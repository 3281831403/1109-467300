# X12 退件核回案例集（GSB1109-PERSONAL-59501）

本目录是 `x12/reconcile/` 核对层的可运行案例，覆盖题面要求的三种情形：

| 目录 | 批准单制度 | 覆盖的题面要点 | 引擎结论 |
| --- | --- | --- | --- |
| `case_a_occurrence/` | 原发生号签署 | 一份 ST 两个 REF，原发生 `#4`/`#9`；重发在第一段前插入同字面 REF（新版 `#2`）并调循环、成分分隔符 `^`→`:`；退件 `RA-01` 只给新版位置 `#10` + `REF03` 第 2 成分；新版 `A::C` 中间明确空、第 4 成分缺席；接收确认 `#9` 仍在 | `RA-01 → 原发生 #9`；插入段 `#2` 标记为无原身份的同字面陷阱 |
| `case_b_ranges/` | 有序粗略编辑范围 | 另一存档只有两组有序编辑范围，两个 REF 字面完全相同（`DUP-LIT-777`）；首退 `RB-01` @新版 `#11` 可同时映射 `#4`/`#9`；后续退件 `RB-02` 点名原发生 `#4` 且约束其段次 `#5` 在 `RB-01`(`#11`) 之前 | 先列双可行 `{#4,#9}`；整组重算后 `RB-02→#4`、`RB-01→#9`（唯一解） |
| `case_c_conflict/` | 原发生号签署 | 退件 `RC-01` 称 `REF` @新版 `#4`，真实物理段是 `DTM`；下一个同名 REF 在 `#5` | 冲突单列，状态 `conflict`，不滑动到 `#5`，不自动归属 |

每个案例目录包含：

- `original.x12`：原发存档真实物理字节（`~` 分段、`*` 分元素；成分分隔符按 ISA16 探测，Case A 原发为 `^`）。
- `resend.x12`：重发存档（允许插段、删点名原发生、换成分分隔符等编辑）。
- `approval.json`：批准单。`regime="occurrence"` 时用 `identifiable_occurrences` + `allowed_edits`（可含 `resend_st_ordinal` 签署插入位）+ `receipt_confirmations`；`regime="ordered_edit_ranges"` 时用有序 `ranges`（原发生区间 ↔ 新版段次区间 + 获准编辑）。
- `returns.json`：退件列表，字段含 `id`、`group`、`claim_segment`、`new_st_ordinal`（收件方按其实际收到的 ST 起算的 1-based 段次，ST 计为 1）、`element_tag`（如 `REF03`）、`component_no`、`quoted_text`、`arrival_order`、可选 `names_original_occurrence` 与 `order_constraint`。
- `mapping_results.json`、`RECONCILIATION_REPORT.md`：运行产物。

运行：

```bash
.venv/bin/python reconcile_returns.py reconcile_case            # 全部案例 + 套件总报告
.venv/bin/python reconcile_returns.py reconcile_case/case_a_occurrence
.venv/bin/python -m pytest tests/test_reconcile.py -q
```

接入真实存档时，把原发/重发字节与批准单、退件清单按上述约定放入一个案例目录即可；
核对层不依赖本目录的演示数据，`PhysicalMessage.load` 直接读取任意真实 X12 物理文件，
普通 `x12.parser.parse` 仍按原方式运行并作为基线输出保留。
