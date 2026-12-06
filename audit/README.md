# Rollup 退租后出件 · 隐私复核工具（GSB1109-PERSONAL-62791）

对 `rollups` gem 的退租后出件做合并证据复核：按**原用电管区 × 本地日界 × 真落格抄表行**
复算各格，区分**空 / 真零**，正读数笔数只统计 `读数 > 0`；再把收件方已持有的旧账、
本次可见合计/整数档带/正读数笔数合并，枚举有界整数账，为每个保护项（实读数、有符号两笔差、
被档带覆盖的格和）验证“发出材料上不可区分但取值不同”的两份账，并按准许格式与权重选组。

## 运行

```sh
# XYZ 题面证明（15 条断言，退出码非 0 即失败）
bundle exec ruby audit/verify_xyz.rb

# 完整复核：复算 + Rollup/SQLite 交叉核对 + 选组 + 产出全部工件
ADAPTER=sqlite TZ=UTC bundle exec ruby audit/run_audit.rb

# 引擎单测
bundle exec ruby audit/test/privacy_audit_test.rb
```

环境沿用 `.gsb-runtime.json`：Ruby 4.0、`.gsb/Gemfile`、SQLite、`TZ=UTC`；
本地日界默认 `Asia/Shanghai`，可用 `LOCAL_TZ` 覆盖。

## 目录

- `lib/privacy_audit.rb` — 整数约束（精确和/档带/正读数笔数）、可行账枚举、
  保护项歧义审计、见证账、按格式权重的联合选组器、XYZ 题面实例。
- `lib/cell_rollup.rb` — CSV 抄表行归格（本地日界）、空/真零/正读数口径，
  并通过 `rollups` gem + Groupdate 在 SQLite 上重算 sum/count/positive 日 rollup 交叉核对。
- `lib/mini_csv.rb` — 零依赖 CSV 读写（Ruby 4 bundle 不含 `csv` gem）。
- `data/meter_readings.csv` — 复核样例抄表行（含跨 UTC 日界行、空管区日、真零格、XYZ 三笔）。
- `data/cell_scope.csv` — 出件格网（含故意无行的空格 GD-03/2026-09-01）。
- `data/old_reports/old_daily_report.csv` — 收件方持有的旧日报（精确合计+正读数笔数，用于勾稽）。
- `data/old_reports/xyz_evidence.csv` — XYZ 旧账两列与原草稿档带的证据清单。
- `data/release_policy.json` — 实际准许的发布格式、权重与硬约束/拦截规则。
- `out/` — 运行产物：`cells.csv`、`release.json`、`xyz_feasibility.json`、
  `old_report_reconcile.json`、`退租后出件.md`（可直接发出的字样）、`rollup_audit.sqlite3`。

## 核心结论（与题面数字一致）

- 旧账 `X+Z=2` ＋ 草稿档带 `Y+Z∈[2,3]`（真和 2 发成 `2至3`）：5 种账，`X−Y∈{−1,0}`。
- 再并入旧正读数列 `pos(Y,Z)=1`：只剩 `(2,2,0)`、`(0,0,2)`；`Y+Z=2`、`X−Y=0` 被锁，
  原组合必须拦截。
- 加权选组的单条修复线：`Y+Z` 改发真实整数宽档 **`1至3`**（安全候选中权重最高）；
  整组联合选定：`Y+Z：1至3` ＋ `X+Y+Z：2至5` ＋ 整格正读数笔数 `2`，
  合并证据下 3 种可行账，X/Y/Z、`X−Y`、两个格和均保留至少两个取值，逐保护项有双账见证。
