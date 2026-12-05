# 参考场景：pysheds 样例流域上的四探头分配

这是随解法包发布的**确定性参考名册**，用来把题面规则落到仓库自带的真实 pysheds 栅格上。
真实测绘员的名册可用同一 JSON schema 替换 `roster.json` 后直接运行 CLI。

## 两版流向（同一 367×359 格网、同一格号体系）

- `season1`（第一季 / 存档测量图）：`../../data/dir.asc`，pysheds 仓库随附的 Hydrosheds D8 流向，
  全部 131753 格均为有效 D8 码。
- `season2`（第二季 / 雨季后复算图）：`../../reports/grids/season2_pysheds_d8.asc`，
  由锁定的 pysheds 0.2.6 从 `../../data/dem.tif` 经
  `fill_depressions → resolve_flats → flowdir` 复算生成（生成参数与输入 SHA-256 见
  `../../reports/grids/season2_generation.json`）。两版编码同为
  `1=E,2=SE,4=S,8=SW,16=W,32=NW,64=N,128=NE`，仿射几何完全一致。

两版代码一致率约 83.4%，主河走廊局部改道，东端支系在第二季出现 `-1` 坑点群
（详见 `../infeasible` 场景与 `../../reports/infeasible/report.md`）。

## 名册与约束

| 探头 | 含义 | 名册原格号 | 允许范围 | 掩膜 |
|---|---|---|---|---|
| `UP` | 上口·签单主河上游断面 | `R083C234` | 周围 3 格半径 | 无 |
| `DN` | 下口·签单主河下游断面 | `R063C254` | 周围 3 格半径 | 无 |
| `IA` | 独立取数点甲·西支出口（教程 Pour 点所在格） | `R100C228` | 行 98–102、列 226–230 窗口 | 无 |
| `IB` | 独立取数点乙·东向支流口 | `R054C270`（主河汇流格） | 显式 6 格 | `channel_mask.asc`（v1 汇流累积 ≥ 800 的渠道网，2603 格） |

约束：

1. `signed_main_stem_up_to_down`：`UP → DN` 在 **season1 与 season2 都必须沿 D8 连通**。
2. `signed_independent_sites_disjoint`：`IA` 与 `IB` 在**每一版**的上游汇水格集合必须不相交。
3. 全局：同一格不得分配给两个探头；位移按格心真实坐标（EPSG:4326 经纬度仿射）欧氏距离求和，
   另报 WGS84 大地米数供测绘参考。

## 求解结果（`../../reports/reference/assignment.json` / `report.md`）

- `UP = R083C234`（位移 0）、`DN = R063C254`（位移 0）：名册格号在两版都沿主河 29 步连通，
  路径在 `R083C236–237` 一带有真实的跨版改道，证据见
  `../../reports/reference/traces/signed_main_stem_up_to_down__season{1,2}.csv`。
- `IA = R100C228`（位移 0）：season1 汇水 11430 格、season2 11412 格。
- `IB = R054C269`（位移 1 个格宽 ≈ 78.1 m）：从名册主河汇流格 `R054C270` 移到支流口；
  该格 season1 汇水 1361 格、season2 1 格（复算图在该汇口局部改道），与 `IA` 共享上游格数均为 0。
- 朴素“各取最近”基线把 `IB` 留在 `R054C270`，其汇水（season1 67664 / season2 65474 格）
  完整包含 `IA` 的汇水（共享 11430 / 11412 格），违反独立取数约束；优化后总位移仅
  `0.0008333` 坐标单位（约 78.1 m）且全部约束成立。

复算：

```bash
.venv/bin/python -m probe_placement.cli solve \
  --roster scenarios/reference/roster.json --outdir reports/reference
```
