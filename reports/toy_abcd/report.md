# 探头格号分配报告：toy_abcd_题面标准例

- 生成时间（UTC）：2026-12-05 20:16:51
- 求解状态：**optimal**；搜索节点 4，用时 0.000 s
- 位移口径：名册格号与候选格均取栅格仿射变换的**格心真实坐标**，按欧氏距离求和（米（本地直角坐标））；同一格全探头不可重复分配。

## 一、两版流向依据

| 版本 | 栅格文件 | 形状(行×列) | CRS | 仿射原点/步长 |
|---|---|---|---|---|
| `season1` | `scenarios/toy_abcd/season1.asc` | 8×8 | None | origin=(0,80) step=(10,10) |
| `season2` | `scenarios/toy_abcd/season2.asc` | 8×8 | None | origin=(0,80) step=(10,10) |

D8 编码采用 pysheds/ESRI 约定：`1=E, 2=SE, 4=S, 8=SW, 16=W, 32=NW, 64=N, 128=NE`；每条回溯轨迹的逐步原始码见本报告同目录 `traces/` 下 CSV，可直接与原栅格逐格核对。

## 二、最优分配（总位移最小）

| 探头 | 名册原格号 | 原名册坐标 (x, y) | 分配格号 | 分配坐标 (x, y) | 单处位移 |
|---|---|---|---|---|---|
| US 上口（上游测流断面） | R000C001 (gid 2) | (15.000000, 75.000000) | **R001C005** (gid 14) | (55.000000, 65.000000) | 41.2311；约 41.2 m |
| DS 下口（下游测流断面） | R004C006 (gid 39) | (65.000000, 35.000000) | **R004C005** (gid 38) | (55.000000, 35.000000) | 10；约 10.0 m |

**总位移（优化目标，CRS 坐标单位）= 51.23105626**

## 三、约束逐版核验（回查原流向）

### 约束 `signed_upper_to_lower`：flows_to（US → DS）— 全部版本成立 ✅

- 版本 `season1`：**成立**；path reaches target in 4 D8 steps
  - 实际路径（4 格）：`R001C005[4:S] -> R002C005[4:S] -> R003C005[4:S] -> R004C005[4:S]`
- 版本 `season2`：**成立**；path reaches target in 4 D8 steps
  - 实际路径（4 格）：`R001C005[4:S] -> R002C005[4:S] -> R003C005[4:S] -> R004C005[4:S]`

逐步轨迹 CSV（本目录 `traces/`）：`traces/signed_upper_to_lower__season1.csv`、`traces/signed_upper_to_lower__season2.csv`

## 四、最近格各自选择（朴素基线）与约束冲突

| 探头 | 独立最近候选 | 位移 |
|---|---|---|
| US 上口（上游测流断面） | R001C001 (gid 10) | 10 |
| DS 下口（下游测流断面） | R004C005 (gid 38) | 10 |

- 基线对约束 `signed_upper_to_lower`（US→DS）：**不满足** — season1:FAIL(no route to target; walk ended status=exit_grid reason=next step leaves the raster bounds at cell (row=8, col=1)); season2:FAIL(no route to target; walk ended status=exit_grid reason=next step leaves the raster bounds at cell (row=-1, col=-1))

## 五、复算方式

```bash
.venv/bin/python -m probe_placement.cli solve --roster scenarios/toy_abcd/roster.json --outdir reports/toy_abcd
```

第二版 pysheds D8 栅格由 `python -m probe_placement.pipeline` 从 `data/dem.tif` 经 `fill_depressions -> resolve_flats -> flowdir` 生成，生成参数与输入哈希见 `reports/grids/season2_generation.json` 与 `reports/grids/pysheds_crosscheck.json`。
