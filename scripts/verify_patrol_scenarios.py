#!/usr/bin/env python3
"""End-to-end verification of the patrol-boundary handoff task.

Runs the four checks called out in the task brief and writes the handoff
artifacts (JSON report, GeoJSON lines/pieces/rings, reconciliation CSV)
under ``handoff_out/``:

  A. ordinary hex center, first ring patrolled, center left unpatrolled
     -> outer ring + center hole ring, every hole line has its own source;
  B. pentagon center -> five-sided hole (no six-edge assumption);
  C. a face-crossing edge with an intermediate bend that straddles the
     antimeridian -> split drawing pieces share one original edge id and
     the true length is counted once;
  D. one-cell handoff -> only incident lines/rings change, result equals a
     full rebuild, untouched rings keep their identity and sequence.

Usage:
    .venv/bin/python scripts/verify_patrol_scenarios.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / 'src'))

import h3  # noqa: E402
from h3 import patrol_handoff as ph  # noqa: E402

OUT_DIR = REPO_ROOT / 'handoff_out'

HEX_CENTER = '89283082e73ffff'
PENT_CENTER = '89080000003ffff'
SPECIAL_EDGE = '1415bbffffffffff'
SPECIAL_ORIGIN = '815bbffffffffff'

failures: list[str] = []
checks_run = 0


def check(condition: bool, message: str) -> None:
    global checks_run
    checks_run += 1
    mark = 'PASS' if condition else 'FAIL'
    print(f'  [{mark}] {message}')
    if not condition:
        failures.append(message)


def section(title: str) -> None:
    print()
    print('=' * 72)
    print(title)
    print('=' * 72)


def line_ids(report: ph.HandoffReport) -> set[str]:
    return {line.line_id for line in report.lines}


def find_face_crossing_seam_edge() -> str | None:
    for resolution in range(0, 3):
        cells = (
            list(h3.get_res0_cells())
            if resolution == 0
            else [
                child
                for base in h3.get_res0_cells()
                for child in h3.cell_to_children(base, resolution)
            ]
        )
        for cell in cells:
            for edge in h3.origin_to_directed_edges(cell):
                boundary = h3.directed_edge_to_boundary(edge)
                if len(boundary) >= 3 and ph.antimeridian_crosses(boundary):
                    return edge
    return None


def scenario_hex_ring() -> ph.HandoffReport:
    section('A. 普通六边形中心的第一圈邻居（中心刻意未巡）')
    ring = h3.grid_ring(HEX_CENTER, 1)
    print(f'  center={HEX_CENTER} (pentagon={h3.is_pentagon(HEX_CENTER)})')
    print(f'  first ring: {len(ring)} neighbors')

    records = [
        {'record_id': f'patrol-{i}', 'cell': cell}
        for i, cell in enumerate(ring)
    ]
    # Deliberately resubmit one cell twice: dedup must keep one contribution.
    records.append({'record_id': 'resubmit-patrol-0', 'cell': ring[0]})

    handoff = ph.PatrolHandoff(records)
    report = handoff.build_report()
    report.write_artifacts(OUT_DIR / 'A_hex_ring')

    check(
        report.summary['unique_patrol_cells'] == 6,
        '去重后巡测格 = 6（补交两次只算一次）',
    )
    check(
        report.summary['duplicate_records'] == 1,
        '重复补交记录被标记为 duplicate_submission',
    )
    actual_line_count = report.summary['boundary_lines']
    check(
        actual_line_count == 24,
        f'边界线总数 = 24（实际 {actual_line_count}）',
    )
    check(report.summary['rings'] == 2, '环数量 = 2（外面一圈 + 中心孔一圈）')

    outer = next(r for r in report.rings if r.kind == ph.RING_OUTER)
    hole = next(r for r in report.rings if r.kind == ph.RING_HOLE)
    check(
        len(outer.edge_ids) == 18 and outer.direction == 'ccw',
        '外环 18 条边、方向 ccw',
    )
    check(
        len(hole.edge_ids) == 6 and hole.direction == 'cw',
        '中心孔环 6 条边、方向 cw（与外环反向）',
    )
    check(
        set(hole.other_cells) == {HEX_CENTER},
        '孔环每条线的另一边原格都是未巡中心格',
    )
    check(
        set(hole.source_cells) == set(ring),
        '孔环 6 条线的巡视来源恰好是 6 个不同邻居',
    )

    hole_lines = [line for line in report.lines if line.ring_id == hole.ring_id]
    sources = {line.patrol_cell for line in hole_lines}
    check(len(sources) == 6, '中心那几条线各自找到独立巡视来源（不因同朝一个空格合并）')
    for line in hole_lines:
        expected = h3.cells_to_directed_edge(line.patrol_cell, HEX_CENTER)
        check(line.line_id == expected, f'孔线 {line.line_id} 可由 H3 邻边反查复现')
        check(line.length_m > 0 and line.length_m == h3.edge_length(line.line_id, 'm'),
              f'线长取自 H3 真线长 {line.length_m:.3f} m')

    dup_line = next(
        line for line in report.lines
        if line.patrol_cell == ring[0] and line.other_cell == HEX_CENTER
    )
    check(
        dup_line.source_record_ids == ['patrol-0', 'resubmit-patrol-0'],
        '重复格的线仍保留两条提交来源，但只产生一条线',
    )
    print(f'  artifacts -> {OUT_DIR / "A_hex_ring"}')
    return report


def scenario_pentagon() -> ph.HandoffReport:
    section('B. 中心换成五边形（不能假定每个边界都是六条真邻边）')
    pent = PENT_CENTER
    neighbors = h3.grid_ring(pent, 1)
    print(f'  pentagon center={pent} at {h3.cell_to_latlng(pent)}')
    print(f'  first ring: {len(neighbors)} neighbors; pentagon own edges = '
          f'{len(h3.origin_to_directed_edges(pent))}')

    pent_records = [
        {'record_id': f'pent-ring-{i}', 'cell': cell}
        for i, cell in enumerate(neighbors)
    ]
    report = ph.build_handoff(pent_records)
    report.write_artifacts(OUT_DIR / 'B_pentagon')

    sizes = sorted(len(ring.edge_ids) for ring in report.rings)
    check(
        sizes == [5, 15],
        f'环边长集合 = [5, 15]（实际 {sizes}），'
        '孔是五边形的 5 条真邻边',
    )
    hole = next(r for r in report.rings if r.kind == ph.RING_HOLE)
    outer = next(r for r in report.rings if r.kind == ph.RING_OUTER)
    check(
        hole.direction == 'cw' and outer.direction == 'ccw',
        '五边孔 cw、外环 ccw，方向可查',
    )
    check(set(hole.other_cells) == {pent}, '五边孔所有线的另一边都是五边形中心原格')
    check(len(set(hole.source_cells)) == 5, '五边孔 5 条线各有独立巡视来源')
    print(f'  artifacts -> {OUT_DIR / "B_pentagon"}')
    return report


def scenario_face_edge() -> None:
    section('C. 跨面产生中间折点且跨 180 经线的原边')
    candidate = find_face_crossing_seam_edge()
    print(f'  runtime-discovered candidate: {candidate}')
    edge = SPECIAL_EDGE if h3.is_valid_directed_edge(SPECIAL_EDGE) else candidate
    origin, destination = h3.directed_edge_to_cells(edge)
    boundary = h3.directed_edge_to_boundary(edge)
    print(f'  edge={edge}  origin={origin}  destination={destination}')
    print(f'  boundary vertices ({len(boundary)}):')
    for point in boundary:
        print(f'    lat={point[0]:.6f} lng={point[1]:.6f}')

    report = ph.build_handoff([{'record_id': 'pacific-patrol', 'cell': origin}])
    report.write_artifacts(OUT_DIR / 'C_face_edge')

    matches = [line for line in report.lines if line.line_id == edge]
    check(len(matches) == 1, '地图两侧切开后仍记为同一条原边（line_id 唯一）')
    line = matches[0]
    check(len(line.geometry) == len(boundary) and len(boundary) >= 3,
          'H3 跨面中间折点作为真实顶点保留')
    check(line.length_m == h3.edge_length(edge, unit='m'),
          f'真线长 {line.length_m:.3f} m 由 H3 按原边计算一次，切分点不另算')
    gc_length = ph.great_circle_length_m(line.geometry)
    length_rel_gap = abs(line.length_m - gc_length) / line.length_m
    check(
        length_rel_gap < 1e-5,
        '线长等于原边界各段大圆距离之和（折点段已包含，无切分追加段）',
    )
    check(
        len(line.map_pieces) == 2 and len(line.seam_cuts) == 1,
        f'按地图经线切成 {len(line.map_pieces)} 个绘制片，切分点 {line.seam_cuts}',
    )
    east, west = line.map_pieces
    check(abs(east[-1][0] - 180.0) < 1e-9 and abs(west[0][0] + 180.0) < 1e-9,
          '两片分别终止/起于 +180 / -180 经线')
    check(
        all(-180.0 <= lng <= 180.0 for piece in line.map_pieces for lng, _ in piece),
        '所有绘制片经度都在地图范围内',
    )
    check(
        report.summary['antimeridian_split_lines'] >= 1,
        '报告汇总记录切分线数量（按原边计数）',
    )
    print(f'  artifacts -> {OUT_DIR / "C_face_edge"}')


def scenario_incremental() -> None:
    section('D. 只改一个格的交接：只更新它影响的线')
    ring = h3.grid_ring(HEX_CENTER, 1)
    records = [
        {'record_id': f'patrol-{i}', 'cell': cell}
        for i, cell in enumerate(ring)
    ]
    store = ph.PatrolHandoff(records)
    original = store.build_report()
    hole = next(r for r in original.rings if r.kind == ph.RING_HOLE)
    outer = next(r for r in original.rings if r.kind == ph.RING_OUTER)

    change = store.apply_cell_change(HEX_CENTER, True)
    filled = store.build_report()
    fresh_filled = ph.build_handoff(
        records + [{'record_id': 'center-handoff', 'cell': HEX_CENTER}]
    )
    check(
        set(change.removed_line_ids) == set(hole.edge_ids),
        '补巡中心：仅 6 条中心孔线被移除',
    )
    check(
        change.added_line_ids == [],
        '补巡中心：没有新增边界线（中心边全部成为内部边）',
    )
    check(change.rings_removed == [hole.ring_id], '中心孔环注销')
    check(change.rings_unchanged == [outer.ring_id], '外环 ring_id 与序列保持不变')
    check(store.rings[outer.ring_id].edge_ids == outer.edge_ids, '外环边序列逐边未动')
    check(
        line_ids(filled) == line_ids(fresh_filled),
        '增量结果与整批重算的线集合一致',
    )
    check(
        sorted(ph.canonical_rotation(r.edge_ids) for r in filled.rings)
        == sorted(ph.canonical_rotation(r.edge_ids) for r in fresh_filled.rings),
        '增量结果与整批重算的环拓扑一致',
    )

    restore = store.apply_cell_change(HEX_CENTER, False)
    restored = store.build_report()
    check(
        set(restore.added_line_ids) == set(hole.edge_ids),
        '撤销中心：6 条孔线按原 H3 边恢复',
    )
    restored_hole = store.rings.get(hole.ring_id)
    check(
        restored_hole is not None and restored_hole.edge_ids == hole.edge_ids,
        '孔环以相同内容 ring_id 和顺序恢复',
    )
    check(
        line_ids(restored) == line_ids(original),
        '恢复后与最初交接完全一致',
    )

    # Removing one ring cell opens the hole into the outside: two old rings
    # merge into one crescent ring; only that cell's incident lines move.
    store2 = ph.PatrolHandoff(records)
    changed_cell = ring[0]
    own_lines = {
        edge_id
        for edge_id, line in store2.lines.items()
        if line.patrol_cell == changed_cell
    }
    merge_change = store2.apply_cell_change(changed_cell, False)
    merged = store2.build_report()
    fresh_merged = ph.build_handoff(
        [r for r in records if r['cell'] != changed_cell]
    )
    check(
        set(merge_change.removed_line_ids) == own_lines,
        f'移除邻格 {changed_cell}：只删除它来源的 {len(own_lines)} 条线',
    )
    check(
        len(merge_change.added_line_ids) == 2,
        '该格的两个巡过邻居各新增一条面对空格的线',
    )
    check(len(merged.rings) == 1 and len(merged.rings[0].edge_ids) == 22,
          '孔与外环经缺口合并为一个 22 边环')
    check(
        line_ids(merged) == line_ids(fresh_merged),
        '合并后的增量结果等于整批重算',
    )
    merged.write_artifacts(OUT_DIR / 'D_incremental_merged')
    (OUT_DIR / 'D_incremental_change.json').write_text(
        json.dumps(merge_change.to_dict(), ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    print(f'  artifacts -> {OUT_DIR / "D_incremental_merged"}')


def scenario_reconciliation() -> None:
    section('E. 每条原记录的 H3 邻边反查与领不到关系的理由')
    ring = h3.grid_ring(HEX_CENTER, 1)
    records = [
        {'record_id': 'center-interior', 'cell': HEX_CENTER},
        *[{'record_id': f'ring-{i}', 'cell': cell} for i, cell in enumerate(ring)],
        {'record_id': 'bad-index', 'cell': 'oops-not-h3'},
        {'record_id': 'other-res', 'cell': h3.latlng_to_cell(37.77, -122.39, 5)},
    ]
    report = ph.build_handoff(records, resolution=9)
    report.write_artifacts(OUT_DIR / 'E_reconciliation')
    by_id = {r.record_id: r for r in report.records}
    check(by_id['center-interior'].status == ph.STATUS_INTERIOR_NO_BOUNDARY,
          '全被巡邻格包围的原件 -> interior_cell_no_boundary 理由')
    check(by_id['bad-index'].status == ph.STATUS_INVALID_CELL,
          '非法索引原件 -> invalid_h3_cell 理由')
    check(by_id['other-res'].status == ph.STATUS_RESOLUTION_MISMATCH,
          '异级原件 -> resolution_mismatch 理由')
    check(all(len(r.neighbor_edges) == 6 for r in report.records if r.canonical_cell),
          '每个合法同级原件都附带 6 条 H3 邻边反查表')
    print(f'  artifacts -> {OUT_DIR / "E_reconciliation"}')


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    scenario_hex_ring()
    scenario_pentagon()
    scenario_face_edge()
    scenario_incremental()
    scenario_reconciliation()

    section('汇总')
    print(f'  checks run: {checks_run}')
    print(f'  failures:   {len(failures)}')
    if failures:
        for message in failures:
            print(f'  - FAIL: {message}')
        print('\nVERIFICATION FAILED')
        return 1
    print('  ALL SCENARIO CHECKS PASSED')
    print(f'  artifacts written under {OUT_DIR}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
