# 逐 LIN 条码对账与共用箱分配报告

运行题：`GSB1109-PERSONAL-59500`　当前证据日：2026-12-05　扩展证据日：2026-12-06

## 结论摘要

- LIN 段 11 条；原始限定符/元素对 14 组；接受条码对 10，坏/宽不符条码 1，BP 对 3。
- GTIN 实物身份组 3 个；托盘实物箱 3 个；冲突/异常票 6 张。
- 锚点校验全部符合题面：是；两批控制总件数桥接全部轧平：是。
- 贪心最早 X 先给甲会死锁：是；当前证据可行分配包 1 个，扩展（乙获批 Y 别名）后可行证据包 2 个。

## 锚点 GTIN 认定（原宽度 + GS1 模 10，通过后按 14 位比）

| 限定符 | 原元素 | 约定宽度 | 宽度符合 | 校验位有效 | 规范 GTIN14 | 题面预期 | 符合 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| UP | 036000291452 | 12 | True | True | 00036000291452 | same_inner | True |
| EN | 0036000291452 | 13 | True | True | 00036000291452 | same_inner | True |
| UK | 10036000291459 | 14 | True | True | 10036000291459 | other_packaging_case | True |
| UP | 036000291453 | 12 | True | False |  | bad_checksum_decoy | True |

- `UP 036000291452` 与 `EN 0036000291452` 校验均通过，左补零到 14 位同为 `00036000291452` → 同一内件实物。
- `UK 10036000291459` 校验通过且规范形保持 `10036000291459`，与内件不同 → 另一包装（获签外箱 REL-CASE-001）。
- `UP 036000291453` 校验失败，留在 A-LIN04 原位，不借 `036000291452` 转正。

## 逐 LIN 段对账表（含原始 LIN 写法与选中实物）

| 定位 | 批 | 原始 LIN 元素 | 数量 | 买方 | 状态 | 候选 | 选中实物 | 库位 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A-LIN01 | A | UP:036000291452 \| EN:0036000291452 | 24EA | B-JIA | grouped_inner | 是 |  |  |  |
| A-LIN02 | A | UP:036000291452 \| UK:10036000291459 | 1CS | B-JIA | mixed_case_inner_proven | 是 | PHYS-CASE-X | DOCK-03/A-01 | 双码行获签关系 REL-CASE-001 支撑：外箱 10036000291459 与内件 00036000291452 可拆为箱/内件两种实物分开查 \| 托盘清单实物 PHYS-CASE-X（PALLET-01/DOCK-03/A-01） \| 同一实物 PHYS-CASE-X 被 2 条 LIN 发生引用（A-LIN02, B-LIN02，可能是不同柜台分别扫外箱/内件码）：按实物身份去重，库存只从同一处实物扣除一次 |
| A-LIN03 | A | BP:BP-JIA-CASE | 1CS | B-JIA | demand_ticket_allocated | 是 | PHYS-CASE-Y | DOCK-03/A-02 | 整体登记全局分配（非贪心）：TICKET-JIA -> PHYS-CASE-Y (Y, PALLET-02/DOCK-03/A-02)；证据 ALIAS-JIA-02 |
| A-LIN04 | A | UP:036000291453 | 12EA | B-JIA | gtin_checksum_invalid | 否 |  |  | UP/036000291453 校验位无效，留在原位置且不进候选：GS1 mod-10 check invalid: trailing 3 but computed 2 |
| A-LIN05 | A | EN:0036000291452 \| UK:10036000291466 | 1CS | B-JIA | returned_unproven_relation | 否 | PHYS-CASE-Y | DOCK-03/A-02 | 同一 LIN 给出内件与外箱两个有效但不同的条码，却没有随单已签料件关系；按规则退回该行，不标本行双实物 \| 托盘清单实物 PHYS-CASE-Y（PALLET-02/DOCK-03/A-02） \| 同一实物 PHYS-CASE-Y 被 2 条 LIN 发生引用（A-LIN05, B-LIN05，可能是不同柜台分别扫外箱/内件码）：按实物身份去重，库存只从同一处实物扣除一次 |
| B-LIN01 | B | EN:0036000291452 | 12EA | B-YI | grouped_inner | 是 |  |  |  |
| B-LIN02 | B | EN:0036000291452 | 12EA | B-YI | physical_duplicate_deduped | 是 | PHYS-CASE-X | DOCK-03/A-01 | 托盘清单实物 PHYS-CASE-X（PALLET-01/DOCK-03/A-01） \| 同一实物 PHYS-CASE-X 被 2 条 LIN 发生引用（A-LIN02, B-LIN02，可能是不同柜台分别扫外箱/内件码）：按实物身份去重，库存只从同一处实物扣除一次 |
| B-LIN03 | B | BP:BP-YI-CASE | 1CS | B-YI | demand_ticket_allocated | 是 | PHYS-CASE-X | DOCK-03/A-01 | 整体登记全局分配（非贪心）：TICKET-YI -> PHYS-CASE-X (X, PALLET-01/DOCK-03/A-01)；证据 ALIAS-YI-01 \| 贪心顺序下 X 会被甲先占导致本票饿死；整体登记已为乙保留 X（当前唯一可行签法 TICKET-YI->PHYS-CASE-X） |
| B-LIN04 | B | BP:BP-YI-UNAPPROVED | 1CS | B-YI | bp_not_approved | 否 |  |  | BP BP-YI-UNAPPROVED 在买方 B-YI 的明确查档表中不存在，非获准 BP 不进候选 |
| B-LIN05 | B | UK:10036000291466 | 1CS | B-YI | physical_duplicate_deduped | 是 | PHYS-CASE-Y | DOCK-03/A-02 | 托盘清单实物 PHYS-CASE-Y（PALLET-02/DOCK-03/A-02） \| 同一实物 PHYS-CASE-Y 被 2 条 LIN 发生引用（A-LIN05, B-LIN05，可能是不同柜台分别扫外箱/内件码）：按实物身份去重，库存只从同一处实物扣除一次 |
| B-LIN06 | B | UK:10036000291459 | 1CS | B-YI | physical_occurrence_scan | 是 | PHYS-CASE-X2 | DOCK-07/B-07 | 托盘清单实物 PHYS-CASE-X2（PALLET-03/DOCK-07/B-07） |

## 原始限定符/元素长表（回读主键）

| 行ID | 限定符 | 原元素(保前导零) | 宽度 | 校验 | 规范14位 | 类型 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A-LIN01-P1 | UP | 036000291452 | 12/12 | True | 00036000291452 | barcode | accepted |
| A-LIN01-P2 | EN | 0036000291452 | 13/13 | True | 00036000291452 | barcode | accepted |
| A-LIN02-P1 | UP | 036000291452 | 12/12 | True | 00036000291452 | barcode | accepted |
| A-LIN02-P2 | UK | 10036000291459 | 14/14 | True | 10036000291459 | barcode | accepted |
| A-LIN03-P1 | BP | BP-JIA-CASE | 11/- |  |  | bp | non_barcode |
| A-LIN04-P1 | UP | 036000291453 | 12/12 | False |  | barcode | checksum_invalid |
| A-LIN05-P1 | EN | 0036000291452 | 13/13 | True | 00036000291452 | barcode | accepted |
| A-LIN05-P2 | UK | 10036000291466 | 14/14 | True | 10036000291466 | barcode | accepted |
| B-LIN01-P1 | EN | 0036000291452 | 13/13 | True | 00036000291452 | barcode | accepted |
| B-LIN02-P1 | EN | 0036000291452 | 13/13 | True | 00036000291452 | barcode | accepted |
| B-LIN03-P1 | BP | BP-YI-CASE | 10/- |  |  | bp | non_barcode |
| B-LIN04-P1 | BP | BP-YI-UNAPPROVED | 16/- |  |  | bp | non_barcode |
| B-LIN05-P1 | UK | 10036000291466 | 14/14 | True | 10036000291466 | barcode | accepted |
| B-LIN06-P1 | UK | 10036000291459 | 14/14 | True | 10036000291459 | barcode | accepted |

## 实物台账与单次扣减

| 实物ID | 标签 | GTIN14 | 托盘/库位 | 可分配 | 状态 | LIN 发生 | 报告次数 | 本次签收扣箱 | 扣减点 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| PHYS-CASE-X | X | 10036000291459 | PALLET-01/DOCK-03/A-01 | 是 | available | A-LIN02, B-LIN02 | 2 | 1 | PALLET-01/DOCK-03/A-01 |
| PHYS-CASE-Y | Y | 10036000291466 | PALLET-02/DOCK-03/A-02 | 是 | available | A-LIN05, B-LIN05 | 2 | 1 | PALLET-02/DOCK-03/A-02 |
| PHYS-CASE-X2 | X-occurrence-2 | 10036000291459 | PALLET-03/DOCK-07/B-07 | 否 | already_dispatched | B-LIN06 | 1 | 0 | PALLET-03/DOCK-07/B-07 |

## 整体登记：X 预留与全局分配

- 贪心复现顺序：TICKET-JIA → TICKET-YI；结果死锁：True，饿死票：TICKET-YI。
- 贪心边：
  - TICKET-JIA（A-LIN03）：assigned_first_available -> PHYS-CASE-X ALIAS-JIA-01
  - TICKET-YI（B-LIN03）：starved -> — 

### 当前证据（2026-12-05）唯一可行签法 `FEAS-CURRENT-1`

| 票 | 买方 | BP 证据 | 候选码 | 选中实物 | 库位 | 签收 |
| --- | --- | --- | --- | --- | --- | --- |
| TICKET-JIA | B-JIA | ALIAS-JIA-02 | Y/10036000291466 | PHYS-CASE-Y | DOCK-03/A-02 | signed_unique |
| TICKET-YI | B-YI | ALIAS-YI-01 | X/10036000291459 | PHYS-CASE-X | DOCK-03/A-01 | signed_unique |

- 关键：乙（TICKET-YI）当前仅 X 获准，全局登记把唯一 X 箱 `PHYS-CASE-X` 预留给乙；甲取 Y 箱 `PHYS-CASE-Y`。

### 扩展证据（2026-12-06 乙新增获批 Y 真码 ALIAS-YI-02-NEW）：两种可行证据

**FEAS-EXPANDED-1**
| 票 | BP 证据 | 码 | 实物 | 库位 | 两包共有边 |
| --- | --- | --- | --- | --- | --- |
| TICKET-JIA | ALIAS-JIA-01 | X/10036000291459 | PHYS-CASE-X | DOCK-03/A-01 | 否（条件） |
| TICKET-YI | ALIAS-YI-02-NEW | Y/10036000291466 | PHYS-CASE-Y | DOCK-03/A-02 | 否（条件） |

**FEAS-EXPANDED-2**
| 票 | BP 证据 | 码 | 实物 | 库位 | 两包共有边 |
| --- | --- | --- | --- | --- | --- |
| TICKET-JIA | ALIAS-JIA-02 | Y/10036000291466 | PHYS-CASE-Y | DOCK-03/A-02 | 否（条件） |
| TICKET-YI | ALIAS-YI-01 | X/10036000291459 | PHYS-CASE-X | DOCK-03/A-01 | 否（条件） |

**两种证据里都可证、才予签收的内容：**
- 实物 PHYS-CASE-X：每个可行包都扣 1 箱（2/2）→ 签收扣减 1 箱。
- 实物 PHYS-CASE-Y：每个可行包都扣 1 箱（2/2）→ 签收扣减 1 箱。
- 票 TICKET-JIA：每个可行包都配 1 箱（2/2）→ 签收需求数量 1 箱。
- 票 TICKET-YI：每个可行包都配 1 箱（2/2）→ 签收需求数量 1 箱。
- 票与具体箱的对应在 FEAS-EXPANDED-1/2 之间互换，属条件关系，不在两种证据中同时可证，故不签死具体对应。

## 冲突票与异常台账

| 票号 | 级别 | 类型 | LIN | 实物 | 摘要 | 处置 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| CONF-001-GREEDY-X | high | shared_inventory_allocation | A-LIN03, B-LIN03 | PHYS-CASE-X, PHYS-CASE-Y | 甲的 BP 可指 X 或 Y，乙当前仅 X 可用；按出现顺序把最早 X 给甲会使乙无箱可配（贪心死锁）。 | 整体登记做全局二部匹配：当前唯一可行签法为乙->PHYS-CASE-X（为乙保留 X）、甲->PHYS-CASE-Y；两票各自校验与别名核对通过不等于全局可行。 | resolved_by_global_allocation |
| TICKET-002-BAD-CHECKSUM | info | bad_gtin_checksum | A-LIN04 |  | UP 036000291453 末位校验失败（正确校验位应为 2，原正确码 036000291452 在 A-LIN01/A-LIN02）。 | 坏码留自己原位并排除出候选；不借同组正确编号把它说成有效。 | excluded_bad_checksum |
| TICKET-003-UNAPPROVED-BP | info | unapproved_bp | B-LIN04 |  | BP-YI-UNAPPROVED 在买方乙的查档表中不存在，属于非获准 BP。 | 不使用该业务编号补足别名，该行不进候选。 | excluded_unapproved_bp |
| TICKET-004-RETURN-UNPROVEN-RELATION | warning | unproven_case_inner_relation | A-LIN05 | PHYS-CASE-Y | A-LIN05 同时给 EN 0036000291452（内件）与 UK 10036000291466（Y 箱），但 signed_relations.json 中无 Y 与该内件的获签关系。 | 退回该行，不认证 Y 条码与锚定内件的箱内关系；Y 的实物存在仅由托盘清单独立证明。 | returned_unproven_relation |
| TICKET-005-DEDUP-SAME-PHYSICAL-CASE | info | cross_counter_duplicate_deduction | A-LIN02, B-LIN02 | PHYS-CASE-X | 不同柜台对同一箱 PHYS-CASE-X：A 行带外箱 UK 10036000291459 + 内件 UP 036000291452，B 行只扫内件 EN 0036000291452；REF*PC 指向同一实物。 | 按实物身份合并为一个扣减点 DOCK-03/A-01，库存只从同一处实物扣除一次。 | deduped_single_deduction |
| TICKET-006-SAME-NUMBER-TWO-OCCURRENCES | info | same_gtin_distinct_physical | B-LIN06, A-LIN02 | PHYS-CASE-X2, PHYS-CASE-X | UK 10036000291459 同一号码对应两次物理发生：PHYS-CASE-X（可分配，A-LIN02/B-LIN02）与 PHYS-CASE-X2（已随 DISP-20261130-OTHER 发出，B-LIN06）。 | 按 physical_id 分开登记，不按同号合并；X2 不可分配，不占用本次 X 的一箱配额。 | kept_separate_occurrences |

## 批次就绪度：可独立确定条目与共用库存冲突票

| 批次 | 买方 | LIN 数 | 状态分布 | 总件数桥接轧平 | 可独立确定 | 异常/共用库存相关 | 冲突票 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| DISP-20261201-A | B-JIA 买方甲 | 5 | {"demand_ticket_allocated": 1, "grouped_inner": 1, "gtin_checksum_invalid": 1, "mixed_case_inner_proven": 1, "returned_unproven_relation": 1} | True | A-LIN01, A-LIN02 | A-LIN03, A-LIN04, A-LIN05 | CONF-001-GREEDY-X, TICKET-002-BAD-CHECKSUM, TICKET-004-RETURN-UNPROVEN-RELATION, TICKET-005-DEDUP-SAME-PHYSICAL-CASE |
| DISP-20261203-B | B-YI 买方乙 | 6 | {"bp_not_approved": 1, "demand_ticket_allocated": 1, "grouped_inner": 1, "physical_duplicate_deduped": 2, "physical_occurrence_scan": 1} | True | B-LIN01, B-LIN02, B-LIN05, B-LIN06 | B-LIN03, B-LIN04 | CONF-001-GREEDY-X, TICKET-003-UNAPPROVED-BP, TICKET-005-DEDUP-SAME-PHYSICAL-CASE, TICKET-006-SAME-NUMBER-TWO-OCCURRENCES |

## 回读方式

```bash
python -m x12.reconcile --data data/reconcile --out out
python -m x12.readback --data data/reconcile --out out
pytest tests/test_reconcile.py -q
```
