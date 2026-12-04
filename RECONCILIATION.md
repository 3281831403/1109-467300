# X12 LIN 两批供货预报合并对账（GSB1109-PERSONAL-59500）

货号组要求把两批 X12 LIN 供货预报按 **UP/EN/UK 原宽度 + GS1 模 10 校验** 认 GTIN，再用**获签箱内关系、买方 BP 别名查档表、实际托盘清单**关联同一批发出去的明细，解决同号多次物理发生、跨柜台外箱/内件重复扣减、以及 X/Y 一箱库存的全局分配冲突，并交付可回读的逐 LIN 对账表。

本仓库在冻结的 `spaceavocado-x12` 解析库上新增了一条可核的对账能力（纯标准库 + 本库 `Context`），并用题面锚点构造了完整小样数据，端到端跑出对账表、回读校验与测试。

## 复跑

```bash
cd <workspace>
.venv/bin/python -m x12.reconcile --data data/reconcile --out out
.venv/bin/python -m x12.readback   --data data/reconcile --out out
.venv/bin/python -m pytest tests/test_reconcile.py -q
```

当前结果：对账引擎运行成功；`readback` 18/18 检查通过；全量测试 `48 passed`（原库 36 + 新增 12）。

## 交付物

- `out/lin_reconciliation.csv` — **逐 LIN 原始限定符/元素长表（主交付表）**：每行一个 `(LIN, 限定符, 原元素)`，含原宽度/实际宽度/校验位/规范 GTIN14、原始 LIN 全文、数量、BP 证据、选中实物 ID/托盘库位、去重组、状态、是否进候选、判定说明。
- `out/lin_segments.csv` — 逐 LIN 段表：每条 LIN 的原始写法、全部限定符对、状态与选中实物。
- `out/lin_reconciliation.json` — 完整结构化结果（锚点核验、批次桥接、身份组、实物台账、贪心复现、两情景分配包、共同签收集、冲突票、批次就绪度）。
- `out/allocation_registry.csv` — 当前唯一签法 + 扩展证据两种可行包的全部边与证据 ID。
- `out/conflict_tickets.csv` — 6 张冲突/异常票及处置。
- `out/reconciliation_report.md` — 中文可读报告（含全部表格）。
- `out/readback_report.json` — 回读校验回执（18 项检查）。
- `x12/gtin.py` — 宽度约定、GS1 模 10、原宽度校验、14 位规范形归并；条码全程字符串。
- `x12/reconcile.py` — X12 LIN 读取（基于 `x12.parser.context.Context`）、证据解析、全局分配/枚举/共同签收、表格与报告生成、CLI。
- `x12/readback.py` — 独立回读器：从磁盘重载 CSV/JSON 并对照源 X12 与证据表重算。
- `tests/test_reconcile.py` — 12 个测试，含用仓库自带 schema 解析器解析两份 X12 并断言前导零原样保留。
- `data/reconcile/` — 小样证据包与两份 X12 批次（字典与行对照见 `data/reconcile/README.md`）。

## 关键结论

**GTIN 认定**
- `UP 036000291452`（12 位，校验 2）与 `EN 0036000291452`（13 位，校验 2）通过后左补零同为 `00036000291452` → 同一内件实物。
- `UK 10036000291459`（14 位，校验 9）规范形不变 → 另一包装（外箱），由获签关系 `REL-CASE-001` 证明每箱 12 件该内件；不与内件按相似数字合并。
- `UP 036000291453` 校验失败（应为 2），保留在 `A-LIN04` 原位并排除候选，不被同组正确码救回。

**实物去重与单次扣减**
- `A-LIN02`（UP+UK 双码）与 `B-LIN02`（仅 EN 内件码）经 `REF*PC=PHYS-CASE-X` 指向同一托盘箱 `PALLET-01/DOCK-03/A-01`：两个柜台的外箱/内件报告合并为一个扣减点，签收扣箱 1 次（报告发生 2 次）。
- `UK 10036000291459` 同号还有第二次物理发生 `PHYS-CASE-X2`（`B-LIN06`，已随另一批发走、不可分配）：按 `physical_id` 分开，不与 `PHYS-CASE-X` 合并，也不占本次 X 配额。

**X/Y 全局分配（题面核心冲突）**
- 甲票 `TICKET-JIA`（`A-LIN03`，买方 `B-JIA`）的获准 BP 别名指向 X=`PHYS-CASE-X`（`ALIAS-JIA-01`）与 Y=`PHYS-CASE-Y`（`ALIAS-JIA-02`）。
- 乙票 `TICKET-YI`（`B-LIN03`，买方 `B-YI`）当前仅 X 获准（`ALIAS-YI-01`；Y 行 `ALIAS-YI-02-PENDING` 未批）。
- 贪心按出现顺序“第一条可查码”会把最早的 X 给甲（引擎复现 `greedy.deadlock=true`、`starved=[TICKET-YI]`）。
- 整体登记做全局二部匹配，当前证据下唯一可行签法：**乙 → `PHYS-CASE-X`（为乙保留 X），甲 → `PHYS-CASE-Y`**；两票各自的校验与别名核对通过只说明局部合法，全局登记另行保证不卡死。

**扩展证据与共同签收**
- 若 `2026-12-06` 乙新增获批真码 `ALIAS-YI-02-NEW`（Y=`UK 10036000291466`→`PHYS-CASE-Y`），则出现两种可行证据包：`FEAS-EXPANDED-1`（甲→X、乙→Y）与 `FEAS-EXPANDED-2`（甲→Y、乙→X）。
- 只签收两包中都可证的内容：两张票各需并各配 1 箱；`PHYS-CASE-X`、`PHYS-CASE-Y` 每个可行包都各扣 1 次（合计 2 箱、两个不同实物、无共用）。票↔具体箱的对应在两包之间互换，列为条件边，不签死。

**剔除与退回**
- 坏校验码 `A-LIN04`、非获准 BP `B-LIN04`（`BP-YI-UNAPPROVED` 不在查档表）不进候选。
- `A-LIN05` 同时给内件码与 Y 外箱码但无获签关系 → 退该行，不用同组正确编号或相似度补证；Y 的实物存在仅由托盘清单独立支持。
- 两批控制总件数桥接均轧平：A 批声明 36 件（`A-LIN01` 24 EA + `A-LIN02` 1 箱×12），B 批声明 24 件（`B-LIN01` 12 EA + `B-LIN05` 1 箱×12）。

## 题面要求 → 证据位置

| 题面要求 | 实现与证据 |
| --- | --- |
| 按 UP/EN/UK 原宽度和检查位认 GTIN | `x12/gtin.py`；`out/lin_reconciliation.csv` 宽度/校验列；`tests/test_reconcile.py::test_anchor_gtin_widths_checks_and_canonical_identity` |
| UP≡EN 同一内件、UK 另一包装 | `item_groups`（JSON/MD）；锚点检查 4 行；同名测试 |
| 获签箱内关系、BP 别名、实际托盘清单关联明细 | `data/reconcile/{signed_relations,bp_aliases,pallet_inventory}.json`；`x12/reconcile.py` 证据解析；报告各表 |
| 不合并同号两次物理发生 | `PHYS-CASE-X` vs `PHYS-CASE-X2`；`TICKET-006`；测试 `test_same_gtin_two_physical_occurrences_stay_separate` |
| 跨柜台外箱/内件同箱只扣一次 | `A-LIN02`+`B-LIN02`→`PHYS-CASE-X` 去重台账；`TICKET-005`；回读 `single-deduction-and-occurrence-separation` |
| 最早 X 给甲会卡乙；整体登记给 X 留位 | 贪心复现 + 全局唯一签法 乙→X/甲→Y；`CONF-001-GREEDY-X`；测试 `test_greedy_deadlock...` |
| 后来获批另一真码使乙可用 Y；列两种可行证据；只签两情皆可证的数量与关系 | `scenarios.expanded` 两包 + `common_signed`；`allocation_registry.csv`；测试 `test_expanded_evidence...` |
| 坏校验码、非获准 BP 不进候选 | `A-LIN04`/`B-LIN04` 状态与 `candidate_eligible=False`；测试 `test_bad_checksum...` |
| 确能回读的逐 LIN 表，查得到原限定符、原元素、选中实物 | `out/lin_reconciliation.csv`（36 列）+ `x12/readback.py` 18 项回读（含源段逐字比对） |
| 不可配齐批次指出独立确定条目与共用库存冲突票 | `out/conflict_tickets.csv` 6 票 + `batch_readiness`（每批独立条目/异常相关条目/冲突票）；报告末节 |
| 普通 x12 解析仍保原元素写法 | 新增模块基于本库 `Context`；`tests/test_reconcile.py::test_x12_library_schema_parse_preserves_original_elements` 用 schema 解析器断言前导零原样 |

## 说明与边界

- 运行环境未向工作区提供任何 X12/别名/托盘数据文件（工作区初始仅含 `x12` 库快照，会话无数据附件，外网与题录目录均被沙箱限制）。`data/reconcile/` 是按题面锚点与约束落地的**标准小样**，引擎本身完全数据驱动：替换为真实两批 X12 与三份证据表即可对真实数据跑同一流程；`readback` 会逐行对照真实源文件。
- 未改动 `x12/` 既有模块与既有测试；新增文件为 `x12/gtin.py`、`x12/reconcile.py`、`x12/readback.py`、`tests/test_reconcile.py`、`data/reconcile/`、`out/` 与本文档。未做 git commit。
