# rainreplay — 雨量更正页 + 封存回条补表引擎

面向题目 **GSB1109-PERSONAL-62766** 的交付物。把“雨量原卷关档后到达的更正页”
做成一套可复核、可逐版续核的补表流水线：

- 首版读取完整来件（`graph.json` 原图 + `rain_pages/` 原雨量页），逐分钟模拟，
  随报表保存不可变回条账本 `receipts.jsonl`（到过哪里、什么时候、还剩多少）。
- 封档后的更正轮**只**读取上一版 run 目录里的回条/冻结图/封存源量与更正页，
  不再打开任何原雨量页；输出新版表、新回条、两次签发合并附件和差异核对。
- 分流比例采用 **pysheds D-infinity 实流比例**（`Grid.flowdir(routing='dinf')`
  + `Grid.angle_to_d8`，由仓库自带 `data/dem.tif` 实算），每条原边带分钟耗时。
- 监测口每分钟按原入雨源号值班顺序、对每分钟限定总量 greedy 签收；水只在第一次
  被某口收下时记在该口；余水沿原出边按 D-infinity 比例继续走。
- 任意查时点把水量分为 **已首收 / 在途 / 实际出图（到出口）/ 未入源**。
- 原图本期不改：图快照带 `graph_sha256`，所有版本共用同一张冻结图。

## 目录

```
rainreplay/                 引擎包（仅标准库 + 可选 pysheds/rasterio）
  model.py                  图/节点/边/源/更正页数据模型与校验（DAG、比例和）
  engine.py                  分钟步进模拟、限量值班签收、首收凭证、时点状态
  ledger.py                 回条 JSONL、快照、封档清单、上一版加载
  attachments.py            每版 SQLite + CSV；两次签发合并库与对照视图
  diff.py                   版本差异、影响闭包（blast radius）、旧回条交付保证
  report.py                 中文 Markdown 报表与差异核对报告
  query.py / cli.py          查询 API 与命令行
  dinf.py                   pysheds D-infinity 比例提取适配器（带来源单元溯源）
  tests/                    21 条 pytest（题面 oracle、语义、封档边界、D-inf、CLI）
case/prompt_example/        题面 A/B/O/P/C 原案（权威验收例）
  incoming/graph.json        冻结原图（O 容量 1；e_OP 1 分钟）
  incoming/rain_pages/*.json  A/B/C 原雨量页（首版读，封档后不再读）
  corrections/corr_A_no_rain.json  更正页：A 旧量 1 → 新量 0
  README.md                  题面映射与手算 oracle
case/dinf_pysheds/          真实 pysheds D-inf 分流例（r200 c38，p≈0.499779/0.500221）
  incoming/                 由 tools/make_dinf_fixture.py 生成
  dinf_provenance.json      比例的 pysheds 溯源
  expected_oracle.json      手算/库算对照值
tools/make_dinf_fixture.py  从 data/dem.tif 实算比例并生成 D-inf 案例
tools/run_demo.sh           一键复现：重建两案 → 跑测试 → 打印关键查询
runs/<case>/v1,v2/          生成的报表、回条、SQLite、CSV、diff
runs/<case>/attachments.sqlite  两次签发合并可查附件
demo_run.log                最近一次一键复现的完整输出回执
```

## 一键复现

```bash
cd <workspace>
bash tools/run_demo.sh
# 或分步：
.venv/bin/python -m rainreplay.cli first \
  --bundle case/prompt_example/incoming \
  --out runs/prompt_example/v1 --issuance V1 --label 首版原签发
.venv/bin/python -m rainreplay.cli correct \
  --previous runs/prompt_example/v1 \
  --corrections case/prompt_example/corrections/corr_A_no_rain.json \
  --out runs/prompt_example/v2 --issuance V2 \
  --label 更正签发-A无入雨 \
  --combined-db runs/prompt_example/attachments.sqlite
.venv/bin/python -m pytest rainreplay/tests -q
```

封档边界的直接证据：`tests/test_seal_boundary.py` 先跑 V1，再**删除整个
`rain_pages/` 目录**，仅凭 `v1/` 回条与更正页完成 V2，结果与 oracle 完全一致；
另一条静态测试确认 `run_correction` 源码不引用 `load_bundle`/`rain_pages`。

## 附件怎么查（两次签发的源号、接受口、分流分钟）

```bash
DB=runs/prompt_example/attachments.sqlite
.venv/bin/python -m rainreplay.cli compare      --db "$DB"   # V1↔V2 源/口/分钟对照
.venv/bin/python -m rainreplay.cli query-signings --db "$DB" --source B
.venv/bin/python -m rainreplay.cli state-at      --db "$DB" --minute 2
.venv/bin/python -m rainreplay.cli edge-handovers --db "$DB" --edge e_OP
.venv/bin/python -m rainreplay.cli timeline     --db "$DB" --source B
sqlite3 "$DB" "SELECT * FROM v_two_issuance_signings;"
sqlite3 "$DB" "SELECT * FROM v_issuance_signing_rows;"
sqlite3 "$DB" "SELECT * FROM v_edge_handover_rows;"
sqlite3 "$DB" "SELECT * FROM v_state_at_each_minute WHERE checkpoint_minute IN (2,3);"
sqlite3 "$DB" "SELECT * FROM destination_changes; SELECT * FROM edge_handover_diff; SELECT * FROM carry_forward;"
```

每个 run 目录还有 `csv/signings.csv`、`csv/handovers.csv`、`csv/state_checkpoints.csv`、
`report.md`、`receipts.jsonl`、`ledger_snapshot.json`、`seal_manifest.json`
（含各文件 sha256 与原雨量页哈希）。合并库同级 `attachments_csv/` 导出全部对照 CSV。

## 关键语义约定（与题面逐条对应）

1. **值班顺序**：`graph.duty_order` 显式给出每个原源号的名次；缺省时按源号自然序
   （A<B<C，S2<S10）。同一口同一分钟的到达碎片按 `(值班序, 到达序号)` 排序后限量签收。
2. **限定总量**：端口 `capacity_per_minute` 是该口每分钟对所有源合计可签收量；
   贪心分配，单个碎片可被部分签收（签收部分即该碎片的“第一次收下”），余量继续。
3. **第一次收下**：签收事件 `port_sign` 只在端口实际收下时产生；被容量挡下的水不记
   该口，而是以带 `lineage`（经过的原边序列）的新碎片沿原出边转发。
4. **D-infinity 比例**：分叉节点每条出边的 `proportion` 之和必须为 1；引擎按比例
   切分体积并为每条原边记录交接量、分流（出发）分钟、边耗时、到达分钟与比例溯源。
5. **版本续核**：更正页必须带 `source_id/old_amount/new_amount`；`correct` 会校验
   `old_amount` 与上一版封存源量一致，再以封存源量+更正后的新量重跑确定性模拟。
6. **影响闭包与 C 规则**：从上一版 `port_batch` 回条求“与更正源共享过某口某分钟
   限量批次”的源闭包（沿下游批次传递）。闭包外的源（题面 C）必须与旧回条逐字段
   一致，由 `receipt_carry_guarantee` 与 `carry_forward.csv` 强制校验；闭包内的 B
   发生预期传导（P@3→O@2）不算违约。
7. **守恒**：每版模拟结束校验 `注入 = 已首收 + 到出口 + 未配平`，非零即报错。

## 题面原案结果（本仓库已实跑生成）

V1 原签发：`A→O 第2分钟 1`（O 容量 1，A 优先）；`B` 的余水走 `e_OP`（第2分钟
分流、1 分钟）于第3分钟到 `P` 首收；`C→Q 第3分钟`。
更正 `CORR-A-01`（A 1→0）后 V2：`B 改由 O 第2分钟首收`，`e_OP` 交接量 1→0；
`A` 无签发（旧记录在 V1 回条封存）；`C` 仍 `Q@3`，逐字段同旧回条。
详见 `runs/prompt_example/v2/diff/diff_report.md` 与 `case/prompt_example/README.md`。
