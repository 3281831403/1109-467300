# 巡测网格边界交接（H3 Patrol Boundary Handoff）

本目录在 `h3` 库之上新增了一个纯 Python 模块，把测站攒下的**同分辨率 H3 巡测格批次**
加工成交给地图供应商的**边界线交接物**，并提供可重复的场景核验与单格增量更新。

- 核心实现：`src/h3/patrol_handoff.py`（随 `h3` 包导入：`from h3 import patrol_handoff as ph`）
- 验收测试：`tests/test_patrol_handoff.py`（10 个用例，覆盖题目全部场景）
- 场景核验脚本：`scripts/verify_patrol_scenarios.py`（52 项检查，全部通过）
- 生成的交接物：`handoff_out/`（已加入 `.gitignore`，由脚本/测试写出）

## 运行

```bash
# 验收测试（本环境 .venv 未装 pytest-cov，覆盖参数需关掉）
.venv/bin/pytest tests/test_patrol_handoff.py -o addopts="" -v

# 五个场景的端到端核验，并把 JSON / GeoJSON / CSV 写到 handoff_out/
.venv/bin/python scripts/verify_patrol_scenarios.py

# 全仓测试（199 个，含上游 h3 测试）
.venv/bin/pytest tests -o addopts="" -q

#  lint
ruff check src/h3/patrol_handoff.py tests/test_patrol_handoff.py scripts/verify_patrol_scenarios.py
```

## 数据模型

- 输入原件（record）：`{'record_id': ..., 'cell': '<H3 索引>'}`；也接受裸索引字符串，
  或 `{'lat':..., 'lng':..., 'resolution':9}` 坐标件（用 H3 转成同级格）。
- `BoundaryLine`（一条边界线 = 一条 H3 有向边 `line_id`）：
  - `patrol_side.cell`：巡过侧原格，即有向边 **origin**，方向按实际
    「已巡格 → 邻格」认定（`cells_to_directed_edge(patrol_cell, other_cell)`）；
  - `other_side.cell`：另一边的原格，即有向边 **destination**，全程用 H3 索引，
    不靠经纬度显示小数追格；
  - `length_m`：`h3.edge_length(edge, unit='m')` 的 H3 真球线长，**每条原边只计一次**；
  - `geometry`：`directed_edge_to_boundary` 的有序顶点（普通边 2 点；跨二十面体
    面接缝的边会多出 1 个 H3 畸变折点，共 3 点，原样保留）；
  - `map_pieces` / `seam_cuts`：仅用于地图绘制的 180° 经线切开片与切分点；
    切开不改变 `line_id`，切分点不是 H3 顶点、不产生新边、不另算长度；
  - `source_record_ids`：该巡格的全部提交记录（重复补交都登记，但线只一条）。
- `Ring`（环）：`ring_id` 由规范化后的 H3 边序列内容哈希得到（同一环跨重建/增量
  保持同一 id）；`edge_ids` 为按行走方向排列的原边；`kind` 为 `outer`/`hole`，
  `direction` 为 `ccw`/`cw`（用与 H3 C 库 `area.c` 相同的 Cagnoli 有符号球面面积
  判定；本实现的行走方向始终让巡测侧在左，故外环 ccw、孔环 cw）。
- `RecordCheck`：每条原始提交的 H3 邻边反查表 `neighbor_edges`（每条邻边的
  edge id、方向位、邻格、邻格是否已巡、是否成为边界线、所属环），以及
  `status` / `reason_code` / 中文 `reason`。

## 关键设计：环按 H3 拓扑接头，不用坐标相等

题目里「用点坐标相同当接头曾让环在 180 度附近接错」的根因是把几何坐标当连接键。
本实现复刻 H3 C 库 `cellsToMultiPolygon` 的拓扑做法：

1. `origin_to_directed_edges(cell)` 返回的集合**无序**（五边形还会因零值移除被
   `move_nonzeros` 旋转），因此从边索引的保留方向位
   `(int(edge, 16) >> 56) & 7` 取方向 1..6；
2. 用 C 库同一张 CCW 置换表把一个格的边排成逆时针顺序：
   六边形槽位 `(0,4,3,5,1,2)`（槽 i 对应方向 i+1）；
   五边形有效方向为 `(2,3,5,4,6)`（对应 C 的 `idxp=(0,1,3,2,4)` 与 `_edges[1..5]`）；
3. 边界边集合 B = 所有「origin 在巡测集、destination 不在」的有向边；
4. `chain_boundary_rings` 用角点拓扑找后继：沿 origin 格的 CCW 顺序取下一条边；
   若它也是边界线即后继；否则它是被抵消的内部对边 `c→m`，环在公共角点跨到
   反向边 `m→c` 在 m 格 CCW 顺序中的下一条。全程只比较 H3 边/格 id。

该后继规则已用 120+ 组随机格子集（东京 res8、挪威五边形区、太平洋跨经线区）
与完整弧段抵消引擎逐环比对，零分歧；`tests/test_patrol_handoff.py` 的随机
增量测试每一步都与整批重算比对。

几何坐标只用于：画线、算长度、以及测试里对「相邻边共享同一 H3 角点」的数值
 oracle 校验，绝不用于生产侧接头或追原格。

## 题目场景与核验对应

- **场景 A：普通六边形中心的第一圈，中心留空**（固定 `89283082e73ffff`，
  旧金山附近 res9）。巡 `grid_ring(center,1)` 6 格 → 24 条线、2 个环：
  外环 18 边 ccw；中心孔环 6 边 cw，6 条线的 `other_cell` 全是中心，但
  `patrol_cell` 是 6 个不同邻居，每条都能用
  `cells_to_directed_edge(src, center)` 反查复现。
  测试：`test_hex_first_ring_yields_outer_ring_and_center_hole`、
  `test_duplicate_submission_contributes_once_but_keeps_provenance`。
- **场景 B：中心换五边形**（固定 `89080000003ffff`，res9 五边形，挪威附近）。
  第一圈只有 5 个邻居 → 环边长集合 `[5, 15]`：孔是**五边形的 5 条真邻边**
  （不是 6），外环 15 边；五边形自身只有 5 条有向边。
  测试：`test_pentagon_center_has_five_sided_hole`。
- **场景 C：跨面中间折点 + 跨 180 经线的原边**。运行时扫描 res0–2 找到同时
  满足「边界 3 点（H3 跨二十面体面接缝的畸变顶点）」与「经度跳变 >180」的边，
  固定样本为 res1 太平洋边 `1415bbffffffffff`
  （`815bbffffffffff → 8171bffffffffff`，三点
  `(9.616,179.7779)` → `(10.463,-178.2382)` → `(11.052,-176.3581)`）。
  `split_at_antimeridian` 先展开经度链再在 ±180 处线性插值切分，得到两片
  （东片止于 `(9.7112,180)`，西片起于 `(9.7112,-180)` 并保留折点）；
  报告中该 `line_id` 仍只有一条，`length_m` 与 `h3.edge_length` 完全相等，
  且等于原边界各段大圆长度之和。
  测试：`test_face_crossing_edge_split_at_meridian_keeps_one_original_edge`。
- **反查与理由**：每条原件都有邻边反查表；领不到巡测关系的原件给稳定码：
  `invalid_h3_cell`（非法索引）、`resolution_mismatch`（异级）、
  `duplicate_submission`（重复补交，指向首次记录）、
  `interior_cell_no_boundary`（合法唯一但全邻皆巡，如 disk 中心）、
  `not_in_current_patrol_set`（该格在后续单格交接中被移出巡测集，重新加回后
   verdict 自动恢复为 `patrol_source`）。
  测试：`test_reverse_lookup_reasons_for_every_original_record`、
  `test_remove_ring_cell_merges_hole_and_outer_and_matches_rebuild`。
- **单格增量**：`PatrolHandoff.apply_cell_change(cell, patrolled, record=None)`
  只枚举该格的 5/6 条出边及其反向边（至多 12 条候选），重算这些边的边界状态，
  再仅对「被触动的旧环 + 新线」的局部边池重新链环；未触动的环保留同一
  `ring_id` 与逐边序列、线记录不变。返回 `UpdateResult` 列出
  `added_line_ids / removed_line_ids / rings_unchanged / rings_removed /
  rings_added / rings_rewired`。测试用 monkeypatch 计数证明补巡新格只触发
  1 次 `origin_to_directed_edges`（撤销已缓存格为 0 次），并用 50 步随机
  加减序列证明增量结果与每次整批重算完全一致；另有「移除一个环格使孔与外环
  合并成 22 边月牙环、加回后完全复原」的用例。
  测试：`test_one_cell_change_updates_only_affected_lines_and_rings`、
  `test_remove_ring_cell_merges_hole_and_outer_and_matches_rebuild`、
  `test_randomized_incremental_sequence_matches_full_rebuild`。

## 编程接口速览

```python
from h3 import patrol_handoff as ph

# 一次性整批交接
report = ph.build_handoff(records, resolution=9)
report.to_json('handoff_report.json')
paths = report.write_artifacts('handoff_out/demo')
# report.lines / report.rings / report.records / report.summary

# 有状态模型 + 单格增量
store = ph.PatrolHandoff(records, resolution=9)
result = store.apply_cell_change('89283082e73ffff', True,
                                 record={'record_id': 'center-handoff',
                                         'cell': '89283082e73ffff'})
report = store.build_report()
```

写出的产物：`handoff_report.json`（全量可查）、`boundary_lines.geojson`
（每条原边一个 Feature，跨经线时为 MultiLineString，属性带 `line_id` 与
巡/非巡侧原格、真线长、ring 归属）、`boundary_line_pieces.geojson`
（每个绘制片一个 Feature，共享同一 `line_id` 与 `piece_index`）、
`rings.geojson`（环 LineString，带 `kind/direction/edge_ids`）、
`record_reconciliation.csv`（原件对账）。

## 边界与假设

- 批次为同一 H3 分辨率；显式 `resolution=` 时异级记录进 `resolution_mismatch`，
  对异级格调用 `apply_cell_change` 会抛 `PatrolHandoffError`。
- 环拼接依赖 H3 同层有向边拓扑；不处理跨分辨率混合批次（题目明确同级）。
- 经线切分按地图常用的等距经纬线性插值取切点；切点仅为绘制连接，长度权威值
  始终是 H3 `edge_length`。
- 所有固定样本格在 h3 4.5.0（本仓子模块 C 库）上验证；场景 C 的测试会在
  res0–2 运行时自行发现同类边，不依赖单一坐标。
