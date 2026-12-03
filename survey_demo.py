#!/usr/bin/env python3
"""外业档案号最近三查服务的可运行小样与大规模交错用例演示。

运行（无需 libspatialindex_c 也可跑算法演示；若本机装有 Rtree 原生库，
会自动改用真实 rtree.index.Index）：

    .venv/bin/python survey_demo.py
"""

from __future__ import annotations

import random

from survey_archive import (
    ArchivePermissions,
    DictGeometryProvider,
    InMemoryBoxIndex,
    Occurrence,
    PolygonGeometry,
    RtreeBoxIndex,
    SurveyArchiveSession,
    brute_force_archives,
    ring_bbox,
)


def build_mini_world():
    """任务最小例：A 框盖点实距 4；B 框距 1 无许可；C 近款 1.5；
    C 远款框距 0.5 实距 5；D 实距 1.5；E 很远用于验证剪枝。"""
    geoms = {
        1: PolygonGeometry(
            [(-5, -5), (5, -5), (5, 5), (-5, 5)],
            holes=[[(-4, -4), (4, -4), (4, 4), (-4, 4)]],
        ),
        2: PolygonGeometry([(1, -1), (2, -1), (2, 1), (1, 1)]),
        3: PolygonGeometry([(1.5, -1), (2.5, -1), (2.5, 1), (1.5, 1)]),
        4: PolygonGeometry(
            [(0.5, -6), (7, -6), (7, 6), (0.5, 6),
             (0.5, 5), (5, 5), (5, -5), (0.5, -5)]
        ),
        5: PolygonGeometry([(-1, 1.5), (1, 1.5), (1, 2.5), (-1, 2.5)]),
        6: PolygonGeometry([(100, 100), (101, 100), (101, 101), (100, 101)]),
    }
    records = [
        Occurrence(1, "A", (-5, -5, 5, 5)),
        Occurrence(2, "B", (1, -1, 2, 1)),
        Occurrence(3, "C", (1.5, -1, 2.5, 1)),
        Occurrence(4, "C", (0.5, -6, 7, 6)),
        Occurrence(5, "D", (-1, 1.5, 1, 2.5)),
        Occurrence(6, "E", (100, 100, 101, 101)),
    ]
    return records, geoms, {1, 3, 4, 5, 6}


def make_index(records):
    try:
        return RtreeBoxIndex.from_occurrences(records), "真实 Rtree(libspatialindex)"
    except Exception as exc:  # 环境无原生库时回退到契约一致的内存索引
        print(f"[info] 真实 Rtree 不可用（{exc}），使用 InMemoryBoxIndex 演示\n")
        return InMemoryBoxIndex(records), "InMemoryBoxIndex(参考实现)"


def demo_mini() -> None:
    records, geoms, permitted = build_mini_world()
    index, kind = make_index(records)
    print(f"=== 最小样例（索引：{kind}）===")

    # 线索一：k=1 的并列语义 —— 首轮 C/D 并列第一，C 只挂近款；撤 C 近款后 D 单列。
    provider1 = DictGeometryProvider(geoms)
    perms1 = ArchivePermissions(set(permitted))
    s1 = SurveyArchiveSession(
        records, perms1, provider1, index=index, k=1, batch_size=2,
    )
    r1 = s1.query((0.0, 0.0), k=1)
    print("--- 线索一 第一轮：P0=(0,0) 查最近 1 名 ---")
    print(r1.format_text())
    perms1.revoke(3)
    r2 = s1.query((0.0, 0.0), k=1)
    print("\n--- 线索一 第二轮：同测点撤回 C 近款(原号3)，查 1 名 ---")
    print(r2.format_text())

    # 线索二：产品口径 k=3 的完整三轮（撤回 + 移动测点复用缓存重算）。
    provider = DictGeometryProvider(geoms)
    permissions = ArchivePermissions(set(permitted))
    session = SurveyArchiveSession(
        records, permissions, provider, index=index, k=3, batch_size=2,
    )
    print("\n--- 线索二 第一轮：P0 查最近 3 个档案号 ---")
    print(session.query((0.0, 0.0), k=3).format_text())
    permissions.revoke(3)
    print("\n--- 线索二 第二轮：同测点撤回 C 近款，查最近 3 个档案号 ---")
    print(session.query((0.0, 0.0), k=3).format_text())
    r3 = session.query((10.0, 0.0), k=3)
    print("\n--- 线索二 第三轮：测点移到 (10,0)，几何实物复用、距离重算 ---")
    print(r3.format_text())
    print(f"几何库累计真实打开调用: {provider.load_calls}（首轮后不再增加）\n")


def demo_stress() -> None:
    print("=== 大规模交错用例：大量失效旧项 + 同号多出现 + cutoff 同距档 ===")
    rnd = random.Random(20261204)
    records: list[Occurrence] = []
    geoms = {}
    permitted: set[int] = set()
    occ_id = 0
    for archive in range(40):
        archive_no = f"P{archive:03d}"
        for _ in range(rnd.randint(1, 6)):
            occ_id += 1
            cx, cy = rnd.uniform(-40, 40), rnd.uniform(-40, 40)
            half = rnd.uniform(0.3, 2.5)
            ring = [(cx - half, cy - half), (cx + half, cy - half),
                    (cx + half, cy + half), (cx - half, cy + half)]
            geom = PolygonGeometry(ring)
            bbox = ring_bbox(ring)
            if rnd.random() < 0.35:
                pad = rnd.uniform(1.0, 12.0)
                bbox = (bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad)
            records.append(Occurrence(occ_id, archive_no, bbox))
            geoms[occ_id] = geom
            if rnd.random() < 0.55:
                permitted.add(occ_id)
    # 额外注入 120 条包框很近但许可已失效的旧版本
    for i in range(120):
        occ_id += 1
        x = rnd.uniform(-3, 3)
        y = rnd.uniform(-3, 3)
        geom = PolygonGeometry([(x, y), (x + 0.5, y), (x + 0.5, y + 0.5), (x, y + 0.5)])
        records.append(Occurrence(occ_id, f"OLD{i:03d}", geom.bounds))
        geoms[occ_id] = geom  # 故意放进库，但许可表不含 -> 绝不打开
    point = (rnd.uniform(-15, 15), rnd.uniform(-15, 15))

    provider = DictGeometryProvider(geoms)
    index, kind = make_index(records)
    session = SurveyArchiveSession(
        records, ArchivePermissions(permitted), provider,
        index=index, k=3, batch_size=16,
    )
    report = session.query(point, k=3)
    oracle, cutoff = brute_force_archives(
        point, records, permitted, lambda occ: geoms[occ.occ_id], k=3
    )
    ok = (
        [a.archive_no for a in report.archives]
        == [a.archive_no for a in oracle]
        and all(
            g.distance == e.distance
            and [o.occ_id for o in g.occurrences] == [o.occ_id for o in e.occurrences]
            for g, e in zip(report.archives, oracle)
        )
    )
    print(f"索引: {kind}；记录数={len(records)}；获准原号={len(permitted)}；"
          f"测点={tuple(round(v, 3) for v in point)}")
    print(f"引擎与暴力 oracle 完全一致: {ok}；cutoff={cutoff:.6f}；"
          f"并列扩入={report.tie_expanded}")
    print(f"本轮实际核过原号 {len(report.checked_occ_ids)} 条，"
          f"真实打开几何 {len(report.opened_occ_ids)} 个，"
          f"无许可跳过 {len(report.skipped_unpermitted_occ_ids)} 条，"
          f"结束时剩余未处理 {report.remaining_count} 条")
    print("结果:")
    for arc in report.archives:
        occs = ", ".join(f"原号{o.occ_id}@{o.distance:g}" for o in arc.occurrences)
        print(f"  #{arc.rank} {arc.archive_no} d={arc.distance:g}  [{occs}]")
    print("剩余候选距离依据:",
          "; ".join(f"原号{c['occ_id']}({c['archive_no']})框距={c['bbox_distance']:.3f}"
                    for c in report.remaining_frontier[:5]) or "无")
    if not ok:
        raise SystemExit("压力用例与 oracle 不一致！")


if __name__ == "__main__":
    demo_mini()
    demo_stress()
    print("\n全部演示通过。")
