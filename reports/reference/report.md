# 探头格号分配报告：reference_pysheds_watershed_参考名册

- 生成时间（UTC）：2026-12-05 20:16:52
- 求解状态：**optimal**；搜索节点 88，用时 0.452 s
- 位移口径：名册格号与候选格均取栅格仿射变换的**格心真实坐标**，按欧氏距离求和（栅格 CRS 坐标单位）；同一格全探头不可重复分配。

## 一、两版流向依据

| 版本 | 栅格文件 | 形状(行×列) | CRS | 仿射原点/步长 |
|---|---|---|---|---|
| `season1` | `data/dir.asc` | 359×367 | EPSG:4326 | origin=(-97.485,32.82166667) step=(0.0008333333333,0.0008333333333) |
| `season2` | `reports/grids/season2_pysheds_d8.asc` | 359×367 | EPSG:4326 | origin=(-97.485,32.82166667) step=(0.0008333333333,0.0008333333333) |

D8 编码采用 pysheds/ESRI 约定：`1=E, 2=SE, 4=S, 8=SW, 16=W, 32=NW, 64=N, 128=NE`；每条回溯轨迹的逐步原始码见本报告同目录 `traces/` 下 CSV，可直接与原栅格逐格核对。

## 二、最优分配（总位移最小）

| 探头 | 名册原格号 | 原名册坐标 (x, y) | 分配格号 | 分配坐标 (x, y) | 单处位移 |
|---|---|---|---|---|---|
| UP 上口·主河签单上游断面 | R083C234 (gid 30696) | (-97.289583, 32.752083) | **R083C234** (gid 30696) | (-97.289583, 32.752083) | 0；约 0.0 m |
| DN 下口·主河签单下游断面 | R063C254 (gid 23376) | (-97.272917, 32.768750) | **R063C254** (gid 23376) | (-97.272917, 32.768750) | 0；约 0.0 m |
| IA 独立取数点甲·西支流域出口 | R100C228 (gid 36929) | (-97.294583, 32.737917) | **R100C228** (gid 36929) | (-97.294583, 32.737917) | 0；约 0.0 m |
| IB 独立取数点乙·东向支流 mouth | R054C270 (gid 20089) | (-97.259583, 32.776250) | **R054C269** (gid 20088) | (-97.260417, 32.776250) | 0.000833333；约 78.1 m |

**总位移（优化目标，CRS 坐标单位）= 0.0008333333333**
（各行米制位移之和约 78.1 m，仅作测绘参考；优化严格按题面要求用本地栅格真实坐标。）

## 三、约束逐版核验（回查原流向）

### 约束 `signed_main_stem_up_to_down`：flows_to（UP → DN）— 全部版本成立 ✅

- 版本 `season1`：**成立**；path reaches target in 29 D8 steps
  - 实际路径（29 格）：`R083C234[1:E] -> R083C235[1:E] -> R083C236[1:E] -> R083C237[1:E] -> R083C238[1:E] -> R083C239[1:E] -> R083C240[128:NE] -> R082C241[128:NE] -> R081C242[128:NE] -> R080C243[64:N] -> R079C243[64:N] -> R078C243[128:NE] -> R077C244[128:NE] -> R076C245[128:NE] -> R075C246[128:NE] -> R074C247[128:NE] -> R073C248[128:NE] -> R072C249[128:NE] -> R071C250[64:N] -> R070C250[128:NE] -> R069C251[64:N] -> R068C251[64:N] -> R067C251[64:N] -> R066C251[64:N] -> R065C251[64:N] -> R064C251[128:NE] -> R063C252[1:E] -> R063C253[1:E] -> R063C254[1:E]`
- 版本 `season2`：**成立**；path reaches target in 29 D8 steps
  - 实际路径（29 格）：`R083C234[1:E] -> R083C235[1:E] -> R083C236[128:NE] -> R082C237[1:E] -> R082C238[1:E] -> R082C239[1:E] -> R082C240[1:E] -> R082C241[128:NE] -> R081C242[128:NE] -> R080C243[64:N] -> R079C243[64:N] -> R078C243[128:NE] -> R077C244[128:NE] -> R076C245[128:NE] -> R075C246[128:NE] -> R074C247[128:NE] -> R073C248[128:NE] -> R072C249[128:NE] -> R071C250[64:N] -> R070C250[128:NE] -> R069C251[64:N] -> R068C251[64:N] -> R067C251[64:N] -> R066C251[64:N] -> R065C251[64:N] -> R064C251[128:NE] -> R063C252[1:E] -> R063C253[1:E] -> R063C254[1:E]`

### 约束 `signed_independent_sites_disjoint`：disjoint_upstream（IA → IB）— 全部版本成立 ✅

- 版本 `season1`：**成立**；upstream cells: IA=11430, IB=1361, shared=0
- 版本 `season2`：**成立**；upstream cells: IA=11412, IB=1, shared=0

逐步轨迹 CSV（本目录 `traces/`）：`traces/signed_main_stem_up_to_down__season1.csv`、`traces/signed_main_stem_up_to_down__season2.csv`

## 四、最近格各自选择（朴素基线）与约束冲突

| 探头 | 独立最近候选 | 位移 |
|---|---|---|
| UP 上口·主河签单上游断面 | R083C234 (gid 30696) | 0 |
| DN 下口·主河签单下游断面 | R063C254 (gid 23376) | 0 |
| IA 独立取数点甲·西支流域出口 | R100C228 (gid 36929) | 0 |
| IB 独立取数点乙·东向支流 mouth | R054C270 (gid 20089) | 0 |

- 基线对约束 `signed_main_stem_up_to_down`（UP→DN）：满足 — season1:OK(path reaches target in 29 D8 steps); season2:OK(path reaches target in 29 D8 steps)
- 基线对约束 `signed_independent_sites_disjoint`（IA→IB）：**不满足** — season1:FAIL(upstream cells: IA=11430, IB=67664, shared=11430); season2:FAIL(upstream cells: IA=11412, IB=65474, shared=11412)

## 五、复算方式

```bash
.venv/bin/python -m probe_placement.cli solve --roster scenarios/reference/roster.json --outdir reports/reference
```

第二版 pysheds D8 栅格由 `python -m probe_placement.pipeline` 从 `data/dem.tif` 经 `fill_depressions -> resolve_flats -> flowdir` 生成，生成参数与输入哈希见 `reports/grids/season2_generation.json` 与 `reports/grids/pysheds_crosscheck.json`。
