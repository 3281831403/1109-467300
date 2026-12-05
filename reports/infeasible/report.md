# 探头格号分配报告：infeasible_east_branch_东支跨版断流

- 生成时间（UTC）：2026-12-05 20:16:52
- 求解状态：**infeasible**；搜索节点 6，用时 0.001 s
- 位移口径：名册格号与候选格均取栅格仿射变换的**格心真实坐标**，按欧氏距离求和（栅格 CRS 坐标单位）；同一格全探头不可重复分配。

## 一、两版流向依据

| 版本 | 栅格文件 | 形状(行×列) | CRS | 仿射原点/步长 |
|---|---|---|---|---|
| `season1` | `data/dir.asc` | 359×367 | EPSG:4326 | origin=(-97.485,32.82166667) step=(0.0008333333333,0.0008333333333) |
| `season2` | `reports/grids/season2_pysheds_d8.asc` | 359×367 | EPSG:4326 | origin=(-97.485,32.82166667) step=(0.0008333333333,0.0008333333333) |

D8 编码采用 pysheds/ESRI 约定：`1=E, 2=SE, 4=S, 8=SW, 16=W, 32=NW, 64=N, 128=NE`；每条回溯轨迹的逐步原始码见本报告同目录 `traces/` 下 CSV，可直接与原栅格逐格核对。

## 二、未能凑出可行分配

所有探头候选组合都无法同时满足全部签单约束（含两版连通/上游不共享与同格互斥）；卡住的关系、逐候选对的分版本核验以及其中一季的实际 D8 流向见下节，供测绘员核查。

## 三、卡住的关系与实际流向（请测绘员核查）

卡住的签单关系：`signed_east_branch_both_seasons`
- 关系 signed_east_branch_both_seasons（flows_to：EU→ED）在全部候选对中，没有任何一对能同时满足版本 season1、season2 的约束

### 关系 `signed_east_branch_both_seasons`（flows_to，EU→ED）候选对核验

| 上游候选 | 下游候选 | 全部版本 | 分版本明细 |
|---|---|---|---|
| R035C352 (gid 13198) | R039C366 (gid 14680) | ✗ | season1:✓ path reaches target in 15 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R035C352 (gid 13198) | R038C365 (gid 14312) | ✗ | season1:✓ path reaches target in 14 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R035C352 (gid 13198) | R037C364 (gid 13944) | ✗ | season1:✓ path reaches target in 13 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R035C352 (gid 13198) | R036C361 (gid 13574) | ✗ | season1:✓ path reaches target in 10 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R035C352 (gid 13198) | R036C358 (gid 13571) | ✗ | season1:✓ path reaches target in 7 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R034C351 (gid 12830) | R039C366 (gid 14680) | ✗ | season1:✓ path reaches target in 16 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R034C351 (gid 12830) | R038C365 (gid 14312) | ✗ | season1:✓ path reaches target in 15 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R034C351 (gid 12830) | R037C364 (gid 13944) | ✗ | season1:✓ path reaches target in 14 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R034C351 (gid 12830) | R036C361 (gid 13574) | ✗ | season1:✓ path reaches target in 11 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R034C351 (gid 12830) | R036C358 (gid 13571) | ✗ | season1:✓ path reaches target in 8 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R033C349 (gid 12461) | R039C366 (gid 14680) | ✗ | season1:✓ path reaches target in 18 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R033C349 (gid 12461) | R038C365 (gid 14312) | ✗ | season1:✓ path reaches target in 17 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R033C349 (gid 12461) | R037C364 (gid 13944) | ✗ | season1:✓ path reaches target in 16 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R033C349 (gid 12461) | R036C361 (gid 13574) | ✗ | season1:✓ path reaches target in 13 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R033C349 (gid 12461) | R036C358 (gid 13571) | ✗ | season1:✓ path reaches target in 10 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R030C339 (gid 11350) | R039C366 (gid 14680) | ✗ | season1:✓ path reaches target in 29 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R030C339 (gid 11350) | R038C365 (gid 14312) | ✗ | season1:✓ path reaches target in 28 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R030C339 (gid 11350) | R037C364 (gid 13944) | ✗ | season1:✓ path reaches target in 27 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R030C339 (gid 11350) | R036C361 (gid 13574) | ✗ | season1:✓ path reaches target in 24 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R030C339 (gid 11350) | R036C358 (gid 13571) | ✗ | season1:✓ path reaches target in 21 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R029C339 (gid 10983) | R039C366 (gid 14680) | ✗ | season1:✓ path reaches target in 28 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R029C339 (gid 10983) | R038C365 (gid 14312) | ✗ | season1:✓ path reaches target in 27 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R029C339 (gid 10983) | R037C364 (gid 13944) | ✗ | season1:✓ path reaches target in 26 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R029C339 (gid 10983) | R036C361 (gid 13574) | ✗ | season1:✓ path reaches target in 23 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |
| R029C339 (gid 10983) | R036C358 (gid 13571) | ✗ | season1:✓ path reaches target in 20 D8 steps; season2:✗ no route to target; walk ended status=invalid_code reason=cell code -1 is not a valid D8 direction at cell (row=36, col=353) |

### 其中一季（版本 `season2`）的实际 D8 流向码

记号：`A/a` 为卡住关系上游候选（首候选大写），`B/b` 为下游候选；数字为原栅格 D8 码。

```text
rows 23..45, cols 333..366 (codes: [1, 2, 4, 8, 16, 32, 64, 128])
       3   4   5   6   7   8   9   0   1   2   3   4   5   6   7   8   9   0   1   2   3   4   5   6   7   8   9   0   1   2   3   4   5   6
r023   2   1   2   4   2   4   2   4   4   4   8   8   8   4   4   8   8 128  64  64 128  64 128  64  32   1   2   1   1 128  64  64  64   0
r024   1   2   2   4   1   4   1   2   4   8  16  16   4   4   8  16  16  64  64  32  16   1 128  64   2   1   1  -1 128  64  64  64   1   0
r025 128   2   1   4   1   2   2   1   2   4   4   8   4   4   8  16  16  32 128  64  32 128  64  64   1   2   4  64  -1  64  64 128   1   0
r026   1   1   1   2   2   1   2   1   2   2   4   4   4   4  16  16  16   8  16  64  64  64   1   2   1   2   4   8  64  32 128  64   1   0
r027   2   1   1   1   1   1   1   1   1   2   2   4   4   8  16  16   8  16   8   1 128   1   1   1   2   4   4   4   8  64  64   1   1   0
r028   4   1   2   1   1   1 128   1   1   1   1   2   4   8   4  16   8   8   8   4  64   2   2   2   1   2   4   4   4   8   1 128   1   0
r029   1   1   1 128 128 128   a 128   1   1   1   1   2   4   4  16  16  16   8   8   2   4   2   1   2   4   4   4   4   8   8  64   1   0
r030   1   1 128   1 128  64   a   1 128 128 128 128   1   2   4   4  16  16   8   4   2   4   2   4   2   4   4   2   4   8   8   8 128   0
r031  64  64  64  64  64  32  64 128  64  64  64  64   1   2   2   4  16   8   8   4   8   4   1   2   1   4   2   1   4   4   4   8   8   0
r032  64  64  64  32   2   4   1   2   1   2   4  16   1   1   1   2   4   4   4   4   4   8   8   2   4   8   1   1   2   4   4   8   8   0
r033  32   2   4   4   4   4   1   1   1   1   2   4   1 128   1   1   a   4   4   8   8   8   2   4   4   8   1   2   1   2   4   8   4   0
r034   2   1   1   2   4   4   1   1   1   1   1   1   1 128  64  64   1   1   a   4   4   2   4   4   4   4   4   2   4   4   8  16   2   0
r035   1   1   1   1   2   2   1 128  64  64   1 128  64  64  32  16 128   1   1   A   4   4   4   4   4   4   4   4   4   4   4   4   4   0
r036   1 128   1   1   1   1 128  64  64  64 128  64  32  16   8  16 128 128   1   1  -1  -1  -1  -1  -1   b  -1  -1   b  -1  -1  -1   2   0
r037 128  64 128   1 128 128  64  32  64  32 128 128  64  32  16  16   2   1 128  64  64  64  64  64  64  64  64  64  64  64  64   b   1   0
r038  64  64  64 128  64  64  64  64  32  16   1   1 128  64  16  16   1 128  64  64 128  64 128  64  32   1 128  64  64 128  64  64   b   0
r039  32   1 128  64   2   4   1  64  64  32 128   1  64  64  32  16  16   1  64  64  32 128  64  64  32 128  64   2   4   4   1  -1   1   B
r040  64 128  64   1   1   1 128  64  64  32 128 128  64  64  64  32  32   1  64  64 128   2   4   4   4   1   2   1   4   4   1   2   1   0
r041  64 128   1 128 128  64  64  64  32  64 128  64 128  64  64  32   1 128  64  64  64   1   2   4   4   4   1   1  -1   2   4   1  -1   0
r042   1 128  64  64  64  64  64  32  32 128  64  64  64 128  64  64 128  64   1   2   4   1   1  -1  -1   4   1  -1  -1   1  -1  -1  -1   0
r043 128  64  16  32  64  32  64  64  64  64  64  64  64 128   1   1   1   1 128   1   2   1   1  64  -1   2   4   8  64   1  -1  -1  -1   0
r044  64  64  32  16  64  32 128 128  64  64  32 128 128 128 128 128   1 128  64   1   1 128 128   1  -1   1  -1  16  -1 128  64  64  64   0
r045  64  32  16  32  32 128  64 128  64  64  32   2   1 128   1   1 128  64   1   1 128  64 128   1  64 128  64  32  -1  -1  64  64   1   0
```

## 四、复算方式

```bash
.venv/bin/python -m probe_placement.cli solve --roster scenarios/infeasible/roster.json --outdir reports/infeasible
```

第二版 pysheds D8 栅格由 `python -m probe_placement.pipeline` 从 `data/dem.tif` 经 `fill_depressions -> resolve_flats -> flowdir` 生成，生成参数与输入哈希见 `reports/grids/season2_generation.json` 与 `reports/grids/pysheds_crosscheck.json`。
