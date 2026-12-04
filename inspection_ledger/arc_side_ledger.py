"""Directed inspection arc × inspection zones: left/right attribution ledger.

Two independent TopoJSON files are consumed:

* an arc topology holding one or more directed patrol arc references (a negative
  arc index ``~i`` is the TopoJSON reverse reference of shared arc ``i``);
* a zone topology holding patrol polygons that may overlap and may contain holes.

Both files share one planar coordinate system but choose their own quantization
grid (``transform.scale`` / ``transform.translate``).  Each topology is
dequantized with its own transform before any geometry comparison.

For every referenced arc the module:

1. collects every exact switch point along the arc -- arc vertices, intersections
   with every zone/hole ring edge, coincident-run endpoints and ring vertices
   on the arc;
2. splits the arc into positive-length elementary segments between consecutive
   switch points (single-point contacts are emitted to a separate contacts
   table and are never turned into coverage segments);
3. classifies each elementary segment against every zone with exact topology:
     - segment midpoint strictly inside a zone polygon -> the arc passes through
       the zone interior, so the zone is attributed on BOTH sides;
     - segment coincides with a ring edge (grazing) -> ring orientation (signed
       area) decides which side the ring interior lies on; an exterior ring's
       interior is the zone material side, a hole ring's interior is the void so
       the zone material is on the opposite side; the arc reference direction
       (same/opposite to the ring edge) maps that side to arc-left/arc-right;
     - otherwise the zone is absent on both sides.

No fixed-width parallel road or offset probe is used, so arbitrarily narrow
zones are handled by the same predicates.

Outputs (``--outdir``, default ``output/`` next to this file):
  ledger.csv      one row per segment per arc reference (flat, machine readable)
  contacts.csv    one row per switch / single-point contact
  ledger.json     full structured result incl. zone/ring catalog and metadata
  对照台账.md      Chinese human-readable ledger

Usage:
  python arc_side_ledger.py
  python arc_side_ledger.py --arcs a.topojson --zones z.topojson \
      --arc ARC-01 ARC-01-REV --outdir out
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

HERE = Path(__file__).resolve().parent

# Clustering tolerance for switch positions measured in arc-length units.
# Far below any genuine feature width in the task; only absorbs float noise
# when the same physical point is reached through different edge pairings.
CLUSTER_REL = 1e-12
CLUSTER_ABS = 1e-12
COLLINEAR_REL = 1e-12


# ---------------------------------------------------------------------------
# TopoJSON decoding
# ---------------------------------------------------------------------------


def load_topology(path: str | Path) -> dict[str, Any]:
    topo = json.loads(Path(path).read_text(encoding="utf-8"))
    if topo.get("type") != "Topology" or "arcs" not in topo:
        raise ValueError(f"{path} is not a TopoJSON topology (missing 'arcs')")
    return topo


def decode_arcs(topo: dict[str, Any]) -> list[list[tuple[float, float]]]:
    """Delta-decode arcs and apply this topology's own quantization transform."""
    transform = topo.get("transform")
    scale = transform.get("scale") if transform else None
    translate = transform.get("translate") if transform else None
    decoded: list[list[tuple[float, float]]] = []
    for raw_arc in topo["arcs"]:
        acc_x = acc_y = 0
        points: list[tuple[float, float]] = []
        for dx, dy in raw_arc:
            acc_x += int(dx)
            acc_y += int(dy)
            if scale is not None and translate is not None:
                x = acc_x * float(scale[0]) + float(translate[0])
                y = acc_y * float(scale[1]) + float(translate[1])
            else:
                x, y = float(acc_x), float(acc_y)
            points.append((x, y))
        decoded.append(points)
    return decoded


def resolve_arc_ref(
    decoded_arcs: list[list[tuple[float, float]]], ref: int
) -> tuple[list[tuple[float, float]], int, bool]:
    """Resolve one TopoJSON arc index reference.

    ``ref >= 0`` references arc ``ref`` forward; ``ref < 0`` is the bitwise
    complement ``~i`` referencing arc ``i`` in reverse traversal.
    """
    if ref >= 0:
        return list(decoded_arcs[ref]), ref, False
    arc_index = ~ref
    return list(reversed(decoded_arcs[arc_index])), arc_index, True


def concat_arc_refs(
    decoded_arcs: list[list[tuple[float, float]]], refs: list[int]
) -> list[tuple[float, float]]:
    """Concatenate arc references that form one LineString or one ring."""
    points: list[tuple[float, float]] = []
    for ref in refs:
        arc_points, _, _ = resolve_arc_ref(decoded_arcs, ref)
        if points and arc_points and points[-1] == arc_points[0]:
            points.extend(arc_points[1:])
        else:
            points.extend(arc_points)
    return points


def iter_geometry_objects(topo: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield every geometry object inside a TopoJSON topology's objects."""
    for obj in topo.get("objects", {}).values():
        yield from _iter_geometry(obj)


def _iter_geometry(obj: dict[str, Any] | None) -> Iterator[dict[str, Any]]:
    if not obj:
        return
    gtype = obj.get("type")
    if gtype == "GeometryCollection":
        for child in obj.get("geometries", []):
            yield from _iter_geometry(child)
    elif gtype == "Feature":
        geometry = obj.get("geometry") or {}
        feature_props = obj.get("properties") or {}
        if geometry:
            merged = dict(geometry)
            merged.setdefault("properties", feature_props)
            if "id" in obj:
                merged.setdefault("id", obj["id"])
            yield merged
    else:
        yield obj


def _ensure_closed(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(points) >= 2 and points[0] != points[-1]:
        return [*points, points[0]]
    return points


def signed_area(points: list[tuple[float, float]]) -> float:
    total = 0.0
    for (x0, y0), (x1, y1) in pairwise(points):
        total += x0 * y1 - x1 * y0
    return total / 2.0


# ---------------------------------------------------------------------------
# Domain model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Ring:
    ring_id: str
    zone_id: str
    role: str  # "outer" or "hole"
    coords: tuple[tuple[float, float], ...]
    area: float

    @property
    def is_ccw(self) -> bool:
        return self.area > 0.0


@dataclass
class Zone:
    zone_id: str
    name: str
    responsible_unit: str
    rings: list[Ring]
    polygon: Polygon


@dataclass
class ArcReference:
    ref_id: str
    properties: dict[str, Any]
    points: list[tuple[float, float]]
    arc_refs: list[int]
    direction: str


@dataclass
class BreakPoint:
    s: float
    x: float
    y: float
    events: list[dict[str, str]] = field(default_factory=list)


@dataclass
class SegmentRow:
    seg_no: int
    s0: float
    s1: float
    t0: float
    t1: float
    x0: float
    y0: float
    x1: float
    y1: float
    length: float
    left_zone_ids: list[str]
    right_zone_ids: list[str]
    left_hole_ids: list[str]
    right_hole_ids: list[str]
    ring_sides: list[dict[str, str]]
    basis: list[str]


@dataclass
class QueryResult:
    ref_id: str
    direction: str
    traversal: str
    properties: dict[str, Any]
    length: float
    segments: list[SegmentRow]
    contacts: list[dict[str, Any]]
    breaks: list[BreakPoint]


# ---------------------------------------------------------------------------
# Parsing the two topologies into domain objects
# ---------------------------------------------------------------------------


def build_zones(
    topo: dict[str, Any], decoded_arcs: list[list[tuple[float, float]]]
) -> list[Zone]:
    zones: list[Zone] = []
    zone_index = 0
    for geom in iter_geometry_objects(topo):
        gtype = geom.get("type")
        if gtype not in ("Polygon", "MultiPolygon") or "arcs" not in geom:
            continue
        zone_index += 1
        props = geom.get("properties") or {}
        zone_id = str(geom.get("id") or props.get("id") or f"ZONE-{zone_index:02d}")
        name = str(props.get("name") or zone_id)
        unit = str(props.get("responsible_unit") or props.get("unit") or "")
        ring_id_meta = props.get("ring_ids") or []
        ring_role_meta = props.get("ring_roles") or []

        if gtype == "Polygon":
            polygon_ring_refs: list[list[list[int]]] = [geom["arcs"]]
        else:
            polygon_ring_refs = geom["arcs"]

        for poly_index, ring_refs in enumerate(polygon_ring_refs):
            ring_points = [
                concat_arc_refs(decoded_arcs, ring_ref) for ring_ref in ring_refs
            ]
            rings: list[Ring] = []
            for ring_index, raw_points in enumerate(ring_points):
                coords = tuple(
                    _ensure_closed([(float(x), float(y)) for x, y in raw_points])
                )
                role = "outer" if ring_index == 0 else "hole"
                if ring_index < len(ring_role_meta):
                    role = str(ring_role_meta[ring_index])
                if ring_index < len(ring_id_meta):
                    ring_id = str(ring_id_meta[ring_index])
                elif ring_index == 0:
                    ring_id = f"{zone_id}-OUT"
                else:
                    ring_id = f"{zone_id}-H{ring_index}"
                rings.append(
                    Ring(ring_id, zone_id, role, coords, signed_area(list(coords)))
                )

            exterior = list(rings[0].coords)
            holes = [list(ring.coords) for ring in rings[1:]]
            polygon = Polygon(exterior, holes)
            if not polygon.is_valid:
                raise ValueError(
                    f"zone {zone_id} produced an invalid polygon after dequantization"
                )

            suffix = f"#P{poly_index + 1}" if len(polygon_ring_refs) > 1 else ""
            zones.append(
                Zone(
                    zone_id=f"{zone_id}{suffix}",
                    name=f"{name}{suffix}",
                    responsible_unit=unit,
                    rings=rings,
                    polygon=polygon,
                )
            )
    return zones


def build_arc_references(
    topo: dict[str, Any], decoded_arcs: list[list[tuple[float, float]]]
) -> list[ArcReference]:
    references: list[ArcReference] = []
    line_index = 0
    for geom in iter_geometry_objects(topo):
        gtype = geom.get("type")
        props = geom.get("properties") or {}
        if gtype == "LineString" and "arcs" in geom:
            line_index += 1
            ref_id = str(geom.get("id") or props.get("id") or f"ARC-{line_index:02d}")
            refs = [int(r) for r in geom["arcs"]]
            points = [
                (float(x), float(y)) for x, y in concat_arc_refs(decoded_arcs, refs)
            ]
            direction = str(
                props.get("direction")
                or ("reverse" if any(r < 0 for r in refs) else "forward")
            )
            references.append(
                ArcReference(ref_id, dict(props), points, refs, direction)
            )
        elif gtype == "MultiLineString" and "arcs" in geom:
            for line_index_in_multi, refs in enumerate(geom["arcs"]):
                line_index += 1
                ref_id = f"{geom.get('id') or props.get('id') or f'ARC-{line_index:02d}'}#L{line_index_in_multi + 1}"
                refs = [int(r) for r in refs]
                points = [
                    (float(x), float(y)) for x, y in concat_arc_refs(decoded_arcs, refs)
                ]
                direction = str(
                    props.get("direction")
                    or ("reverse" if any(r < 0 for r in refs) else "forward")
                )
                references.append(
                    ArcReference(ref_id, dict(props), points, refs, direction)
                )
    return references


# ---------------------------------------------------------------------------
# Arc path parameterization and switch-point extraction
# ---------------------------------------------------------------------------


class ArcPath:
    def __init__(self, points: list[tuple[float, float]]):
        if len(points) < 2:
            raise ValueError("arc reference must contain at least two points")
        self.points = points
        self.cumulative = [0.0]
        for (x0, y0), (x1, y1) in pairwise(points):
            self.cumulative.append(self.cumulative[-1] + math.hypot(x1 - x0, y1 - y0))
        self.length = self.cumulative[-1]

    def point_at(self, s: float) -> tuple[float, float]:
        s = min(max(s, 0.0), self.length)
        edge = bisect.bisect_right(self.cumulative, s) - 1
        edge = min(edge, len(self.points) - 2)
        segment_length = self.cumulative[edge + 1] - self.cumulative[edge]
        fraction = (
            0.0
            if segment_length == 0.0
            else (s - self.cumulative[edge]) / segment_length
        )
        x0, y0 = self.points[edge]
        x1, y1 = self.points[edge + 1]
        return (x0 + (x1 - x0) * fraction, y0 + (y1 - y0) * fraction)


def _shapely_parts(geometry: BaseGeometry) -> Iterator[BaseGeometry]:
    if geometry.geom_type in ("Point", "LineString"):
        yield geometry
    elif hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from _shapely_parts(part)


def _event(ring: Ring, kind: str) -> dict[str, str]:
    return {
        "zone_id": ring.zone_id,
        "ring_id": ring.ring_id,
        "role": ring.role,
        "kind": kind,
    }


def _collect_edge_raw_events(
    path: ArcPath,
    edge_index: int,
    arc_edge: LineString,
    zones: list[Zone],
) -> list[tuple[float, float, float, dict[str, str] | None]]:
    """Raw switch events produced by one straight arc edge against all rings."""
    raw: list[tuple[float, float, float, dict[str, str] | None]] = []
    for zone in zones:
        for ring in zone.rings:
            coords = ring.coords
            for ring_edge_index in range(len(coords) - 1):
                e0 = coords[ring_edge_index]
                e1 = coords[ring_edge_index + 1]
                ring_edge = LineString([e0, e1])

                intersection = arc_edge.intersection(ring_edge)
                if not intersection.is_empty:
                    for part in _shapely_parts(intersection):
                        if part.geom_type == "Point":
                            s = path.cumulative[edge_index] + arc_edge.project(part)
                            raw.append(
                                (
                                    s,
                                    part.x,
                                    part.y,
                                    _event(ring, "boundary-intersection"),
                                )
                            )
                        elif part.geom_type == "LineString":
                            # Collinear overlap: both endpoints are switches.
                            for coord in part.coords:
                                point = Point(coord)
                                s = path.cumulative[edge_index] + arc_edge.project(
                                    point
                                )
                                raw.append(
                                    (
                                        s,
                                        coord[0],
                                        coord[1],
                                        _event(ring, "coincident-overlap-end"),
                                    )
                                )

                # Every ring vertex lying on this arc edge is a contact.
                vertex = Point(e0)
                if arc_edge.covers(vertex):
                    s = path.cumulative[edge_index] + arc_edge.project(vertex)
                    raw.append((s, e0[0], e0[1], _event(ring, "ring-vertex-on-arc")))
    return raw


def find_break_points(path: ArcPath, zones: list[Zone]) -> list[BreakPoint]:
    """Collect and cluster every exact switch position along the arc."""
    tolerance = max(CLUSTER_ABS, CLUSTER_REL * max(1.0, path.length))
    raw: list[tuple[float, float, float, dict[str, str] | None]] = []

    # Arc vertices are always switches (direction change / reference structure).
    for index, (x, y) in enumerate(path.points):
        raw.append(
            (path.cumulative[index], x, y, {"kind": "arc-vertex", "ring_id": ""})
        )

    for edge_index in range(len(path.points) - 1):
        a = path.points[edge_index]
        b = path.points[edge_index + 1]
        arc_edge = LineString([a, b])
        raw.extend(_collect_edge_raw_events(path, edge_index, arc_edge, zones))

    raw.sort(key=lambda item: item[0])

    clusters: list[list[tuple[float, float, float, dict[str, str] | None]]] = []
    for item in raw:
        if clusters and item[0] - clusters[-1][-1][0] <= tolerance:
            clusters[-1].append(item)
        else:
            clusters.append([item])

    breaks: list[BreakPoint] = []
    for cluster in clusters:
        s_rep = sum(item[0] for item in cluster) / len(cluster)
        x_rep, y_rep = path.point_at(s_rep)
        events: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for _, _, _, event in cluster:
            if event is None:
                continue
            key = (
                event.get("zone_id", ""),
                event.get("ring_id", ""),
                event.get("kind", ""),
            )
            if key not in seen:
                seen.add(key)
                events.append(event)

        # Annotate the representative point with every ring passing through it,
        # including rings whose edge overlaps the arc through this point but
        # whose own intersection endpoints lie elsewhere (e.g. a corner of one
        # zone touching the middle of another zone's ring edge).
        point = Point(x_rep, y_rep)
        for zone in zones:
            for ring in zone.rings:
                if LineString(ring.coords).covers(point):
                    event = _event(ring, "ring-boundary-pass-through")
                    key = (event["zone_id"], event["ring_id"], event["kind"])
                    if key not in seen:
                        seen.add(key)
                        events.append(event)

        breaks.append(BreakPoint(s=s_rep, x=x_rep, y=y_rep, events=events))

    return breaks


# ---------------------------------------------------------------------------
# Exact left/right classification of one elementary segment
# ---------------------------------------------------------------------------


def _ordered_unique(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def classify_segment(
    p0: tuple[float, float],
    p1: tuple[float, float],
    zones: list[Zone],
) -> tuple[list[str], list[str], list[str], list[str], list[dict[str, str]], list[str]]:
    """Return left zones, right zones, left hole ids, right hole ids, ring detail, basis."""
    ax = p1[0] - p0[0]
    ay = p1[1] - p0[1]
    arc_length = math.hypot(ax, ay)
    midpoint = Point((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)

    left_zones: list[str] = []
    right_zones: list[str] = []
    left_holes: list[str] = []
    right_holes: list[str] = []
    ring_sides: list[dict[str, str]] = []
    basis: list[str] = []

    collinear_tol = COLLINEAR_REL * max(1.0, arc_length)

    for zone in zones:
        polygon = zone.polygon

        if polygon.contains(midpoint):
            # The arc runs through the zone's interior: material is on both sides.
            left_zones.append(zone.zone_id)
            right_zones.append(zone.zone_id)
            basis.append(f"{zone.zone_id}:弧段穿过区内部(两侧均归属)")
            continue

        if not polygon.covers(midpoint):
            # Midpoint is strictly outside this zone and no boundary coincides.
            continue

        # Midpoint sits on the zone boundary: the elementary segment must coincide
        # with one or more ring edges (all crossings were split at break points).
        for ring in zone.rings:
            coords = ring.coords
            for edge_index in range(len(coords) - 1):
                e0 = coords[edge_index]
                e1 = coords[edge_index + 1]
                rx = e1[0] - e0[0]
                ry = e1[1] - e0[1]
                ring_length = math.hypot(rx, ry)
                cross = ax * ry - ay * rx
                if abs(cross) > collinear_tol * max(1.0, ring_length):
                    continue  # not a collinear grazing edge
                if not LineString([e0, e1]).covers(midpoint):
                    continue

                dot = ax * rx + ay * ry
                same_direction = dot >= 0.0
                # For a ring stored in CCW order its enclosed interior is on the
                # LEFT of each directed edge; CW rings (typical holes) have it on
                # the RIGHT.
                ring_interior_left_of_edge = ring.is_ccw
                # Reverse the mapping when the arc reference traverses the shared
                # edge opposite to the ring's stored direction.
                ring_interior_left_of_arc = (
                    ring_interior_left_of_edge
                    if same_direction
                    else not ring_interior_left_of_edge
                )
                void_side = "left" if ring_interior_left_of_arc else "right"

                if ring.role == "hole":
                    # The ring encloses the hole VOID; zone material is opposite.
                    material_left = not ring_interior_left_of_arc
                    if void_side == "left":
                        left_holes.append(ring.ring_id)
                    else:
                        right_holes.append(ring.ring_id)
                else:
                    material_left = ring_interior_left_of_arc

                ring_sides.append(
                    {
                        "zone_id": zone.zone_id,
                        "ring_id": ring.ring_id,
                        "role": ring.role,
                        "ring_orientation": "CCW" if ring.is_ccw else "CW",
                        "arc_vs_ring": "same" if same_direction else "reversed",
                        "ring_interior_side_on_arc": void_side,
                        "material_side_on_arc": "left" if material_left else "right",
                    }
                )

                if material_left:
                    left_zones.append(zone.zone_id)
                else:
                    right_zones.append(zone.zone_id)

                relation = (
                    "洞环擦边(实体在对侧)"
                    if ring.role == "hole"
                    else "外环擦边(实体在内侧)"
                )
                basis.append(
                    f"{zone.zone_id}:{relation}于{ring.ring_id}"
                    f"[{'同向' if same_direction else '反向'};实体在弧{'左' if material_left else '右'}侧]"
                )

    return (
        _ordered_unique(left_zones),
        _ordered_unique(right_zones),
        _ordered_unique(left_holes),
        _ordered_unique(right_holes),
        ring_sides,
        _ordered_unique(basis),
    )


# ---------------------------------------------------------------------------
# Analysis of one arc reference
# ---------------------------------------------------------------------------


def contact_nature(break_point: BreakPoint, path: ArcPath) -> str:
    kinds = {event.get("kind", "") for event in break_point.events}
    ring_refs = [e for e in break_point.events if e.get("ring_id")]
    is_endpoint = (
        abs(break_point.s) <= CLUSTER_ABS
        or abs(break_point.s - path.length) <= CLUSTER_ABS
    )
    tags: list[str] = []
    if is_endpoint and ring_refs:
        tags.append("弧端点与区边界接触")
    if "ring-vertex-on-arc" in kinds:
        tags.append("环角点落在弧上")
    if "coincident-overlap-end" in kinds:
        tags.append("重合擦边段端点")
    if "boundary-intersection" in kinds:
        tags.append("边界相交点")
    if "ring-boundary-pass-through" in kinds and not (
        "ring-vertex-on-arc" in kinds or "coincident-overlap-end" in kinds
    ):
        tags.append("环边经过该点")
    if len({(e["zone_id"], e["ring_id"]) for e in ring_refs}) > 1:
        tags.append("多环/多区交接")
    return "；".join(tags) if tags else "弧上切换点"


def analyze_reference(ref: ArcReference, zones: list[Zone]) -> QueryResult:
    path = ArcPath(ref.points)
    breaks = find_break_points(path, zones)

    segments: list[SegmentRow] = []
    for index in range(len(breaks) - 1):
        b0 = breaks[index]
        b1 = breaks[index + 1]
        if b1.s - b0.s <= max(CLUSTER_ABS, CLUSTER_REL * max(1.0, path.length)):
            continue  # zero-length / duplicated switch: never a coverage segment
        left_zones, right_zones, left_holes, right_holes, ring_sides, basis = (
            classify_segment((b0.x, b0.y), (b1.x, b1.y), zones)
        )
        segments.append(
            SegmentRow(
                seg_no=len(segments) + 1,
                s0=round(b0.s, 12),
                s1=round(b1.s, 12),
                t0=b0.s / path.length if path.length else 0.0,
                t1=b1.s / path.length if path.length else 0.0,
                x0=round(b0.x, 12),
                y0=round(b0.y, 12),
                x1=round(b1.x, 12),
                y1=round(b1.y, 12),
                length=round(b1.s - b0.s, 12),
                left_zone_ids=left_zones,
                right_zone_ids=right_zones,
                left_hole_ids=left_holes,
                right_hole_ids=right_holes,
                ring_sides=ring_sides,
                basis=basis,
            )
        )

    contacts: list[dict[str, Any]] = []
    for order, break_point in enumerate(breaks, start=1):
        ring_refs: list[str] = []
        seen_rings: set[tuple[str, str]] = set()
        for event in break_point.events:
            if not event.get("ring_id"):
                continue
            ring_key = (event["zone_id"], event["ring_id"])
            if ring_key in seen_rings:
                continue
            seen_rings.add(ring_key)
            ring_refs.append(f"{event['zone_id']}/{event['ring_id']}/{event['role']}")
        is_endpoint = (
            abs(break_point.s) <= CLUSTER_ABS
            or abs(break_point.s - path.length) <= CLUSTER_ABS
        )
        contacts.append(
            {
                "order": order,
                "reference_id": ref.ref_id,
                "direction": ref.direction,
                "x": round(break_point.x, 12),
                "y": round(break_point.y, 12),
                "arc_s": round(break_point.s, 12),
                "arc_t": round(break_point.s / path.length if path.length else 0.0, 12),
                "is_arc_endpoint": is_endpoint,
                "nature": contact_nature(break_point, path),
                "refs": ring_refs,
                "review_required": bool(ring_refs),
                "disposition": "单点接触/切换位置，留查验；不登记为覆盖段"
                if ring_refs
                else "弧自身节点",
            }
        )

    traversal = ref.properties.get("traversal")
    if not traversal:
        traversal = f"({ref.points[0][0]:g},{ref.points[0][1]:g}) -> ({ref.points[-1][0]:g},{ref.points[-1][1]:g})"

    return QueryResult(
        ref_id=ref.ref_id,
        direction=ref.direction,
        traversal=str(traversal),
        properties=ref.properties,
        length=round(path.length, 12),
        segments=segments,
        contacts=contacts,
        breaks=breaks,
    )


# ---------------------------------------------------------------------------
# Ledger assembly and serialization
# ---------------------------------------------------------------------------


def build_ledger(
    arcs_path: str | Path,
    zones_path: str | Path,
    arc_ids: list[str] | None = None,
) -> dict[str, Any]:
    arcs_topo = load_topology(arcs_path)
    zones_topo = load_topology(zones_path)
    arcs_decoded = decode_arcs(arcs_topo)
    zones_decoded = decode_arcs(zones_topo)

    zones = build_zones(zones_topo, zones_decoded)
    references = build_arc_references(arcs_topo, arcs_decoded)

    if arc_ids:
        wanted = set(arc_ids)
        references = [ref for ref in references if ref.ref_id in wanted]
        if not references:
            available = [
                ref.ref_id for ref in build_arc_references(arcs_topo, arcs_decoded)
            ]
            raise KeyError(
                f"no arc reference matching {arc_ids}; available: {available}"
            )

    queries = [analyze_reference(ref, zones) for ref in references]

    return {
        "task_id": "GSB1109-PERSONAL-59494",
        "title": "管网有向巡查弧左右归属对照台账",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "coordinate_system": "两份 TopoJSON 按各自 transform 反量化后的同一平面坐标",
        "inputs": {
            "arcs_topojson": str(Path(arcs_path).resolve()),
            "zones_topojson": str(Path(zones_path).resolve()),
            "arc_quantization": arcs_topo.get("transform"),
            "zone_quantization": zones_topo.get("transform"),
        },
        "zone_catalog": [
            {
                "zone_id": zone.zone_id,
                "name": zone.name,
                "responsible_unit": zone.responsible_unit,
                "rings": [
                    {
                        "ring_id": ring.ring_id,
                        "role": ring.role,
                        "orientation": "CCW" if ring.is_ccw else "CW",
                        "signed_area": round(ring.area, 12),
                    }
                    for ring in zone.rings
                ],
            }
            for zone in zones
        ],
        "queries": [_query_to_dict(query) for query in queries],
    }


def _query_to_dict(query: QueryResult) -> dict[str, Any]:
    return {
        "reference_id": query.ref_id,
        "direction": query.direction,
        "traversal": query.traversal,
        "properties": query.properties,
        "arc_length": query.length,
        "segments": [_segment_to_dict(seg) for seg in query.segments],
        "contacts": query.contacts,
    }


def _segment_to_dict(seg: SegmentRow) -> dict[str, Any]:
    return {
        "seg_no": seg.seg_no,
        "s_start": seg.s0,
        "s_end": seg.s1,
        "t_start": round(seg.t0, 12),
        "t_end": round(seg.t1, 12),
        "x_start": seg.x0,
        "y_start": seg.y0,
        "x_end": seg.x1,
        "y_end": seg.y1,
        "length": seg.length,
        "left_zone_ids": seg.left_zone_ids,
        "right_zone_ids": seg.right_zone_ids,
        "left_hole_ids": seg.left_hole_ids,
        "right_hole_ids": seg.right_hole_ids,
        "ring_sides": seg.ring_sides,
        "basis": seg.basis,
    }


SEGMENT_CSV_FIELDS = [
    "reference_id",
    "direction",
    "seg_no",
    "s_start",
    "s_end",
    "t_start",
    "t_end",
    "x_start",
    "y_start",
    "x_end",
    "y_end",
    "length",
    "left_zone_ids",
    "right_zone_ids",
    "left_hole_ids",
    "right_hole_ids",
    "ring_sides",
    "basis",
]

CONTACT_CSV_FIELDS = [
    "reference_id",
    "direction",
    "order",
    "x",
    "y",
    "arc_s",
    "arc_t",
    "is_arc_endpoint",
    "nature",
    "refs",
    "review_required",
    "disposition",
]


def write_csvs(ledger: dict[str, Any], outdir: Path) -> None:
    outdir.mkdir(parents=True, exist_ok=True)

    with (outdir / "ledger.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SEGMENT_CSV_FIELDS)
        writer.writeheader()
        for query in ledger["queries"]:
            for seg in query["segments"]:
                row = {
                    "reference_id": query["reference_id"],
                    "direction": query["direction"],
                    **{key: seg[key] for key in SEGMENT_CSV_FIELDS if key in seg},
                }
                row["left_zone_ids"] = "|".join(seg["left_zone_ids"])
                row["right_zone_ids"] = "|".join(seg["right_zone_ids"])
                row["left_hole_ids"] = "|".join(seg["left_hole_ids"])
                row["right_hole_ids"] = "|".join(seg["right_hole_ids"])
                row["ring_sides"] = ";".join(
                    f"{item['ring_id']}:{item['material_side_on_arc']}"
                    for item in seg["ring_sides"]
                )
                row["basis"] = "；".join(seg["basis"])
                writer.writerow(row)

    with (outdir / "contacts.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=CONTACT_CSV_FIELDS)
        writer.writeheader()
        for query in ledger["queries"]:
            for contact in query["contacts"]:
                row = dict(contact)
                row["refs"] = ";".join(contact["refs"])
                writer.writerow({key: row.get(key, "") for key in CONTACT_CSV_FIELDS})


def render_markdown(ledger: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# 管网有向巡查弧 · 左右归属对照台账")
    lines.append("")
    lines.append(f"- 任务编号：`{ledger['task_id']}`")
    lines.append(f"- 坐标基准：{ledger['coordinate_system']}")
    arcs_q = ledger["inputs"]["arc_quantization"]
    zones_q = ledger["inputs"]["zone_quantization"]
    lines.append(
        "- 量化网格（各自独立反量化）：巡查弧 "
        f"`scale={arcs_q['scale']} translate={arcs_q['translate']}`；"
        f"巡查区 `scale={zones_q['scale']} translate={zones_q['translate']}`"
    )
    lines.append(f"- 生成时间（UTC）：{ledger['generated_at']}")
    lines.append("")

    lines.append("## 巡查区与环编号目录（区、洞均可回查）")
    lines.append("")
    lines.append("| 区编号 | 名称 | 负责单位 | 环编号 | 角色 | 绕行方向 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for zone in ledger["zone_catalog"]:
        for ring in zone["rings"]:
            role_zh = "外框" if ring["role"] == "outer" else "洞"
            lines.append(
                f"| `{zone['zone_id']}` | {zone['name']} | {zone['responsible_unit'] or '—'} "
                f"| `{ring['ring_id']}` | {role_zh} | {ring['orientation']} |"
            )
    lines.append("")

    for query in ledger["queries"]:
        direction_zh = (
            "原引用方向（正向）"
            if query["direction"] == "forward"
            else "同一弧的反向引用"
        )
        lines.append(f"## 查询 `{query['reference_id']}` — {direction_zh}")
        lines.append("")
        lines.append(
            f"走向：`{query['traversal']}`；弧长合计 `{query['arc_length']:g}`。"
        )
        if query["properties"].get("reverse_reference_of"):
            lines.append(
                f"反向引用对应原弧 `{query['properties']['reverse_reference_of']}`；"
                "段的先后顺序与左右栏均随引用方向反转，区/洞编号不变。"
            )
        lines.append("")
        lines.append("### 分段左右归属（按该引用方向排序）")
        lines.append("")
        lines.append(
            "| 段序 | 原弧上的精确段位置 | 弧长区间 s（t） | 左栏：负责单位/区 | 右栏：负责单位/区 | 洞与擦边依据 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- |")
        zone_name = {z["zone_id"]: z["name"] for z in ledger["zone_catalog"]}
        for seg in query["segments"]:
            position = (
                f"({seg['x_start']:g},{seg['y_start']:g}) → "
                f"({seg['x_end']:g},{seg['y_end']:g})"
            )
            arc_range = (
                f"[{seg['s_start']:g}, {seg['s_end']:g}]"
                f"（t {seg['t_start']:.4f}–{seg['t_end']:.4f}，长 {seg['length']:g}）"
            )
            left_cell = _side_cell(
                seg["left_zone_ids"], seg["left_hole_ids"], zone_name
            )
            right_cell = _side_cell(
                seg["right_zone_ids"], seg["right_hole_ids"], zone_name
            )
            basis = "<br>".join(seg["basis"]) if seg["basis"] else "—"
            lines.append(
                f"| {seg['seg_no']} | {position} | {arc_range} | {left_cell} | {right_cell} | {basis} |"
            )
        lines.append("")

        lines.append("### 切换处精确位置与单点接触（留查验，不写成覆盖段）")
        lines.append("")
        lines.append(
            "| 序 | 原弧精确位置 (x, y) | 沿本引用弧长 s / 归一化 t | 性质 | 涉及区/环编号 | 处置 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for contact in query["contacts"]:
            if not contact["review_required"] and contact["nature"] == "弧上切换点":
                continue
            refs = "<br>".join(f"`{ref}`" for ref in contact["refs"]) or "—"
            lines.append(
                f"| {contact['order']} | ({contact['x']:g}, {contact['y']:g}) "
                f"| s={contact['arc_s']:g}，t={contact['arc_t']:.4f} "
                f"| {contact['nature']} | {refs} | {contact['disposition']} |"
            )
        lines.append("")

    lines.append("## 判据说明")
    lines.append("")
    lines.append(
        "- 左右一律按**当前引用方向**判定：沿引用走向，左手侧为左栏、右手侧为右栏；反向引用时段序与左右同时反转。"
    )
    lines.append(
        "- 弧从区内部穿过时，该区在左右两栏均出现；弧与区/洞边界擦边重合时，只按环的实体侧归属（洞环的环内是虚空，实体在对侧）。"
    )
    lines.append(
        "- 巡查区重叠时同栏并列多个区编号；洞不产生负责单位，但洞编号（如 `A-H1`）随段保留以便回查。"
    )
    lines.append(
        "- 所有切换点均给原弧坐标与弧长参数；单点接触只列入接触表供查验，不生成零长度覆盖段。"
    )
    lines.append(
        "- 判定基于精确拓扑（环绕行方向 + 交点切分），未使用固定宽度平行路或偏移探针，极窄两侧区同样适用。"
    )
    lines.append("")
    return "\n".join(lines)


def _side_cell(
    zone_ids: list[str], hole_ids: list[str], zone_name: dict[str, str]
) -> str:
    parts: list[str] = []
    for zone_id in zone_ids:
        parts.append(f"`{zone_id}` {zone_name.get(zone_id, '')}".strip())
    if not parts:
        if hole_ids:
            parts.append(
                "无巡查区（邻接洞虚空："
                + "、".join(f"`{hid}`" for hid in hole_ids)
                + "）"
            )
        else:
            parts.append("—（无巡查区）")
    if hole_ids and zone_ids:
        parts.append("同侧重合洞：" + "、".join(f"`{hid}`" for hid in hole_ids))
    return "<br>".join(parts)


def write_ledger_files(ledger: dict[str, Any], outdir: str | Path) -> list[Path]:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "ledger.json"
    json_path.write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    write_csvs(ledger, out)
    md_path = out / "对照台账.md"
    md_path.write_text(render_markdown(ledger), encoding="utf-8")
    return [json_path, out / "ledger.csv", out / "contacts.csv", md_path]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the directed-arc left/right attribution ledger."
    )
    parser.add_argument(
        "--arcs",
        default=str(HERE / "inspection_arcs.topojson"),
        help="arc TopoJSON path",
    )
    parser.add_argument(
        "--zones",
        default=str(HERE / "inspection_zones.topojson"),
        help="zone TopoJSON path",
    )
    parser.add_argument(
        "--arc",
        action="append",
        default=None,
        help="arc reference id to query (repeatable); default: every LineString reference",
    )
    parser.add_argument(
        "--outdir", default=str(HERE / "output"), help="output directory"
    )
    args = parser.parse_args(argv)

    ledger = build_ledger(args.arcs, args.zones, args.arc)
    paths = write_ledger_files(ledger, args.outdir)
    for path in paths:
        print(f"wrote {path}")
    for query in ledger["queries"]:
        print(
            f"\n[{query['reference_id']}] direction={query['direction']} "
            f"traversal={query['traversal']} segments={len(query['segments'])} contacts={len(query['contacts'])}"
        )
        for seg in query["segments"]:
            print(
                f"  #{seg['seg_no']} ({seg['x_start']:g},{seg['y_start']:g})->"
                f"({seg['x_end']:g},{seg['y_end']:g})  L={seg['left_zone_ids']} R={seg['right_zone_ids']} "
                f"Lholes={seg['left_hole_ids']} Rholes={seg['right_hole_ids']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
