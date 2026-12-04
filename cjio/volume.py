"""Offline volume and shared-boundary audits for CityJSON solids.

The audit is deliberately independent from any triangulation library: a shell's
signed volume is computed from its face area vectors (the divergence theorem),
so faces with holes and arbitrary polygons are supported.

The work order (the "interface sheet") is the authority for which source faces
are the same physical boundary, how much of a boundary is actually connected,
and which models have been withdrawn or are duplicate stock items.
"""

import csv
import json
import math
import os
import os.path

import numpy as np

DEFAULT_TOLERANCE = 1e-6
COORD_DECIMALS = 12


# ---------------------------------------------------------------------------
# small geometry helpers
# ---------------------------------------------------------------------------
def _normal(points):
    """Newell normal of a ring; the magnitude is twice the ring area."""
    n = np.zeros(3, dtype=np.float64)
    m = len(points)
    for i, p in enumerate(points):
        q = points[(i + 1) % m]
        n[0] += (p[1] - q[1]) * (p[2] + q[2])
        n[1] += (p[2] - q[2]) * (p[0] + q[0])
        n[2] += (p[0] - q[0]) * (p[1] + q[1])
    return n


def _unit(vector, fallback=None):
    length = float(np.linalg.norm(vector))
    if length <= 1e-15:
        if fallback is None:
            return np.array([0.0, 0.0, 1.0])
        return np.asarray(fallback, dtype=np.float64)
    return np.asarray(vector, dtype=np.float64) / length


def _face_area_vector(rings):
    """Area vector of a planar face, with interior rings subtracted.

    CityJSON interior rings are normally wound opposite to the exterior ring,
    but this implementation does not depend on that: the absolute area of each
    hole is always removed from the exterior area vector.
    """
    if not rings or len(rings[0]) < 3:
        return np.zeros(3, dtype=np.float64)
    outer = _normal(rings[0])
    n = _unit(outer)
    area_vec = outer / 2.0
    for ring in rings[1:]:
        if len(ring) < 3:
            continue
        hole = _normal(ring)
        area = abs(float(np.linalg.norm(hole))) / 2.0
        area_vec -= n * area
    return area_vec


def _face_area(rings):
    return float(np.linalg.norm(_face_area_vector(rings)))


def _face_centroid(rings):
    vertices = [p for ring in rings for p in ring]
    if not vertices:
        return np.zeros(3, dtype=np.float64)
    return np.mean(np.asarray(vertices, dtype=np.float64), axis=0)


def _polygon_centroid_2d(points):
    area = 0.0
    cx = 0.0
    cy = 0.0
    m = len(points)
    for i, p in enumerate(points):
        q = points[(i + 1) % m]
        cross = p[0] * q[1] - q[0] * p[1]
        area += cross
        cx += (p[0] + q[0]) * cross
        cy += (p[1] + q[1]) * cross
    area *= 0.5
    if abs(area) <= 1e-15:
        return np.mean(np.asarray(points, dtype=np.float64), axis=0), 0.0
    return np.array([cx / (6.0 * area), cy / (6.0 * area)]), area


def _plane_basis(n):
    n = _unit(n)
    helper = np.array([1.0, 0.0, 0.0])
    if abs(float(np.dot(helper, n))) > 0.9:
        helper = np.array([0.0, 1.0, 0.0])
    x = helper - np.dot(helper, n) * n
    x = _unit(x)
    y = np.cross(n, x)
    return x, y


def _project(points, origin, basis):
    return [
        [float(np.dot(np.asarray(p, dtype=np.float64) - origin, basis[0])),
         float(np.dot(np.asarray(p, dtype=np.float64) - origin, basis[1]))]
        for p in points
    ]


def _signed_area_2d(points):
    total = 0.0
    m = len(points)
    for i, p in enumerate(points):
        q = points[(i + 1) % m]
        total += p[0] * q[1] - q[0] * p[1]
    return total / 2.0


def _point_in_triangle(p, a, b, c):
    def cross(o, u, v):
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])

    d1 = cross(a, b, p)
    d2 = cross(b, c, p)
    d3 = cross(c, a, p)
    has_neg = d1 < -1e-12 or d2 < -1e-12 or d3 < -1e-12
    has_pos = d1 > 1e-12 or d2 > 1e-12 or d3 > 1e-12
    return not (has_neg and has_pos)


def _triangulate_2d(points):
    """Ear-clip a simple 2D ring, returning CCW triangles."""
    pts = [(float(p[0]), float(p[1])) for p in points]
    # drop repeated consecutive points
    clean = []
    for p in pts:
        if not clean or math.hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > 1e-12:
            clean.append(p)
    if len(clean) > 1 and math.hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) <= 1e-12:
        clean.pop()
    if len(clean) < 3:
        return []
    if _signed_area_2d(clean) < 0:
        clean.reverse()

    triangles = []
    guard = 0
    while len(clean) > 3 and guard < len(points) * len(points) + 10:
        guard += 1
        ear = None
        m = len(clean)
        for i in range(m):
            prev = (i - 1) % m
            nxt = (i + 1) % m
            a = clean[prev]
            b = clean[i]
            c = clean[nxt]
            cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            if cross <= 1e-12:
                continue
            if any(
                _point_in_triangle(p, a, b, c)
                for j, p in enumerate(clean)
                if j not in (prev, i, nxt)
            ):
                continue
            ear = i
            break
        if ear is None:
            # Degenerate/self-intersecting ring: fall back to a fan.
            break
        a = clean[(ear - 1) % m]
        b = clean[ear]
        c = clean[(ear + 1) % m]
        triangles.append((a, b, c))
        del clean[ear]
    if len(clean) == 3:
        triangles.append((clean[0], clean[1], clean[2]))
    elif len(clean) > 3:
        for i in range(1, len(clean) - 1):
            triangles.append((clean[0], clean[i], clean[i + 1]))
    return triangles


def _clip_convex(subject, clip):
    """Sutherland-Hodgman: clip a convex subject polygon by a convex clip polygon."""
    output = list(subject)
    if len(output) == 0:
        return []
    orientation = _signed_area_2d(clip)
    if orientation == 0:
        return []

    def inside(p, a, b):
        cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        return cross >= -1e-12 if orientation > 0 else cross <= 1e-12

    def intersect(p, q, a, b):
        x1, y1 = p
        x2, y2 = q
        x3, y3 = a
        x4, y4 = b
        den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(den) <= 1e-15:
            return q
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))

    for i in range(len(clip)):
        a = clip[i]
        b = clip[(i + 1) % len(clip)]
        input_list = output
        output = []
        if len(input_list) == 0:
            break
        s = input_list[-1]
        for e in input_list:
            if inside(e, a, b):
                if not inside(s, a, b):
                    output.append(intersect(s, e, a, b))
                output.append(e)
            elif inside(s, a, b):
                output.append(intersect(s, e, a, b))
            s = e
    return output


def _triangle_intersection_area(t1, t2):
    clipped = _clip_convex(t1, t2)
    if len(clipped) < 3:
        return 0.0
    return abs(_signed_area_2d(clipped))


def _overlap_area(face_a, face_b, tol):
    """Planar overlap area between two faces, in real coordinates."""
    n_a = face_a["normal"]
    n_b = face_b["normal"]
    if abs(float(np.dot(n_a, n_b))) < 1.0 - 1e-6:
        return 0.0, "not-coplanar"
    plane_a = float(np.dot(n_a, face_a["centroid"]))
    for point in face_b["outer_points"]:
        # Planarity is a geometry check, not a coordinate-matching tolerance:
        # faces separated by more than the work-order tolerance must not be
        # treated as the same physical boundary.
        if abs(float(np.dot(n_a, point)) - plane_a) > max(tol, 1e-9):
            return 0.0, "not-coplanar"
    plane_b = float(np.dot(n_b, face_b["centroid"]))
    for point in face_a["outer_points"]:
        if abs(float(np.dot(n_b, point)) - plane_b) > max(tol, 1e-9):
            return 0.0, "not-coplanar"

    basis = _plane_basis(n_a)
    origin = (face_a["centroid"] + face_b["centroid"]) / 2.0
    a2d = _project(face_a["outer_points"], origin, basis)
    b2d = _project(face_b["outer_points"], origin, basis)
    tris_a = _triangulate_2d(a2d)
    tris_b = _triangulate_2d(b2d)
    total = 0.0
    for ta in tris_a:
        for tb in tris_b:
            total += _triangle_intersection_area(ta, tb)
    # Remove the part covered by holes: overlap with each hole is subtracted.
    for hole in face_a.get("rings", [])[1:]:
        h2d = _project(hole, origin, basis)
        tris_h = _triangulate_2d(h2d)
        sub = 0.0
        for tb in tris_b:
            for th in tris_h:
                sub += _triangle_intersection_area(tb, th)
        total -= sub
    for hole in face_b.get("rings", [])[1:]:
        h2d = _project(hole, origin, basis)
        tris_h = _triangulate_2d(h2d)
        sub = 0.0
        for ta in tris_a:
            for th in tris_h:
                sub += _triangle_intersection_area(ta, th)
        total -= sub
    return max(0.0, float(total)), "ok"


def _snap_key(point, tol):
    if tol <= 0:
        return tuple(round(float(v), COORD_DECIMALS) for v in point)
    return tuple(int(round(float(v) / tol)) for v in point)


class _VertexCanonicalizer:
    """Map near-coincident coordinates to one canonical vertex identifier.

    Exact duplicates are O(1). Two coordinates that differ by no more than
    ``tol`` are merged, so tolerance given in a work order is respected
    without splitting vertices that straddle a quantisation cell.
    """

    def __init__(self, tol):
        self.tol = float(tol)
        self.ids = {}
        self.next_id = 0
        self.representatives = {}

    def canonical(self, point):
        key = tuple(round(float(v), COORD_DECIMALS) for v in point)
        if key in self.ids:
            return self.ids[key]
        if self.tol > 0:
            base = _snap_key(point, self.tol)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        neighbour = (base[0] + dx, base[1] + dy, base[2] + dz)
                        for candidate_key in self.representatives.get(neighbour, []):
                            if _points_close(point, candidate_key, self.tol):
                                self.ids[key] = self.ids[candidate_key]
                                return self.ids[key]
            self.representatives.setdefault(base, []).append(key)
        self.ids[key] = self.next_id
        self.next_id += 1
        return self.ids[key]


def _points_close(a, b, tol):
    return float(np.linalg.norm(np.asarray(a) - np.asarray(b))) <= tol


# ---------------------------------------------------------------------------
# CityJSON face traversal
# ---------------------------------------------------------------------------
def real_vertices(cm):
    """Return the CityJSON vertices in real (de-compressed) coordinates."""
    vertices = cm.j.get("vertices", [])
    transform = cm.j.get("transform")
    if not transform:
        return [np.asarray(v, dtype=np.float64) for v in vertices]
    scale = transform.get("scale", [1.0, 1.0, 1.0])
    translate = transform.get("translate", [0.0, 0.0, 0.0])
    return [
        np.array([
            float(v[0]) * scale[0] + translate[0],
            float(v[1]) * scale[1] + translate[1],
            float(v[2]) * scale[2] + translate[2],
        ])
        for v in vertices
    ]


def _solid_shell_lists(cm, coid, geom, geometry_index):
    """Yield (solid_index, shells, kind) for each solid primitive."""
    kind = geom.get("type")
    if kind == "Solid":
        yield None, geom.get("boundaries", []), "Solid", geometry_index
    elif kind in ("MultiSolid", "CompositeSolid"):
        for si, shells in enumerate(geom.get("boundaries", [])):
            yield si, shells, kind, geometry_index


def _face_label(model_id, coid, geometry_index, solid_index, shell_index, face_index):
    parts = [str(model_id), str(coid), str(geometry_index)]
    if solid_index is not None:
        parts.append(str(solid_index))
    parts.extend([str(shell_index), str(face_index)])
    return "/".join(parts)


def _build_face(vertices, rings_indices, label):
    rings = []
    for ring in rings_indices:
        points = []
        for index in ring:
            if isinstance(index, list):
                # A CityJSON face is an array of rings; this branch is a
                # defensive guard for malformed nested input.
                continue
            points.append(vertices[int(index)])
        if points:
            rings.append(points)
    if not rings:
        return None
    area_vec = _face_area_vector(rings)
    area = float(np.linalg.norm(area_vec))
    if area <= 1e-15:
        return None
    normal = _unit(area_vec)
    return {
        "label": label,
        "rings": rings,
        "outer_points": rings[0],
        "area_vector": area_vec,
        "area": area,
        "normal": normal,
        "centroid": _face_centroid(rings),
    }


def iter_solid_records(cm, model_id):
    """Yield solid records with faces, shells and a stable source face label."""
    vertices = real_vertices(cm)
    for coid, cityobject in cm.j.get("CityObjects", {}).items():
        for gi, geom in enumerate(cityobject.get("geometry", [])):
            if geom.get("type") not in ("Solid", "MultiSolid", "CompositeSolid"):
                continue
            for si, shells_indices, kind, geometry_index in _solid_shell_lists(cm, coid, geom, gi):
                shells = []
                for shi, shell_indices in enumerate(shells_indices):
                    faces = []
                    for fi, rings_indices in enumerate(shell_indices):
                        label = _face_label(model_id, coid, gi, si, shi, fi)
                        face = _build_face(vertices, rings_indices, label)
                        if face is not None:
                            face["face_index"] = fi
                            face["shell_index"] = shi
                            face["solid_index"] = si
                            faces.append(face)
                    shells.append({
                        "shell_index": shi,
                        "is_outer": shi == 0,
                        "faces": faces,
                    })
                yield {
                    "model": model_id,
                    "coid": coid,
                    "geometry": gi,
                    "solid": si,
                    "kind": kind,
                    "shells": shells,
                    "record_id": _record_id(model_id, coid, gi, si),
                    "source": dict(cityobject.get("attributes", {})),
                }


def _record_id(model_id, coid, geometry_index, solid_index):
    if solid_index is None:
        return "%s/%s/%s" % (model_id, coid, geometry_index)
    return "%s/%s/%s/%s" % (model_id, coid, geometry_index, solid_index)


def shell_volume(shell):
    """Signed volume of one shell (independent of winding confidence is not
    possible, so callers use absolute values)."""
    total = 0.0
    for face in shell["faces"]:
        p0 = face["outer_points"][0]
        total += float(np.dot(face["area_vector"], p0))
    return total / 3.0


def _edge_counts(shell, tol):
    counts = {}
    directed = {}
    canon = _VertexCanonicalizer(tol)
    for face in shell["faces"]:
        for ring in face["rings"]:
            keys = [canon.canonical(p) for p in ring]
            m = len(keys)
            for i in range(m):
                a = keys[i]
                b = keys[(i + 1) % m]
                if a == b:
                    continue
                edge = (a, b) if a <= b else (b, a)
                counts[edge] = counts.get(edge, 0) + 1
                directed[(a, b)] = directed.get((a, b), 0) + 1
    return counts, directed


def shell_closure(shell, tol=DEFAULT_TOLERANCE):
    """Check whether a shell is a closed two-manifold.

    Every undirected edge must have exactly two incident face edges, and each
    directed edge must occur once so that adjacent faces are consistently
    oriented.
    """
    counts, directed = _edge_counts(shell, tol)
    if not counts:
        return False, "empty shell"
    bad_count = [edge for edge, count in counts.items() if count != 2]
    if bad_count:
        return False, "%d edge(s) not shared by exactly two faces" % len(bad_count)
    bad_direction = []
    for (a, b), count in directed.items():
        if count != 1:
            bad_direction.append((a, b))
        if (b, a) not in directed:
            bad_direction.append((a, b))
    if bad_direction:
        return False, "inconsistent face orientation on %d edge(s)" % len(bad_direction)
    return True, "closed two-manifold shell"


def solid_volume(record, tol=DEFAULT_TOLERANCE):
    """Net volume of one CityJSON solid, subtracting verified inner shells."""
    shells = []
    all_closed = True
    outer_volume = 0.0
    inner_volume = 0.0
    for shell in record["shells"]:
        volume = abs(shell_volume(shell))
        closed, reason = shell_closure(shell, tol)
        if not closed:
            all_closed = False
        shells.append({
            "shell_index": shell["shell_index"],
            "is_outer": shell["is_outer"],
            "volume": volume,
            "closed": closed,
            "closure_reason": reason,
            "face_count": len(shell["faces"]),
        })
        if shell["is_outer"]:
            outer_volume += volume
        else:
            inner_volume += volume
    net = outer_volume - inner_volume
    if not all_closed:
        return {
            "volume": None,
            "outer_volume": outer_volume,
            "inner_volume": inner_volume,
            "closed": False,
            "shells": shells,
            "status": "pending",
            "reason": "not provably closed: shell closure check failed",
        }
    if net < -tol:
        return {
            "volume": None,
            "outer_volume": outer_volume,
            "inner_volume": inner_volume,
            "closed": False,
            "shells": shells,
            "status": "pending",
            "reason": "inner shells exceed the outer shell volume",
        }
    count_inner = len(record["shells"]) - 1
    return {
        "volume": max(0.0, net),
        "outer_volume": outer_volume,
        "inner_volume": inner_volume,
        "closed": True,
        "shells": shells,
        "status": "approved",
        "reason": "outer shell minus %d verified inner shell(s)" % count_inner,
    }


# ---------------------------------------------------------------------------
# work-order parsing
# ---------------------------------------------------------------------------
def _as_float(value, default=None):
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value, default=None):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y", "approved", "confirmed", "ok", "接受", "确认"):
        return True
    if text in ("0", "false", "no", "n", "rejected", "withdrawn", "pending", "未批准", "撤销"):
        return False
    return default


def _face_ref_key(model, coid, geometry_index, solid_index, shell_index, face_index):
    return _record_id(model, coid, geometry_index, solid_index) + "/%s/%s" % (shell_index, face_index)


def parse_face_ref(value):
    """Normalise the many reasonable spellings of a source-face reference.

    A string face path may be written with or without a leading model ID::

        "P1/co1/0/1/4"     # model/cityobject/geometry/shell/face
        "co1/0/1/4"        # cityobject/geometry/shell/face, model given elsewhere
        "P1/co1/0/0/1/4"   # model/cityobject/geometry/solid/shell/face
        "co1/0/0/1/4"      # cityobject/geometry/solid/shell/face

    A reference object uses named fields; ``model`` may also come from the
    ``package`` column, and ``cityobject`` from ``co_id``.
    """
    if isinstance(value, str):
        return parse_face_ref({"face_id": value})
    if not isinstance(value, dict):
        raise ValueError("face reference must be an object or string")

    model = value.get("model") or value.get("package") or value.get("source")
    coid = (
        value.get("cityobject")
        or value.get("city_object")
        or value.get("co_id")
        or value.get("object")
    )
    geometry_index = value.get("geometry", value.get("geometry_index"))
    solid_index = value.get("solid", value.get("solid_index"))
    shell_index = value.get("shell", value.get("shell_index"))
    face_index = value.get("face", value.get("face_index"))

    if value.get("face_id"):
        parts = [p for p in str(value["face_id"]).strip().split("/") if p != ""]
        if model is not None and len(parts) >= 2 and parts[0] == str(model):
            parts = parts[1:]
        if len(parts) == 6:
            # model/cityobject/geometry/solid/shell/face
            model = parts[0] if model is None else model
            coid = parts[1] if coid is None else coid
            geometry_index, solid_index, shell_index, face_index = [
                int(float(x)) for x in parts[2:]
            ]
        elif len(parts) == 5:
            # model/cityobject/geometry/shell/face
            model = parts[0] if model is None else model
            coid = parts[1] if coid is None else coid
            geometry_index, shell_index, face_index = [
                int(float(x)) for x in parts[2:]
            ]
        elif len(parts) == 4:
            # cityobject/geometry/shell/face; model must be supplied
            coid = parts[0] if coid is None else coid
            geometry_index, shell_index, face_index = [
                int(float(x)) for x in parts[1:]
            ]
        elif len(parts) == 3:
            # cityobject/shell/face; model and geometry supplied elsewhere
            coid = parts[0] if coid is None else coid
            shell_index, face_index = [int(float(x)) for x in parts[1:]]
        else:
            raise ValueError(
                "face_id must be [model/]cityobject/[geometry/]"
                "[solid/]shell/face: %r" % value["face_id"]
            )

    path = value.get("path")
    if path is not None:
        numbers = [int(float(x)) for x in path]
        if len(numbers) == 4:
            geometry_index, solid_index, shell_index, face_index = numbers
        elif len(numbers) == 3:
            geometry_index, shell_index, face_index = numbers
            solid_index = None
        elif len(numbers) == 2:
            shell_index, face_index = numbers
        elif len(numbers) == 1:
            face_index = numbers[0]
        else:
            raise ValueError("cannot interpret face path %r" % (numbers,))

    if geometry_index is None:
        geometry_index = 0
    if shell_index is None:
        shell_index = 0
    if model is None:
        raise ValueError("face reference is missing 'model'")
    if coid is None:
        raise ValueError("face reference is missing 'cityobject'")
    if face_index is None:
        raise ValueError("face reference does not identify a face")

    def as_index(item, default=None):
        if item in (None, "", "null"):
            return default
        return int(float(item))

    geometry_index = as_index(geometry_index, 0)
    solid_index = as_index(solid_index, None)
    shell_index = as_index(shell_index, 0)
    face_index = as_index(face_index)
    return {
        "model": str(model),
        "cityobject": str(coid),
        "geometry": geometry_index,
        "solid": solid_index,
        "shell": shell_index,
        "face": face_index,
        "key": _face_ref_key(
            str(model), str(coid), geometry_index, solid_index, shell_index, face_index
        ),
        "source_face_id": value.get("face_id") or value.get("id") or "",
    }


def _normalise_model_entry(model_id, value, base_dir):
    if isinstance(value, str):
        entry = {"id": model_id, "path": value}
    elif isinstance(value, dict):
        entry = dict(value)
        entry.setdefault("id", model_id)
    else:
        raise ValueError("bad model entry for %r" % model_id)
    if "file" in entry and "path" not in entry:
        entry["path"] = entry["file"]
    if entry.get("path") and base_dir:
        entry["path"] = os.path.normpath(os.path.join(base_dir, entry["path"]))
    return entry


def load_workorder(path):
    """Load a JSON or CSV work order and return a normalised dictionary.

    JSON accepts ``models`` as either a map (id -> path) or a list of
    ``{"id": ..., "path": ...}`` objects. Boundaries are listed under
    ``boundaries`` (alias ``shared_boundaries`` or ``interfaces``).
    CSV accepts one boundary per row with columns: id, model_a, co_a,
    geometry_a, solid_a, shell_a, face_a, model_b, co_b, geometry_b, solid_b,
    shell_b, face_b, approved, connected_area, partial, note.
    """
    base_dir = os.path.dirname(os.path.abspath(path))
    if str(path).lower().endswith(".csv"):
        return _load_workorder_csv(path, base_dir)
    with open(path, "r", encoding="utf-8-sig") as file:
        data = json.load(file)

    models = []
    raw_models = data.get("models", {})
    if isinstance(raw_models, dict):
        for model_id, value in raw_models.items():
            models.append(_normalise_model_entry(model_id, value, base_dir))
    elif isinstance(raw_models, list):
        for item in raw_models:
            if isinstance(item, str):
                model_id = os.path.splitext(os.path.basename(item))[0]
                models.append(_normalise_model_entry(model_id, item, base_dir))
            else:
                entry = dict(item)
                model_id = entry.get("id") or os.path.splitext(os.path.basename(entry.get("path", "")))[0]
                models.append(_normalise_model_entry(model_id, entry, base_dir))
    else:
        raise ValueError("work order 'models' must be an object or array")

    raw_boundaries = data.get("boundaries", data.get("shared_boundaries", data.get("interfaces", [])))
    boundaries = []
    for raw in raw_boundaries:
        if isinstance(raw, dict):
            faces = raw.get("faces")
            if faces is None:
                faces = [raw.get(k) for k in ("face_a", "face_b") if raw.get(k)]
            boundary = dict(raw)
            boundary["faces"] = faces
            boundaries.append(boundary)
        else:
            raise ValueError("each boundary must be an object")

    known_ids = set(entry["id"] for entry in models)
    withdrawn = []
    duplicates = []
    for item in data.get("withdrawn", []):
        if isinstance(item, dict):
            withdrawn.append(str(item.get("model") or item.get("id")))
        else:
            withdrawn.append(str(item))
    for item in data.get("duplicates", data.get("duplicate_items", [])):
        if isinstance(item, dict):
            duplicates.append({
                "model": str(item.get("model") or item.get("id")),
                "of": str(item.get("of") or item.get("duplicate_of") or item.get("original") or ""),
            })
        else:
            duplicates.append({"model": str(item), "of": ""})
    # models may also carry the flags inline
    for entry in models:
        if entry.get("withdrawn") is True and entry["id"] not in withdrawn:
            withdrawn.append(entry["id"])
        if entry.get("duplicate_of") and entry["id"] not in [d["model"] for d in duplicates]:
            duplicates.append({"model": entry["id"], "of": str(entry["duplicate_of"])})

    return {
        "path": os.path.abspath(path),
        "tolerance": _as_float(data.get("tolerance"), None),
        "models": models,
        "boundaries": boundaries,
        "withdrawn": withdrawn,
        "duplicates": duplicates,
        "known_model_ids": known_ids,
        "raw": data,
    }


def _load_workorder_csv(path, base_dir):
    models = {}
    boundaries = []
    withdrawn = []
    duplicates = []
    with open(path, "r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        for row in reader:
            for side in ("a", "b"):
                model = row.get("model_%s" % side)
                if model and model not in models:
                    path_key = "path_%s" % side
                    if row.get(path_key):
                        models[model] = row[path_key]
            faces = []
            for side in ("a", "b"):
                model = row.get("model_%s" % side)
                if not model:
                    continue
                face = {
                    "model": model,
                    "cityobject": row.get("co_%s" % side),
                    "geometry": row.get("geometry_%s" % side, 0),
                    "shell": row.get("shell_%s" % side, 0),
                    "face": row.get("face_%s" % side),
                }
                if row.get("solid_%s" % side):
                    face["solid"] = row["solid_%s" % side]
                faces.append(face)
            boundary = {
                "id": row.get("id") or row.get("boundary_id") or "B%d" % (len(boundaries) + 1),
                "faces": faces,
                "approved": row.get("approved"),
                "connected_area": row.get("connected_area"),
                "connected_fraction": row.get("connected_fraction"),
                "partial": row.get("partial"),
                "status": row.get("status"),
                "note": row.get("note") or row.get("reason"),
            }
            boundaries.append(boundary)
            if row.get("withdrawn"):
                withdrawn.append(row["withdrawn"])
            if row.get("duplicate_of"):
                duplicates.append({"model": row.get("model_a"), "of": row["duplicate_of"]})
    return {
        "path": os.path.abspath(path),
        "tolerance": None,
        "models": [_normalise_model_entry(model_id, value, base_dir) for model_id, value in models.items()],
        "boundaries": boundaries,
        "withdrawn": withdrawn,
        "duplicates": duplicates,
        "known_model_ids": set(models),
        "raw": {},
    }


# ---------------------------------------------------------------------------
# audit
# ---------------------------------------------------------------------------
def _resolve_face(records_by_model, ref):
    model_id = ref["model"]
    candidates = records_by_model.get(model_id, [])
    for record in candidates:
        if record["coid"] != ref["cityobject"]:
            continue
        if record["geometry"] != ref["geometry"]:
            continue
        if ref["solid"] is not None and record["solid"] != ref["solid"]:
            continue
        for shell in record["shells"]:
            if shell["shell_index"] != ref["shell"]:
                continue
            for face in shell["faces"]:
                if face["face_index"] == ref["face"]:
                    return record, shell, face
    return None, None, None


def _face_coordinates(face):
    return [
        [round(float(coord), 6) for coord in point]
        for point in face["outer_points"]
    ]


def _vertex_match_ratio(face_a, face_b, tol):
    if not face_a["outer_points"] or not face_b["outer_points"]:
        return 0.0
    matched_a = sum(
        1 for p in face_a["outer_points"]
        if any(_points_close(p, q, tol) for q in face_b["outer_points"])
    )
    matched_b = sum(
        1 for q in face_b["outer_points"]
        if any(_points_close(q, p, tol) for p in face_a["outer_points"])
    )
    return min(matched_a / len(face_a["outer_points"]),
               matched_b / len(face_b["outer_points"]))


def _boundary_area(boundary, faces, tol):
    explicit = _as_float(boundary.get("connected_area"), None)
    if explicit is not None:
        if explicit < 0:
            raise ValueError("connected_area cannot be negative")
        return explicit, "work order connected_area"
    fraction = _as_float(boundary.get("connected_fraction"), None)
    if fraction is not None:
        if not 0.0 <= fraction <= 1.0:
            raise ValueError("connected_fraction must be between 0 and 1")
        return (
            min(f["area"] for f in faces) * fraction,
            "work order connected_fraction",
        )
    fractions = boundary.get("connected_fractions")
    if isinstance(fractions, (list, tuple)) and fractions:
        # Fractions are per face, but a shared boundary has one connected
        # area. The smallest implied area is the conservative interpretation.
        return (
            min(f["area"] * float(frac) for f, frac in zip(faces, fractions)),
            "work order connected_fractions",
        )
    if len(faces) >= 2:
        area, _ = _overlap_area(faces[0], faces[1], tol)
        for i in range(1, len(faces)):
            for j in range(i + 1, len(faces)):
                other, _ = _overlap_area(faces[i], faces[j], tol)
                area = max(area, other)
        return area, "geometric overlap"
    return 0.0, "no face pair"


def _boundary_approved(boundary):
    if "approved" in boundary:
        return _as_bool(boundary.get("approved"), True)
    if "confirmed" in boundary:
        return _as_bool(boundary.get("confirmed"), True)
    status = boundary.get("status")
    if status is None:
        return True
    text = str(status).strip().lower()
    if text in ("approved", "confirmed", "accepted", "ok", "closed", "确认"):
        return True
    if text in (
        "pending",
        "unapproved",
        "rejected",
        "withdrawn",
        "partial",
        "待核",
        "撤销",
    ):
        return False
    return True


def _boundary_partial(boundary, connected_area, face_area):
    if "partial" in boundary:
        return _as_bool(boundary.get("partial"), False)
    status = str(boundary.get("status", "")).strip().lower()
    if status in ("partial", "partly", "partially", "部分"):
        return True
    note = str(boundary.get("note") or boundary.get("reason") or "").lower()
    if any(word in note for word in ("partial", "partly", "部分")):
        return True
    return connected_area < face_area - 1e-9


def _model_status(entry, withdrawn, duplicate_map):
    if entry["id"] in withdrawn:
        return "withdrawn"
    if entry["id"] in duplicate_map:
        return "duplicate"
    return "active"


def audit_volume(models, workorder, tolerance=None):
    """Audit one or more CityJSON models against an interface work order.

    ``models`` is either a mapping ``{model_id: CityJSON}`` or a sequence of
    ``(model_id, CityJSON)`` pairs. ``workorder`` may be a path or an already
    loaded work-order dictionary. The return value is a JSON-serialisable
    report with per-solid, per-boundary and per-connected-body decisions.
    """
    if isinstance(workorder, (str, bytes, os.PathLike)):
        workorder = load_workorder(workorder)
    if tolerance is None:
        tolerance = workorder.get("tolerance")
    if tolerance is None:
        tolerance = DEFAULT_TOLERANCE
    tolerance = float(tolerance)

    if isinstance(models, dict):
        model_pairs = list(models.items())
    else:
        model_pairs = list(models)

    withdrawn = set(workorder.get("withdrawn", []))
    duplicate_map = {}
    for item in workorder.get("duplicates", []):
        duplicate_map[item["model"]] = item.get("of") or ""

    records_by_model = {}
    for model_id, cm in model_pairs:
        records_by_model[str(model_id)] = list(iter_solid_records(cm, str(model_id)))

    auto_duplicate_map = _auto_duplicate_map(records_by_model)

    solids = []
    by_record_id = {}
    for model_id, cm in model_pairs:
        model_id = str(model_id)
        status = _model_status({"id": model_id}, withdrawn, duplicate_map)
        for record in records_by_model[model_id]:
            result = solid_volume(record, tolerance)
            item = {
                "model": model_id,
                "cityobject": record["coid"],
                "geometry": record["geometry"],
                "solid": record["solid"],
                "record_id": record["record_id"],
                "kind": record["kind"],
                "model_status": status,
                "shells": result["shells"],
                "volume": result["volume"],
                "outer_volume": result["outer_volume"],
                "inner_volume": result["inner_volume"],
                "closed": result["closed"],
                "status": result["status"] if status == "active" else status,
                "reason": result["reason"],
                "computed_volume": result["volume"],
                "source": record["source"],
            }
            if status == "duplicate":
                item["volume"] = None
                item["reason"] = "duplicate inventory item, counted through its original"
            if status == "withdrawn":
                item["volume"] = None
                item["reason"] = "model withdrawn by field confirmation"
            if status == "active" and record["record_id"] in auto_duplicate_map:
                original = auto_duplicate_map[record["record_id"]]
                item["status"] = "duplicate-auto"
                item["volume"] = None
                item["reason"] = (
                    "exact real-coordinate duplicate of %s; counted once"
                    % original["record_id"]
                )
            solids.append(item)
            by_record_id[record["record_id"]] = item

    # ---- boundary decisions
    boundaries = []
    boundary_edges = []  # (record_a, record_b, connected_area, approved)
    used_area_by_face = {}
    face_decisions = {}
    pending_decisions = {}
    for index, raw in enumerate(workorder.get("boundaries", [])):
        boundary_id = raw.get("id") or raw.get("boundary_id") or "B%d" % index
        approved = _boundary_approved(raw)
        raw_faces = raw.get("faces") or []
        refs = []
        missing = []
        for raw_face in raw_faces:
            ref = parse_face_ref(raw_face)
            refs.append(ref)
            if ref["model"] in withdrawn:
                approved = False

        resolved = []
        for ref in refs:
            record, shell, face = _resolve_face(records_by_model, ref)
            if face is None:
                missing.append(ref)
            resolved.append({
                "ref": ref,
                "record": record,
                "shell": shell,
                "face": face,
            })

        faces = [item["face"] for item in resolved if item["face"] is not None]
        connected_area, area_reason = _boundary_area(raw, faces, tolerance)
        if faces:
            maximum = min(face["area"] for face in faces)
            if connected_area > maximum + max(tolerance, 1e-9):
                connected_area = maximum
                area_reason += " (capped at the smaller face area %g)" % maximum
        partial = _boundary_partial(raw, connected_area, min((f["area"] for f in faces), default=0.0))
        matched_ratio = None
        if len(faces) >= 2:
            matched_ratio = min(_vertex_match_ratio(faces[0], f, tolerance) for f in faces[1:])

        if missing:
            status = "pending-missing-face"
            approved = False
            reason = "source face(s) not found: " + ", ".join(
                ref["key"] for ref in missing
            )
        elif any(
            ref["model"] in withdrawn or ref["model"] in duplicate_map
            for ref in refs
        ):
            status = "pending-withdrawal"
            approved = False
            reason = "the other model was withdrawn or is a duplicate"
        elif raw.get("status") and str(raw["status"]).strip().lower() in (
            "withdrawn",
            "撤销",
        ):
            status = "pending-withdrawal"
            approved = False
            reason = raw.get("note") or "interface withdrawn"
        elif not approved:
            status = "pending"
            reason = raw.get("note") or raw.get("reason") or "boundary not approved"
        elif connected_area <= 1e-12:
            status = "pending"
            approved = False
            reason = "no connected area can be proved between these faces"
        elif partial:
            status = "approved-partial"
            reason = raw.get("note") or "partially connected; only the connected part is interior"
        else:
            status = "approved"

        face_entries = []
        for item in resolved:
            ref = item["ref"]
            face = item["face"]
            model_active = (
                ref["model"] not in withdrawn and ref["model"] not in duplicate_map
            )
            if item["record"] is not None:
                model_active = model_active and (
                    by_record_id[item["record"]["record_id"]]["status"]
                    != "duplicate-auto"
                )
            entry = {
                "model": ref["model"],
                "cityobject": ref["cityobject"],
                "geometry": ref["geometry"],
                "solid": ref["solid"],
                "shell": ref["shell"],
                "face": ref["face"],
                "key": ref["key"],
                "source_face_id": ref["source_face_id"],
            }
            if face is None:
                entry["found"] = False
                entry["area"] = None
                entry["real_coordinates"] = []
                entry["decision"] = "pending: source face missing"
                entry["included_as"] = "pending"
            else:
                before = used_area_by_face.get(ref["key"], 0.0)
                allowed = max(0.0, face["area"] - before)
                counted = approved and model_active
                contribution = min(connected_area, allowed) if counted else 0.0
                if counted:
                    used_area_by_face[ref["key"]] = before + contribution
                remainder = max(
                    0.0, face["area"] - used_area_by_face.get(ref["key"], before)
                )
                entry.update({
                    "found": True,
                    "area": face["area"],
                    "real_coordinates": _face_coordinates(face),
                    "vertex_match_ratio": matched_ratio,
                    "normal": [round(float(x), 9) for x in face["normal"]],
                    "decision": (
                        "interior: approved connected part %.6g of %.6g"
                        % (contribution, face["area"])
                        if counted
                        else "retained as exterior/pending: %s" % status
                    ),
                    "included_as": (
                        "interior-shared" if counted else "exterior-pending"
                    ),
                    "interior_area": contribution,
                    "exterior_area": remainder,
                    "volume_contribution": None,
                })
                if counted:
                    face_decisions.setdefault(ref["key"], {
                        "boundary_ids": [],
                        "interior_area": 0.0,
                        "area": face["area"],
                    })
                    decision = face_decisions[ref["key"]]
                    decision["boundary_ids"].append(boundary_id)
                    decision["interior_area"] += contribution
                else:
                    pending_decisions.setdefault(ref["key"], []).append({
                        "boundary_id": boundary_id,
                        "status": status,
                    })
            face_entries.append(entry)

        boundaries.append({
            "id": boundary_id,
            "approved": approved,
            "status": status,
            "partial": partial,
            "connected_area": connected_area,
            "connected_area_source": area_reason,
            "vertex_match_ratio": matched_ratio,
            "note": raw.get("note") or raw.get("reason") or "",
            "faces": face_entries,
        })

        if not missing and len(resolved) >= 2 and resolved[0]["record"] is not None:
            involved_models = [item["ref"]["model"] for item in resolved]
            boundary_edges.append({
                "id": boundary_id,
                "records": [item["record"]["record_id"] for item in resolved if item["record"] is not None],
                "connected_area": connected_area,
                "approved": approved,
                "status": status,
                "with_inactive": any(
                    model_id in withdrawn or model_id in duplicate_map
                    for model_id in involved_models
                ),
            })
    # ---- connected bodies (union-find over shared boundary records)
    parent = {}

    def find(key):
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    active_ids = []
    for item in solids:
        if item["model_status"] != "active" or item["status"] == "duplicate-auto":
            continue
        active_ids.append(item["record_id"])
        find(item["record_id"])

    for edge in boundary_edges:
        records = [rid for rid in edge["records"] if rid in by_record_id
                   and by_record_id[rid]["model_status"] == "active"
                   and by_record_id[rid]["status"] != "duplicate-auto"]
        if not records:
            continue
        # A boundary to a withdrawn model cannot prove union closure, but
        # each remaining record can still stand on its own shell.
        first = records[0]
        for other in records[1:]:
            if edge["approved"]:
                union(first, other)

    components = {}
    for rid in active_ids:
        components.setdefault(find(rid), []).append(rid)

    # Face ledger / exterior accounting per component.
    component_face_areas = {}
    component_record_ids = {}
    for rid in active_ids:
        item = by_record_id[rid]
        root = find(rid)
        component_record_ids.setdefault(root, []).append(rid)
        record = next(
            r for r in records_by_model[item["model"]]
            if r["record_id"] == rid
        )
        component_face_areas.setdefault(root, 0.0)
        for shell in record["shells"]:
            for face in shell["faces"]:
                component_face_areas[root] += face["area"]

    approved_boundary_area = {}
    pending_boundary_area = {}
    blocked_body_ids = set()
    for edge in boundary_edges:
        records = [rid for rid in edge["records"]
                   if rid in by_record_id and by_record_id[rid]["model_status"] == "active"
                   and by_record_id[rid]["status"] != "duplicate-auto"]
        if not records:
            continue
        roots = set(find(rid) for rid in records)
        active_roots = roots
        if not edge["approved"]:
            if edge.get("with_inactive"):
                # Some counterpart model is inactive (withdrawn or duplicate).
                # The surviving closed records can still stand alone; this is
                # a note, not a reason to reject their provable closure.
                continue
            if len(set(edge["records"])) >= 2:
                # A genuinely open interface between two distinct solids
                # means neither can be approved as a complete body yet.
                for root in active_roots:
                    blocked_body_ids.add(root)
            for root in active_roots:
                pending_boundary_area.setdefault(root, 0.0)
                pending_boundary_area[root] += edge["connected_area"]
            continue
        if len(roots) != 1:
            # Approved boundary between separately active records normally
            # unions them; this guard catches internally inconsistent input.
            continue
        root = roots.pop()
        approved_boundary_area.setdefault(root, 0.0)
        approved_boundary_area[root] += edge["connected_area"]
    bodies = []
    for root, rids in components.items():
        members = [by_record_id[rid] for rid in rids]
        volume = sum(item["volume"] for item in members if item["volume"] is not None)
        closed = all(item["closed"] and item["volume"] is not None for item in members)
        shared_area = approved_boundary_area.get(root, 0.0)
        pending_area = pending_boundary_area.get(root, 0.0)
        exterior_area = component_face_areas.get(root, 0.0) - 2.0 * shared_area
        ledger = []
        for item in members:
            record = next(
                r for r in records_by_model[item["model"]]
                if r["record_id"] == item["record_id"]
            )
            for shell in record["shells"]:
                for face in shell["faces"]:
                    decision = face_decisions.get(face["label"])
                    pending_refs = pending_decisions.get(face["label"])
                    if decision is not None:
                        interior = min(decision["interior_area"], face["area"])
                        exterior = max(0.0, face["area"] - interior)
                        if interior >= face["area"] - 1e-9:
                            included_as = "interior-shared"
                        elif interior > 1e-12:
                            included_as = "interior-shared-partial"
                        else:
                            included_as = "exterior"
                        face_reason = (
                            "approved boundaries %s: %.6g of %.6g became interior, "
                            "%.6g remains exterior"
                            % (
                                ",".join(decision["boundary_ids"]),
                                interior,
                                face["area"],
                                exterior,
                            )
                        )
                        interior_area = interior
                    elif pending_refs:
                        included_as = "exterior-pending"
                        interior_area = 0.0
                        face_reason = (
                            "kept exterior; boundary/boundaries %s are %s"
                            % (
                                ",".join(p["boundary_id"] for p in pending_refs),
                                ",".join(sorted(set(p["status"] for p in pending_refs))),
                            )
                        )
                    elif closed:
                        included_as = "exterior"
                        interior_area = 0.0
                        face_reason = "encloses the %s solid" % item["kind"]
                    else:
                        included_as = "pending"
                        interior_area = 0.0
                        face_reason = "solid not provably closed"
                    ledger.append({
                        "face_id": face["label"],
                        "model": item["model"],
                        "cityobject": item["cityobject"],
                        "geometry": item["geometry"],
                        "solid": item["solid"],
                        "shell": face["shell_index"],
                        "face": face["face_index"],
                        "real_coordinates": _face_coordinates(face),
                        "area": face["area"],
                        "normal": [round(float(x), 9) for x in face["normal"]],
                        "volume_term": (
                            float(
                                np.dot(
                                    face["area_vector"],
                                    face["outer_points"][0],
                                )
                            )
                            / 3.0
                        ),
                        "volume_sign": 1.0 if face["shell_index"] == 0 else -1.0,
                        "is_inner_shell": face["shell_index"] > 0,
                        "included_as": included_as,
                        "interior_area": interior_area,
                        "exterior_area": max(0.0, face["area"] - interior_area),
                        "reason": face_reason,
                    })
        # Approve only bodies whose members are all closed and whose
        # approved boundaries are internally consistent. A genuinely
        # unapproved interface leaves the body pending even if individual
        # volumes are known.
        if closed and root not in blocked_body_ids:
            body_status = "approved"
            reason = (
                "all member solids closed; approved shared areas removed once"
                if pending_area <= 1e-9
                else "all member solids closed; withdrawn counterpart left the pending area exterior"
            )
        elif closed:
            body_status = "pending-boundary"
            reason = "member volumes provable, but an unapproved boundary remains pending"
        else:
            body_status = "pending-closure"
            reason = "at least one member solid is not provably closed"
        bodies.append({
            "body_id": "body-%d" % (len(bodies) + 1),
            "members": [item["record_id"] for item in members],
            "member_volumes": [
                {
                    "record_id": item["record_id"],
                    "volume": item["volume"],
                    "computed_volume": item["computed_volume"],
                    "status": item["status"],
                    "shells": item["shells"],
                }
                for item in members
            ],
            "model_ids": sorted(set(item["model"] for item in members)),
            "volume": volume if body_status == "approved" else None,
            "provisional_volume": volume,
            "exterior_area": exterior_area,
            "shared_area_removed": shared_area,
            "pending_boundary_area": pending_area,
            "closed": closed,
            "status": body_status,
            "reason": reason,
            "face_ledger": ledger,
        })

    duplicates = []
    for model_id, original in duplicate_map.items():
        for record in records_by_model.get(model_id, []):
            duplicates.append({
                "model": model_id,
                "of": original,
                "record_id": record["record_id"],
                "cityobject": record["coid"],
                "reason": "duplicate inventory item; coordinates shared with %s" % (original or "an active model"),
            })

    # Automatic duplicate detection is reported but only the explicit work
    # order removes a model from totals. Identical geometry in two packages
    # with no joint is the classic duplicate-stock control.
    auto_duplicates = _auto_duplicates(
        records_by_model, auto_duplicate_map, by_record_id
    )

    approved_solids = [s for s in solids if s["status"] == "approved" and s["volume"] is not None]
    total = sum(s["volume"] for s in approved_solids)
    return {
        "tolerance": tolerance,
        "models": [
            {
                "id": str(model_id),
                "status": _model_status({"id": str(model_id)}, withdrawn, duplicate_map),
                "withdrawn": str(model_id) in withdrawn,
                "duplicate_of": duplicate_map.get(str(model_id)),
            }
            for model_id, _ in model_pairs
        ],
        "solids": solids,
        "boundaries": boundaries,
        "bodies": bodies,
        "duplicates": duplicates,
        "auto_duplicates": auto_duplicates,
        "totals": {
            "approved_solid_volume": total,
            "approved_solid_count": len(approved_solids),
            "duplicate_excluded_volume": sum(
                s["computed_volume"] or 0.0
                for s in solids
                if s["model_status"] != "active" or s["status"] == "duplicate-auto"
            ),
            "pending_solid_count": sum(
                1 for s in solids if s["status"].startswith("pending")
            ),
            "pending_boundary_count": sum(
                1 for b in boundaries if b["status"].startswith("pending")
            ),
            "approved_body_volume": sum(
                b["volume"] or 0.0 for b in bodies if b["status"] == "approved"
            ),
        },
        "workorder": workorder.get("path"),
    }


def _geometry_signature(record):
    points = []
    areas = []
    for shell in record["shells"]:
        for face in shell["faces"]:
            points.extend(tuple(round(float(c), 6) for c in p) for p in face["outer_points"])
            areas.append(round(face["area"], 6))
    if not points:
        return None
    # Vertex numbering is deliberately excluded: the same wall may arrive with
    # different vertex indices in two packages.
    return (tuple(sorted(points)), tuple(sorted(areas)))


def _auto_duplicate_map(records_by_model):
    """Map every later record in an exact geometry-signature group to a keeper.

    Only records with identical real coordinates and face areas in different
    packages are treated as duplicate stock. Models are processed in input
    order, so the first occurrence is the keeper. An explicit work order can
    still remove or confirm duplicates by ID.
    """
    groups = {}
    for model_id in records_by_model:
        for record in records_by_model[model_id]:
            sig = _geometry_signature(record)
            if sig is None:
                continue
            groups.setdefault(sig, []).append(record)

    result = {}
    for sig, records in groups.items():
        models = set(r["model"] for r in records)
        if len(models) < 2:
            continue
        keeper = records[0]
        for duplicate in records[1:]:
            if duplicate["model"] == keeper["model"]:
                continue
            result[duplicate["record_id"]] = {
                "record_id": keeper["record_id"],
                "model": keeper["model"],
                "cityobject": keeper["coid"],
            }
    return result


def _auto_duplicates(records_by_model, auto_duplicate_map, by_record_id):
    results = []
    for duplicate_id, keeper in auto_duplicate_map.items():
        item = by_record_id.get(duplicate_id)
        if item is None:
            continue
        results.append({
            "record_id": duplicate_id,
            "model": item["model"],
            "cityobject": item["cityobject"],
            "possible_duplicate_of": keeper["model"],
            "keeper_record_id": keeper["record_id"],
            "counted": item["volume"] is not None,
            "reason": (
                "same real-coordinate and face-area signature as %s"
                % keeper["record_id"]
            ),
        })
    return results


# ---------------------------------------------------------------------------
# convenience functions used by the CLI and API
# ---------------------------------------------------------------------------
def calculate_solid_volume(cm, cityobject_id=None, tolerance=DEFAULT_TOLERANCE):
    """Calculate the net volume of solids in a CityJSON object.

    With no ``cityobject_id``, returns a dictionary mapping source record IDs
    to volumes. With an ID, returns the volume of all solids of that object,
    or ``None`` when the object is not provably closed.
    """
    model_id = getattr(cm, "path", None) or "input"
    model_id = os.path.splitext(os.path.basename(str(model_id)))[0]
    records = list(iter_solid_records(cm, model_id))
    results = {}
    for record in records:
        result = solid_volume(record, tolerance)
        results[record["record_id"]] = result["volume"]
    if cityobject_id is not None:
        values = [record for record in records if record["coid"] == cityobject_id]
        if not values:
            return None
        volumes = []
        for record in values:
            result = solid_volume(record, tolerance)
            if result["volume"] is None:
                return None
            volumes.append(result["volume"])
        return sum(volumes)
    return results
