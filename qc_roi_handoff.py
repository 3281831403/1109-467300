# qc_roi_handoff.py

"""Build minimal ImageJ multi-point ROI ZIPs for QC stack hand-off.

A QC work order lists, for every plane of the reassembled stack, the
original points that are authorized to show on that plane together with
their actual original C/Z/T indices and source volume.

ImageJ ROI convention used by the receiving side:

* The ROI header fields ``c_position``/``z_position``/``t_position`` are
  1-based; ``0`` means the axis is unconstrained (all planes selected).
* A point entry carries a packed hyper-stack position in the counters
  block (channel fastest, then Z, then T). A positive position pins the
  point to the single plane it encodes; position ``0`` lets the point
  show on every plane selected by the ROI header.
* An original point may appear at most once on a given new plane.

For each original point (identified by coordinates, per-point count,
source volume and actual original C/Z/T) the authorized new planes are
partitioned into the minimum number of axis-aligned boxes. Each box
becomes one ROI holding one point entry:

* a multi-plane box gets wildcard header axes and point position ``0``;
* a single-plane box gets a fully fixed header and the positive packed
  position of that plane.

Ties are broken deterministically using the archive axis priority
(default ``C, Z, T``; wildcard sorts before positive plane numbers) and
then the positive plane numbers. Coordinates and per-point counts are
never rewritten. Planes lacking an original source are held back for
review and reported instead of being emitted.

"""

from __future__ import annotations

import csv
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy

from roifile import ImagejRoi, roiwrite, roiread

DEFAULT_AXIS_ORDER = ('C', 'Z', 'T')


@dataclass(frozen=True)
class PointRecord:
    """One authorized occurrence of an original point on a new plane."""

    new_c: int
    new_z: int
    new_t: int
    x: float
    y: float
    count: int
    source: str
    origin_c: int
    origin_z: int
    origin_t: int

    @property
    def plane(self) -> tuple[int, int, int]:
        return self.new_c, self.new_z, self.new_t

    @property
    def key(self) -> tuple[Any, ...]:
        return (
            float(self.x),
            float(self.y),
            int(self.count),
            self.source,
            self.origin_c,
            self.origin_z,
            self.origin_t,
        )


@dataclass(frozen=True)
class Box:
    """Axis-aligned box of new planes covered by one ROI point entry."""

    c: int
    z: int
    t: int
    cells: frozenset[tuple[int, int, int]]

    def descriptor(self, axis_order: tuple[str, ...]) -> tuple[int, ...]:
        values = {'C': self.c, 'Z': self.z, 'T': self.t}
        return tuple(values[axis] for axis in axis_order)


@dataclass(frozen=True)
class PointGroup:
    """Minimum box cover for one original point."""

    key: tuple[Any, ...]
    x: float
    y: float
    count: int
    source: str
    origin_c: int
    origin_z: int
    origin_t: int
    boxes: tuple[Box, ...]


@dataclass(frozen=True)
class HandoffPlan:
    groups: tuple[PointGroup, ...]
    held_records: tuple[PointRecord, ...]
    duplicate_records: int

    @property
    def roi_count(self) -> int:
        return sum(len(group.boxes) for group in self.groups)

    @property
    def point_entry_count(self) -> int:
        return self.roi_count


def stack_position(c: int, z: int, t: int, n_c: int, n_z: int) -> int:
    """Return 1-based packed hyper-stack position (channel fastest)."""
    if not (1 <= c <= n_c and 1 <= z <= n_z and t >= 1):
        msg = f'plane out of range: C{c} Z{z} T{t}'
        raise ValueError(msg)
    return ((t - 1) * n_c * n_z) + ((z - 1) * n_c) + (c - 1) + 1


def decode_position(
    position: int, n_c: int, n_z: int
) -> tuple[int, int, int]:
    """Decode a positive packed position into 1-based C, Z, T."""
    if position <= 0:
        msg = f'position must be positive, got {position}'
        raise ValueError(msg)
    index = position - 1
    t = index // (n_c * n_z) + 1
    remainder = index % (n_c * n_z)
    z = remainder // n_c + 1
    c = remainder % n_c + 1
    return c, z, t


def _all_boxes(
    n_c: int, n_z: int, n_t: int
) -> tuple[Box, ...]:
    boxes: list[Box] = []
    for c in range(0, n_c + 1):
        for z in range(0, n_z + 1):
            for t in range(0, n_t + 1):
                c_values = range(1, n_c + 1) if c == 0 else (c,)
                z_values = range(1, n_z + 1) if z == 0 else (z,)
                t_values = range(1, n_t + 1) if t == 0 else (t,)
                cells = frozenset(
                    (cc, zz, tt)
                    for tt in t_values
                    for zz in z_values
                    for cc in c_values
                )
                boxes.append(Box(c=c, z=z, t=t, cells=cells))
    return tuple(boxes)


def _maximal_feasible_boxes(
    planes: frozenset[tuple[int, int, int]],
    all_boxes: tuple[Box, ...],
) -> tuple[Box, ...]:
    feasible = [box for box in all_boxes if box.cells <= planes]
    maximal: list[Box] = []
    for index, box in enumerate(feasible):
        dominated = False
        for other_index, other in enumerate(feasible):
            if index == other_index:
                continue
            if box.cells < other.cells:
                dominated = True
                break
        if not dominated:
            maximal.append(box)
    return tuple(maximal)


def _minimum_cover(
    planes: frozenset[tuple[int, int, int]],
    n_c: int,
    n_z: int,
    n_t: int,
    axis_order: tuple[str, ...],
) -> tuple[Box, ...]:
    all_boxes = _all_boxes(n_c, n_z, n_t)
    memo: dict[
        frozenset[tuple[int, int, int]], tuple[Box, ...]
    ] = {}

    def solve(
        remaining: frozenset[tuple[int, int, int]],
    ) -> tuple[Box, ...]:
        if not remaining:
            return ()
        if remaining in memo:
            return memo[remaining]
        candidates = _maximal_feasible_boxes(remaining, all_boxes)
        best: tuple[Box, ...] | None = None
        best_key: tuple[tuple[int, ...], ...] | None = None
        for box in candidates:
            tail = solve(remaining - box.cells)
            solution = (box, *tail)
            solution_key = tuple(
                sorted(
                    item.descriptor(axis_order) for item in solution
                )
            )
            if (
                best is None
                or len(solution) < len(best)
                or (
                    len(solution) == len(best)
                    and (best_key is None or solution_key < best_key)
                )
            ):
                best = solution
                best_key = solution_key
        assert best is not None
        memo[remaining] = best
        return best

    return tuple(
        sorted(solve(planes), key=lambda box: box.descriptor(axis_order))
    )


def plan_handoff(
    records: list[PointRecord],
    n_c: int,
    n_z: int,
    n_t: int,
    *,
    held_planes: frozenset[tuple[int, int, int]] | set[tuple[int, int, int]]
        | None = None,
    axis_order: tuple[str, ...] = DEFAULT_AXIS_ORDER,
) -> HandoffPlan:
    """Plan the minimum-entry ROI cover implied by the work order."""

    if min(n_c, n_z, n_t) < 1:
        msg = 'stack dimensions must be positive'
        raise ValueError(msg)
    if (
        len(axis_order) != 3
        or set(axis_order) != set(DEFAULT_AXIS_ORDER)
        or len(set(axis_order)) != 3
    ):
        msg = f'invalid axis order {axis_order}'
        raise ValueError(msg)
    held = frozenset(held_planes or ())
    for plane in held:
        c, z, t = plane
        if not (1 <= c <= n_c and 1 <= z <= n_z and 1 <= t <= n_t):
            msg = f'held plane outside stack: C{c} Z{z} T{t}'
            raise ValueError(msg)

    grouped: dict[tuple[Any, ...], list[PointRecord]] = {}
    held_records: list[PointRecord] = []
    seen: set[tuple[Any, ...]] = set()
    duplicate_records = 0
    for record in records:
        c, z, t = record.plane
        if not (1 <= c <= n_c and 1 <= z <= n_z and 1 <= t <= n_t):
            msg = f'record plane outside stack: C{c} Z{z} T{t}'
            raise ValueError(msg)
        if not 0 <= record.count <= 255:
            msg = f'counter out of uint8 range: {record.count}'
            raise ValueError(msg)
        if record.plane in held:
            held_records.append(record)
            continue
        dedup_key = (record.key, record.plane)
        if dedup_key in seen:
            duplicate_records += 1
            continue
        seen.add(dedup_key)
        grouped.setdefault(record.key, []).append(record)

    groups: list[PointGroup] = []
    for key, point_records in sorted(grouped.items()):
        planes = frozenset(record.plane for record in point_records)
        boxes = _minimum_cover(
            planes, n_c, n_z, n_t, axis_order
        )
        covered = frozenset(
            plane for box in boxes for plane in box.cells
        )
        assert covered == planes
        first = point_records[0]
        groups.append(
            PointGroup(
                key=key,
                x=first.x,
                y=first.y,
                count=first.count,
                source=first.source,
                origin_c=first.origin_c,
                origin_z=first.origin_z,
                origin_t=first.origin_t,
                boxes=boxes,
            )
        )

    return HandoffPlan(
        groups=tuple(groups),
        held_records=tuple(held_records),
        duplicate_records=duplicate_records,
    )


def build_roi(
    group: PointGroup,
    box: Box,
    n_c: int,
    n_z: int,
    index: int,
) -> ImagejRoi:
    """Build the single-point ROI for one box of a point group."""

    name = (
        f'P{index:04d}_C{box.c or 0}-Z{box.z or 0}-T{box.t or 0}'
    )
    roi = ImagejRoi.frompoints([[group.x, group.y]], name=name)
    roi.c_position = box.c
    roi.z_position = box.z
    roi.t_position = box.t
    if box.c == 0 or box.z == 0 or box.t == 0:
        position = 0
    else:
        position = stack_position(box.c, box.z, box.t, n_c, n_z)
    roi.counters = numpy.array([group.count], dtype=numpy.uint8)
    roi.counter_positions = numpy.array([position], dtype=numpy.uint32)
    roi.properties = {
        'source': group.source,
        'origin_c': group.origin_c,
        'origin_z': group.origin_z,
        'origin_t': group.origin_t,
        'point_id': f'P{index:04d}',
    }
    return roi


def write_handoff_zip(
    path: str | Path,
    records: list[PointRecord],
    n_c: int,
    n_z: int,
    n_t: int,
    *,
    held_planes: frozenset[tuple[int, int, int]] | None = None,
    axis_order: tuple[str, ...] = DEFAULT_AXIS_ORDER,
) -> HandoffPlan:
    """Plan and write the hand-off ZIP, returning the audited plan."""

    plan = plan_handoff(
        records,
        n_c,
        n_z,
        n_t,
        held_planes=held_planes,
        axis_order=axis_order,
    )
    rois: list[ImagejRoi] = []
    index = 0
    for group in plan.groups:
        for box in group.boxes:
            rois.append(build_roi(group, box, n_c, n_z, index))
            index += 1
    roiwrite(str(path), rois, mode='w')
    return plan


@dataclass(frozen=True)
class AuditPoint:
    roi_name: str
    x: float
    y: float
    count: int
    position: int
    header: tuple[int, int, int]
    planes: tuple[tuple[int, int, int], ...]
    source: str
    origin: tuple[int, int, int]


def _header_planes(
    header: tuple[int, int, int],
    n_c: int,
    n_z: int,
    n_t: int,
) -> tuple[tuple[int, int, int], ...]:
    c, z, t = header
    c_values = range(1, n_c + 1) if c == 0 else (c,)
    z_values = range(1, n_z + 1) if z == 0 else (z,)
    t_values = range(1, n_t + 1) if t == 0 else (t,)
    return tuple(
        (cc, zz, tt)
        for tt in t_values
        for zz in z_values
        for cc in c_values
    )


def audit_handoff_zip(
    path: str | Path, n_c: int, n_z: int, n_t: int
) -> list[AuditPoint]:
    """Reopen a ZIP and resolve true planes, counts and provenance."""

    rois = roiread(str(path))
    if isinstance(rois, ImagejRoi):
        rois = [rois]
    audited: list[AuditPoint] = []
    for roi in rois:
        if roi.counters is None or roi.counter_positions is None:
            msg = f'ROI {roi.name!r} has no point counters block'
            raise ValueError(msg)
        if len(roi.counters) != 1 or len(roi.counter_positions) != 1:
            msg = f'ROI {roi.name!r} must hold exactly one point entry'
            raise ValueError(msg)
        coordinates = roi.coordinates()
        x = float(coordinates[0][0])
        y = float(coordinates[0][1])
        count = int(roi.counters[0])
        position = int(roi.counter_positions[0])
        header = (
            int(roi.c_position),
            int(roi.z_position),
            int(roi.t_position),
        )
        if position == 0:
            planes = _header_planes(header, n_c, n_z, n_t)
        else:
            planes = (decode_position(position, n_c, n_z),)
        props = roi.properties
        source = str(props.get('source', ''))
        origin = (
            int(props.get('origin_c', 0)),
            int(props.get('origin_z', 0)),
            int(props.get('origin_t', 0)),
        )
        audited.append(
            AuditPoint(
                roi_name=roi.name,
                x=x,
                y=y,
                count=count,
                position=position,
                header=header,
                planes=planes,
                source=source,
                origin=origin,
            )
        )
    return audited


def read_records_csv(path: str | Path) -> list[PointRecord]:
    """Read work-order records from a CSV file."""

    records: list[PointRecord] = []
    with open(path, newline='', encoding='utf-8') as handle:
        reader = csv.DictReader(handle)
        required = {
            'new_c',
            'new_z',
            'new_t',
            'x',
            'y',
            'count',
            'source',
            'origin_c',
            'origin_z',
            'origin_t',
        }
        if reader.fieldnames is None or not required <= set(
            reader.fieldnames
        ):
            msg = f'CSV must contain columns: {sorted(required)}'
            raise ValueError(msg)
        for row in reader:
            records.append(
                PointRecord(
                    new_c=int(row['new_c']),
                    new_z=int(row['new_z']),
                    new_t=int(row['new_t']),
                    x=float(row['x']),
                    y=float(row['y']),
                    count=int(row['count']),
                    source=row['source'].strip(),
                    origin_c=int(row['origin_c']),
                    origin_z=int(row['origin_z']),
                    origin_t=int(row['origin_t']),
                )
            )
    return records


def read_planes_csv(path: str | Path) -> frozenset[tuple[int, int, int]]:
    """Read held planes (columns c, z, t) from a CSV file."""

    held: set[tuple[int, int, int]] = set()
    with open(path, newline='', encoding='utf-8') as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or not {
            'c',
            'z',
            't',
        } <= set(reader.fieldnames):
            msg = 'held-plane CSV must contain columns: c, z, t'
            raise ValueError(msg)
        for row in reader:
            held.add((int(row['c']), int(row['z']), int(row['t'])))
    return frozenset(held)


def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description='Build minimal ImageJ point-ROI hand-off ZIP.'
    )
    parser.add_argument('orders', help='work-order CSV file')
    parser.add_argument(
        '-o', '--output', required=True, help='output ROI ZIP file'
    )
    parser.add_argument('--nc', type=int, required=True)
    parser.add_argument('--nz', type=int, required=True)
    parser.add_argument('--nt', type=int, required=True)
    parser.add_argument(
        '--held', help='CSV of planes lacking original source'
    )
    parser.add_argument(
        '--axis-order',
        default='CZT',
        help='archive tie-break axis order (default: CZT)',
    )
    args = parser.parse_args(argv)

    axis_order = tuple(args.axis_order.upper())
    records = read_records_csv(args.orders)
    held = read_planes_csv(args.held) if args.held else frozenset()
    plan = write_handoff_zip(
        args.output,
        records,
        args.nc,
        args.nz,
        args.nt,
        held_planes=held,
        axis_order=axis_order,  # type: ignore[arg-type]
    )
    print(
        f'wrote {plan.roi_count} ROI files / '
        f'{plan.point_entry_count} point entries for '
        f'{len(plan.groups)} original points'
    )
    if plan.duplicate_records:
        print(f'collapsed {plan.duplicate_records} duplicate records')
    if plan.held_records:
        print(
            f'held back {len(plan.held_records)} records on '
            f'source-less planes for review'
        )
    return 0


if __name__ == '__main__':
    sys.exit(_main())
