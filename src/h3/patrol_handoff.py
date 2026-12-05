"""Patrol-grid boundary handoff built on H3.

A survey station submits a batch of actually patrolled H3 cells that all
share one resolution.  The handoff to the map vendor is a set of boundary
lines.  Each line is an H3 *directed edge* and carries:

* which side was patrolled (the directed edge origin cell),
* the original H3 cell on the other side (the directed edge destination),
* the true spherical edge length, measured once per original edge,
* drawing geometry that may be split at the antimeridian without changing
  the identity of the original edge.

Ring assembly never joins points by coordinate equality.  It follows the
same H3 topology used by the C library's ``cellsToMultiPolygon``: each cell's
directed edges are ordered counter-clockwise with the fixed direction
permutations, internal edge pairs cancel, and the surviving edges are
chained through shared cell corners.  Ring identity is the ordered list of
H3 edge ids, so rings that meet near longitude 180 can never be mis-joined
from displayed coordinates.

The module also provides per-record reverse lookup through H3 neighbor
edges, stable reason codes for records that cannot claim a patrol
relationship, and :class:`PatrolHandoff.apply_cell_change` for updating
only the lines and rings affected by a one-cell handoff.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from collections.abc import Iterable, Sequence

import h3

SCHEMA_VERSION = 'patrol-boundary-handoff/1'

# Mean Earth radius used only for optional length cross-checks; the
# authoritative line length always comes from ``h3.edge_length``.
EARTH_RADIUS_M = 6_371_008.8

# Record reconciliation statuses / reason codes.
STATUS_PATROL_SOURCE = 'patrol_source'
STATUS_DUPLICATE = 'duplicate_submission'
STATUS_INVALID_CELL = 'invalid_h3_cell'
STATUS_RESOLUTION_MISMATCH = 'resolution_mismatch'
STATUS_INTERIOR_NO_BOUNDARY = 'interior_cell_no_boundary'
STATUS_NOT_IN_CURRENT_SET = 'not_in_current_patrol_set'

REASON_TEXT = {
    STATUS_PATROL_SOURCE: (
        '该原件是去重后的同级巡测格，'
        '按 H3 邻边反查到它流向邻格的边界线。'
    ),
    STATUS_DUPLICATE: (
        '同一 H3 格被补交多次，只保留首次提交的格参与边界，'
        '本条登记为重复件。'
    ),
    STATUS_INVALID_CELL: (
        '原件不是合法 H3 索引，无法用 H3 按邻边反查巡测关系。'
    ),
    STATUS_RESOLUTION_MISMATCH: (
        '原件的 H3 分辨率与本批同级分辨率不一致，'
        '不能并入同一层边界。'
    ),
    STATUS_INTERIOR_NO_BOUNDARY: (
        '该格合法且唯一，但它的全部邻格都已巡过，'
        '没有邻边成为边界线。'
    ),
    STATUS_NOT_IN_CURRENT_SET: (
        '该原件格在后续单格交接中被移出当前巡测集，'
        '本次不贡献边界线；影响范围见报告 change。'
    ),
}

RING_OUTER = 'outer'
RING_HOLE = 'hole'
DIRECTION_CCW = 'ccw'
DIRECTION_CW = 'cw'

# Direction-slot permutations from the H3 C library
# (``cellsToMultiPoly.c`` ``cellToEdgeArcs``).  ``originToDirectedEdges``
# fills slot ``i`` with reserved direction digit ``i + 1``; the permutation
# lists the slot indices in counter-clockwise linked order.
_HEX_CCW_SLOT_ORDER = (0, 4, 3, 5, 1, 2)
# A pentagon has no direction-1 (K_AXES) edge; the C code indexes the five
# valid edges (direction digits 2..6) with ``idxp = (0,1,3,2,4)``.
_PENT_CCW_DIRECTIONS = (2, 3, 5, 4, 6)


class PatrolHandoffError(ValueError):
    """Raised when a handoff change cannot be applied to the model."""


def direction_digit(edge_id: str) -> int:
    """Return the H3 reserved direction digit (1..6) of a directed edge."""
    return (int(edge_id, 16) >> 56) & 0x7


def ccw_edge_order(cell: str) -> list[str]:
    """Return the cell's directed edge ids in counter-clockwise walk order.

    The returned edges are oriented along the cell's own boundary, so the
    origin (patrolled) cell stays on the left of the walk.  The public
    ``origin_to_directed_edges`` collection is unordered (and its zero
    removal can rotate pentagon output), so sequencing is derived from the
    edge index direction bits plus H3's fixed CCW permutation.
    """
    by_direction = {
        direction_digit(edge): edge
        for edge in h3.origin_to_directed_edges(cell)
    }
    if h3.is_pentagon(cell):
        return [by_direction[digit] for digit in _PENT_CCW_DIRECTIONS]
    slots = [by_direction[digit] for digit in range(1, 7)]
    return [slots[index] for index in _HEX_CCW_SLOT_ORDER]


def _ccw_order(cell: str, cache: dict[str, list[str]] | None) -> list[str]:
    if cache is not None and cell in cache:
        return cache[cell]
    order = ccw_edge_order(cell)
    if cache is not None:
        cache[cell] = order
    return order


def canonical_rotation(edge_ids: Sequence[str]) -> tuple[str, ...]:
    """Rotate a closed edge cycle to start at its smallest edge id."""
    seq = list(edge_ids)
    if not seq:
        return ()
    start = min(range(len(seq)), key=seq.__getitem__)
    return tuple(seq[start:] + seq[:start])


def ring_identity(edge_ids: Sequence[str]) -> str:
    """Content-stable ring id: identical edge cycles get the same id."""
    canonical = canonical_rotation(edge_ids)
    digest = hashlib.sha1('|'.join(canonical).encode('ascii')).hexdigest()[:12]
    return f'ring-{digest}'


def signed_spherical_area_rads(points: Iterable[Sequence[float]]) -> float:
    """Signed spherical area of a closed lat/lng (degrees) loop.

    Uses the Cagnoli sum from H3's ``area.c`` (d3-geo style).  The formula
    is periodic in longitude, so rings crossing the antimeridian need no
    coordinate unwrapping.  Positive means counter-clockwise with the
    interior on the left when viewed from outside the sphere.
    """
    pts = [(math.radians(float(lat)), math.radians(float(lng))) for lat, lng in points]
    total = 0.0
    count = len(pts)
    for i in range(count):
        x_lat, x_lng = pts[i]
        y_lat, y_lng = pts[(i + 1) % count]
        x = x_lat / 2.0 + math.pi / 4.0
        y = y_lat / 2.0 + math.pi / 4.0
        sin_x = math.sin(x)
        sin_y = math.sin(y)
        sa = sin_x * sin_y
        ca = math.cos(x) * math.cos(y)
        delta_lng = y_lng - x_lng
        total += -2.0 * math.atan2(
            sa * math.sin(delta_lng),
            sa * math.cos(delta_lng) + ca,
        )
    return total


def great_circle_length_m(points: Iterable[Sequence[float]]) -> float:
    """Sum haversine great-circle lengths between consecutive lat/lng points."""
    pts = [(float(lat), float(lng)) for lat, lng in points]
    total = 0.0
    for (lat1, lng1), (lat2, lng2) in zip(pts, pts[1:]):
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        d_phi = math.radians(lat2 - lat1)
        d_lambda = math.radians(lng2 - lng1)
        a = (
            math.sin(d_phi / 2.0) ** 2
            + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
        )
        total += 2.0 * EARTH_RADIUS_M * math.asin(math.sqrt(a))
    return total


def antimeridian_crosses(points: Iterable[Sequence[float]]) -> bool:
    """True if a polyline segment jumps the +/-180 longitude seam."""
    pts = list(points)
    for (_, lng1), (_, lng2) in zip(pts, pts[1:]):
        if abs(lng2 - lng1) > 180.0:
            return True
    return False


def split_at_antimeridian(
    points: Iterable[Sequence[float]],
) -> tuple[list[list[tuple[float, float]]], list[tuple[float, float]]]:
    """Split a lat/lng polyline at the map antimeridian for drawing.

    Longitudes are unwrapped along the chain first, then every crossing of a
    ``180 * k`` meridian is subdivided with a linearly interpolated cut
    point (equirectangular map space).  Each returned piece uses longitudes
    in ``[-180, 180]``.  Cut points are drawing-only connectors: they are
    not H3 vertices and must never be counted as extra edges or length.

    Returns ``(pieces, cuts)`` where each piece is a list of ``(lat, lng)``
    and ``cuts`` are the inserted seam points ``(lat, +/-180)``.
    """
    pts = [(float(lat), float(lng)) for lat, lng in points]
    if len(pts) < 2:
        return [pts], []

    unwrapped_lng = [pts[0][1]]
    for _, lng in pts[1:]:
        value = lng
        while value - unwrapped_lng[-1] > 180.0:
            value -= 360.0
        while value - unwrapped_lng[-1] < -180.0:
            value += 360.0
        unwrapped_lng.append(value)

    pieces: list[list[tuple[float, float]]] = []
    cuts: list[tuple[float, float]] = []
    piece: list[tuple[float, float]] = [pts[0]]

    for i in range(len(pts) - 1):
        lat0, _ = pts[i]
        lat1, _ = pts[i + 1]
        lng0 = unwrapped_lng[i]
        lng1 = unwrapped_lng[i + 1]
        low = min(lng0, lng1)
        high = max(lng0, lng1)
        crossings: list[tuple[float, float]] = []
        for k in range(math.floor(low / 180.0) - 1, math.ceil(high / 180.0) + 1):
            boundary = 180.0 * k
            if low < boundary < high:
                fraction = (boundary - lng0) / (lng1 - lng0)
                cut_lat = lat0 + fraction * (lat1 - lat0)
                crossings.append((fraction, cut_lat))
        crossings.sort()

        for _, cut_lat in crossings:
            end_lng = 180.0 if lng1 > lng0 else -180.0
            cut = (cut_lat, end_lng)
            piece.append(cut)
            pieces.append(piece)
            cuts.append(cut)
            piece = [(cut_lat, -end_lng)]

        piece.append(pts[i + 1])

    pieces.append(piece)
    return pieces, cuts


def chain_boundary_rings(
    boundary_edges: Iterable[str],
    ccw_cache: dict[str, list[str]] | None = None,
) -> list[list[str]]:
    """Chain surviving boundary directed edges into ordered rings.

    The successor rule is H3 topology only.  For a boundary edge
    ``e = c -> n``, take the next edge of ``c`` in CCW order around its own
    cell corner.  If that edge is also a boundary line it is the ring
    successor; otherwise it is an internal pair ``c -> m``, cancelled in
    the union boundary, and the ring crosses to the CCW successor of the
    reversed edge ``m -> c`` around cell ``m``.  No coordinates are used as
    join keys.
    """
    edges = list(boundary_edges)
    edge_set = set(edges)
    successor: dict[str, str] = {}

    for edge in edges:
        origin = h3.get_directed_edge_origin(edge)
        order = _ccw_order(origin, ccw_cache)
        index = order.index(edge)
        following = order[(index + 1) % len(order)]

        if following in edge_set:
            successor[edge] = following
            continue

        follow_origin, follow_dest = h3.directed_edge_to_cells(following)
        reversed_internal = h3.cells_to_directed_edge(follow_dest, follow_origin)
        neighbour_order = _ccw_order(follow_dest, ccw_cache)
        reverse_index = neighbour_order.index(reversed_internal)
        jump = neighbour_order[(reverse_index + 1) % len(neighbour_order)]
        if jump not in edge_set:
            raise PatrolHandoffError(
                f'boundary edge {edge} cannot be chained at shared H3 corner'
            )
        successor[edge] = jump

    cycles: list[list[str]] = []
    seen: set[str] = set()
    for edge in edges:
        if edge in seen:
            continue
        cycle: list[str] = []
        current = edge
        while current not in seen:
            seen.add(current)
            cycle.append(current)
            current = successor[current]
        if current != edge:
            raise PatrolHandoffError(
                'boundary edges do not partition into closed rings'
            )
        cycles.append(cycle)
    return cycles


@dataclass
class RecordCheck:
    """Reverse-lookup result for one original submission record."""

    record_id: str
    source: str
    raw_cell: str | None
    lat: float | None
    lng: float | None
    resolution: int | None
    status: str
    reason_code: str
    reason: str
    canonical_cell: str | None = None
    canonical_record_id: str | None = None
    line_ids: list[str] = field(default_factory=list)
    ring_ids: list[str] = field(default_factory=list)
    neighbor_edges: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            'record_id': self.record_id,
            'source': self.source,
            'raw_cell': self.raw_cell,
            'lat': self.lat,
            'lng': self.lng,
            'resolution': self.resolution,
            'status': self.status,
            'reason_code': self.reason_code,
            'reason': self.reason,
            'canonical_cell': self.canonical_cell,
            'canonical_record_id': self.canonical_record_id,
            'line_ids': list(self.line_ids),
            'ring_ids': list(self.ring_ids),
            'neighbor_edges': [dict(item) for item in self.neighbor_edges],
        }


@dataclass
class BoundaryLine:
    """One vendor boundary line, keyed by its original H3 directed edge."""

    line_id: str
    resolution: int
    patrol_cell: str
    other_cell: str
    direction_flow: str
    length_m: float
    geometry: list[list[float]]
    map_pieces: list[list[list[float]]]
    seam_cuts: list[list[float]]
    source_record_ids: list[str]
    ring_id: str | None = None
    ring_position: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            'line_id': self.line_id,
            'resolution': self.resolution,
            'patrol_side': {
                'cell': self.patrol_cell,
                'side': 'patrolled',
                'origin': self.patrol_cell,
                'source_record_ids': list(self.source_record_ids),
            },
            'other_side': {
                'cell': self.other_cell,
                'side': 'unpatrolled',
                'destination': self.other_cell,
            },
            'direction_flow': self.direction_flow,
            'length_m': self.length_m,
            'length_km': self.length_m / 1000.0,
            'geometry': [list(point) for point in self.geometry],
            'map_pieces': [
                [list(position) for position in piece] for piece in self.map_pieces
            ],
            'seam_cuts': [list(point) for point in self.seam_cuts],
            'antimeridian_split': bool(self.seam_cuts),
            'ring_id': self.ring_id,
            'ring_position': self.ring_position,
        }


@dataclass
class Ring:
    """A closed boundary ring assembled from ordered H3 edge ids."""

    ring_id: str
    kind: str
    direction: str
    edge_ids: list[str]
    geometry: list[list[float]]
    signed_area_rads2: float
    area_m2: float
    source_cells: list[str]
    other_cells: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            'ring_id': self.ring_id,
            'kind': self.kind,
            'direction': self.direction,
            'edge_count': len(self.edge_ids),
            'edge_ids': list(self.edge_ids),
            'geometry': [list(point) for point in self.geometry],
            'geojson_ring': [
                [lng, lat] for lat, lng in self.geometry
            ],
            'signed_area_rads2': self.signed_area_rads2,
            'area_m2': self.area_m2,
            'source_cells': list(self.source_cells),
            'other_cells': list(self.other_cells),
        }


@dataclass
class UpdateResult:
    """What a one-cell handoff changed."""

    changed_cell: str
    changed: bool
    patrolled: bool
    candidate_edge_ids: list[str]
    added_line_ids: list[str]
    removed_line_ids: list[str]
    unchanged_candidate_line_ids: list[str]
    rings_unchanged: list[str]
    rings_removed: list[str]
    rings_added: list[str]
    rings_rewired: list[dict[str, Any]]
    neighbor_cells: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            'changed_cell': self.changed_cell,
            'changed': self.changed,
            'patrolled': self.patrolled,
            'candidate_edge_ids': list(self.candidate_edge_ids),
            'added_line_ids': list(self.added_line_ids),
            'removed_line_ids': list(self.removed_line_ids),
            'unchanged_candidate_line_ids': list(self.unchanged_candidate_line_ids),
            'rings_unchanged': list(self.rings_unchanged),
            'rings_removed': list(self.rings_removed),
            'rings_added': list(self.rings_added),
            'rings_rewired': [dict(item) for item in self.rings_rewired],
            'neighbor_cells': list(self.neighbor_cells),
        }


@dataclass
class HandoffReport:
    schema: str
    resolution: int | None
    records: list[RecordCheck]
    lines: list[BoundaryLine]
    rings: list[Ring]
    patrol_cells: list[str]
    summary: dict[str, Any]
    change: UpdateResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            'schema': self.schema,
            'resolution': self.resolution,
            'summary': dict(self.summary),
            'patrol_cells': list(self.patrol_cells),
            'records': [record.to_dict() for record in self.records],
            'lines': [line.to_dict() for line in self.lines],
            'rings': [ring.to_dict() for ring in self.rings],
            'change': self.change.to_dict() if self.change is not None else None,
        }

    def to_json(self, path: str | Path | None = None) -> str:
        text = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        if path is not None:
            Path(path).write_text(text + '\n', encoding='utf-8')
        return text

    def write_artifacts(self, outdir: str | Path) -> dict[str, Path]:
        """Write JSON report plus GeoJSON/CSV vendor artifacts."""
        out = Path(outdir)
        out.mkdir(parents=True, exist_ok=True)
        paths: dict[str, Path] = {}

        report_path = out / 'handoff_report.json'
        report_path.write_text(self.to_json(), encoding='utf-8')
        paths['report'] = report_path

        line_features: list[dict[str, Any]] = []
        piece_features: list[dict[str, Any]] = []
        for line in self.lines:
            properties = {
                'line_id': line.line_id,
                'patrol_cell': line.patrol_cell,
                'other_cell': line.other_cell,
                'direction_flow': line.direction_flow,
                'length_m': line.length_m,
                'ring_id': line.ring_id,
                'ring_position': line.ring_position,
                'source_record_ids': line.source_record_ids,
                'antimeridian_split': bool(line.seam_cuts),
                'piece_count': len(line.map_pieces),
            }
            if len(line.map_pieces) == 1:
                geometry = {'type': 'LineString', 'coordinates': line.map_pieces[0]}
            else:
                geometry = {'type': 'MultiLineString', 'coordinates': line.map_pieces}
            line_features.append(
                {'type': 'Feature', 'geometry': geometry, 'properties': properties}
            )
            for index, piece in enumerate(line.map_pieces):
                piece_properties = dict(properties)
                piece_properties['piece_index'] = index
                piece_properties['piece_count'] = len(line.map_pieces)
                piece_features.append(
                    {
                        'type': 'Feature',
                        'geometry': {'type': 'LineString', 'coordinates': piece},
                        'properties': piece_properties,
                    }
                )

        lines_path = out / 'boundary_lines.geojson'
        lines_path.write_text(
            json.dumps(
                {'type': 'FeatureCollection', 'features': line_features},
                ensure_ascii=False,
                indent=2,
            )
            + '\n',
            encoding='utf-8',
        )
        paths['lines_geojson'] = lines_path

        pieces_path = out / 'boundary_line_pieces.geojson'
        pieces_path.write_text(
            json.dumps(
                {'type': 'FeatureCollection', 'features': piece_features},
                ensure_ascii=False,
                indent=2,
            )
            + '\n',
            encoding='utf-8',
        )
        paths['pieces_geojson'] = pieces_path

        ring_features = []
        for ring in self.rings:
            ring_geojson = [[lng, lat] for lat, lng in ring.geometry]
            ring_features.append(
                {
                    'type': 'Feature',
                    'geometry': {
                        'type': 'LineString',
                        'coordinates': ring_geojson,
                    },
                    'properties': {
                        'ring_id': ring.ring_id,
                        'kind': ring.kind,
                        'direction': ring.direction,
                        'edge_count': len(ring.edge_ids),
                        'edge_ids': ring.edge_ids,
                        'source_cells': ring.source_cells,
                        'other_cells': ring.other_cells,
                        'area_m2': ring.area_m2,
                    },
                }
            )
        rings_path = out / 'rings.geojson'
        rings_path.write_text(
            json.dumps(
                {'type': 'FeatureCollection', 'features': ring_features},
                ensure_ascii=False,
                indent=2,
            )
            + '\n',
            encoding='utf-8',
        )
        paths['rings_geojson'] = rings_path

        csv_path = out / 'record_reconciliation.csv'
        with csv_path.open('w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    'record_id',
                    'source',
                    'raw_cell',
                    'resolution',
                    'status',
                    'reason_code',
                    'canonical_cell',
                    'canonical_record_id',
                    'line_count',
                    'ring_ids',
                    'reason',
                ]
            )
            for record in self.records:
                writer.writerow(
                    [
                        record.record_id,
                        record.source,
                        record.raw_cell or '',
                        record.resolution if record.resolution is not None else '',
                        record.status,
                        record.reason_code,
                        record.canonical_cell or '',
                        record.canonical_record_id or '',
                        len(record.line_ids),
                        ';'.join(record.ring_ids),
                        record.reason,
                    ]
                )
        paths['reconciliation_csv'] = csv_path
        return paths


def _normalize_record(record: Any, index: int) -> dict[str, Any]:
    if isinstance(record, str):
        return {
            'record_id': f'rec-{index + 1:04d}',
            'source': 'h3_cell',
            'cell': record,
            'lat': None,
            'lng': None,
            'resolution': None,
        }
    if isinstance(record, dict):
        record_id = (
            record.get('record_id')
            or record.get('id')
            or record.get('submission_id')
            or f'rec-{index + 1:04d}'
        )
        cell = (
            record.get('cell')
            or record.get('h3')
            or record.get('h3_index')
            or record.get('index')
        )
        lat = record.get('lat')
        lng = record.get('lng')
        resolution = record.get('resolution', record.get('res'))
        return {
            'record_id': str(record_id),
            'source': 'h3_cell' if cell is not None else 'latlng',
            'cell': str(cell) if cell is not None else None,
            'lat': float(lat) if lat is not None else None,
            'lng': float(lng) if lng is not None else None,
            'resolution': int(resolution) if resolution is not None else None,
        }
    raise TypeError(f'unsupported patrol record: {type(record).__name__}')


class PatrolHandoff:
    """Stateful patrol-boundary model with batch build and local updates."""

    def __init__(
        self,
        records: Iterable[Any] | None = None,
        resolution: int | None = None,
    ) -> None:
        self.expected_resolution = resolution
        self._raw_records: list[dict[str, Any]] = []
        self._checks: list[RecordCheck] = []
        self._cell_order: list[str] = []
        self._cell_records: dict[str, list[str]] = {}
        self._canonical_record: dict[str, str] = {}
        self.resolution: int | None = resolution
        self.patrolled: set[str] = set()

        self._ccw_cache: dict[str, list[str]] = {}
        self._edge_cells_cache: dict[str, tuple[str, str]] = {}

        self.lines: dict[str, BoundaryLine] = {}
        self.rings: dict[str, Ring] = {}
        self._edge_ring: dict[str, str] = {}
        self._ring_seq: dict[str, list[str]] = {}
        self._last_change: UpdateResult | None = None

        if records is not None:
            self.add_records(records)

    # ------------------------------------------------------------------ input
    def add_records(self, records: Iterable[Any]) -> HandoffReport:
        """Append original submissions and rebuild the whole handoff."""
        for index, record in enumerate(records):
            record_index = len(self._raw_records) + index
            self._raw_records.append(_normalize_record(record, record_index))
        self._reconcile_records(reset_patrol=True)
        self._rebuild_all()
        return self.build_report()

    def _reconcile_records(self, *, reset_patrol: bool) -> None:
        """Validate/deduplicate raw records and build per-record checks."""
        checks: list[RecordCheck] = []
        cell_order: list[str] = []
        cell_records: dict[str, list[str]] = {}
        canonical_record: dict[str, str] = {}
        resolutions: set[int] = set()

        for raw in self._raw_records:
            record_id = raw['record_id']
            cell = raw['cell']
            source = raw['source']
            lat = raw['lat']
            lng = raw['lng']
            record_res = raw['resolution']

            if cell is None and lat is not None and lng is not None:
                target_res = record_res or self.expected_resolution
                if target_res is None:
                    checks.append(
                        RecordCheck(
                            record_id=record_id,
                            source='latlng',
                            raw_cell=None,
                            lat=lat,
                            lng=lng,
                            resolution=None,
                            status=STATUS_RESOLUTION_MISMATCH,
                            reason_code=STATUS_RESOLUTION_MISMATCH,
                            reason='坐标原件必须指定 H3 分辨率才能反查邻边。',
                        )
                    )
                    continue
                cell = h3.latlng_to_cell(lat, lng, int(target_res))
                raw['cell'] = cell
                source = 'latlng'

            if cell is None or not h3.is_valid_cell(cell):
                checks.append(
                    RecordCheck(
                        record_id=record_id,
                        source=source,
                        raw_cell=raw['cell'],
                        lat=lat,
                        lng=lng,
                        resolution=record_res,
                        status=STATUS_INVALID_CELL,
                        reason_code=STATUS_INVALID_CELL,
                        reason=REASON_TEXT[STATUS_INVALID_CELL],
                    )
                )
                continue

            cell_res = h3.get_resolution(cell)
            if (
                self.expected_resolution is not None
                and cell_res != self.expected_resolution
            ):
                checks.append(
                    RecordCheck(
                        record_id=record_id,
                        source=source,
                        raw_cell=cell,
                        lat=lat,
                        lng=lng,
                        resolution=cell_res,
                        status=STATUS_RESOLUTION_MISMATCH,
                        reason_code=STATUS_RESOLUTION_MISMATCH,
                        reason=(
                            f'{REASON_TEXT[STATUS_RESOLUTION_MISMATCH]} '
                            f'本批分辨率={self.expected_resolution}，原件分辨率={cell_res}。'
                        ),
                    )
                )
                continue

            resolutions.add(cell_res)
            if cell in cell_records:
                cell_records[cell].append(record_id)
                checks.append(
                    RecordCheck(
                        record_id=record_id,
                        source=source,
                        raw_cell=cell,
                        lat=lat,
                        lng=lng,
                        resolution=cell_res,
                        status=STATUS_DUPLICATE,
                        reason_code=STATUS_DUPLICATE,
                        reason=(
                            f'{REASON_TEXT[STATUS_DUPLICATE]} '
                            f'首次提交记录={canonical_record[cell]}。'
                        ),
                        canonical_cell=cell,
                        canonical_record_id=canonical_record[cell],
                    )
                )
                continue

            cell_records[cell] = [record_id]
            canonical_record[cell] = record_id
            cell_order.append(cell)
            checks.append(
                RecordCheck(
                    record_id=record_id,
                    source=source,
                    raw_cell=cell,
                    lat=lat,
                    lng=lng,
                    resolution=cell_res,
                    status=STATUS_PATROL_SOURCE,
                    reason_code=STATUS_PATROL_SOURCE,
                    reason=REASON_TEXT[STATUS_PATROL_SOURCE],
                    canonical_cell=cell,
                    canonical_record_id=record_id,
                )
            )

        self._checks = checks
        self._cell_order = cell_order
        self._cell_records = cell_records
        self._canonical_record = canonical_record
        if self.expected_resolution is not None:
            self.resolution = self.expected_resolution
        elif resolutions:
            self.resolution = max(resolutions)
        if reset_patrol:
            self.patrolled = set(cell_order)

    # ------------------------------------------------------------- topology
    def _order(self, cell: str) -> list[str]:
        return _ccw_order(cell, self._ccw_cache)

    def _edge_cells(self, edge: str) -> tuple[str, str]:
        cached = self._edge_cells_cache.get(edge)
        if cached is None:
            cached = h3.directed_edge_to_cells(edge)
            self._edge_cells_cache[edge] = cached
        return cached

    def _reverse_table(self, cell: str) -> list[dict[str, Any]]:
        table = []
        for position, edge in enumerate(self._order(cell)):
            origin, destination = self._edge_cells(edge)
            table.append(
                {
                    'position': position,
                    'edge_id': edge,
                    'direction': direction_digit(edge),
                    'origin_cell': origin,
                    'neighbor_cell': destination,
                    'neighbor_is_patrolled': destination in self.patrolled,
                    'boundary_line_id': edge if edge in self.lines else None,
                    'ring_id': self._edge_ring.get(edge),
                }
            )
        return table

    def _make_line(self, edge: str) -> BoundaryLine:
        origin, destination = self._edge_cells(edge)
        boundary = h3.directed_edge_to_boundary(edge)
        geometry = [[float(lat), float(lng)] for lat, lng in boundary]
        pieces, cuts = split_at_antimeridian(geometry)
        map_pieces = [
            [[float(lng), float(lat)] for lat, lng in piece] for piece in pieces
        ]
        return BoundaryLine(
            line_id=edge,
            resolution=h3.get_resolution(origin),
            patrol_cell=origin,
            other_cell=destination,
            direction_flow='patrolled_cell -> neighbor_cell (H3 directed edge)',
            length_m=float(h3.edge_length(edge, unit='m')),
            geometry=geometry,
            map_pieces=map_pieces,
            seam_cuts=[[float(lat), float(lng)] for lat, lng in cuts],
            source_record_ids=list(self._cell_records.get(origin, [])),
        )

    def _make_ring(self, sequence: list[str]) -> Ring:
        # Canonical rotation keeps the walk orientation but gives every
        # identical cycle one deterministic start, independent of extraction
        # order (important for incremental local re-chaining).
        sequence = list(canonical_rotation(sequence))
        points: list[list[float]] = []
        for edge in sequence:
            boundary = h3.directed_edge_to_boundary(edge)
            points.extend([[float(lat), float(lng)] for lat, lng in boundary[:-1]])
        first_point = h3.directed_edge_to_boundary(sequence[0])[0]
        geometry = points + [[float(first_point[0]), float(first_point[1])]]

        signed_area = signed_spherical_area_rads(points)
        if signed_area > 0.0:
            kind = RING_OUTER
            direction = DIRECTION_CCW
        else:
            kind = RING_HOLE
            direction = DIRECTION_CW

        sources: list[str] = []
        others: list[str] = []
        for edge in sequence:
            origin, destination = self._edge_cells(edge)
            if origin not in sources:
                sources.append(origin)
            if destination not in others:
                others.append(destination)

        return Ring(
            ring_id=ring_identity(sequence),
            kind=kind,
            direction=direction,
            edge_ids=list(sequence),
            geometry=geometry,
            signed_area_rads2=signed_area,
            area_m2=abs(signed_area) * EARTH_RADIUS_M**2,
            source_cells=sources,
            other_cells=others,
        )

    def _rebuild_all(self) -> None:
        """Rebuild every line and ring from the current patrol set."""
        self.lines = {}
        self.rings = {}
        self._edge_ring = {}
        self._ring_seq = {}

        boundary_edges: list[str] = []
        for cell in self._cell_order:
            for edge in self._order(cell):
                _, destination = self._edge_cells(edge)
                if destination not in self.patrolled:
                    boundary_edges.append(edge)

        cycles = chain_boundary_rings(boundary_edges, self._ccw_cache)
        for sequence in cycles:
            ring = self._make_ring(sequence)
            self.rings[ring.ring_id] = ring
            self._ring_seq[ring.ring_id] = list(ring.edge_ids)
            for position, edge in enumerate(ring.edge_ids):
                line = self._make_line(edge)
                line.ring_id = ring.ring_id
                line.ring_position = position
                self.lines[edge] = line
                self._edge_ring[edge] = ring.ring_id

    def _populate_checks(self) -> None:
        for check in self._checks:
            cell = check.canonical_cell
            if cell is None or not h3.is_valid_cell(cell):
                continue
            check.neighbor_edges = self._reverse_table(cell)
            sourced = [edge for edge in self._order(cell) if edge in self.lines]
            check.line_ids = sourced
            check.ring_ids = sorted(
                {self._edge_ring[edge] for edge in sourced if edge in self._edge_ring}
            )
            # Only the canonical record of a cell gets a verdict recomputed
            # from the current model; duplicate/invalid/mismatch records are
            # terminal and keep their reconciliation status. Recomputing here
            # also makes repeated reports idempotent after incremental toggles.
            if check.canonical_record_id != check.record_id:
                continue
            if cell not in self.patrolled:
                check.status = STATUS_NOT_IN_CURRENT_SET
                check.reason_code = STATUS_NOT_IN_CURRENT_SET
                check.reason = REASON_TEXT[STATUS_NOT_IN_CURRENT_SET]
            elif not sourced:
                check.status = STATUS_INTERIOR_NO_BOUNDARY
                check.reason_code = STATUS_INTERIOR_NO_BOUNDARY
                check.reason = REASON_TEXT[STATUS_INTERIOR_NO_BOUNDARY]
            else:
                check.status = STATUS_PATROL_SOURCE
                check.reason_code = STATUS_PATROL_SOURCE
                check.reason = REASON_TEXT[STATUS_PATROL_SOURCE]

    # ------------------------------------------------------------- reporting
    def build_report(self) -> HandoffReport:
        self._populate_checks()
        ring_order = {
            ring.ring_id: index
            for index, ring in enumerate(
                sorted(
                    self.rings.values(),
                    key=lambda ring: (
                        0 if ring.kind == RING_OUTER else 1,
                        -ring.area_m2,
                        ring.ring_id,
                    ),
                )
            )
        }
        ordered_rings = sorted(
            self.rings.values(),
            key=lambda ring: (
                0 if ring.kind == RING_OUTER else 1,
                -ring.area_m2,
                ring.ring_id,
            ),
        )
        ordered_lines = sorted(
            self.lines.values(),
            key=lambda line: (
                ring_order.get(line.ring_id, len(ring_order)),
                line.ring_position if line.ring_position is not None else 0,
                line.line_id,
            ),
        )
        total_length_m = sum(line.length_m for line in self.lines.values())
        summary = {
            'schema': SCHEMA_VERSION,
            'resolution': self.resolution,
            'submission_records': len(self._raw_records),
            'unique_patrol_cells': len(self.patrolled),
            'duplicate_records': sum(
                check.status == STATUS_DUPLICATE for check in self._checks
            ),
            'invalid_records': sum(
                check.status == STATUS_INVALID_CELL for check in self._checks
            ),
            'resolution_mismatch_records': sum(
                check.status == STATUS_RESOLUTION_MISMATCH for check in self._checks
            ),
            'interior_cells': sum(
                check.status == STATUS_INTERIOR_NO_BOUNDARY for check in self._checks
            ),
            'records_not_in_current_set': sum(
                check.status == STATUS_NOT_IN_CURRENT_SET for check in self._checks
            ),
            'boundary_lines': len(self.lines),
            'rings': len(self.rings),
            'outer_rings': sum(r.kind == RING_OUTER for r in self.rings.values()),
            'hole_rings': sum(r.kind == RING_HOLE for r in self.rings.values()),
            'antimeridian_split_lines': sum(
                bool(line.seam_cuts) for line in self.lines.values()
            ),
            'total_true_length_m': total_length_m,
        }
        return HandoffReport(
            schema=SCHEMA_VERSION,
            resolution=self.resolution,
            records=list(self._checks),
            lines=ordered_lines,
            rings=ordered_rings,
            patrol_cells=list(self._cell_order)
            if set(self._cell_order) == self.patrolled
            else sorted(self.patrolled),
            summary=summary,
            change=self._last_change,
        )

    # --------------------------------------------------------- incremental
    def apply_cell_change(
        self,
        cell: str,
        patrolled: bool,
        record: Any | None = None,
    ) -> UpdateResult:
        """Apply a one-cell handoff and update only incident lines/rings.

        Only the changed cell's five/six directed edges and their reverses
        can change boundary status, because a boundary edge's status depends
        solely on the patrol membership of its two endpoint cells.  Rings not
        touching those edges keep their id, ordered edge sequence and line
        records untouched.
        """
        if not h3.is_valid_cell(cell):
            raise PatrolHandoffError(f'not a valid H3 cell: {cell!r}')
        cell_res = h3.get_resolution(cell)
        if self.resolution is not None and cell_res != self.resolution:
            raise PatrolHandoffError(
                f'cell {cell} resolution {cell_res} '
                f'!= batch resolution {self.resolution}'
            )

        if record is not None:
            self._raw_records.append(
                _normalize_record(record, len(self._raw_records))
            )
            self._reconcile_records(reset_patrol=False)

        already = cell in self.patrolled
        if bool(patrolled) == already:
            result = UpdateResult(
                changed_cell=cell,
                changed=False,
                patrolled=already,
                candidate_edge_ids=[],
                added_line_ids=[],
                removed_line_ids=[],
                unchanged_candidate_line_ids=[],
                rings_unchanged=sorted(self.rings),
                rings_removed=[],
                rings_added=[],
                rings_rewired=[],
                neighbor_cells=[],
            )
            self._last_change = result
            return result

        cell_order = self._order(cell)
        neighbor_cells: list[str] = []
        candidate_edges = set(cell_order)
        for edge in cell_order:
            _, destination = self._edge_cells(edge)
            if destination not in neighbor_cells:
                neighbor_cells.append(destination)
            candidate_edges.add(h3.cells_to_directed_edge(destination, cell))
        candidate_list = sorted(candidate_edges)

        old_ring_ids = {
            self._edge_ring[edge]
            for edge in candidate_list
            if edge in self._edge_ring
        }
        old_ring_seqs = {
            ring_id: list(self._ring_seq[ring_id]) for ring_id in old_ring_ids
        }
        unchanged_ring_ids = [
            ring_id for ring_id in self.rings if ring_id not in old_ring_ids
        ]

        if patrolled:
            self.patrolled.add(cell)
        else:
            self.patrolled.discard(cell)

        added_lines: list[BoundaryLine] = []
        removed_lines: list[BoundaryLine] = []
        unchanged_candidates: list[str] = []
        for edge in candidate_list:
            origin, destination = self._edge_cells(edge)
            is_boundary = origin in self.patrolled and destination not in self.patrolled
            existed = edge in self.lines
            if is_boundary and not existed:
                line = self._make_line(edge)
                self.lines[edge] = line
                added_lines.append(line)
            elif not is_boundary and existed:
                removed_lines.append(self.lines.pop(edge))
            elif is_boundary and existed:
                unchanged_candidates.append(edge)

        # Local ring rebuild pool: full sequences of touched old rings plus
        # every newly added candidate line.  The successor chain is closed
        # inside this pool (proved by the H3 corner topology).
        pool: set[str] = set()
        for sequence in old_ring_seqs.values():
            pool.update(edge for edge in sequence if edge in self.lines)
        pool.update(line.line_id for line in added_lines)

        for ring_id in old_ring_ids:
            self.rings.pop(ring_id, None)
            self._ring_seq.pop(ring_id, None)
            for edge in old_ring_seqs[ring_id]:
                self._edge_ring.pop(edge, None)

        new_cycles = chain_boundary_rings(pool, self._ccw_cache) if pool else []
        new_rings: list[Ring] = []
        for sequence in new_cycles:
            ring = self._make_ring(sequence)
            self.rings[ring.ring_id] = ring
            self._ring_seq[ring.ring_id] = list(ring.edge_ids)
            for position, edge in enumerate(ring.edge_ids):
                self._edge_ring[edge] = ring.ring_id
                line = self.lines.get(edge)
                if line is not None:
                    line.ring_id = ring.ring_id
                    line.ring_position = position
            new_rings.append(ring)

        rewired: list[dict[str, Any]] = []
        for old_id, old_seq in old_ring_seqs.items():
            old_set = set(old_seq)
            for ring in new_rings:
                shared = old_set.intersection(ring.edge_ids)
                if not shared:
                    continue
                new_set = set(ring.edge_ids)
                rewired.append(
                    {
                        'old_ring_id': old_id,
                        'new_ring_id': ring.ring_id,
                        'kind': ring.kind,
                        'direction': ring.direction,
                        'shared_edge_count': len(shared),
                        'removed_edge_ids': sorted(old_set - new_set),
                        'added_edge_ids': sorted(new_set - old_set),
                    }
                )

        result = UpdateResult(
            changed_cell=cell,
            changed=True,
            patrolled=bool(patrolled),
            candidate_edge_ids=candidate_list,
            added_line_ids=[line.line_id for line in added_lines],
            removed_line_ids=[line.line_id for line in removed_lines],
            unchanged_candidate_line_ids=sorted(unchanged_candidates),
            rings_unchanged=sorted(unchanged_ring_ids),
            rings_removed=sorted(old_ring_ids),
            rings_added=[ring.ring_id for ring in new_rings],
            rings_rewired=rewired,
            neighbor_cells=neighbor_cells,
        )
        self._last_change = result
        return result


def build_handoff(
    records: Iterable[Any],
    resolution: int | None = None,
) -> HandoffReport:
    """Convenience entry point: build a complete handoff report."""
    return PatrolHandoff(records, resolution=resolution).build_report()
