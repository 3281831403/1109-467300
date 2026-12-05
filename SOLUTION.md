# 探头格号落位：双版 pysheds D8 河网约束优化（GSB1109-PERSONAL-62764）

## 1. 任务与结论

雨季清支后两张测量图河网不一致，仓库内有两套 pysheds D8 流向，而探头名册只发一份格号。
需要把每支探头落到**允许范围 + 可选掩膜**内的合格格，距离按本地栅格仿射的**真实坐标**计算，
同格不重复分配；签单的上下游关系必须在**两版河网都成立**；签明独立取数的两处
在**每一版**都不得共享上游格；在这些约束下取**总位移最小**的一组，并给出格号、每处位移和
可逐格回查原流向的各版依据；凑不齐时输出卡住的关系与其中一季的实际流向。

本交付在仓库内新增一个零额外重依赖的 Python 包 `probe_placement/`（仅用已安装的
`numpy`/`rasterio`/`affine`/`pyproj`，生成第二版栅格与交叉校验时调用仓库自带 pysheds 0.2.6）、
三套可复算场景、12 项 pytest 与完整报告产物。

**题面标准例（A/B/C/D）的确定答案：上口定 `C=R001C005`、下口定 `D=R004C005`，
每处位移 41.231 m 与 10.000 m，总位移 51.231 m。** 各自最近的 `A`（10 m）与 `D`（10 m）
组合在两版均无 `US→DS` 连通；`(A,B)` 只在第一季成立、第二季断支；唯一双版可行即 `(C,D)`，
与题面叙述一致，并由 `tests/test_probe_placement.py` 固化断言。

**真实 pysheds 样例流域参考名册（4 探头）的最优分配：**

| 探头 | 名册原格号 | 分配格号 | 单处位移 | 约束 |
|---|---|---|---|---|
| `UP` 上口·主河上游 | `R083C234` (gid 30696) | `R083C234` | 0 | `UP→DN` 两版 29 步连通 |
| `DN` 下口·主河下游 | `R063C254` (gid 23376) | `R063C254` | 0 | 同上 |
| `IA` 独立甲·西支出口 | `R100C228` (gid 36929) | `R100C228` | 0 | 与 `IB` 两版共享上游格 = 0 |
| `IB` 独立乙·东向支流口 | `R054C270` (gid 20089) | `R054C269` (gid 20088) | 0.0008333° ≈ 78.1 m | 与 `IA` 两版共享上游格 = 0 |

总位移 = `0.0008333333` 个 EPSG:4326 坐标单位（约 78.1 m）。朴素“各取最近”把 `IB` 留在
主河汇流格 `R054C270`，其汇水（第一季 67664 格 / 第二季 65474 格）完整包含 `IA` 汇水
（共享 11430 / 11412 格），违反独立取数约束；优化把 `IB` 移到掩膜内的支流口 `R054C269`
（第一季汇水 1361 格）后满足全部条件。

**不可行演示（真实东支跨版断流）：** `scenarios/infeasible` 的 25 对候选在第一季全部连通、
第二季全部死于 `R036C353` 的 `-1` 坑点码，双版可行对数为 0；报告
`reports/infeasible/report.md` 列出卡住关系 `signed_east_branch_both_seasons`、
25 对分版本核验表和 season2 实际 D8 码窗口图（`-1` 坑群与候选标记一目了然），可直接交测绘员。

## 2. 两版流向的界定与依据

两版栅格形状均为 359×367、仿射完全相同（`cellsize=1/1200°`，原点
`(-97.485, 32.82166667)`），因此名册只发一份格号（`row,col` 与 1 基线性 gid
`row*ncols+col+1`）对两版通用。

- **第一季 `season1`**：仓库自带 `data/dir.asc`（pysheds 教程使用的 Hydrosheds D8 图，
  367×359，码值为 1/2/4/8/16/32/64/128，无 nodata 格）。
- **第二季 `season2`**：`reports/grids/season2_pysheds_d8.asc`，用锁定的仓库内 pysheds 0.2.6
  从 `data/dem.tif` 复算：`Grid.from_raster` → `fill_depressions(inplace=False)` →
  `resolve_flats(inplace=False)` → `flowdir(inplace=False)`。生成脚本
  `probe_placement/pipeline.py:build_season2_grid`，参数、pysheds 路径/版本、输入与输出
  SHA-256、各码计数见 `reports/grids/season2_generation.json`。

D8 编码采用 pysheds/ESRI 约定（与 `Grid.flowdir` 默认 `dirmap=(64,128,1,2,4,8,16,32)`
在邻居序 `[N,NE,E,SE,S,SW,W,NW]` 上一致）：

| 码 | 方向 | (Δrow,Δcol) | | 码 | 方向 | (Δrow,Δcol) |
|---|---|---|---|---|---|---|
| 1 | E | (0,+1) | | 16 | W | (0,-1) |
| 2 | SE | (+1,+1) | | 32 | NW | (-1,-1) |
| 4 | S | (+1,0) | | 64 | N | (-1,0) |
| 8 | SW | (+1,-1) | | 128 | NE | (-1,+1) |

**回查正确性的独立证据**：本包的反向汇水遍历与 pysheds 原生
`Grid.catchment(..., xytype='index')` 在 `data/dir.asc` 锚点 `(100,228)` 上得到
**完全相同的 11430 格集合**（`reports/grids/pysheds_crosscheck.json`，测试
`test_reverse_catchment_matches_pysheds_native` 每次运行复核）。每条入选关系的逐步轨迹
（格号、gid、真实 x/y、原始码、方向）导出为 `reports/<场景>/traces/*.csv`，
可直接打开原栅格逐格核对。

## 3. 问题形式化与求解算法

对探头集合 `P`、版本集合 `V={s1,s2}`：

- 候选域 `D_p`：名册原格号 `n_p=(r0,c0)` 出发，由允许范围
  （显式格表 / 行列窗口 / `radius_cells` 指数半径 / `radius_coord` 真实坐标半径）
  与可选掩膜（栅格非零/阈值/取值，或显式格表）取交，再要求在指定版本上 D8 可流向；
  每个候选 `c` 的位移成本 `w_p(c)=‖xy(c)-xy(n_p)‖₂`，坐标由栅格仿射格心变换
  `x=aff.c+(c+0.5)*aff.a, y=aff.f+(r+0.5)*aff.e` 得到（地理 CRS 下目标函数为经纬度
  欧氏距离，另用 WGS84 大地线报米数；题面样例为 10 m 格网直角坐标，成本即米）。
- 约束：
  - `flows_to(u,d)`：对每个 `v∈V`，从 `u` 候选沿 D8 逐格行走，必须在异常终止
    （出界 / 非法码如 `-1`、`0` / 环 / 超步）前到达 `d` 候选。
  - `disjoint_upstream(a,b)`：对每个 `v`，反向遍历求两格的上游汇水集合 `C_v(a),C_v(b)`，
    要求 `|C_v(a)∩C_v(b)|=0`（D8 森林中等价于两格不在同一下游链上；实现按题面字面做
    集合交并报告共享格数）。
  - 全探头候选格两两不同（全局 all-different）。
- 目标：`min Σ_p w_p(x_p)`，精确求解。实现为带前向约束检查、最小成本下界剪枝的
  分支限界 DFS（`probe_placement/solver.py:solve_assignment`），并列最优按
  `(总成本, 名册顺序 gid 元组)` 确定性取一；另提供 `brute_force_solve` 全枚举，
  测试在题面样例与 12 组随机小实例上证明两者答案一致。
- 不可行时 `diagnose_roster` 对每条签单关系枚举全部候选对、给出分版本可达性与终止原因，
  定位零可行对的“卡住关系”，并生成指定季节的原始 D8 码窗口图供测绘员核查；
  CLI `solve` 对不可行名册以退出码 2 返回但仍写出完整报告。

## 4. 交付文件

```
probe_placement/                 求解包（核心交付）
  grids.py                       D8 编码、FlowGrid 追踪/汇水/真实坐标距离/码图/累积/ASC 写出
  roster.py                      名册 JSON schema、范围与掩膜候选生成、栅格加载
  solver.py                      精确分支限界、全枚举校验、约束求值、不可行诊断
  report.py                      assignment.json/csv 与中文 report.md、轨迹 CSV
  cli.py                         `solve` / `diagnose` / `build-season2` 命令
  pipeline.py                    生成 season2、pysheds 交叉校验、渠道掩膜、跑三场景
scenarios/
  toy_abcd/                      题面 A/B/C/D 标准例：两套 8×8/10m D8 栅格 + roster.json + README
  reference/                     真实流域参考名册 + channel_mask.asc(+json) + README
  infeasible/                    真实东支断流不可行名册 + README
tests/test_probe_placement.py    12 项 pytest（含 pysheds 原生对照、暴力一致性、真实场景）
reports/
  grids/season2_pysheds_d8.asc  第二季流向栅格（可回查的各版依据之一）
  grids/season2_generation.json  生成参数与哈希
  grids/pysheds_crosscheck.json  与 pysheds 原生 catchment 的逐格一致性
  toy_abcd/ …                   样例 assignment.json/csv、report.md、traces/*.csv
  reference/ …                   参考场景全套证据
  infeasible/ …                  不可行诊断报告与候选对表
  run_summary.json               三场景运行汇总
SOLUTION.md                      本文件
```

## 5. 复现与接入真实名册

```bash
# 环境已在仓库 .venv（Python 3.11，含 numpy/rasterio/pyproj/pytest；pysheds 经
# .venv/lib/python3.11/site-packages/gsb-pinned-source.pth 指向本仓库源码）
.venv/bin/python -m pytest tests/test_probe_placement.py -q          # 12 passed
.venv/bin/python -m probe_placement.pipeline                           # 重建 season2/掩膜并跑三场景
# 或单场景：
.venv/bin/python -m probe_placement.cli solve \
  --roster scenarios/toy_abcd/roster.json --outdir reports/toy_abcd
.venv/bin/python -m probe_placement.cli diagnose \
  --roster scenarios/infeasible/roster.json
```

接入测绘员真实名册时，按 `scenarios/reference/roster.json` 的 schema 提供：
`grids`（两版 D8 栅格路径，建议同几何；不同几何时需先配准到同一格号）、
每个探头的 `nominal{row,col}`、`range`（`cells`/`window`/`radius_cells`/`radius_coord`）、
可选 `mask`（栅格路径或格表）、`constraints`（`flows_to` 或 `disjoint_upstream` 及
`versions`），以及可选 `crs`（ASC 无 `.prj` 时声明坐标参考）。输出
`assignment.json`（含每格坐标、位移、逐约束分版本核验与完整轨迹）、`assignment.csv`、
`report.md` 和 `traces/*.csv`。

## 6. 验证记录与边界

- `pytest tests/test_probe_placement.py`：**12 passed**（D8 编码约定、与 pysheds 原生
  catchment 逐格一致、toy 精确 C/D 与位移数值、DFS 与暴力全枚举一致、真实仿射距离、
  范围∩掩膜语义、同格互斥、独立汇水不相交、随机小实例、不可行诊断与季节码图、
  两个真实栅格场景）。
- 三场景端到端运行结果见 `reports/run_summary.json`；所有报告中的路径/数值均由代码生成，
  可重跑复现。
- 已知边界：第二季栅格是用仓库锁定的旧版 pysheds 0.2.6 对原始 int16 DEM 的标准管线复算，
  其 126 个内部 `-1` 坑点与 1448 个边界 `0` 码是该管线/数据的真实产物（也是不可行场景的
  证据来源）；若测绘员持有正式的第二季流向产品，只需替换 `grids.season2` 路径，求解与
  证据链路不变。优化器面向名册级小规模探头（候选域通常数十格）做精确搜索；超大候选域可
  改用 `radius`/掩膜收紧，或在 `solver.py` 基础上接 MILP/CP 求解。
