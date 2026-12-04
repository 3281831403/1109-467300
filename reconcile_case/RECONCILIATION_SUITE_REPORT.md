# GSB1109-PERSONAL-59501 · X12 退件柜两次发送核回原字段总报告

本报告由 `reconcile_returns.py` 基于 `x12/reconcile/` 核对层生成：物理段与成分槽证据来自真实存档字节，普通 `x12.parser.parse` 输出原样保留为基线；身份认定只依据 ST 内真实物理段次、循环结构与批准单签署对应，不把当前循环路径或段名当作原身份。

## 结论速览

### case_a_occurrence_4_9（批准制度：`occurrence`）

- 退件 `RA-01`：状态 `mapped_unique`；候选映射 [9]；最终归属 **原发生 #9**

### case_b_ranges_dual_mapping（批准制度：`ordered_edit_ranges`）

- 退件 `RB-01`：状态 `group_resolved`；候选映射 [4, 9]；最终归属 **原发生 #9**
- 退件 `RB-02`：状态 `named_anchor_confirmed`；候选映射 [4]；最终归属 **原发生 #4**

### case_c_name_position_conflict（批准制度：`occurrence`）

- 退件 `RC-01`：状态 `conflict`；候选映射 —；最终归属 **无归属（冲突/插入段/未决）**
- 冲突 `RC-01`：称 `REF` @#4，实段 `DTM`；下一同名段 #5 未滑动采用。

## 分案例详报

- `reconcile_case/case_a_occurrence/RECONCILIATION_REPORT.md` — 逐张退件证据链、候选映射与组重算
- `reconcile_case/case_a_occurrence/mapping_results.json` — 机器可读完整结果
- `reconcile_case/case_b_ranges/RECONCILIATION_REPORT.md` — 逐张退件证据链、候选映射与组重算
- `reconcile_case/case_b_ranges/mapping_results.json` — 机器可读完整结果
- `reconcile_case/case_c_conflict/RECONCILIATION_REPORT.md` — 逐张退件证据链、候选映射与组重算
- `reconcile_case/case_c_conflict/mapping_results.json` — 机器可读完整结果
