"""外业测点最近三个有测绘许可档案号的 Rtree 查询服务。

业务语义（与任务说明逐条对应）
--------------------------------

* Rtree 中每个索引条目是一条**原记录**（出现号 / 原号 ``occ_id``），携带该
  记录边界版本的包框 ``bbox = (minx, miny, maxx, maxy)``。同一个档案号
  ``archive_no`` 可能因为两个地块恰好用了同一编号、或同一档案的不同边界版本
  而存在多条索引记录，各有独立 ``occ_id``。
* 许可由归档表（:class:`PermissionSource`）按原记录给出，并且**每一轮查询都
  重新读取**：两轮之间撤回的许可必须立即生效；撤回某条同号记录不能删掉整个
  档案号，同号其他获准出现仍然在档。
* 排名距离是测点到**真实地块几何**的欧氏距离（:class:`PolygonGeometry` 等），
  不是包框距离。边界正好接触（点落在边/顶点上）距离为 ``0``，这是正常距离，
  不引入任何新的 nearest 含义；Rtree 的普通 ``nearest`` 仍然只按包框距离排序。
* 包框距离 ``box_distance`` 永远是真实几何距离的下界（几何在其包框内）。
* 同一档案号的多条**获准**出现中，只取真实距离最近的一条（组）代表该档案：
  若多条出现恰好并列最近，全部保留在该档案下（``winners``）。
* 结果取最近 ``k`` 个档案号；第 ``k`` 名距离上若还有其他档案号并列，一并纳入
  （cutoff tie expansion）。

惰性几何与剪枝证明
------------------

打开真实几何比查包框贵，因此引擎按包框距离升序从 Rtree 拉候选（倍增批量调用
普通 :meth:`rtree.index.Index.nearest`，绝不每次全量枚举包框），只对**本轮
获准**的原号按需打开几何。每处理完一条，用当前已确定的第 ``k`` 个档案距离
``T`` 做判断：

1. 有序流的下一条未处理包框距离 ``L > T`` 时，触发正式验证；
2. 用 Rtree 的 ``intersection`` 查窗口
   ``[px-T, px+T] × [py-T, py+T]``。所有满足 ``box_distance <= T`` 的包框
   一定与该窗口相交（窗口是半径 ``T`` 圆盘的外接正方形，是保守超集）；
   把窗口内尚未处理的条目全部处理完（许可校验 + 按需开几何），并随 ``T``
   下降做不动点迭代；
3. 最后一次窗口探针的命中条目全部已处理时，即可断定剩余包框的下界都严格大于
    cutoff，不可能改变结果——此时停止。

每轮报告 :class:`QueryReport` 列出：本轮实际计算过真实距离的原号
（``checked_occ_ids``）、真正打开几何的原号（``opened_occ_ids``，缓存未命中）、
复用旧几何实物的原号（``reused_occ_ids``）、因无许可跳过的原号
（``skipped_unpermitted_occ_ids``），以及结束时剩余候选的包框距离依据
（``remaining_frontier`` / ``stop_cutoff`` / ``proof``）。

跨轮复用
--------

:class:`SurveyArchiveSession` 持有跨轮的 :class:`GeometryCache`：上一轮读过且
版本未变的几何实物直接复用（``geometry_revision`` 变化时重新打开），但每轮的
测点距离全部重算，许可、包框下界与排名一律以本轮为准。

本模块只依赖标准库；``rtree`` 在构造 :class:`RtreeBoxIndex` 时才惰性导入，
因此在没有安装 ``libspatialindex_c`` 的环境里也能导入核心并用
:class:`InMemoryBoxIndex` 跑全部算法与测试。
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol, Sequence

__all__ = [
    "Point",
    "BBox",
    "Geometry",
    "PolygonGeometry",
    "Occurrence",
    "PermissionSource",
    "ArchivePermissions",
    "CallablePermissions",
    "GeometryProvider",
    "DictGeometryProvider",
    "GeometryCache",
    "BoxIndex",
    "RtreeBoxIndex",
    "InMemoryBoxIndex",
    "OccurrenceResult",
    "ArchiveResult",
    "QueryReport",
    "SurveyArchiveSession",
    "ArchiveNearestFinder",
    "brute_force_archives",
    "box_distance",
    "point_segment_distance",
    "point_in_ring",
    "polygon_distance",
    "ring_bbox",
]

Point = tuple[float, float]
BBox = tuple[float, float, float, float]  # (minx, miny, maxx, maxy)


# ---------------------------------------------------------------------------
# 几何与距离（纯标准库；生产环境也可传入 shapely 等实现了 distance 的对象）
# ---------------------------------------------------------------------------


def point_segment_distance(
    p: Point, a: Point, b: Point
) -> float:
    """点到线段 ``a-b`` 的欧氏距离；点在线段上（含端点）返回 0。"""
    px, py = p
    ax, ay = a
    bx, by = b
    vx, vy = bx - ax, by - ay
    length_sq = vx * vx + vy * vy
    if length_sq == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * vx + (py - ay) * vy) / length_sq
    if t <= 0.0:
        return math.hypot(px - ax, py - ay)
    if t >= 1.0:
        return math.hypot(px - bx, py - by)
    qx, qy = ax + t * vx, ay + t * vy
    return math.hypot(px - qx, py - qy)


def point_in_ring(p: Point, ring: Sequence[Point]) -> bool:
    """射线法判断点是否在环内；落在环边上（含顶点）也算在内。"""
    px, py = p
    inside = False
    n = len(ring)
    for i in range(n):
        ax, ay = ring[i]
        bx, by = ring[(i + 1) % n]
        if point_segment_distance(p, (ax, ay), (bx, by)) == 0.0:
            return True
        if (ay > py) != (by > py):
            x_cross = ax + (py - ay) * (bx - ax) / (by - ay)
            if x_cross > px:
                inside = not inside
    return inside


def polygon_distance(
    p: Point,
    exterior: Sequence[Point],
    holes: Sequence[Sequence[Point]] = (),
) -> float:
    """点到多边形区域的距离。

    点在地块区域内（外环内且不在任何孔洞内）或落在边界上时为 0；否则返回点到
    所有环（外环 + 孔洞环）线段的最小距离。
    """
    rings: list[Sequence[Point]] = [exterior, *holes]
    boundary = min(
        point_segment_distance(p, ring[i], ring[(i + 1) % len(ring)])
        for ring in rings
        for i in range(len(ring))
    )
    if point_in_ring(p, exterior) and not any(
        point_in_ring(p, hole) for hole in holes
    ):
        return 0.0
    return boundary


def ring_bbox(ring: Sequence[Point]) -> BBox:
    xs = [v[0] for v in ring]
    ys = [v[1] for v in ring]
    return (min(xs), min(ys), max(xs), max(ys))


def box_distance(p: Point, bbox: BBox) -> float:
    """点到轴对齐包框的欧氏距离；点在包框内或边界接触时为 0。"""
    px, py = p
    minx, miny, maxx, maxy = bbox
    dx = max(minx - px, 0.0, px - maxx)
    dy = max(miny - py, 0.0, py - maxy)
    return math.hypot(dx, dy)


class Geometry(Protocol):
    """真实地块几何需要提供的最小接口（shapely geometry 天然满足）。"""

    def distance(self, point: Point) -> float: ...

    @property
    def bounds(self) -> BBox: ...


@dataclass(frozen=True)
class PolygonGeometry:
    """由外环和可选孔洞构成的多边形几何，距离用 :func:`polygon_distance`。"""

    exterior: tuple[Point, ...]
    holes: tuple[tuple[Point, ...], ...] = ()
    _bbox: BBox | None = field(default=None, repr=False, compare=False)

    def __init__(
        self,
        exterior: Sequence[Point],
        holes: Sequence[Sequence[Point]] = (),
    ) -> None:
        object.__setattr__(self, "exterior", tuple(exterior))
        object.__setattr__(self, "holes", tuple(tuple(h) for h in holes))
        object.__setattr__(self, "_bbox", ring_bbox(self.exterior))

    @property
    def bounds(self) -> BBox:
        assert self._bbox is not None
        return self._bbox

    def distance(self, point: Point) -> float:
        return polygon_distance(point, self.exterior, self.holes)


# ---------------------------------------------------------------------------
# 档案记录、许可表、几何供给与跨轮缓存
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Occurrence:
    """Rtree 中的一条索引记录（一个独立出现号 / 原号）。"""

    occ_id: int
    archive_no: str
    bbox: BBox
    geometry_key: Any = None

    def key(self) -> Any:
        return self.geometry_key if self.geometry_key is not None else self.occ_id


class PermissionSource(Protocol):
    """归档表授权视图：每轮查询时被调用，反映当前最新许可。"""

    def is_permitted(self, occ_id: int) -> bool: ...


class ArchivePermissions:
    """以原号为键的归档许可表（可在两轮之间 grant/revoke）。"""

    def __init__(self, permitted: Iterable[int] = ()) -> None:
        self._permitted: set[int] = set(permitted)

    def grant(self, occ_id: int) -> None:
        self._permitted.add(occ_id)

    def revoke(self, occ_id: int) -> None:
        self._permitted.discard(occ_id)

    def is_permitted(self, occ_id: int) -> bool:
        return occ_id in self._permitted

    def snapshot(self) -> frozenset[int]:
        return frozenset(self._permitted)


class CallablePermissions:
    """用任意 ``occ_id -> bool`` 回调表示的归档表（例如实时查库）。"""

    def __init__(self, predicate: Callable[[int], bool]) -> None:
        self._predicate = predicate

    def is_permitted(self, occ_id: int) -> bool:
        return bool(self._predicate(occ_id))


class GeometryProvider(Protocol):
    """按需获取真实几何的存储；``geometry_revision`` 用于跨轮复用判定。"""

    def load_geometry(self, occ: Occurrence) -> Geometry: ...

    def geometry_revision(self, occ: Occurrence) -> Any: ...


class DictGeometryProvider:
    """测试/小样用的内存几何库，同时记录真实打开次数与版本号。"""

    def __init__(
        self,
        geometries: dict[Any, Geometry] | None = None,
        revisions: dict[Any, Any] | None = None,
    ) -> None:
        self.geometries: dict[Any, Geometry] = dict(geometries or {})
        self.revisions: dict[Any, Any] = dict(revisions or {})
        self.load_calls: list[Any] = []

    def add(self, key: Any, geometry: Geometry, revision: Any = 0) -> None:
        self.geometries[key] = geometry
        self.revisions[key] = revision

    def bump_revision(self, key: Any) -> None:
        self.revisions[key] = self.revisions.get(key, 0) + 1

    def load_geometry(self, occ: Occurrence) -> Geometry:
        key = occ.key()
        self.load_calls.append(key)
        return self.geometries[key]

    def geometry_revision(self, occ: Occurrence) -> Any:
        return self.revisions.get(occ.key(), 0)


class GeometryCache:
    """跨轮几何实物缓存：版本未变则复用，否则重新打开。"""

    def __init__(self, provider: GeometryProvider) -> None:
        self._provider = provider
        self._cache: dict[int, tuple[Any, Geometry]] = {}
        self.open_count = 0

    def get(self, occ: Occurrence) -> tuple[Geometry, bool]:
        """返回 ``(几何对象, 本轮是否真实打开)``。"""
        revision = self._provider.geometry_revision(occ)
        cached = self._cache.get(occ.occ_id)
        if cached is not None and cached[0] == revision:
            return cached[1], False
        geometry = self._provider.load_geometry(occ)
        self._cache[occ.occ_id] = (revision, geometry)
        self.open_count += 1
        return geometry, True

    def invalidate(self, occ_id: int | None = None) -> None:
        if occ_id is None:
            self._cache.clear()
        else:
            self._cache.pop(occ_id, None)

    def cached_occ_ids(self) -> list[int]:
        return sorted(self._cache)


# ---------------------------------------------------------------------------
# 包框索引抽象：生产用 Rtree，测试用等价的内存实现
# ---------------------------------------------------------------------------


class BoxIndex(Protocol):
    def nearest_ids(self, point: Point, num_results: int) -> list[int]:
        """普通 Rtree nearest 契约：按包框距离升序返回前 ``num_results`` 个 id；
        边界距离并列时按 Rtree 语义把同距条目全部返回（可能多于请求数）。"""

    def intersect_ids(self, bbox: BBox) -> list[int]:
        """返回与查询包框 AABB 相交（含边界接触）的全部条目 id。"""

    def __len__(self) -> int: ...


class RtreeBoxIndex:
    """:class:`rtree.index.Index` 的适配器；rtree 与原生库在此刻才需要。"""

    def __init__(self, index: Any | None = None) -> None:
        if index is None:
            from rtree import index as rtree_index  # 惰性导入

            index = rtree_index.Index()
        self.idx = index

    @classmethod
    def from_occurrences(cls, occurrences: Sequence[Occurrence]) -> "RtreeBoxIndex":
        from rtree import index as rtree_index  # 惰性导入

        idx = rtree_index.Index()
        for occ in occurrences:
            idx.insert(occ.occ_id, occ.bbox)
        return cls(idx)

    def nearest_ids(self, point: Point, num_results: int) -> list[int]:
        x, y = point
        return [int(oid) for oid in self.idx.nearest((x, y, x, y), num_results)]

    def intersect_ids(self, bbox: BBox) -> list[int]:
        return [int(oid) for oid in self.idx.intersection(tuple(bbox))]

    def __len__(self) -> int:
        return len(self.idx)


class InMemoryBoxIndex:
    """与 Rtree nearest/intersection 契约一致的纯 Python 参考索引。

    用于在没有 ``libspatialindex_c`` 的环境验证算法；排序与并列展开严格模仿
    Rtree 的可观察行为（按包框距离升序，第 ``n`` 名同距桶全部返回）。
    """

    def __init__(self, occurrences: Sequence[Occurrence] = ()) -> None:
        self._records: dict[int, Occurrence] = {}
        for occ in occurrences:
            self.insert(occ)

    def insert(self, occ: Occurrence) -> None:
        self._records[occ.occ_id] = occ

    def _ordered(self, point: Point) -> list[tuple[float, int]]:
        return sorted(
            ((box_distance(point, occ.bbox), occ_id) for occ_id, occ in self._records.items()),
            key=lambda item: (item[0], item[1]),
        )

    def nearest_ids(self, point: Point, num_results: int) -> list[int]:
        ordered = self._ordered(point)
        if num_results <= 0 or not ordered:
            return []
        if num_results >= len(ordered):
            return [oid for _distance, oid in ordered]
        # 模仿 Rtree：第 n 名距离上的同距条目全部返回（可能多于 n 条）。
        boundary_distance = ordered[num_results - 1][0]
        return [oid for distance, oid in ordered if distance <= boundary_distance]

    def intersect_ids(self, bbox: BBox) -> list[int]:
        minx, miny, maxx, maxy = bbox
        hits: list[int] = []
        for occ_id, occ in self._records.items():
            ox0, oy0, ox1, oy1 = occ.bbox
            if ox0 <= maxx and ox1 >= minx and oy0 <= maxy and oy1 >= miny:
                hits.append(occ_id)
        return sorted(hits)

    def __len__(self) -> int:
        return len(self._records)


# ---------------------------------------------------------------------------
# 报告结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OccurrenceResult:
    occ_id: int
    archive_no: str
    distance: float
    bbox_distance: float


@dataclass(frozen=True)
class ArchiveResult:
    archive_no: str
    distance: float
    occurrences: tuple[OccurrenceResult, ...]
    rank: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "archive_no": self.archive_no,
            "distance": self.distance,
            "rank": self.rank,
            "occurrences": [
                {
                    "occ_id": o.occ_id,
                    "archive_no": o.archive_no,
                    "distance": o.distance,
                    "bbox_distance": o.bbox_distance,
                }
                for o in self.occurrences
            ],
        }


@dataclass
class QueryReport:
    point: Point
    k: int
    round_no: int
    archives: list[ArchiveResult] = field(default_factory=list)
    all_archives: list[ArchiveResult] = field(default_factory=list)
    cutoff_distance: float | None = None
    tie_expanded: bool = False
    checked_occ_ids: list[int] = field(default_factory=list)
    opened_occ_ids: list[int] = field(default_factory=list)
    reused_occ_ids: list[int] = field(default_factory=list)
    skipped_unpermitted_occ_ids: list[int] = field(default_factory=list)
    handled_occ_ids: list[int] = field(default_factory=list)
    stop_reason: str = ""
    proof_radius: float | None = None
    window_probe_hit_counts: list[int] = field(default_factory=list)
    frontier_lb: float | None = None
    remaining_frontier: list[dict[str, Any]] = field(default_factory=list)
    remaining_count: int = 0
    batches: list[tuple[int, int]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "round_no": self.round_no,
            "point": list(self.point),
            "k": self.k,
            "cutoff_distance": self.cutoff_distance,
            "tie_expanded": self.tie_expanded,
            "archives": [a.to_dict() for a in self.archives],
            "all_archives": [a.to_dict() for a in self.all_archives],
            "checked_occ_ids": self.checked_occ_ids,
            "opened_occ_ids": self.opened_occ_ids,
            "reused_occ_ids": self.reused_occ_ids,
            "skipped_unpermitted_occ_ids": self.skipped_unpermitted_occ_ids,
            "stop_reason": self.stop_reason,
            "proof_radius": self.proof_radius,
            "window_probe_hit_counts": self.window_probe_hit_counts,
            "frontier_lb": self.frontier_lb,
            "remaining_frontier": self.remaining_frontier,
            "remaining_count": self.remaining_count,
            "nearest_batches": self.batches,
        }

    def format_text(self) -> str:
        lines = [
            f"第 {self.round_no} 轮查询 测点={self.point} k={self.k}",
            f"停止依据: {self.stop_reason}",
        ]
        if self.cutoff_distance is not None:
            lines.append(
                f"cutoff 距离={self.cutoff_distance:.6f} "
                f"并列扩入={'是' if self.tie_expanded else '否'} "
                f"验证窗口半径={self.proof_radius}"
            )
        lines.append("结果档案号（按真实距离）:")
        for arc in self.archives:
            occs = ", ".join(
                f"原号{o.occ_id}(d={o.distance:g},框下界={o.bbox_distance:g})"
                for o in arc.occurrences
            )
            lines.append(f"  #{arc.rank} {arc.archive_no}: {arc.distance:g}  [{occs}]")
        lines.append(
            "实际核过原号: "
            + (", ".join(map(str, self.checked_occ_ids)) or "（无）")
        )
        lines.append(
            "本轮真实打开几何原号: "
            + (", ".join(map(str, self.opened_occ_ids)) or "（无，全部复用缓存）")
        )
        lines.append(
            "复用几何实物原号: "
            + (", ".join(map(str, self.reused_occ_ids)) or "（无）")
        )
        lines.append(
            "无许可跳过原号: "
            + (", ".join(map(str, self.skipped_unpermitted_occ_ids)) or "（无）")
        )
        if self.remaining_frontier:
            basis = "; ".join(
                f"原号{c['occ_id']}({c['archive_no']})包框距={c['bbox_distance']:g}"
                for c in self.remaining_frontier
            )
            lines.append(f"结束时剩余候选距离依据(最近若干): {basis}")
            lines.append(f"剩余未处理原号数: {self.remaining_count}")
        else:
            lines.append("结束时无剩余候选（索引条目全部处理）")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 有序包框流：倍增批量调用 Rtree 普通 nearest，按我方包框距离归并排序
# ---------------------------------------------------------------------------


class _OrderedBoxStream:
    def __init__(
        self,
        index: BoxIndex,
        records: dict[int, Occurrence],
        point: Point,
        batch_size: int,
    ) -> None:
        self.index = index
        self.records = records
        self.point = point
        self.batch_size = max(1, batch_size)
        self._requested = self.batch_size
        self._seen: set[int] = set()
        self._heap: list[tuple[float, int]] = []
        self._exhausted = False
        self.batches: list[tuple[int, int]] = []

    def _lb(self, occ_id: int) -> float:
        return box_distance(self.point, self.records[occ_id].bbox)

    def _refill(self) -> None:
        if self._exhausted:
            return
        ids = self.index.nearest_ids(self.point, self._requested)
        self.batches.append((self._requested, len(ids)))
        for occ_id in ids:
            if occ_id not in self._seen:
                self._seen.add(occ_id)
                heapq.heappush(self._heap, (self._lb(occ_id), occ_id))
        # Rtree 契约：请求 n 条而返回少于 n，说明整个索引前缀已取完。
        if len(ids) < self._requested:
            self._exhausted = True
        self._requested *= 2

    def peek(self) -> tuple[int, float] | None:
        while not self._heap and not self._exhausted:
            self._refill()
        if not self._heap:
            return None
        distance, occ_id = self._heap[0]
        return occ_id, distance

    def consume(self) -> int:
        _distance, occ_id = heapq.heappop(self._heap)
        return occ_id

    def skip_handled(self, handled: set[int]) -> None:
        while self._heap and self._heap[0][1] in handled:
            heapq.heappop(self._heap)

    def collect_frontier(
        self, handled: set[int], limit: int = 5
    ) -> tuple[float | None, list[dict[str, Any]]]:
        """按包框升序取最近若干个尚未处理的候选，仅用于报告距离依据。

        有界读取：最多取 ``limit`` 个，不会为了统计总数而把整个索引流拉完。
        """
        frontier: list[dict[str, Any]] = []
        min_lb: float | None = None
        while len(frontier) < limit:
            self.skip_handled(handled)
            peeked = self.peek()
            if peeked is None:
                break
            occ_id, lb = peeked
            self.consume()
            if occ_id in handled:
                continue
            if min_lb is None:
                min_lb = lb
            occ = self.records[occ_id]
            frontier.append(
                {"occ_id": occ_id, "archive_no": occ.archive_no, "bbox_distance": lb}
            )
        return min_lb, frontier


# ---------------------------------------------------------------------------
# 查询引擎
# ---------------------------------------------------------------------------


class ArchiveNearestFinder:
    """无状态一轮查询的执行器；跨轮状态（几何缓存）由 session 持有。"""

    def __init__(
        self,
        records: Sequence[Occurrence] | dict[int, Occurrence],
        index: BoxIndex,
        permissions: PermissionSource,
        cache: GeometryCache,
        k: int = 3,
        batch_size: int = 32,
        round_no: int = 1,
    ) -> None:
        self.records = (
            dict(records) if isinstance(records, dict) else {o.occ_id: o for o in records}
        )
        self.index = index
        self.permissions = permissions
        self.cache = cache
        self.k = max(1, int(k))
        self.batch_size = batch_size
        self.round_no = round_no

        self.handled: set[int] = set()
        self.checked: list[int] = []
        self.opened: list[int] = []
        self.reused: list[int] = []
        self.skipped: list[int] = []
        self.best: dict[str, float] = {}
        self.winners: dict[str, list[int]] = {}
        self.window_hit_counts: list[int] = []
        self.stop_reason = ""
        self.proof_radius: float | None = None

    # -- 单条记录处理 -------------------------------------------------------

    def _handle(self, occ_id: int, point: Point) -> None:
        if occ_id in self.handled:
            return
        self.handled.add(occ_id)
        occ = self.records[occ_id]

        if not self.permissions.is_permitted(occ_id):
            self.skipped.append(occ_id)
            return

        geometry, was_opened = self.cache.get(occ)
        if was_opened:
            self.opened.append(occ_id)
        else:
            self.reused.append(occ_id)

        distance = geometry.distance(point)
        self.checked.append(occ_id)

        archive_no = occ.archive_no
        current = self.best.get(archive_no)
        if current is None or distance < current:
            self.best[archive_no] = distance
            self.winners[archive_no] = [occ_id]
        elif distance == current:
            self.winners[archive_no].append(occ_id)

    def _cutoff(self, k: int) -> float | None:
        if len(self.best) < k:
            return None
        ordered = sorted(self.best.values())
        return ordered[k - 1]

    # -- 窗口验证：形式化证明剩余包框够远 -----------------------------------

    def _verify_window(self, point: Point, k: int) -> float | None:
        px, py = point
        while True:
            cutoff = self._cutoff(k)
            if cutoff is None:
                return None
            radius = cutoff
            hits = list(
                self.index.intersect_ids(
                    (px - radius, py - radius, px + radius, py + radius)
                )
            )
            self.window_hit_counts.append(len(hits))
            fresh = [occ_id for occ_id in hits if occ_id not in self.handled]
            if not fresh:
                self.proof_radius = radius
                return radius
            for occ_id in fresh:
                self._handle(occ_id, point)

    # -- 主流程 -------------------------------------------------------------

    def run(self, point: Point, k: int | None = None) -> QueryReport:
        k = max(1, int(k if k is not None else self.k))
        stream = _OrderedBoxStream(self.index, self.records, point, self.batch_size)
        exhausted = False

        while True:
            peeked = stream.peek()
            if peeked is None:
                exhausted = True
                self.stop_reason = "索引包框已按距离序全部处理完毕"
                break
            occ_id, _lb = peeked
            stream.consume()
            self._handle(occ_id, point)

            cutoff = self._cutoff(k)
            if cutoff is None:
                continue

            nxt = stream.peek()
            next_lb = nxt[1] if nxt is not None else math.inf
            if next_lb > cutoff:
                verified_radius = self._verify_window(point, k)
                final_cutoff = self._cutoff(k)
                self.stop_reason = (
                    f"下一未处理包框下界 {next_lb:g} 大于当前第 {k} 名真实距离 "
                    f"{cutoff:g}；Rtree 窗口(半径 {verified_radius:g})相交验证完成，"
                    f"窗口内条目均已处理，剩余包框下界均大于最终 cutoff "
                    f"{final_cutoff:g}"
                )
                break

        cutoff_final = self._cutoff(k)
        if exhausted:
            self.proof_radius = cutoff_final

        frontier_lb, frontier = stream.collect_frontier(self.handled, limit=8)
        remaining_count = len(self.records) - len(self.handled)

        all_ranked = self._build_archive_results(point)
        chosen, cutoff_value, tie_expanded = self._select_answer(all_ranked, k)

        return QueryReport(
            point=point,
            k=k,
            round_no=self.round_no,
            archives=chosen,
            all_archives=all_ranked,
            cutoff_distance=cutoff_value,
            tie_expanded=tie_expanded,
            checked_occ_ids=list(self.checked),
            opened_occ_ids=list(self.opened),
            reused_occ_ids=list(self.reused),
            skipped_unpermitted_occ_ids=list(self.skipped),
            handled_occ_ids=sorted(self.handled),
            stop_reason=self.stop_reason,
            proof_radius=self.proof_radius,
            window_probe_hit_counts=list(self.window_hit_counts),
            frontier_lb=frontier_lb,
            remaining_frontier=frontier,
            remaining_count=remaining_count,
            batches=list(stream.batches),
        )

    def _build_archive_results(self, point: Point) -> list[ArchiveResult]:
        ordered_archives = sorted(
            self.best.items(), key=lambda item: (item[1], item[0])
        )
        results: list[ArchiveResult] = []
        for rank, (archive_no, distance) in enumerate(ordered_archives, start=1):
            occ_results = tuple(
                OccurrenceResult(
                    occ_id=occ_id,
                    archive_no=archive_no,
                    distance=distance,
                    bbox_distance=box_distance(
                        point, self.records[occ_id].bbox
                    ),
                )
                for occ_id in sorted(self.winners[archive_no])
            )
            results.append(
                ArchiveResult(
                    archive_no=archive_no,
                    distance=distance,
                    occurrences=occ_results,
                    rank=rank,
                )
            )
        return results

    @staticmethod
    def _select_answer(
        ranked: Sequence[ArchiveResult], k: int
    ) -> tuple[list[ArchiveResult], float | None, bool]:
        if not ranked:
            return [], None, False
        if len(ranked) <= k:
            return list(ranked), ranked[-1].distance, False
        cutoff = ranked[k - 1].distance
        chosen = [arc for arc in ranked if arc.distance <= cutoff]
        tie_expanded = len(chosen) > k
        return chosen, cutoff, tie_expanded


# ---------------------------------------------------------------------------
# 跨轮会话
# ---------------------------------------------------------------------------


class SurveyArchiveSession:
    """在同一大目录上连续查询移动测点的会话。

    持有 Rtree 包框索引与跨轮几何缓存；许可源每轮实时读取。
    """

    def __init__(
        self,
        occurrences: Sequence[Occurrence] | dict[int, Occurrence],
        permissions: PermissionSource,
        geometry_provider: GeometryProvider,
        index: BoxIndex | None = None,
        k: int = 3,
        batch_size: int = 32,
    ) -> None:
        self.records: dict[int, Occurrence] = (
            dict(occurrences)
            if isinstance(occurrences, dict)
            else {occ.occ_id: occ for occ in occurrences}
        )
        self.permissions = permissions
        self.geometry_provider = geometry_provider
        self.cache = GeometryCache(geometry_provider)
        if index is None:
            index = RtreeBoxIndex.from_occurrences(list(self.records.values()))
        self.index = index
        self.k = k
        self.batch_size = batch_size
        self.round_no = 0

    def query(self, point: Point, k: int | None = None) -> QueryReport:
        self.round_no += 1
        finder = ArchiveNearestFinder(
            records=self.records,
            index=self.index,
            permissions=self.permissions,
            cache=self.cache,
            k=self.k,
            batch_size=self.batch_size,
            round_no=self.round_no,
        )
        return finder.run(point, k=k)

    def invalidate_geometry_cache(self, occ_id: int | None = None) -> None:
        self.cache.invalidate(occ_id)


# 语义化别名
ArchiveNearestQuery = SurveyArchiveSession


# ---------------------------------------------------------------------------
# 暴力参照实现（测试与小样核对用：枚举全部获准记录的真实几何距离）
# ---------------------------------------------------------------------------


def brute_force_archives(
    point: Point,
    occurrences: Sequence[Occurrence],
    permitted: Iterable[int] | PermissionSource,
    geometry_of: Callable[[Occurrence], Geometry],
    k: int = 3,
) -> tuple[list[ArchiveResult], float | None]:
    """不做任何剪枝的标准答案：逐条算真实距离，再做同号聚合与 cutoff 扩并。"""
    if hasattr(permitted, "is_permitted"):
        is_permitted = permitted.is_permitted
    else:
        allowed = set(permitted)
        is_permitted = allowed.__contains__

    bbox_by_id = {occ.occ_id: occ.bbox for occ in occurrences}
    best: dict[str, float] = {}
    winners: dict[str, list[int]] = {}
    for occ in occurrences:
        if not is_permitted(occ.occ_id):
            continue
        distance = geometry_of(occ).distance(point)
        archive_no = occ.archive_no
        current = best.get(archive_no)
        if current is None or distance < current:
            best[archive_no] = distance
            winners[archive_no] = [occ.occ_id]
        elif distance == current:
            winners[archive_no].append(occ.occ_id)

    ranked: list[ArchiveResult] = []
    for archive_no, distance in sorted(best.items(), key=lambda item: (item[1], item[0])):
        occ_results = tuple(
            OccurrenceResult(
                occ_id=occ_id,
                archive_no=archive_no,
                distance=distance,
                bbox_distance=box_distance(point, bbox_by_id[occ_id]),
            )
            for occ_id in sorted(winners[archive_no])
        )
        ranked.append(
            ArchiveResult(
                archive_no=archive_no,
                distance=distance,
                occurrences=occ_results,
                rank=len(ranked) + 1,
            )
        )

    if len(ranked) <= k:
        return ranked, (ranked[-1].distance if ranked else None)
    cutoff = ranked[k - 1].distance
    chosen = [arc for arc in ranked if arc.distance <= cutoff]
    return chosen, cutoff
