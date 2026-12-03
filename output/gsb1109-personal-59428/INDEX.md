# GSB1109-PERSONAL-59428 瓦片合样例产物索引

本目录由 `examples/gsb59428_tile_merge_demo.py` 用仓库内 `pypcd4.tilemosaic` 生成，
所有 PCD 均经 pypcd4 写出并重新读回核验。复现：

```shell
.venv/bin/python examples/gsb59428_tile_merge_demo.py
```

## 场景 A：2 行 4 列小样（首件左 2 列；第二件上排第 2–4 列）

- 输入存档与随档小模板：`scenario_a/bundle/manifest.json`、`scenario_a/bundle/tiles/`、
  `scenario_a/bundle/fill_template.pcd`
- 正式二维网格 PCD（WIDTH=4 HEIGHT=2 POINTS=8，含 x/y/z/intensity/rgb）：
  `scenario_a/mosaic_2x4_official.pcd`
- 覆盖表（CSV/JSON，逐格状态、来源部件、档内点号、样点号、字段一致性、NaN 证据）：
  `scenario_a/coverage.csv`、`scenario_a/coverage.json`
- 中文合并报告（含按部件号查询与汇总）：`scenario_a/merge_report.md`
- 原有不组织合并习惯产物（HEIGHT=1，7 点）：`scenario_a/legacy_unorganized_concat.pcd`

关键结论：重叠格 `(0,1)` 两份样点号均为 1、字段一致 → 正式 PCD 只重开一份坐标，
覆盖表登记 `P-A-LEFT2#档内点号1` 与 `P-B-TOP234#档内点号0` 两份来源；
下排第 3、4 列 `(1,2),(1,3)` 未拍，写入小模板 NaN 填充但覆盖表记 `not_shot_filled`；
`(1,0)` 是真实采到且 intensity 同为 NaN 的像素（样点号 4），状态 `measured` 并保留证据。

## 场景 A 冲突变体：重叠格两份点号不同

- 报告（先报 `(0,1)` 格两次原测，不挑前一次）：`scenario_a_conflict/conflict_report.md`、
  `scenario_a_conflict/conflict_report.json`
- 该束不产出正式 PCD（`merge` 结果 `cloud=None`）。第二件重叠点样点号改为 901，
  与首件的 1 冲突，报告逐字段列出两份原测。

## 场景 B：两条重扫轨次 + 已签轨次（一行三格，平移候选）

- 交接单（每轨一组共用候选编号）：`scenario_b/bundle/handover.json`
- 多解逐格报告（4 个候选组合、2 个可行交叉解、同选一格冲突、NaN=NaN、候选依赖、按部件追索）：
  `scenario_b/alignment_report.md`、`scenario_b/alignment_report.json`
- 两个可行解的候选草稿 PCD/覆盖表（明确非正式）：`scenario_b/drafts/`
- 交接单签认选择：`scenario_b/signed_choice.json`
- 签认后才产出的正式 PCD 与覆盖表：`scenario_b/official_roll_1x3.pcd`、
  `scenario_b/coverage_official.csv`、`scenario_b/coverage_official.json`、
  `scenario_b/official_report.md`

关键结论：`TRK-R1`(样点号101) 与 `TRK-R2`(样点号202) 各可放第 1/第 2 格；
单轨任一选择均可行；两轨同选一格（组合 #0/#3）在 `(0,0)` 或 `(0,1)` 出现不同原点号冲突；
交叉组合 #1/#2 为两个多解；已签 `TRK-SIGNED`(样点号3001) 固定第 3 格；
未拍格不产生约束，真实 NaN（R1/R2/SIGNED 的 intensity）仍参与样点号核验。
未签认时 `publish_official()` 抛出 `AlignmentNotUniqueError`，签认 `R1-C1 + R2-C2` 后才出正式 PCD。

## 自验证

- 机器可读核验结果（每项要求一条 PASS/FAIL）：`verification_report.json`
