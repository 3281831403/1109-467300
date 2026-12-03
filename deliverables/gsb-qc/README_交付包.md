# GSB1109 质检宽表交付包

本目录由 `rows.qc_pivot` 按 `rules/gsb_pivot_rules.json` 的保存规则一键生成，
包含交给报表的宽表与足以复原原纵表、核清损失、执行月报增量更新的全部来源材料。

## 自检结果

- 检查项：21，通过：21，失败：0
- 全部通过：True
- 明细见 `verification_report.json`；复跑：`.venv/bin/python scripts/gsb_qc_scenario.py build`

## 目录索引

- 根目录 `报表宽表_*.csv`：直接交给报表的宽表副本（每个项目一对数值+单位列，
  非有值状态用 `未报送`/`不适用` 标记，明确发空留空并由状态/凭据列佐证）。
- `wide/`：宽表全量版本。`*_pairs.csv` 是交给报表的“每个项目一对数值+单位列”版本；
  `*_extended.csv` 额外带 `状态/凭据` 列，区分 有值/明确发空/适用未发/不适用。
  - `wide_q1_published_*`：第一季原发布稿（第一批磨耗现行 12.5mm）
  - `wide_q1_withdrawn_*`：撤回第二次发生号后的瞬间（明确空，指回 REC-Q1-0001）
  - `wide_q1_corrected_*`：更正稿（叠加撤回与晚到 8.7mm；现行仍为第一次空）
  - `wide_q2_published_*`：第二季（磨耗 %·v2，仅部分门店适用）
  - `wide_cross_season_version_split_*`：跨季同名短名版本分列总宽表
- `audit/`：每个宽格的状态、现行凭据、候选/撤回/空值/晚到计数（核损台账）
- `restore/`：按规则+凭据台账复原的原纵表；`*_source_shape.csv` 为源五字段形状，
  `*_evidence.csv` 带记录 ID/发生号/原发生时间/追认与撤回状态
- `reconcile/`：各稿核清损失表
- `monthly/`：月报增量更正包（仅 1 个受影响宽格 + 对应凭据，不重放整季）
- `queries/narrative_queries.json`：任务书六组查询的结构化答案与时间线
- `rules/`：保存的转宽/复原规则；`source_materials/`：原始五字段纵表、
  项目定义、适用清单、发生台账、追认日志、更正事件

## 关键口径

1. `磨耗[mm·v1]`（MW-MM-Q1）与 `磨耗[%·v2]`（MW-PCT-Q2）是两个项目定义，
   列组独立、单位不换算、跨季不借值。
2. 现行值按原发生时间取未撤回最后一项，不按接收时间。
3. 撤回按发生号精确作用于一次出现；原发布稿与更正稿互不覆盖、可分别查询。
4. 身份用 record_id/occurrence_id/自然键，不依赖源行绝对顺序；重复记录逐条追认。
