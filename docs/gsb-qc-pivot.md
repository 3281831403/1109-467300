# GSB1109 质检长表转宽：版本口径、草稿复原与增量月报

本文件说明本次在 `rows` 仓库中交付的质检纵表→宽表新口径。它是一条**新口径**
（实现于 `rows/qc_pivot.py`，仅用标准库，`rows.Table` 为惰性适配），
**没有修改 `rows/operations.py`**：未启用新口径时 `rows.transpose` 保持库内
原有行为，回归断言见 `tests/tests_qc_pivot.py::test_transpose_legacy_caliber_unchanged`
与仓库原有 `tests/tests_operations.py`。

## 一句话交付

- 交给报表的宽表：`deliverables/gsb-qc/wide/wide_cross_season_version_split_pairs.csv`
  （跨季版本分列）与各稿 `wide_*_pairs.csv`（每个项目一对“数值/单位”列）。
- 足够复原的来源材料：`deliverables/gsb-qc/source_materials/`（原始五字段纵表、
  项目定义版本、各季适用清单、发生台账、追认日志、更正事件）、
  `rules/gsb_pivot_rules.json`（保存的规则）、`restore/`（复原纵表）、
  `audit/` 与 `reconcile/`（宽格凭据与核损）。
- 月报增量包：`deliverables/gsb-qc/monthly/`。
- 六组指定查询的结构化答案：`deliverables/gsb-qc/queries/narrative_queries.json`。
- 自检报告：`deliverables/gsb-qc/verification_report.json`（21 项检查全部通过）；
  自动化测试：`tests/tests_qc_pivot.py`（17 个用例全部通过）。

复跑：

```bash
.venv/bin/python scripts/gsb_qc_scenario.py build
.venv/bin/python -m pytest tests/tests_qc_pivot.py -q
.venv/bin/python -m rows.qc_pivot query --draft CORRECTED-Q1 \
    --store ST01 --batch B2026Q1-001 --definition MW-MM-Q1
```

## 场景数据（与任务书一一对应）

| 要素 | 取值 |
| --- | --- |
| 门店 | `ST01` 杭州湖滨店、`ST02` 宁波天一店、`ST03` 温州五马店 |
| 第一季批次 | `B2026Q1-001`（第一批，焦点）、`B2026Q1-002` |
| 第二季批次 | `B2026Q2-001`、`B2026Q2-002` |
| Q1 磨耗定义 | `MW-MM-Q1`，短名 `磨耗`，版本 `v1`，单位 `mm`（毫米） |
| Q2 磨耗定义 | `MW-PCT-Q2`，短名 `磨耗`，版本 `v2`，单位 `%`（百分数） |
| 短名相等事实 | 采集方确认两项短名此前确实相等（`item_definitions.csv` 备注 + 规则 `item_definitions.known_version_split`） |
| Q1 第一批两次出现 | `REC-Q1-0001`（第一次，`occurrence_id` 为空，数值空，2026-01-10 09:00）；`REC-Q1-0002` / 发生号 `OCC-2026Q1-B001-MW-02`（第二次，12.5 mm，2026-01-12 11:30） |
| 撤回 | `CORR-20260519-W01`，按发生号撤回 `OCC-2026Q1-B001-MW-02` 这一次显示 |
| 晚到旧值补单 | `SUPP-20260520-L01` / `REC-Q1-9001` / 原出现 ID `OCC-2026Q1-B001-MW-L00`，8.7 mm，原发生时间 **2026-01-05 08:30（早于第一次空值）**，接收时间 2026-05-20 |
| Q2 磨耗适用范围 | 仅 `ST01/B2026Q2-001`、`ST02/B2026Q2-001`、`ST01/B2026Q2-002`；`ST03/B2026Q2-001` 不在清单（不适用） |
| Q2 四态样例 | ST01/B001=3.2% 有值；ST02/B001 适用未发（`未报送`）；ST01/B002 明确发空；ST03/B001 不适用（`不适用`） |
| 重复记录 | `ST02/B2026Q1-001` 磨耗 `REC-Q1-0003` 与 `REC-Q1-0004`（同为 10.8 mm，不同记录号/发生号），追认日志逐条登记 |

## 关键口径

1. **版本分列，不接同列、不转单位。** 列头由保存规则的模板
   `{短名}[{单位}·{版本}]{角色}` 生成，因此同名项落地为
   `磨耗[mm·v1]数值/单位/状态/凭据` 与 `磨耗[%·v2]数值/单位/状态/凭据`
   两组互不相交的列。跨季总宽表
   `wide_cross_season_version_split_*.csv` 同时含两组列：Q1 批次在 `%·v2`
   列一律 `不适用`，Q2 批次在 `mm·v1` 列一律 `不适用`；`12.5/8.7` 永远不出现在
   `%` 列，也没有任何毫米→百分数换算。
2. **三种（实为四种）空白严格分流。** 解析器对每个 `(门店,批号,定义)` 输出
   `VALUE / EXPLICIT_EMPTY / APPLICABLE_NO_ROW / NOT_APPLICABLE`（外加
   全撤回的 `WITHDRAWN`）。报表对列 CSV 用不同可见标记：有值写数字；明确发空
   数值格留空但扩展表 `状态=明确发空` 且 `凭据` 指回那次空值出现；适用未发写
   `未报送`；不适用写 `不适用`、单位格 `—`。
3. **现行值按原发生时间，不按接收时间。** `select_current` 在未撤回出现中取
   `max((occurred_at, occurrence_id, record_id))`。更正稿焦点键的时间线为
   晚到 8.7（01-05）→ 第一次空（01-10）→ 第二次 12.5（01-12，已撤回），
   故现行仍选中第一次空值，宽格显示明确空并指回 `record:REC-Q1-0001`。
   测试 `test_current_selection_uses_occurred_time_not_receipt_time` 用合成
   反例证明：若晚到记录原时间晚于空值，则它会成为现行——排序确实由
   `occurred_at` 驱动。
4. **草稿不可变、分别查询。** `PUBLISHED-Q1-20260201` 台账只含发布时的两条
   焦点原材料，任何更正都在深拷贝上叠加；`WITHDRAWN-Q1-20260519` 只应用撤回；
   `CORRECTED-Q1-20260520` 应用撤回+晚到补单。发布稿查询永远还原两条原材料与
   12.5；更正稿中撤回集合恰好是 `{REC-Q1-0002}`，晚到记录挂在
   `MW-MM-Q1` 下。
5. **身份不靠行序，重复可逐条追认。** 定位键是
   `(store_id, batch_id, definition_id)`，记录身份是 `record_id`，发生号是
   `occurrence_id`；CSV 以 `utf-8-sig` 读写，装载后全部进字典/排序。
   `test_result_independent_of_source_row_order` 把登记台账与原始纵表行随机
   洗牌后重建，宽表逐格相等。`ratifications.csv` 对 `REC-Q1-0003/0004`
   分别追认；库 API `Ledger.ratify(record_id, ...)` 按记录号独立生效。
6. **月报增量更新。** `build_monthly_package` 对比发布稿与更正稿同构宽表的
   单元格签名，差异只有 1 格（12.5/有值/OCC-…-02 → 空/明确发空/REC-Q1-0001），
   总包声明 `replay_full_season=false`、`scope_keys=[[ST01,B2026Q1-001,MW-MM-Q1]]`，
   证据含两个事件与三条纵表凭据；`monthly_cell_patch.csv` 是可直接入账的逐格补丁。
7. **按保存规则复原并核损。** `restore_source_long` 还原源五字段形状
   （发布稿与 `long_q1_raw.csv` 多重集一致，含两条相同 10.8 重复行）；
   `restore_evidence_long` 保留每条出现的 ID、时间、性质、现行/已撤回/在册状态与
   追认信息；`verify_wide_csv_against_ledger` 用规则模板反解落盘宽表表头并逐格
   与台账核对（自检 GSB-20）；`reconcile/*.csv` 给出每格原始/有效/撤回/空值/
   晚到计数与说明，即“核清损失”：被撤回的 12.5 从现行移除但凭据行保留，
   没有任何原材料被删除。

## 需求 → 实现/产物/测试 追溯

| 任务书要求 | 实现 | 产物 | 测试/自检 |
| --- | --- | --- | --- |
| 源五字段、报表每项目一对数值/单位列 | `build_wide_table` + 规则模板 | `wide/*_pairs.csv` | `test_saved_rules_split...`、GSB-02 |
| 每份表带当时适用项目清单 | `Applicability` + `applicability_q1/q2.csv` | `source_materials/applicability_*.csv` | GSB-10 |
| 不适用/适用未发/发空三态不能都是空格 | `resolve_cell` 四分流 + 状态/凭据列 | `wide/*_extended.csv`、`audit/` | `test_q2_four_states...`、GSB-10/17 |
| 按保存规则恢复原纵表行并核清损失 | `RuleBook`、`restore_*`、`reconciliation_rows`、`verify_wide_csv_against_ledger` | `restore/`、`reconcile/` | GSB-18/19/20 |
| Q1 毫米、Q2 同名百分数，短名曾相等 | `ItemDefinition` 版本化 + 规则拆分 | `item_definitions.csv`、跨季宽表 | GSB-02/09/12 |
| 同一列不接两种类型、不转单位 | 列头按 definition 版本分组；单位一致性校验 | `wide_cross_season_version_split_*` | GSB-11/12 |
| 第一批两次出现（空/值），宽表现行第二次 | 时间排序选择 | `wide_q1_published_*` | GSB-03/04 |
| 允许将来撤回这次显示；撤回前有数、撤回后明确空并指回第一次 | `CorrectionEvent/WITHDRAW` + 三个草稿 | `wide_q1_withdrawn_*`、`monthly/` | GSB-05/06 |
| Q2 该项仅部分门店适用，不借 Q1 | 适用清单缺失即 NOT_APPLICABLE | `wide_q2_*`、跨季表 | GSB-10/11 |
| 交付一份宽表 + 足够复原的来源材料 | `run_pipeline` 自包含交付包 + `manifest.json` 哈希 | `deliverables/gsb-qc/` | GSB-21、`test_pipeline_writes_bundle...` |
| 不靠行绝对顺序找批次；重复逐条追认 | 自然键 + record_id/occurrence_id + `Ledger.ratify` | `occurrence_registry_*.csv`、`ratifications.csv` | GSB-13/14 |
| 没开新口径的 `rows.transpose` 保持 | 未改 `rows/operations.py`；新逻辑在独立模块 | — | `test_transpose_legacy_caliber_unchanged`、GSB-01、原有 `tests_operations.py` |
| 月报不因撤回重放整季，范围=受影响宽格+凭据 | `build_monthly_package` | `monthly/*` | GSB-16、`test_monthly_package...` |
| 补单携带定义版本与原出现 ID | `CorrectionEvent`/`Occurrence` 字段 + 装载校验 | `corrections.csv`、证据纵表 | GSB-07/09 |
| 切到 Q2 后再收 Q1 撤回+晚到旧值；分别查发布稿/更正稿 | 四个不可变草稿 + `query` CLI | `queries/narrative_queries.json` | GSB-08、`test_query_cli...` |
| 发布稿可还原两条原材料；更正稿只撤有发生号那次；晚到归旧定义 | 草稿深拷贝隔离 + 按 occurrence_id 精确撤回 | `restore/restored_q1_*` | GSB-04/06/08/19 |
| 现行按原发生时间、不按接收时间；晚到时间设在第一次空之前仍显空 | `select_current` | 叙事 Q4 时间线 | GSB-07/15、`test_current_selection...` |
| 三态与撤回在各稿仍可区分 | 每稿独立宽表/核损/复原，状态码贯穿 | 全部 `wide/audit/reconcile/restore` | GSB-17 |

## 模块 API 速览

- `rows.qc_pivot.load_rules(path)` / `RuleBook.header(definition, role)`
- `load_stores / load_definitions / load_applicability / load_registry /
  load_ratifications / load_corrections`
- `Ledger.add / by_key / withdraw / ratify / clone`
- `select_current(occurrences)`、`resolve_cell(...)`
- `build_wide_table(...) -> WideTable`（`write_csv`、`to_rows_table`、`resolution_map`）
- `restore_source_long` / `restore_evidence_long` / `reconciliation_rows`
- `build_monthly_package` / `monthly_patch_rows`
- `assemble_scenario(data_dir, rules) -> ScenarioBundle`（含 `checks` 预言）
- `run_pipeline(data_dir, rules_path, out_dir)` 生成整套交付物与
  `verification_report.json`；`main(argv)` 提供 `build` / `query` 子命令。

## 环境说明

引擎与测试只依赖 Python 标准库与仓库自身的 `rows` 包（CSV 插件路径未被使用）。
当前 `.venv` 未安装 lxml/openpyxl/click 等可选依赖，因此仓库中依赖这些插件的
既有测试在本环境会在收集/运行时跳过或报错，与本次改动无关；核心
`tests_table / tests_fields / tests_operations / tests_plugin_csv /
tests_plugin_json / tests_plugin_dicts / tests_qc_pivot` 等共 200+ 用例通过。
