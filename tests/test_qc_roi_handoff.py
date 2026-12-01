"""Tests for the QC point-ROI hand-off builder."""

import itertools

import numpy
import pytest

from qc_roi_handoff import (
    AuditPoint,
    PointRecord,
    audit_handoff_zip,
    decode_position,
    plan_handoff,
    stack_position,
    write_handoff_zip,
)


def make_record(
    plane: tuple[int, int, int],
    xy: tuple[float, float] = (10.0, 20.0),
    count: int = 5,
    source: str = 'vol-A',
    origin: tuple[int, int, int] = (1, 1, 1),
) -> PointRecord:
    c, z, t = plane
    return PointRecord(
        new_c=c,
        new_z=z,
        new_t=t,
        x=xy[0],
        y=xy[1],
        count=count,
        source=source,
        origin_c=origin[0],
        origin_z=origin[1],
        origin_t=origin[2],
    )


def resolved_planes(plan: object) -> set[tuple[int, int, int]]:
    planes: set[tuple[int, int, int]] = set()
    for group in plan.groups:
        for box in group.boxes:
            planes.update(box.cells)
    return planes


def test_packed_position_channel_fastest() -> None:
    n_c, n_z = 3, 3
    assert stack_position(1, 1, 1, n_c, n_z) == 1
    assert stack_position(2, 1, 1, n_c, n_z) == 2
    assert stack_position(3, 1, 1, n_c, n_z) == 3
    assert stack_position(1, 2, 1, n_c, n_z) == 4
    assert stack_position(1, 1, 2, n_c, n_z) == 10
    assert decode_position(7, n_c, n_z) == (1, 3, 1)
    for c, z, t in itertools.product(
        range(1, 4), range(1, 4), range(1, 3)
    ):
        position = stack_position(c, z, t, n_c, n_z)
        assert decode_position(position, n_c, n_z) == (c, z, t)


def test_worked_example_uses_three_entries_not_five() -> None:
    # T1: C1 on all three Z, plus all channels on Z1 and Z2; T2 empty.
    planes = {
        (1, 1, 1),
        (1, 2, 1),
        (1, 3, 1),
        (2, 1, 1),
        (3, 1, 1),
        (2, 2, 1),
        (3, 2, 1),
    }
    records = [make_record(plane) for plane in sorted(planes)]
    plan = plan_handoff(records, n_c=3, n_z=3, n_t=2)

    assert len(plan.groups) == 1
    group = plan.groups[0]
    descriptors = [
        box.descriptor(('C', 'Z', 'T')) for box in group.boxes
    ]
    # Two Z-fixed, channel-wildcard boxes plus the C1/Z3 singleton.
    assert descriptors == [(0, 1, 1), (0, 2, 1), (1, 3, 1)]
    assert plan.roi_count == 3
    assert resolved_planes(plan) == planes

    # A C1 wildcard first forces the remaining four cells to be singletons.
    naive = [
        box
        for box in group.boxes
        if box.descriptor(('C', 'Z', 'T')) == (1, 0, 1)
    ]
    assert not naive


def test_wildcard_header_uses_zero_point_position(tmp_path) -> None:
    records = [
        make_record((1, 1, 1)),
        make_record((2, 1, 1)),
        make_record((3, 1, 1)),
    ]
    zip_path = tmp_path / 'handoff.zip'
    plan = write_handoff_zip(zip_path, records, 3, 3, 2)
    assert plan.roi_count == 1

    audited = audit_handoff_zip(zip_path, 3, 3, 2)
    assert len(audited) == 1
    point = audited[0]
    assert point.header == (0, 1, 1)
    assert point.position == 0
    assert point.planes == (
        (1, 1, 1),
        (2, 1, 1),
        (3, 1, 1),
    )
    assert point.count == 5


def test_single_plane_uses_positive_position(tmp_path) -> None:
    records = [make_record((1, 3, 1))]
    zip_path = tmp_path / 'single.zip'
    write_handoff_zip(zip_path, records, 3, 3, 2)

    point = audit_handoff_zip(zip_path, 3, 3, 2)[0]
    assert point.header == (1, 3, 1)
    assert point.position == stack_position(1, 3, 1, 3, 3)
    assert point.planes == ((1, 3, 1),)


def test_same_coordinates_different_count_and_source_stay_separable(
    tmp_path,
) -> None:
    planes_a = {(1, 1, 1), (2, 1, 1), (3, 1, 1)}
    planes_b = {(1, 1, 1), (1, 2, 1)}
    records = [
        make_record(
            plane,
            xy=(42.0, 7.0),
            count=3,
            source='vol-A',
            origin=(2, 1, 1),
        )
        for plane in sorted(planes_a)
    ]
    records += [
        make_record(
            plane,
            xy=(42.0, 7.0),
            count=9,
            source='vol-B-backfill',
            origin=(1, 4, 2),
        )
        for plane in sorted(planes_b)
    ]
    zip_path = tmp_path / 'twopoints.zip'
    plan = write_handoff_zip(zip_path, records, 3, 3, 2)

    assert len(plan.groups) == 2
    audited = audit_handoff_zip(zip_path, 3, 3, 2)
    by_source = {point.source: point for point in audited}
    assert set(by_source) == {'vol-A', 'vol-B-backfill'}
    assert by_source['vol-A'].count == 3
    assert by_source['vol-A'].origin == (2, 1, 1)
    assert by_source['vol-B-backfill'].count == 9
    assert by_source['vol-B-backfill'].origin == (1, 4, 2)
    for point in audited:
        assert (point.x, point.y) == (42.0, 7.0)


def test_duplicate_point_on_same_plane_collapses() -> None:
    records = [
        make_record((2, 2, 1)),
        make_record((2, 2, 1)),
        make_record((1, 1, 1)),
    ]
    plan = plan_handoff(records, 3, 3, 2)
    assert plan.duplicate_records == 1
    assert len(plan.groups) == 1
    group = plan.groups[0]
    assert sum(len(box.cells) for box in group.boxes) == 2
    assert resolved_planes(plan) == {(2, 2, 1), (1, 1, 1)}


def test_planes_without_source_are_held_back(tmp_path) -> None:
    records = [
        make_record((1, 1, 1)),
        make_record((2, 2, 2)),
    ]
    held = frozenset({(2, 2, 2)})
    zip_path = tmp_path / 'held.zip'
    plan = write_handoff_zip(
        zip_path, records, 3, 3, 2, held_planes=held
    )

    assert len(plan.held_records) == 1
    assert plan.held_records[0].plane == (2, 2, 2)
    assert resolved_planes(plan) == {(1, 1, 1)}
    audited = audit_handoff_zip(zip_path, 3, 3, 2)
    assert all((2, 2, 2) not in point.planes for point in audited)


def test_tie_break_follows_archive_axis_order() -> None:
    # L-shape on a 2x2x1 stack: two covers of two boxes each.
    planes = frozenset({(1, 1, 1), (2, 1, 1), (1, 2, 1)})
    records = [make_record(plane) for plane in sorted(planes)]

    plan_czt = plan_handoff(
        records, 2, 2, 1, axis_order=('C', 'Z', 'T')
    )
    boxes_czt = plan_czt.groups[0].boxes
    # T is wildcard (0) because the stack has a single time frame.
    assert [
        box.descriptor(('C', 'Z', 'T')) for box in boxes_czt
    ] == [(0, 1, 0), (1, 2, 0)]

    plan_zct = plan_handoff(
        records, 2, 2, 1, axis_order=('Z', 'C', 'T')
    )
    boxes_zct = plan_zct.groups[0].boxes
    assert [
        box.descriptor(('Z', 'C', 'T')) for box in boxes_zct
    ] == [(0, 1, 0), (1, 2, 0)]
    # Same L-shape, different cover: wildcard Z column first.
    assert [
        box.descriptor(('C', 'Z', 'T')) for box in boxes_zct
    ] == [(1, 0, 0), (2, 1, 0)]


def brute_force_optimum(
    planes: frozenset[tuple[int, int, int]],
    n_c: int,
    n_z: int,
    n_t: int,
) -> int:
    boxes = []
    for c, z, t in itertools.product(
        range(0, n_c + 1),
        range(0, n_z + 1),
        range(0, n_t + 1),
    ):
        cs = range(1, n_c + 1) if c == 0 else (c,)
        zs = range(1, n_z + 1) if z == 0 else (z,)
        ts = range(1, n_t + 1) if t == 0 else (t,)
        cells = frozenset(itertools.product(cs, zs, ts))
        if cells <= planes:
            boxes.append(cells)
    best = len(planes)

    def search(
        remaining: frozenset[tuple[int, int, int]], used: int
    ) -> None:
        nonlocal best
        if used >= best:
            return
        if not remaining:
            best = used
            return
        for cells in boxes:
            if cells <= remaining:
                search(remaining - cells, used + 1)

    search(planes, 0)
    return best


@pytest.mark.parametrize('seed', range(24))
def test_cover_is_minimum_on_random_subsets(seed: int) -> None:
    rng = numpy.random.default_rng(seed)
    n_c, n_z, n_t = 2, 2, 2
    universe = frozenset(
        itertools.product(
            range(1, n_c + 1),
            range(1, n_z + 1),
            range(1, n_t + 1),
        )
    )
    mask = rng.integers(0, 2, size=len(universe)).astype(bool)
    planes = frozenset(
        plane for plane, keep in zip(universe, mask) if keep
    )
    if not planes:
        return
    records = [make_record(plane) for plane in sorted(planes)]
    plan = plan_handoff(records, n_c, n_z, n_t)
    assert plan.roi_count == brute_force_optimum(
        planes, n_c, n_z, n_t
    )
    assert resolved_planes(plan) == planes


def test_zip_roundtrip_preserves_coordinates_count_and_provenance(
    tmp_path,
) -> None:
    records = [
        make_record(
            (1, 1, 1),
            xy=(12.5, 8.25),
            count=42,
            source='vol-C',
            origin=(3, 2, 1),
        ),
        make_record(
            (2, 1, 1),
            xy=(12.5, 8.25),
            count=42,
            source='vol-C',
            origin=(3, 2, 1),
        ),
    ]
    zip_path = tmp_path / 'roundtrip.zip'
    plan = write_handoff_zip(zip_path, records, 3, 3, 2)
    # No wildcard box is feasible: C-wildcard would also select C3.
    assert plan.roi_count == 2

    audited = audit_handoff_zip(zip_path, 3, 3, 2)
    point = audited[0]
    assert isinstance(point, AuditPoint)
    assert point.x == pytest.approx(12.5)
    assert point.y == pytest.approx(8.25)
    assert point.count == 42
    assert point.source == 'vol-C'
    assert point.origin == (3, 2, 1)
    assert sorted(
        plane for item in audited for plane in item.planes
    ) == [(1, 1, 1), (2, 1, 1)]


def test_rewriting_zip_replaces_entries(tmp_path) -> None:
    records = [make_record((1, 1, 1))]
    zip_path = tmp_path / 'rewrite.zip'
    write_handoff_zip(zip_path, records, 3, 3, 2)
    write_handoff_zip(zip_path, records, 3, 3, 2)
    assert len(audit_handoff_zip(zip_path, 3, 3, 2)) == 1


def test_invalid_planes_and_counter_raise() -> None:
    with pytest.raises(ValueError, match='outside stack'):
        plan_handoff([make_record((4, 1, 1))], 3, 3, 2)
    with pytest.raises(ValueError, match='uint8'):
        plan_handoff([make_record((1, 1, 1), count=256)], 3, 3, 2)
    with pytest.raises(ValueError, match='axis order'):
        plan_handoff(
            [make_record((1, 1, 1))],
            3,
            3,
            2,
            axis_order=('C', 'C', 'T'),  # type: ignore[arg-type]
        )
