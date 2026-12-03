# 外业测点档案号最近三查（Rtree + 许可 + 惰性几何）

本目录在 `rtree` 仓库之上新增了一个面向外业手持机场景的查询服务，实现文件：

- `survey_archive.py` —— 全部领域逻辑（仅依赖标准库；`rtree` 在构造索引适配器时惰性导入）。
- `tests/test_survey_archive.py` —— 93 个测试（含 80 组随机对拍参数组合），另有 2 个真实 `rtree.index.Index` 集成测试，在缺少 `libspatialindex_c` 的环境自动跳过。
- `survey_demo.py` —— 任务最小样例三轮复现 + 242 条记录的大规模交错用例（与暴力 oracle 对拍），直接运行：

  ```bash
  .venv/bin/python survey_demo.py
  ```

  跑测试（本仓库自带的 `tests/conftest.py` 依赖原生 `libspatialindex_c`；在未装该库的环境用 `--noconftest` 只跑本特性测试）：

  ```bash
  .venv/bin/python -m pytest tests/test_survey_archive.py --noconftest -q
  # 装有 libspatialindex_c 的环境可直接：
  .venv/bin/pytest tests/test_survey_archive.py -q
  ```

## 业务规则（与任务说明逐条对应）

1. **索引粒度是原记录（出现号 / 原号 `occ_id`）**：Rtree 每条条目对应一个边界版本记录，携带包框 `(minx, miny, maxx, maxy)`；同一档案号 `archive_no` 可因两个地块共用编号或不同边界版本而有多条记录。
2. **许可按原记录、按轮读取**：`ArchivePermissions`（或任意 `occ_id -> bool` 回调 `CallablePermissions`）代表归档表；每次 `session.query(...)` 都重新判定，两轮之间 `revoke(occ_id)` 立即生效。撤回同号的某一条出现不会删除整个档案号，同号其他获准出现仍参与排名。
3. **排名用真实几何距离**：`Geometry.distance(point)`（自带纯 Python 多边形/孔洞实现 `PolygonGeometry`，也可传入 shapely 几何）。包框距离 `box_distance` 只是下界（几何 ⊆ 包框）。点落在边界/顶点上距离为 `0`，是普通欧氏距离；Rtree 的普通 `nearest` 语义未被替换，它仍然只按包框距离排序。
4. **同号聚合**：每个档案号只保留真实距离最小的获准出现；若多条出现恰好并列最小，全部挂在该档案下（`ArchiveResult.occurrences`）。
5. **第 k 名同距扩并**：档案号按 `(距离, 档案号)` 排序，取第 `k` 个距离 `T` 为 cutoff，所有 `距离 <= T` 的档案号都返回（最后一名距离相同的其他档案一并纳入）。

## 惰性打开几何与剪枝证明

算法是带分支限界的有序扫描，不会每次全量枚举 Rtree 包框：

- `_OrderedBoxStream` 用**倍增批量**调用普通 `Index.nearest(point, n)`（`n = batch_size, 2*batch, ...`）取包框距离前缀，并用我方 `box_distance` 重新归并成 `(lb, occ_id)` 最小堆，按包框下界升序产出候选。
- 每条候选先查本轮许可；无许可直接跳过（**绝不打开几何**）；获准记录才经 `GeometryCache` 按需取几何并计算真实距离，更新同号最优与并列出现。
- 一旦已确定至少 `k` 个档案号，记当前第 `k` 个档案距离为 `T`；若有序流的下一条包框下界 `L > T`，触发正式验证：用 `Index.intersection` 查窗口 `[px-T, px+T] × [py-T, py+T]`。所有满足 `box_distance <= T` 的包框必与该窗口相交（该正方形是半径 `T` 圆盘的外接保守超集），把窗口内未处理条目全部处理完，并随 `T` 下降做不动点迭代。
- 最后一次窗口探针命中条目全部已处理时，即可证明剩余包框下界都严格大于最终 cutoff，不可能改变结果，立即停止。被剪枝的获准几何因此**从未被打开**。

每轮 `QueryReport` 如实报告：

- `archives` / `all_archives`：扩并后的答案与完整排名（含每个档案下挂的真实最近出现及各自 `distance` / `bbox_distance`）。
- `checked_occ_ids`：本轮实际算过真实距离的原号；`opened_occ_ids`：本轮真正打开几何的原号（缓存未命中）；`reused_occ_ids`：复用跨轮几何实物的原号；`skipped_unpermitted_occ_ids`：因无许可跳过的原号。
- `stop_reason` / `proof_radius` / `window_probe_hit_counts`：停止依据与窗口验证证据。
- `frontier_lb` / `remaining_frontier` / `remaining_count`：结束时最近剩余候选的包框距离依据。
- `batches`：本轮发出的 `(请求 n, 返回条数)` nearest 批次，便于核对没有全量枚举。

## 跨轮会话

`SurveyArchiveSession` 持有 Rtree 索引与跨轮 `GeometryCache`：上一轮读过且 `geometry_revision` 未变的几何对象直接复用（`DictGeometryProvider.bump_revision` 模拟几何修改后会重新打开）；但每轮的测点距离全部重算，许可状态、包框下界（随测点变化）与排名一律以本轮为准。

## 快速使用

```python
from survey_archive import (
    Occurrence, ArchivePermissions, DictGeometryProvider,
    InMemoryBoxIndex, PolygonGeometry, SurveyArchiveSession,
)

records = [
    Occurrence(1, "C", (1.5, -1, 2.5, 1)),
    Occurrence(2, "C", (0.5, -6, 7, 6)),
    # ...
]
geoms = {1: PolygonGeometry([(1.5, -1), (2.5, -1), (2.5, 1), (1.5, 1)]), ...}
permissions = ArchivePermissions({1, 2})          # 归档表当前授权（按原号）
provider = DictGeometryProvider(geoms)            # 真实部署换成按 occ_id 取几何的 store
index = InMemoryBoxIndex(records)                 # 有 libspatialindex 时用
# index = RtreeBoxIndex.from_occurrences(records)  # 生产路径：真实 Rtree

session = SurveyArchiveSession(records, permissions, provider, index=index, k=3)
report = session.query((0.0, 0.0))
print(report.format_text())

permissions.revoke(1)                 # 两轮之间撤回 C 近款
report2 = session.query((0.0, 0.0))  # 同测点：D 单列第一，C 的另一获准出现仍在档
report3 = session.query((10.0, 0.0)) # 移动测点：几何复用，距离重算
```

`brute_force_archives(...)` 是不做剪枝的标准答案，测试与 demo 用它对拍。
