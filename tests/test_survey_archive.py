"""survey_archive 的行为与正确性测试。

覆盖任务说明中的：
* 最小样例三轮（首轮 C/D 并列、C 只挂最近出现；二轮撤 C 近款后 D 单列第一、
  C 远款仍在档；三轮移动测点复用几何实物并重算距离）；
* cutoff 同距档扩并、同号多有效出现恰好相等保全部、边界接触距离 0；
* 大量失效旧项 + 同号多出现 + 阈值同距档交错的随机对拍（与暴力 oracle 一致）；
* 惰性剪枝：被证明无关的几何绝不打开；报告的实际核过原号与剩余包框距离依据；
* 跨轮几何缓存与版本失效；Rtree 调用模式（倍增 nearest + 窗口 intersection，
  不全量枚举）；
* 若环境装有 libspatialindex_c，额外用真实 ``rtree.index.Index`` 跑同一套对拍。
"""

from __future__ import annotations

import json
import math
import os
import random
import sys
from typing import Any

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from survey_archive import (  # noqa: E402
    ArchivePermissions,
    DictGeometryProvider,
    InMemoryBoxIndex,
    Occurrence,
    PolygonGeometry,
    RtreeBoxIndex,
    SurveyArchiveSession,
    box_distance,
    brute_force_archives,
    ring_bbox,
)

P0 = (0.0, 0.0)


# ---------------------------------------------------------------------------
# 最小样例（坐标按任务叙事的距离手工构造，距离均为精确值）
# ---------------------------------------------------------------------------


def _mini_geometries() -> dict[int, PolygonGeometry]:
    a = PolygonGeometry(
        [(-5, -5), (5, -5), (5, 5), (-5, 5)],
        holes=[[(-4, -4), (4, -4), (4, 4), (-4, 4)]],
    )  # 包框盖住 P0(lb=0)，P0 在孔洞内，真实距离 4
    b = PolygonGeometry([(1, -1), (2, -1), (2, 1), (1, 1)])  # 框距/实距 1，无许可
    c_near = PolygonGeometry([(1.5, -1), (2.5, -1), (2.5, 1), (1.5, 1)])  # 1.5
    c_far_ring = [
        (0.5, -6),
        (7, -6),
        (7, 6),
        (0.5, 6),
        (0.5, 5),
        (5, 5),
        (5, -5),
        (0.5, -5),
    ]  # 凹形缺口：包框距 0.5，真实轮廓距 5
    c_far = PolygonGeometry(c_far_ring)
    d = PolygonGeometry([(-1, 1.5), (1, 1.5), (1, 2.5), (-1, 2.5)])  # 1.5
    e = PolygonGeometry([(100, 100), (101, 100), (101, 101), (100, 101)])  # 很远
    return {1: a, 2: b, 3: c_near, 4: c_far, 5: d, 6: e}


def _mini_records() -> list[Occurrence]:
    return [
        Occurrence(1, "A", (-5, -5, 5, 5)),
        Occurrence(2, "B", (1, -1, 2, 1)),
        Occurrence(3, "C", (1.5, -1, 2.5, 1)),
        Occurrence(4, "C", (0.5, -6, 7, 6)),
        Occurrence(5, "D", (-1, 1.5, 1, 2.5)),
        Occurrence(6, "E", (100, 100, 101, 101)),
    ]


def _mini_session(
    permitted: set[int] | None = None,
    k: int = 3,
    batch_size: int = 4,
    index: Any | None = None,
) -> tuple[SurveyArchiveSession, DictGeometryProvider, ArchivePermissions, list[Occurrence]]:
    records = _mini_records()
    geoms = _mini_geometries()
    provider = DictGeometryProvider(geoms)
    if permitted is None:
        permitted = {1, 3, 4, 5, 6}  # B(2) 这一版无许可
    permissions = ArchivePermissions(permitted)
    if index is None:
        index = InMemoryBoxIndex(records)
    session = SurveyArchiveSession(
        records, permissions, provider, index=index, k=k, batch_size=batch_size
    )
    return session, provider, permissions, records


def _archive_ids(report) -> list[str]:
    return [arc.archive_no for arc in report.archives]


def _winner_occ_ids(arc) -> list[int]:
    return [o.occ_id for o in arc.occurrences]


def test_mini_geometry_distances_match_story() -> None:
    geoms = _mini_geometries()
    assert geoms[1].distance(P0) == pytest.approx(4.0)
    assert geoms[2].distance(P0) == pytest.approx(1.0)
    assert geoms[3].distance(P0) == pytest.approx(1.5)
    assert geoms[4].distance(P0) == pytest.approx(5.0)
    assert geoms[5].distance(P0) == pytest.approx(1.5)
    records = {o.occ_id: o for o in _mini_records()}
    assert box_distance(P0, records[1].bbox) == 0.0
    assert box_distance(P0, records[2].bbox) == 1.0
    assert box_distance(P0, records[3].bbox) == 1.5
    assert box_distance(P0, records[4].bbox) == pytest.approx(0.5)
    assert box_distance(P0, records[5].bbox) == 1.5


def test_round1_k1_delivers_c_and_d_with_c_only_nearest_occurrence() -> None:
    session, provider, _perm, _records = _mini_session(k=1)
    report = session.query(P0, k=1)

    assert _archive_ids(report) == ["C", "D"]  # 1.5 并列，cutoff 扩入
    c = next(arc for arc in report.archives if arc.archive_no == "C")
    d = next(arc for arc in report.archives if arc.archive_no == "D")
    assert c.distance == 1.5 and d.distance == 1.5
    assert _winner_occ_ids(c) == [3]  # C 下只挂真实最近那张（近款 1.5），远款 4(5m) 不挂
    assert _winner_occ_ids(d) == [5]
    assert report.tie_expanded is True
    assert report.cutoff_distance == 1.5

    # B 因无许可从未打开几何；E 被剪枝，几何从未打开
    assert set(provider.load_calls) <= {1, 3, 4, 5}
    assert 2 not in provider.load_calls
    assert 6 not in provider.load_calls
    assert report.skipped_unpermitted_occ_ids == [2]
    assert set(report.checked_occ_ids) == {1, 3, 4, 5}
    assert report.opened_occ_ids == report.checked_occ_ids  # 首轮全部真实打开

    # 报告给出结束时剩余候选的包框距离依据：E 的包框距 ~141.421
    assert report.frontier_lb == pytest.approx(math.hypot(100, 100))
    assert report.remaining_frontier[0]["occ_id"] == 6
    assert report.remaining_frontier[0]["bbox_distance"] == pytest.approx(
        math.hypot(100, 100)
    )
    assert report.remaining_count == 1
    assert report.proof_radius == 1.5
    assert report.window_probe_hit_counts  # 至少一次窗口相交验证


def test_round1_k3_ranks_c_d_a_and_keeps_c__far_in_full_ranking() -> None:
    session, _provider, _perm, _records = _mini_session(k=3)
    report = session.query(P0, k=3)

    assert _archive_ids(report) == ["C", "D", "A"]
    distances = {arc.archive_no: arc.distance for arc in report.archives}
    assert distances == {"C": 1.5, "D": 1.5, "A": 4.0}
    c = report.archives[0]
    assert _winner_occ_ids(c) == [3]
    # 全量排名里 C 的远款仍作为 C 的备选出现被核过（checked 含 4，距离 5）
    all_c = next(arc for arc in report.all_archives if arc.archive_no == "C")
    assert all_c.distance == 1.5
    assert [o.occ_id for o in all_c.occurrences] == [3]
    assert 4 in report.checked_occ_ids
    assert report.cutoff_distance == 4.0


def test_round2_revoke_c_near_d_sole_first_c_far_remains() -> None:
    permitted = {1, 3, 4, 5, 6}
    session, provider, permissions, _records = _mini_session(permitted=permitted, k=1)
    session.query(P0, k=1)  # 第一轮：建立几何缓存与打开记录
    provider.load_calls.clear()

    permissions.revoke(3)  # 刚好撤掉此前占并列第一的 C 近款
    report_k1 = session.query(P0, k=1)
    assert _archive_ids(report_k1) == ["D"]  # D 单列第一
    assert report_k1.archives[0].distance == 1.5
    assert report_k1.tie_expanded is False
    assert 3 in report_k1.skipped_unpermitted_occ_ids
    assert 2 in report_k1.skipped_unpermitted_occ_ids  # B 仍然无许可
    # C 没有被整个删除：远款 occ4 仍获准、仍在全量排名中（距离 5）
    c_all = next(arc for arc in report_k1.all_archives if arc.archive_no == "C")
    assert c_all.distance == 5.0
    assert _winner_occ_ids(c_all) == [4]
    # 二轮没有真实打开任何几何（全部命中跨轮缓存）
    assert report_k1.opened_occ_ids == []
    assert set(report_k1.reused_occ_ids) == {1, 4, 5}
    assert provider.load_calls == []  # 撤权记录的几何也不会被重新拿取

    # 同一轮权限状态下查 k=3：D(1.5)、A(4)、C 远款(5) 三个档案号都在
    report_k3 = session.query(P0, k=3)
    assert _archive_ids(report_k3) == ["D", "A", "C"]
    assert {a.archive_no: a.distance for a in report_k3.archives} == {
        "D": 1.5,
        "A": 4.0,
        "C": 5.0,
    }


def test_revoke_third_place_record_promotes_next_archive_keeps_archive() -> None:
    """两轮间撤掉此前占第三名的那条原号：下一名档案递补，同号远款仍在档。"""
    records: list[Occurrence] = []
    geoms: dict[int, PolygonGeometry] = {}
    permitted: set[int] = set()

    def add_square(occ_id: int, archive: str, box: tuple[float, float, float, float],
                   allowed: bool = True) -> None:
        occ, geom = _square(occ_id, archive, *box)
        records.append(occ)
        geoms[occ_id] = geom
        if allowed:
            permitted.add(occ_id)

    add_square(1, "A", (1.0, -0.5, 2.0, 0.5))     # d=1 第 1
    add_square(2, "B", (2.0, -0.5, 3.0, 0.5))     # d=2 第 2
    add_square(3, "C", (3.0, -0.5, 4.0, 0.5))     # C 近款 d=3，此前占第 3
    # C 远款：真实地块在 x=9（d=9），但索引包框很松（下界仅 0.2），
    # 与任务小样“框距 0.5、实距 5”同构，因此会被早扫到并保留在全量排名里。
    records.append(Occurrence(4, "C", (0.2, -10.0, 10.0, 10.0)))
    geoms[4] = _square(4, "C", 9.0, -0.5, 10.0, 0.5)[1]
    permitted.add(4)
    add_square(5, "D", (3.5, 0.0, 4.5, 1.0))      # d=3.5 第 4，撤权后递补
    add_square(6, "DEAD", (0.2, -0.2, 0.6, 0.2), allowed=False)  # 很近但失效

    permissions = ArchivePermissions(permitted)
    provider = DictGeometryProvider(geoms)
    session = SurveyArchiveSession(
        records, permissions, provider, index=InMemoryBoxIndex(records), k=3, batch_size=2
    )
    r1 = session.query(P0, k=3)
    assert _archive_ids(r1) == ["A", "B", "C"]
    assert _winner_occ_ids(next(a for a in r1.archives if a.archive_no == "C")) == [3]

    permissions.revoke(3)  # 撤掉此前占第三名的 C 近款
    r2 = session.query(P0, k=3)
    assert _archive_ids(r2) == ["A", "B", "D"]  # D 递补进前三
    c_all = next(a for a in r2.all_archives if a.archive_no == "C")
    assert c_all.distance == 9.0 and _winner_occ_ids(c_all) == [4]  # C 未被整个删除
    assert 3 in r2.skipped_unpermitted_occ_ids
    assert 4 in r2.reused_occ_ids and 3 not in r2.checked_occ_ids


def test_round3_move_point_reuses_geometry_and_recomputes() -> None:
    permitted = {1, 3, 4, 5, 6}
    session, provider, permissions, _records = _mini_session(permitted=permitted, k=3)
    r1 = session.query(P0, k=3)
    opens_round1 = list(provider.load_calls)
    assert set(opens_round1) == {1, 3, 4, 5}  # E 被剪枝；B 无许可
    permissions.revoke(3)
    r2 = session.query(P0, k=3)
    assert r2.opened_occ_ids == []

    moved = (10.0, 0.0)
    r3 = session.query(moved, k=3)
    # 已有几何实物被复用，没有新的 open
    assert r3.opened_occ_ids == []
    assert provider.load_calls == opens_round1
    assert set(r3.reused_occ_ids) == {1, 4, 5}
    # 距离按新测点重算，与直接对几何求距一致
    geoms = _mini_geometries()
    expected = {
        "C": geoms[4].distance(moved),   # 凹形地块右缘 x=7 -> 3
        "A": geoms[1].distance(moved),   # 外环右缘 x=5 -> 5
        "D": geoms[5].distance(moved),   # 角点 (1,1.5) -> sqrt(83.25)
    }
    assert {a.archive_no: pytest.approx(a.distance) for a in r3.archives} == {
        k: pytest.approx(v) for k, v in expected.items()
    }
    assert _archive_ids(r3) == ["C", "A", "D"]
    assert r3.archives[0].distance == pytest.approx(3.0)
    assert r3.archives[1].distance == pytest.approx(5.0)


def test_geometry_revision_change_forces_reopen() -> None:
    session, provider, _perm, _records = _mini_session(k=3)
    r1 = session.query(P0, k=3)
    assert 1 in r1.opened_occ_ids
    provider.bump_revision(1)  # 真实几何被修改（版本变化）
    r2 = session.query(P0, k=3)
    assert 1 in r2.opened_occ_ids  # 版本未变才复用；变了重新打开
    assert 1 not in r2.reused_occ_ids
    assert 4 in r2.reused_occ_ids


# ---------------------------------------------------------------------------
# 边界接触 = 距离 0；同号并列；cutoff 同距档交错扩并
# ---------------------------------------------------------------------------


def _square(occ_id: int, archive_no: str, x0: float, y0: float, x1: float, y1: float,
            permitted: set[int] | None = None) -> tuple[Occurrence, PolygonGeometry]:
    ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    geom = PolygonGeometry(ring)
    occ = Occurrence(occ_id, archive_no, ring_bbox(ring))
    return occ, geom


def test_boundary_touch_counts_as_zero() -> None:
    # 测点正好落在地块边线上；包框也接触，距离必须为 0 而不是别的含义
    occ, geom = _square(1, "ZERO", 0.0, -1.0, 2.0, 1.0)  # 左边线 x=0 经过 P0
    assert geom.distance(P0) == 0.0
    session = SurveyArchiveSession(
        [occ], ArchivePermissions({1}), DictGeometryProvider({1: geom}),
        index=InMemoryBoxIndex([occ]), k=3,
    )
    report = session.query(P0)
    assert report.archives[0].archive_no == "ZERO"
    assert report.archives[0].distance == 0.0
    assert report.cutoff_distance == 0.0


def test_cutoff_tie_bucket_and_within_archive_ties() -> None:
    records: list[Occurrence] = []
    geoms: dict[int, PolygonGeometry] = {}
    permitted: set[int] = set()
    next_id = 0

    def add(archive: str, *boxes, allow: bool = True) -> list[int]:
        ids = []
        for box in boxes:
            nonlocal next_id
            next_id += 1
            occ, geom = _square(next_id, archive, *box)
            records.append(occ)
            geoms[next_id] = geom
            if allow:
                permitted.add(next_id)
            ids.append(next_id)
        return ids

    # T1：同一档案号两个不同地块/出现，真实距离都恰好 1 -> 两个出现都挂在 T1 下
    t1 = add("T1", (1, -0.5, 2, 0.5), (-0.5, 1, 0.5, 2))
    # 距离档 2：四个不同档案号，其中 T2C 另有一个很远的同号出现（松散包框）
    add("T2A", (2, 0, 3, 1))
    add("T2B", (0, 2, 1, 3))
    t2c_near = add("T2C", (2, -1, 3, 1))
    next_id += 1
    c_far_occ = Occurrence(next_id, "T2C", (0.2, -10, 10, 10))  # 索引包框很松
    c_far_geom = PolygonGeometry([(9, -1), (10, -1), (10, 1), (9, 1)])  # 实距 9
    records.append(c_far_occ)
    geoms[next_id] = c_far_geom
    permitted.add(next_id)
    add("T2D", (2, -1, 3, 0), (-1, 2, 0, 3))  # T2D 自身两个 d=2 并列出现
    # 距离档 3：三个档案号，k=3 的 cutoff 本来会落在档 2，它们不应进入
    add("T3A", (3, -1, 4, 1))
    add("T3B", (-1, 3, 1, 4))
    add("T3C", (0, -4, 1, -3))
    # 大量失效旧项：包框很近但本版无许可（含比 T1 更近的 0.1 档）
    add("DEAD1", (0.1, -0.2, 0.6, 0.2), allow=False)
    add("DEAD2", (-0.3, 0.05, -0.05, 0.5), allow=False)
    add("DEAD3", (0.05, -0.9, 0.2, -0.7), allow=False)
    for i in range(30):
        add(f"OLD{i:02d}", (5 + (i % 7), -20 + i, 6 + (i % 7), -19 + i), allow=False)

    provider = DictGeometryProvider(geoms)
    session = SurveyArchiveSession(
        records, ArchivePermissions(permitted), provider,
        index=InMemoryBoxIndex(records), k=3, batch_size=3,
    )

    report = session.query(P0, k=3)
    names = _archive_ids(report)
    assert names == ["T1", "T2A", "T2B", "T2C", "T2D"]  # cutoff=2 整档扩入
    assert report.cutoff_distance == 2.0
    assert report.tie_expanded is True

    t1_res = next(a for a in report.archives if a.archive_no == "T1")
    assert sorted(_winner_occ_ids(t1_res)) == sorted(t1)  # 同号最近并列全保
    t2c_res = next(a for a in report.archives if a.archive_no == "T2C")
    assert _winner_occ_ids(t2c_res) == t2c_near  # 只挂 d=2 那张，d=9 的远款不挂
    t2d_res = next(a for a in report.archives if a.archive_no == "T2D")
    assert len(t2d_res.occurrences) == 2

    # 暴力 oracle 完全一致
    chosen, cutoff = brute_force_archives(
        P0, records, permitted, lambda o: geoms[o.occ_id], k=3
    )
    assert [a.archive_no for a in chosen] == names
    assert cutoff == 2.0
    for got, exp in zip(report.archives, chosen):
        assert got.distance == exp.distance
        assert _winner_occ_ids(got) == _winner_occ_ids(exp)

    # 失效项几何一个都没打开；所有“已处理且无许可”的原号都属于失效集合。
    assert set(provider.load_calls) <= permitted
    assert set(report.skipped_unpermitted_occ_ids) <= {
        o.occ_id for o in records if o.occ_id not in permitted
    }
    # 包框很近的 DEAD1-3 在剪枝证明之前就会被扫到并按无许可跳过；
    # 远处的 30 个 OLD 失效项允许被剪枝（根本不处理、更不会开几何）。
    dead_near = {o.occ_id for o in records if o.archive_no in {"DEAD1", "DEAD2", "DEAD3"}}
    assert dead_near <= set(report.skipped_unpermitted_occ_ids)
    old_far = {o.occ_id for o in records if o.archive_no.startswith("OLD")}
    assert old_far.isdisjoint(report.checked_occ_ids)
    assert old_far.isdisjoint(provider.load_calls)


# ---------------------------------------------------------------------------
# 随机大对拍：大量失效旧项 + 同号多出现 + 交错距离档
# ---------------------------------------------------------------------------


def _random_world(seed: int, n_records: int = 220, n_archives: int = 26):
    rnd = random.Random(seed)
    records: list[Occurrence] = []
    geoms: dict[int, PolygonGeometry] = {}
    permitted: set[int] = set()
    occ_id = 0
    for a in range(n_archives):
        archive_no = f"ARC{a:03d}"
        for _ in range(rnd.randint(1, 6)):
            occ_id += 1
            cx = rnd.uniform(-35, 35)
            cy = rnd.uniform(-35, 35)
            half = rnd.uniform(0.3, 2.2)
            ring = [
                (cx - half, cy - half),
                (cx + half, cy - half),
                (cx + half, cy + half),
                (cx - half, cy + half),
            ]
            geom = PolygonGeometry(ring)
            bbox = ring_bbox(ring)
            if rnd.random() < 0.35:  # 索引包框比真实包络更松（版本/凹形差异）
                pad = rnd.uniform(1.0, 10.0)
                bbox = (bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad)
            records.append(Occurrence(occ_id, archive_no, bbox))
            geoms[occ_id] = geom
            if rnd.random() < 0.55:  # 约四成失效旧项
                permitted.add(occ_id)
    return records, geoms, permitted


@pytest.mark.parametrize("seed", [1, 2, 3, 42, 20261204])
@pytest.mark.parametrize("batch_size", [1, 2, 7, 64])
@pytest.mark.parametrize("k", [1, 2, 3, 5])
def test_fuzz_engine_matches_brute_force_oracle(seed, batch_size, k) -> None:
    records, geoms, permitted = _random_world(seed)
    rnd = random.Random(seed + 1000)
    point = (rnd.uniform(-25, 25), rnd.uniform(-25, 25))

    provider = DictGeometryProvider(geoms)
    session = SurveyArchiveSession(
        records, ArchivePermissions(permitted), provider,
        index=InMemoryBoxIndex(records), k=k, batch_size=batch_size,
    )
    report = session.query(point, k=k)
    oracle, oracle_cutoff = brute_force_archives(
        point, records, permitted, lambda occ: geoms[occ.occ_id], k=k
    )

    assert _archive_ids(report) == [a.archive_no for a in oracle]
    assert report.cutoff_distance == oracle_cutoff
    for got, exp in zip(report.archives, oracle):
        assert got.distance == exp.distance
        assert _winner_occ_ids(got) == _winner_occ_ids(exp)
        for go, eo in zip(got.occurrences, exp.occurrences):
            assert go.bbox_distance == eo.bbox_distance

    # 只可能打开获准几何；首轮缓存为空，checked 与 opened 一致
    assert set(provider.load_calls) <= permitted
    assert report.checked_occ_ids == report.opened_occ_ids
    assert set(report.checked_occ_ids) <= permitted
    assert set(report.skipped_unpermitted_occ_ids).isdisjoint(permitted)
    assert len(report.handled_occ_ids) == len(set(report.handled_occ_ids))

    # 停止证明自洽：剩余候选下界不小于 cutoff（严格剪枝成立时 >）
    if report.frontier_lb is not None and report.cutoff_distance is not None:
        assert report.frontier_lb + 1e-9 >= report.cutoff_distance
    assert report.window_probe_hit_counts  # 走了窗口验证
    assert report.to_dict()  # 可序列化结构


class _CountingIndex:
    """包装索引，记录 Rtree 调用形状，验证不全量枚举。"""

    def __init__(self, inner: InMemoryBoxIndex) -> None:
        self.inner = inner
        self.nearest_requests: list[int] = []
        self.intersection_windows: list[tuple[float, float, float, float]] = []

    def nearest_ids(self, point: Any, num_results: int) -> list[int]:
        self.nearest_requests.append(num_results)
        return self.inner.nearest_ids(point, num_results)

    def intersect_ids(self, bbox: Any) -> list[int]:
        self.intersection_windows.append(tuple(bbox))  # type: ignore[arg-type]
        return self.inner.intersect_ids(bbox)

    def __len__(self) -> int:
        return len(self.inner)


def test_query_uses_bounded_nearest_batches_not_full_enumeration() -> None:
    records, geoms, permitted = _random_world(seed=7, n_records=200, n_archives=30)
    counting = _CountingIndex(InMemoryBoxIndex(records))
    provider = DictGeometryProvider(geoms)
    session = SurveyArchiveSession(
        records, ArchivePermissions(permitted), provider,
        index=counting, k=3, batch_size=8,
    )
    report = session.query((3.0, -4.0), k=3)

    n = len(records)
    # 倍增批量 nearest 的请求量始终小于总条目数（没有 nearest(n=全量) 式枚举）
    assert counting.nearest_requests
    assert max(counting.nearest_requests) < n
    assert len(counting.nearest_requests) <= 8  # 早停，只需少量倍增批次
    # 至少一次窗口相交验证，窗口半径围绕 cutoff
    assert counting.intersection_windows
    assert report.proof_radius is not None
    px, py = (3.0, -4.0)
    w = counting.intersection_windows[-1]
    assert w == (
        pytest.approx(px - report.proof_radius),
        pytest.approx(py - report.proof_radius),
        pytest.approx(px + report.proof_radius),
        pytest.approx(py + report.proof_radius),
    )
    # 结果仍与 oracle 一致
    oracle, _ = brute_force_archives(
        (3.0, -4.0), records, permitted, lambda occ: geoms[occ.occ_id], k=3
    )
    assert _archive_ids(report) == [a.archive_no for a in oracle]


def test_live_permission_callback_takes_revocation_next_round() -> None:
    records = _mini_records()
    geoms = _mini_geometries()
    live = {1, 3, 4, 5, 6}
    from survey_archive import CallablePermissions

    permissions = CallablePermissions(lambda oid: oid in live)
    provider = DictGeometryProvider(geoms)
    session = SurveyArchiveSession(
        records, permissions, provider, index=InMemoryBoxIndex(records), k=1
    )
    r1 = session.query(P0)
    assert _archive_ids(r1) == ["C", "D"]
    live.discard(3)  # 归档表撤回 C 近款
    r2 = session.query(P0)
    assert _archive_ids(r2) == ["D"]
    assert 3 in r2.skipped_unpermitted_occ_ids


def test_empty_and_all_unpermitted() -> None:
    records = _mini_records()
    geoms = _mini_geometries()
    provider = DictGeometryProvider(geoms)
    session = SurveyArchiveSession(
        records, ArchivePermissions(set()), provider,
        index=InMemoryBoxIndex(records), k=3,
    )
    report = session.query(P0)
    assert report.archives == []
    assert report.cutoff_distance is None
    assert set(report.skipped_unpermitted_occ_ids) == {o.occ_id for o in records}
    assert provider.load_calls == []  # 全部无许可，几何一个都不打开


def test_report_json_serializable() -> None:
    session, _p, _perm, _r = _mini_session(k=3)
    report = session.query(P0)
    payload = report.to_dict()
    text = json.dumps(payload, ensure_ascii=False)
    assert "C" in text and "remaining_frontier" in text
    assert report.format_text().startswith("第 1 轮")


# ---------------------------------------------------------------------------
# Rtree 适配器的坐标/类型转换（用桩索引，不需要 libspatialindex_c）
# ---------------------------------------------------------------------------


class _StubRtreeIndex:
    def __init__(self) -> None:
        self.nearest_calls: list[tuple[Any, int]] = []
        self.intersection_calls: list[tuple[Any, ...]] = []

    def nearest(self, coordinates: Any, num_results: int):
        self.nearest_calls.append((coordinates, num_results))
        return [np_int(7), np_int(3)]

    def intersection(self, coordinates: Any):
        self.intersection_calls.append(tuple(coordinates))
        return [np_int(1), np_int(2)]

    def __len__(self) -> int:
        return 2


def np_int(value: int):
    """模拟 rtree 返回的 numpy/ctypes 整数对象（适配器需 int() 归一）。"""

    class _Int:
        def __init__(self, v: int) -> None:
            self._v = v

        def __int__(self) -> int:
            return self._v

    return _Int(value)


def test_rtree_adapter_translates_point_and_bbox() -> None:
    stub = _StubRtreeIndex()
    adapter = RtreeBoxIndex(stub)
    assert len(adapter) == 2
    assert adapter.nearest_ids((1.5, -2.25), 4) == [7, 3]
    assert stub.nearest_calls[0][0] == (1.5, -2.25, 1.5, -2.25)
    assert stub.nearest_calls[0][1] == 4
    assert adapter.intersect_ids((-1.0, -2.0, 3.0, 4.0)) == [1, 2]
    assert stub.intersection_calls[0] == (-1.0, -2.0, 3.0, 4.0)


# ---------------------------------------------------------------------------
# 真实 Rtree 集成（仅当 libspatialindex_c 可用时运行）
# ---------------------------------------------------------------------------


def _rtree_native_available() -> bool:
    try:
        from rtree import index as rtree_index

        idx = rtree_index.Index()
        idx.insert(0, (0.0, 0.0, 1.0, 1.0))
        assert list(idx.nearest((0.0, 0.0, 0.0, 0.0), 1)) == [0]
        return True
    except Exception:  # noqa: BLE001 - 无原生库时环境预期不可用
        return False


RTREE_OK = _rtree_native_available()
requires_rtree = pytest.mark.skipif(
    not RTREE_OK, reason="libspatialindex_c 不可用，跳过真实 Rtree 集成测试"
)


@requires_rtree
def test_real_rtree_mini_scenario_rounds() -> None:
    records = _mini_records()
    geoms = _mini_geometries()
    provider = DictGeometryProvider(geoms)
    permissions = ArchivePermissions({1, 3, 4, 5, 6})
    index = RtreeBoxIndex.from_occurrences(records)
    session = SurveyArchiveSession(
        records, permissions, provider, index=index, k=1, batch_size=2
    )
    r1 = session.query(P0, k=1)
    assert _archive_ids(r1) == ["C", "D"]
    assert _winner_occ_ids(next(a for a in r1.archives if a.archive_no == "C")) == [3]

    permissions.revoke(3)
    r2 = session.query(P0, k=1)
    assert _archive_ids(r2) == ["D"]
    assert next(a for a in r2.all_archives if a.archive_no == "C").distance == 5.0

    r3 = session.query((10.0, 0.0), k=3)
    assert r3.opened_occ_ids == []
    assert _archive_ids(r3) == ["C", "A", "D"]


@requires_rtree
def test_real_rtree_fuzz_matches_oracle() -> None:
    records, geoms, permitted = _random_world(seed=99, n_records=120, n_archives=20)
    provider = DictGeometryProvider(geoms)
    index = RtreeBoxIndex.from_occurrences(records)
    session = SurveyArchiveSession(
        records, ArchivePermissions(permitted), provider,
        index=index, k=3, batch_size=5,
    )
    point = (7.0, -9.0)
    report = session.query(point, k=3)
    oracle, _ = brute_force_archives(
        point, records, permitted, lambda occ: geoms[occ.occ_id], k=3
    )
    assert _archive_ids(report) == [a.archive_no for a in oracle]
    for got, exp in zip(report.archives, oracle):
        assert got.distance == exp.distance
        assert _winner_occ_ids(got) == _winner_occ_ids(exp)
