"""Acceptance tests for the patrol-boundary handoff pipeline.

These tests mirror the verification scenarios in the task brief:

1. first ring of a normal hex center, center deliberately unpatrolled ->
   outer ring plus center-hole ring, each hole line with its own source;
2. pentagon center -> a five-sided hole (no assumption of six edges);
3. a face-crossing H3 edge with an intermediate distortion vertex that also
   straddles the antimeridian -> split drawing pieces share one original
   edge identity and the true length is counted once;
4. H3 neighbor-edge reverse lookup for every original record, with ring
   direction, holes and stable reasons for records without a patrol link;
5. a one-cell handoff updates exactly the affected lines/rings and matches
   a full rebuild, while unrelated rings stay byte-for-byte stable.
"""

from __future__ import annotations

import math
from pathlib import Path

import h3
import pytest

from h3 import patrol_handoff as ph

HEX_CENTER = '89283082e73ffff'  # normal res-9 hex near San Francisco
PENT_CENTER = '89080000003ffff'  # res-9 pentagon near (64.7N, 10.5E)
SPECIAL_EDGE = '1415bbffffffffff'  # res-1 Pacific edge: 3 pts + seam cross
SPECIAL_ORIGIN = '815bbffffffffff'


def ring_records(center: str, prefix: str = 'patrol') -> list[dict]:
    return [
        {'record_id': f'{prefix}-{index}', 'cell': cell}
        for index, cell in enumerate(h3.grid_ring(center, 1))
    ]


def ring_by_kind(report: ph.HandoffReport, kind: str) -> ph.Ring:
    rings = [ring for ring in report.rings if ring.kind == kind]
    assert len(rings) == 1
    return rings[0]


def canonical_ring_set(rings: list[ph.Ring]) -> list[tuple[str, ...]]:
    return sorted(ph.canonical_rotation(ring.edge_ids) for ring in rings)


def edge_endpoints_match(point_a, point_b, tol_deg: float = 1e-9) -> bool:
    return math.isclose(point_a[0], point_b[0], abs_tol=tol_deg) and math.isclose(
        point_a[1], point_b[1], abs_tol=tol_deg
    )


def assert_ring_geometry_continuous(ring: ph.Ring) -> None:
    """Coordinate-free assembly is tested via H3 ids; this oracle only checks
    that consecutive ordered edges really share their H3 corner."""
    boundaries = [h3.directed_edge_to_boundary(edge) for edge in ring.edge_ids]
    for index in range(len(boundaries)):
        current_end = boundaries[index][-1]
        next_start = boundaries[(index + 1) % len(boundaries)][0]
        assert edge_endpoints_match(current_end, next_start)


# ---------------------------------------------------------------- scenario 1
def test_hex_first_ring_yields_outer_ring_and_center_hole() -> None:
    ring = h3.grid_ring(HEX_CENTER, 1)
    assert len(ring) == 6
    assert not h3.is_pentagon(HEX_CENTER)
    assert HEX_CENTER not in ring

    report = ph.build_handoff(ring_records(HEX_CENTER))

    assert report.summary['unique_patrol_cells'] == 6
    assert report.summary['boundary_lines'] == 24
    assert report.summary['rings'] == 2
    assert report.summary['outer_rings'] == 1
    assert report.summary['hole_rings'] == 1

    outer = ring_by_kind(report, ph.RING_OUTER)
    hole = ring_by_kind(report, ph.RING_HOLE)

    assert outer.direction == ph.DIRECTION_CCW
    assert hole.direction == ph.DIRECTION_CW
    assert len(outer.edge_ids) == 18
    assert len(hole.edge_ids) == 6
    assert outer.signed_area_rads2 > 0
    assert hole.signed_area_rads2 < 0
    assert_ring_geometry_continuous(outer)
    assert_ring_geometry_continuous(hole)

    # The center stays unpatrolled: every hole line faces the same center
    # cell, but each of the six lines has its own patrol source.
    assert set(hole.other_cells) == {HEX_CENTER}
    assert set(hole.source_cells) == set(ring)
    hole_lines = [line for line in report.lines if line.ring_id == hole.ring_id]
    assert len(hole_lines) == 6
    assert {line.patrol_cell for line in hole_lines} == set(ring)
    assert len({line.line_id for line in hole_lines}) == 6
    for line in hole_lines:
        assert line.other_cell == HEX_CENTER
        assert line.patrol_cell in ring
        assert line.source_record_ids == [f'patrol-{ring.index(line.patrol_cell)}']
        # H3 neighbor-edge reverse lookup must reproduce the exact line id.
        assert h3.cells_to_directed_edge(line.patrol_cell, HEX_CENTER) == line.line_id
        expected_length = h3.edge_length(line.line_id, unit='m')
        assert line.length_m == pytest.approx(expected_length, rel=1e-12)
        assert len(line.geometry) >= 2
        assert line.direction_flow.startswith('patrolled_cell -> neighbor_cell')

    # Every delivered line is a real H3 directed edge with a positive length.
    assert len(report.lines) == 24
    for line in report.lines:
        assert h3.is_valid_directed_edge(line.line_id)
        assert line.length_m > 0
        assert line.ring_id is not None
        assert line.ring_position is not None


def test_duplicate_submission_contributes_once_but_keeps_provenance() -> None:
    ring = h3.grid_ring(HEX_CENTER, 1)
    records = ring_records(HEX_CENTER)
    duplicate_cell = ring[0]
    records.append(
        {'record_id': 'late-resubmission-of-patrol-0', 'cell': duplicate_cell}
    )

    report = ph.build_handoff(records)

    assert report.summary['submission_records'] == 7
    assert report.summary['unique_patrol_cells'] == 6
    assert report.summary['duplicate_records'] == 1
    assert report.summary['boundary_lines'] == 24

    duplicate_check = next(
        record
        for record in report.records
        if record.record_id == 'late-resubmission-of-patrol-0'
    )
    assert duplicate_check.status == ph.STATUS_DUPLICATE
    assert duplicate_check.reason_code == ph.STATUS_DUPLICATE
    assert duplicate_check.canonical_record_id == 'patrol-0'
    assert duplicate_check.canonical_cell == duplicate_cell
    # The duplicate still gets the H3 neighbor-edge reverse table.
    assert len(duplicate_check.neighbor_edges) == 6

    sourced_line = next(
        line
        for line in report.lines
        if line.patrol_cell == duplicate_cell and line.other_cell == HEX_CENTER
    )
    assert sourced_line.source_record_ids == [
        'patrol-0',
        'late-resubmission-of-patrol-0',
    ]
    sourced_for_dup = [
        line for line in report.lines if line.patrol_cell == duplicate_cell
    ]
    assert len(sourced_for_dup) == 4


# ---------------------------------------------------------------- scenario 2
def test_pentagon_center_has_five_sided_hole() -> None:
    pent = PENT_CENTER
    assert h3.is_pentagon(pent)
    neighbors = h3.grid_ring(pent, 1)
    assert len(neighbors) == 5
    assert all(h3.are_neighbor_cells(pent, cell) for cell in neighbors)
    # The pentagon itself has only five topological edges.
    assert len(h3.origin_to_directed_edges(pent)) == 5

    report = ph.build_handoff(ring_records(pent))

    assert report.summary['unique_patrol_cells'] == 5
    assert report.summary['boundary_lines'] == 20
    ring_sizes = sorted(len(ring.edge_ids) for ring in report.rings)
    assert ring_sizes == [5, 15]  # not [6, 18]

    hole = ring_by_kind(report, ph.RING_HOLE)
    outer = ring_by_kind(report, ph.RING_OUTER)
    assert hole.direction == ph.DIRECTION_CW
    assert outer.direction == ph.DIRECTION_CCW
    assert len(hole.edge_ids) == 5
    assert len(outer.edge_ids) == 15

    assert set(hole.other_cells) == {pent}
    assert set(hole.source_cells) == set(neighbors)
    hole_lines = [line for line in report.lines if line.ring_id == hole.ring_id]
    assert len(hole_lines) == 5
    assert len({line.patrol_cell for line in hole_lines}) == 5
    for line in hole_lines:
        assert h3.cells_to_directed_edge(line.patrol_cell, pent) == line.line_id

    assert_ring_geometry_continuous(hole)
    assert_ring_geometry_continuous(outer)


# ---------------------------------------------------------------- scenario 3
def find_face_crossing_seam_edge() -> str:
    """Find an original edge that both has an H3 distortion vertex (crosses an
    icosahedron face edge) and straddles the antimeridian."""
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
    pytest.skip('no face-crossing antimeridian edge found in scanned resolutions')


def test_face_crossing_edge_split_at_meridian_keeps_one_original_edge() -> None:
    candidate = find_face_crossing_seam_edge()
    assert candidate == SPECIAL_EDGE or candidate is not None

    origin, destination = h3.directed_edge_to_cells(SPECIAL_EDGE)
    assert origin == SPECIAL_ORIGIN
    boundary = h3.directed_edge_to_boundary(SPECIAL_EDGE)
    assert len(boundary) == 3  # two topological endpoints + distortion bend
    assert ph.antimeridian_crosses(boundary)

    report = ph.build_handoff([{'record_id': 'pacific-patrol', 'cell': origin}])

    matches = [line for line in report.lines if line.line_id == SPECIAL_EDGE]
    assert len(matches) == 1  # splitting never duplicates the original edge
    line = matches[0]

    # The intermediate face-crossing bend is preserved as a real vertex.
    assert line.geometry[1][0] == pytest.approx(boundary[1][0])
    assert line.geometry[1][1] == pytest.approx(boundary[1][1])
    assert line.geometry[0][0] == pytest.approx(boundary[0][0])
    assert line.geometry[0][1] == pytest.approx(boundary[0][1])
    assert line.geometry[-1][0] == pytest.approx(boundary[-1][0])
    assert line.geometry[-1][1] == pytest.approx(boundary[-1][1])

    # True length is H3's spherical edge length, counted exactly once and
    # matching the sum over the original boundary sub-segments.
    expected_special_length = h3.edge_length(SPECIAL_EDGE, unit='m')
    assert line.length_m == pytest.approx(expected_special_length, rel=1e-12)
    gc_length = ph.great_circle_length_m(line.geometry)
    assert line.length_m == pytest.approx(gc_length, rel=1e-5)
    assert report.summary['total_true_length_m'] == pytest.approx(
        sum(item.length_m for item in report.lines), rel=1e-12
    )
    assert report.summary['antimeridian_split_lines'] >= 1

    # Drawing split: two map pieces on opposite sides of the meridian, both
    # carried by the same line identity.
    assert len(line.map_pieces) == 2
    piece_east, piece_west = line.map_pieces
    assert piece_east[-1][0] == pytest.approx(180.0, abs=1e-9)
    assert piece_west[0][0] == pytest.approx(-180.0, abs=1e-9)
    for position in (*piece_east, *piece_west):
        assert -180.0 <= position[0] <= 180.0
    assert len(line.seam_cuts) == 1
    cut_lat, cut_lng = line.seam_cuts[0]
    assert cut_lng == 180.0
    assert cut_lat == pytest.approx(9.71116368, abs=1e-6)
    # The distortion bend survives inside the west map piece.
    bend_lng = boundary[1][1]  # -178.238...
    assert any(
        abs(position[0] - bend_lng) < 1e-9 and abs(position[1] - boundary[1][0]) < 1e-9
        for piece in line.map_pieces
        for position in piece
    )

    # The edge participates in the single-cell ring assembled by H3 topology.
    assert any(SPECIAL_EDGE in ring.edge_ids for ring in report.rings)


def test_split_helper_is_identity_for_normal_edges() -> None:
    neighbor = h3.grid_ring(HEX_CENTER, 1)[0]
    edge = h3.cells_to_directed_edge(neighbor, HEX_CENTER)
    points = h3.directed_edge_to_boundary(edge)
    pieces, cuts = ph.split_at_antimeridian(points)
    assert cuts == []
    assert len(pieces) == 1
    assert pieces[0] == [tuple(point) for point in points]


# ------------------------------------------------------------- reconciliation
def test_reverse_lookup_reasons_for_every_original_record() -> None:
    center = HEX_CENTER
    ring = h3.grid_ring(center, 1)  # six neighbors, center deliberately separate
    wrong_res = h3.latlng_to_cell(37.769377, -122.388903, 5)
    records = [
        {'record_id': 'disk-center', 'cell': center},
        *[
            {'record_id': f'disk-ring-{index}', 'cell': cell}
            for index, cell in enumerate(ring)
        ],
        {'record_id': 'dup-center', 'cell': center},
        {'record_id': 'garbage', 'cell': 'not-an-h3-index'},
        {'record_id': 'wrong-res', 'cell': wrong_res},
        {
            'record_id': 'from-coords',
            'lat': 37.769377,
            'lng': -122.388903,
            'resolution': 9,
        },
    ]

    report = ph.build_handoff(records, resolution=9)

    by_id = {record.record_id: record for record in report.records}
    assert report.summary['submission_records'] == len(records)
    assert report.summary['unique_patrol_cells'] == 7  # center + six ring cells
    assert report.summary['duplicate_records'] == 2  # dup-center and from-coords
    assert report.summary['invalid_records'] == 1
    assert report.summary['resolution_mismatch_records'] == 1

    # The disk center is fully surrounded by patrolled neighbors: it can
    # claim a patrol record but sources no boundary line.
    center_check = by_id['disk-center']
    assert center_check.status == ph.STATUS_INTERIOR_NO_BOUNDARY
    assert center_check.reason_code == ph.STATUS_INTERIOR_NO_BOUNDARY
    assert center_check.line_ids == []
    assert len(center_check.neighbor_edges) == 6
    assert all(item['neighbor_is_patrolled'] for item in center_check.neighbor_edges)
    assert all(item['boundary_line_id'] is None for item in center_check.neighbor_edges)

    # Ring cells each source three outer lines (the edge to the center and the
    # two sibling edges are internal to the disk).
    for index, cell in enumerate(ring):
        check = by_id[f'disk-ring-{index}']
        assert check.status == ph.STATUS_PATROL_SOURCE
        assert len(check.line_ids) == 3
        assert len(check.ring_ids) == 1
        assert len(check.neighbor_edges) == 6
        boundary_entries = [
            item for item in check.neighbor_edges if item['boundary_line_id']
        ]
        assert len(boundary_entries) == 3
        for item in boundary_entries:
            assert item['boundary_line_id'] in {line.line_id for line in report.lines}

    assert by_id['dup-center'].status == ph.STATUS_DUPLICATE
    assert by_id['dup-center'].canonical_record_id == 'disk-center'
    assert by_id['garbage'].status == ph.STATUS_INVALID_CELL
    assert by_id['garbage'].neighbor_edges == []
    assert by_id['wrong-res'].status == ph.STATUS_RESOLUTION_MISMATCH
    assert by_id['wrong-res'].resolution == 5
    assert by_id['from-coords'].canonical_cell == HEX_CENTER
    # Coordinates resolve to the same cell as disk-center -> duplicate.
    assert by_id['from-coords'].status == ph.STATUS_DUPLICATE

    # Every reason is a stable code plus non-empty human-readable text.
    for check in report.records:
        assert check.reason_code
        assert check.reason


def test_report_artifacts_are_written(tmp_path: Path) -> None:
    report = ph.build_handoff(ring_records(HEX_CENTER))
    report.write_artifacts(tmp_path)
    assert (tmp_path / 'handoff_report.json').exists()
    assert (tmp_path / 'boundary_lines.geojson').exists()
    assert (tmp_path / 'boundary_line_pieces.geojson').exists()
    assert (tmp_path / 'rings.geojson').exists()
    assert (tmp_path / 'record_reconciliation.csv').exists()

    import json

    lines_path = tmp_path / 'boundary_lines.geojson'
    geojson = json.loads(lines_path.read_text(encoding='utf-8'))
    assert geojson['type'] == 'FeatureCollection'
    assert len(geojson['features']) == 24
    rings_path = tmp_path / 'rings.geojson'
    rings_geojson = json.loads(rings_path.read_text(encoding='utf-8'))
    assert len(rings_geojson['features']) == 2


# ------------------------------------------------------------- incremental
def test_one_cell_change_updates_only_affected_lines_and_rings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ph.PatrolHandoff(ring_records(HEX_CENTER))
    before = store.build_report()
    hole_before = ring_by_kind(before, ph.RING_HOLE)
    outer_before = ring_by_kind(before, ph.RING_OUTER)

    origin_calls = {'count': 0}
    original_origin_edges = h3.origin_to_directed_edges

    def counting_origin_edges(cell: str):
        origin_calls['count'] += 1
        return original_origin_edges(cell)

    monkeypatch.setattr(h3, 'origin_to_directed_edges', counting_origin_edges)

    # Fill the deliberately empty center: exactly the six hole lines vanish;
    # the outer ring and all 18 of its lines are untouched.
    result = store.apply_cell_change(HEX_CENTER, True)
    assert result.changed is True
    assert result.added_line_ids == []
    assert set(result.removed_line_ids) == set(hole_before.edge_ids)
    assert result.rings_removed == [hole_before.ring_id]
    assert result.rings_unchanged == [outer_before.ring_id]
    assert result.rings_added == []
    # The changed cell was not cached yet: exactly one edge enumeration for it.
    assert origin_calls['count'] == 1

    after_fill = store.build_report()
    fresh_fill = ph.build_handoff(
        ring_records(HEX_CENTER) + [{'record_id': 'center-handoff', 'cell': HEX_CENTER}]
    )
    assert {line.line_id for line in after_fill.lines} == {
        line.line_id for line in fresh_fill.lines
    }
    assert canonical_ring_set(after_fill.rings) == canonical_ring_set(fresh_fill.rings)
    assert store.rings[outer_before.ring_id].edge_ids == outer_before.edge_ids
    untouched_line = store.lines[outer_before.edge_ids[0]]
    assert untouched_line.ring_id == outer_before.ring_id

    # Remove the center again: the six hole lines and the same content ring id
    # come back; the outer ring never moved.
    origin_calls['count'] = 0
    result_back = store.apply_cell_change(HEX_CENTER, False)
    assert set(result_back.added_line_ids) == set(hole_before.edge_ids)
    assert result_back.removed_line_ids == []
    assert origin_calls['count'] == 0  # center edge order was cached
    after_restore = store.build_report()
    assert {line.line_id for line in after_restore.lines} == {
        line.line_id for line in before.lines
    }
    assert hole_before.ring_id in store.rings
    assert store.rings[hole_before.ring_id].edge_ids == hole_before.edge_ids
    assert store.rings[outer_before.ring_id].edge_ids == outer_before.edge_ids


def test_remove_ring_cell_merges_hole_and_outer_and_matches_rebuild() -> None:
    ring = h3.grid_ring(HEX_CENTER, 1)
    changed = ring[0]
    store = ph.PatrolHandoff(ring_records(HEX_CENTER))
    before_seqs = {rid: list(ring.edge_ids) for rid, ring in store.rings.items()}
    lines_of_changed = {
        edge_id for edge_id, line in store.lines.items() if line.patrol_cell == changed
    }
    assert len(lines_of_changed) == 4  # one center-facing + three outer

    result = store.apply_cell_change(changed, False)

    assert set(result.removed_line_ids) == lines_of_changed
    # The two ring siblings now face the newly empty cell.
    assert len(result.added_line_ids) == 2
    assert result.rings_removed  # both old rings touched
    assert len(result.rings_added) == 1

    after = store.build_report()
    fresh = ph.build_handoff(
        [
            {'record_id': f'p-{index}', 'cell': cell}
            for index, cell in enumerate(ring)
            if cell != changed
        ]
    )
    assert {line.line_id for line in after.lines} == {
        line.line_id for line in fresh.lines
    }
    assert [len(ring.edge_ids) for ring in after.rings] == [22]
    assert canonical_ring_set(after.rings) == canonical_ring_set(fresh.rings)
    assert all(ring.kind == ph.RING_OUTER for ring in after.rings)  # crescent, no hole

    # The removed cell's original record gets an explicit current-set reason.
    removed_record = next(r for r in after.records if r.record_id == 'patrol-0')
    assert removed_record.canonical_cell == changed
    assert removed_record.status == ph.STATUS_NOT_IN_CURRENT_SET
    assert removed_record.reason_code == ph.STATUS_NOT_IN_CURRENT_SET
    assert removed_record.line_ids == []

    # Rings not touched keep their exact sequences.
    for rid in result.rings_unchanged:
        assert store.rings[rid].edge_ids == before_seqs[rid]

    # Adding the cell back restores the original two-ring handoff exactly.
    store.apply_cell_change(changed, True)
    restored = store.build_report()
    original = ph.build_handoff(ring_records(HEX_CENTER))
    assert {line.line_id for line in restored.lines} == {
        line.line_id for line in original.lines
    }
    assert canonical_ring_set(restored.rings) == canonical_ring_set(original.rings)
    restored_record = next(r for r in restored.records if r.record_id == 'patrol-0')
    assert restored_record.status == ph.STATUS_PATROL_SOURCE
    assert len(restored_record.line_ids) == 4


def test_randomized_incremental_sequence_matches_full_rebuild() -> None:
    import random

    base = h3.latlng_to_cell(35.6812, 139.7671, 8)  # Tokyo, res 8
    universe = h3.grid_disk(base, 3)
    rng = random.Random(20261206)
    initial = rng.sample(universe, 12)

    initial_records = [
        {'record_id': f'init-{i}', 'cell': c} for i, c in enumerate(initial)
    ]
    store = ph.PatrolHandoff(initial_records)
    current = set(initial)

    for step in range(50):
        cell = rng.choice(universe)
        target = cell not in current
        before_lines = set(store.lines)
        before_rings = {rid: list(ring.edge_ids) for rid, ring in store.rings.items()}

        result = store.apply_cell_change(cell, target)
        current.add(cell) if target else current.discard(cell)

        after_lines = set(store.lines)
        assert set(result.added_line_ids) == after_lines - before_lines
        assert set(result.removed_line_ids) == before_lines - after_lines
        for rid in result.rings_unchanged:
            assert store.rings[rid].edge_ids == before_rings[rid]

        report = store.build_report()
        fresh = ph.build_handoff([{'record_id': 'fresh', 'cell': c} for c in current])
        assert {line.line_id for line in report.lines} == {
            line.line_id for line in fresh.lines
        }
        assert canonical_ring_set(report.rings) == canonical_ring_set(fresh.rings)
        # Every ring is still a closed, continuously chained cycle.
        for ring in report.rings:
            assert_ring_geometry_continuous(ring)
