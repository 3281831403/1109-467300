"""Geometry for antimeridian-aware survey areas."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence, Tuple

INSIDE = "inside"
OUTSIDE = "outside"
BOUNDARY = "outer_boundary"
HOLE_INSIDE = "hole_inside"
HOLE_BOUNDARY = "hole_boundary"

Point = Tuple[float, float]
Ring = List[Point]

EPS = 1e-9
_NUM_RE = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


def _clean_ring(ring: Sequence[Point], *, closed: bool = True) -> Ring:
    out: Ring = []
    for x, y in ring:
        p = (float(x), float(y))
        if not out or not _same_point(out[-1], p):
            out.append(p)
    if closed and len(out) > 1 and _same_point(out[0], out[-1]):
        out.pop()
    if len(out) >= 1 and _same_point(out[0], out[-1]):
        out.pop()
    if len(out) < 3:
        raise ValueError("a polygon ring needs at least 3 distinct vertices")
    return out


def _same_point(a: Point, b: Point, tol: float = EPS) -> bool:
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _signed_area(ring: Ring) -> float:
    total = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        total += x1 * y2 - x2 * y1
    return total / 2.0


def _orient(ring: Ring, clockwise: bool) -> Ring:
    area = _signed_area(ring)
    if (area < 0 and not clockwise) or (area > 0 and clockwise):
        return list(reversed(ring))
    return list(ring)


@dataclass
class SurveyPolygon:
    """A polygon with zero or more holes; coordinates are always open rings."""

    outer: Ring
    holes: List[Ring] = field(default_factory=list)
    original_wkt: Optional[str] = None

    def copy(self) -> "SurveyPolygon":
        return SurveyPolygon(
            list(self.outer), [list(h) for h in self.holes], self.original_wkt
        )

    def bounds(self) -> Tuple[float, float, float, float]:
        xs = [p[0] for p in self.outer] + [p[0] for h in self.holes for p in h]
        ys = [p[1] for p in self.outer] + [p[1] for h in self.holes for p in h]
        return min(xs), min(ys), max(xs), max(ys)


def _ring_groups(wkt: str) -> List[str]:
    """Split ``POLYGON((...),(...))`` into one string per ring."""
    text = wkt.strip()
    if not re.match(r"^POLYGON\s*(?:Z|M|ZM)?\s*\(", text, re.IGNORECASE):
        raise ValueError("only POLYGON WKT is supported")
    first = text.find("(")
    # Walk parentheses so commas inside a ring do not split rings.
    depth = 0
    current: List[str] = []
    groups: List[str] = []
    for ch in text[first:]:
        if ch == "(":
            depth += 1
            if depth == 2:
                current = []
        elif ch == ")":
            if depth == 2:
                groups.append("".join(current))
            depth -= 1
        elif depth == 2:
            current.append(ch)
    return groups


def _parse_ring(text: str) -> Ring:
    coords: Ring = []
    for piece in text.split(","):
        numbers = _NUM_RE.findall(piece)
        if len(numbers) < 2:
            raise ValueError("each WKT position needs longitude and latitude")
        coords.append((float(numbers[0]), float(numbers[1])))
    return _clean_ring(coords)


def parse_polygon_wkt(wkt: str) -> SurveyPolygon:
    """Parse a ``POLYGON((...))`` (optionally with holes) into open rings.

    The outer ring is oriented counter-clockwise and holes clockwise, which is
    the orientation expected by GBIF polygon searches.
    """
    groups = _ring_groups(wkt)
    if not groups:
        raise ValueError("POLYGON without rings")
    rings = [_parse_ring(g) for g in groups]
    outer = _orient(rings[0], clockwise=False)
    holes = [_orient(r, clockwise=True) for r in rings[1:]]
    return SurveyPolygon(outer=outer, holes=holes, original_wkt=wkt)


def _unwrap_ring_values(ring: Ring) -> Ring:
    out: Ring = [(ring[0][0], ring[0][1])]
    previous = ring[0][0]
    for x, y in ring[1:]:
        while x - previous > 180.0:
            x -= 360.0
        while x - previous < -180.0:
            x += 360.0
        out.append((x, y))
        previous = x
    return out


def unwrap_ring(ring: Sequence[Point]) -> Ring:
    """Unwrap a ring along the continuous-longitude side of each edge.

    ``180`` and ``-180`` are treated as the same meridian.  A step from 179 to
    -179 therefore becomes 179 -> 181 rather than a 358 degree jump.
    """
    return _unwrap_ring_values(_clean_ring(ring))


def unwrap_polygon(poly: SurveyPolygon) -> SurveyPolygon:
    """Unwrap all rings onto a common continuous-longitude axis.

    Holes are shifted by whole turns so that they remain aligned with the
    outer ring even when their own first vertex starts on the other side of
    the antimeridian.
    """
    outer = _orient(_unwrap_ring_values(_clean_ring(poly.outer)), clockwise=False)
    cx = sum(p[0] for p in outer) / len(outer)

    holes: List[Ring] = []
    for hole in poly.holes:
        ring = _orient(_unwrap_ring_values(_clean_ring(hole)), clockwise=True)
        hx = sum(p[0] for p in ring) / len(ring)
        k = round((cx - hx) / 360.0)
        if k:
            ring = [(x + 360.0 * k, y) for x, y in ring]
        holes.append(ring)
    return SurveyPolygon(outer=outer, holes=holes, original_wkt=poly.original_wkt)


def _point_on_segment(p: Point, a: Point, b: Point, tol: float = EPS) -> bool:
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= tol * tol:
        return math.hypot(px - ax, py - ay) <= tol
    t = ((px - ax) * dx + (py - ay) * dy) / length2
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy)) <= tol


def point_on_ring(p: Point, ring: Ring, tol: float = EPS) -> bool:
    return any(
        _point_on_segment(p, a, b, tol)
        for a, b in zip(ring, ring[1:] + ring[:1])
    )


def point_in_ring(p: Point, ring: Ring) -> bool:
    """Even-odd point-in-ring test; boundary points are not guaranteed."""
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y):
            x_cross = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < x_cross:
                inside = not inside
    return inside


def classify_point_in_survey(
    longitude: float,
    latitude: float,
    polygon: SurveyPolygon,
    tol: float = EPS,
) -> str:
    """Classify a lon/lat against the survey, with dateline equivalence.

    Outer-boundary points are accepted as :data:`BOUNDARY`; points on or in a
    hole are reported separately and must not become final occurrences.
    """
    # Unwrapping is idempotent for already-continuous rings and also aligns
    # hole rings with the outer ring, so always normalize here.
    poly = unwrap_polygon(polygon)
    minx, _, maxx, _ = poly.bounds()
    center = (minx + maxx) / 2.0
    lon = longitude + 360.0 * round((center - longitude) / 360.0)
    p = (lon, latitude)

    for hole in poly.holes:
        if point_on_ring(p, hole, tol):
            return HOLE_BOUNDARY
    for hole in poly.holes:
        if point_in_ring(p, hole):
            return HOLE_INSIDE
    if point_on_ring(p, poly.outer, tol):
        return BOUNDARY
    if point_in_ring(p, poly.outer):
        return INSIDE
    return OUTSIDE


# --------------------------------------------------------------------------
# Sharding


@dataclass
class Shard:
    id: str
    query_wkt: str
    bounds: Tuple[float, float, float, float]
    area: float

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "query_wkt": self.query_wkt,
            "bounds": list(self.bounds),
            "area": self.area,
        }


def _closed_wkt(ring: Ring) -> str:
    closed = list(ring) + [ring[0]]
    body = ", ".join(
        "{:.12g} {:.12g}".format(x, y) for x, y in closed
    )
    return "POLYGON((" + body + "))"


def assert_query_wkt(wkt: str, max_vertices: int = 5) -> None:
    """Validate the service's entry constraints for one search polygon.

    A query must be a hole-free ``POLYGON`` with at most ``max_vertices``
    closed coordinates (the repeated final coordinate is counted) and must not
    cross the antimeridian.
    """
    poly = parse_polygon_wkt(wkt)
    if poly.holes:
        raise ValueError("query WKT must not contain holes")
    if len(poly.outer) + 1 > max_vertices:
        raise ValueError(
            "query WKT has {} closed coordinates, maximum is {}".format(
                len(poly.outer) + 1, max_vertices
            )
        )
    ring = unwrap_ring(poly.outer)
    minx = min(p[0] for p in ring)
    maxx = max(p[0] for p in ring)
    if maxx - minx >= 360.0 - EPS:
        raise ValueError("query WKT spans a full turn")
    for k in range(-2, 3):
        boundary = 180.0 + 360.0 * k
        if minx + EPS < boundary < maxx - EPS:
            raise ValueError("query WKT crosses the antimeridian")


def _edge_y(edge: Tuple[Point, Point], x: float) -> float:
    (x1, y1), (x2, y2) = edge
    if abs(x2 - x1) <= EPS:
        return y1
    return y1 + (x - x1) * (y2 - y1) / (x2 - x1)


def _dedupe_points(ring: Ring) -> Ring:
    out: Ring = []
    for p in ring:
        if out and _same_point(out[-1], p):
            continue
        out.append(p)
    if len(out) > 1 and _same_point(out[0], out[-1]):
        out.pop()
    return out


def _cells_for_polygon(poly: SurveyPolygon) -> List[Ring]:
    """Vertical slab decomposition into hole-free convex cells.

    Every output cell lies between consecutive distinct x coordinates, so no
    cell contains a hole or a hole boundary in its interior.  Slabs are also
    split at every antimeridian meridian.
    """
    rings = [poly.outer] + list(poly.holes)
    xs = sorted({p[0] for ring in rings for p in ring})
    minx, maxx = xs[0], xs[-1]
    for k in range(-2, 3):
        boundary = 180.0 + 360.0 * k
        if minx + EPS < boundary < maxx - EPS:
            xs.append(boundary)
    xs = sorted(set(round(x, 12) for x in xs))

    cells: List[Ring] = []
    for xl, xr in zip(xs, xs[1:]):
        if xr - xl <= EPS:
            continue
        xm = (xl + xr) / 2.0
        hits: List[Tuple[float, Tuple[Point, Point]]] = []
        for ring in rings:
            for edge in zip(ring, ring[1:] + ring[:1]):
                (x1, _), (x2, _) = edge
                if abs(x2 - x1) <= EPS:
                    continue
                if xm < min(x1, x2) - EPS or xm > max(x1, x2) + EPS:
                    continue
                hits.append((_edge_y(edge, xm), edge))
        if not hits:
            continue
        hits.sort(key=lambda item: item[0])
        merged: List[Tuple[float, Tuple[Point, Point]]] = []
        for y, edge in hits:
            if merged and abs(y - merged[-1][0]) <= EPS:
                continue
            merged.append((y, edge))
        for (y_low, low_edge), (y_high, high_edge) in zip(merged, merged[1:]):
            if y_high - y_low <= EPS:
                continue
            ymid = (y_low + y_high) / 2.0
            if not point_in_ring((xm, ymid), poly.outer):
                continue
            if any(point_in_ring((xm, ymid), h) for h in poly.holes):
                continue
            ring = _dedupe_points(
                [
                    (xl, _edge_y(low_edge, xl)),
                    (xr, _edge_y(low_edge, xr)),
                    (xr, _edge_y(high_edge, xr)),
                    (xl, _edge_y(high_edge, xl)),
                ]
            )
            if len(ring) < 3:
                continue
            ring = _orient(ring, clockwise=False)
            if abs(_signed_area(ring)) <= EPS:
                continue
            # A slab never crosses an antimeridian, so one whole-turn offset
            # maps all its vertices into the conventional [-180, 180] range.
            k = math.floor((xm + 180.0) / 360.0)
            normalized = [(x - 360.0 * k, y) for x, y in ring]
            cells.append(normalized)
    return cells


def make_shards(polygon: SurveyPolygon, max_vertices: int = 5) -> List[Shard]:
    """Decompose a survey (outer ring + holes) into entry-valid search WKTs."""
    unwrapped = unwrap_polygon(polygon)
    raw_cells = _cells_for_polygon(unwrapped)
    # Cells are normalized, so east-side cells have non-negative longitudes
    # and west-side cells are negative.  Ordering keeps shard ids stable.
    raw_cells = sorted(
        raw_cells,
        key=lambda ring: (
            0 if min(p[0] for p in ring) >= 0 else 1,
            min(p[0] for p in ring),
            min(p[1] for p in ring),
        ),
    )
    shards: List[Shard] = []
    for i, ring in enumerate(raw_cells, start=1):
        wkt = _closed_wkt(ring)
        assert_query_wkt(wkt, max_vertices=max_vertices)
        minx = min(p[0] for p in ring)
        miny = min(p[1] for p in ring)
        maxx = max(p[0] for p in ring)
        maxy = max(p[1] for p in ring)
        shards.append(
            Shard(
                id="S{:02d}".format(i),
                query_wkt=wkt,
                bounds=(minx, miny, maxx, maxy),
                area=abs(_signed_area(ring)),
            )
        )
    return shards
