"""Face orientation normalization for OBJ meshes.

The planner works on *original* face records.  A corner stores the resolved
one-based vertex, texture coordinate and normal indices together with the
token found in the OBJ file.  Flipping a face keeps its first corner and
reverses the remaining corners, so every corner keeps its own ``vt`` and ``vn``
assignment.

Shared edges are identified by resolved vertex indices only.  Vertices that
happen to have identical coordinates but different indices are never merged.
An edge with exactly one incident face is an open boundary and imposes no
orientation constraint.  An edge with more than two incident faces is a
non-manifold edge; its whole connected patch is reported as pending rather
than arbitrarily choosing two of the incident faces.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from fractions import Fraction
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

Number = Union[int, float, Fraction]


class OrientationError(ValueError):
    """Base error raised by this module."""


class ObjIndexError(OrientationError):
    """Raised when an OBJ face refers to an index that does not exist yet."""


class OrientationVerificationError(OrientationError):
    """Raised when an imported copy does not preserve the planned corners."""


class FaceStatus(str, Enum):
    NORMALIZED = "normalized"
    PENDING = "pending"
    CONFLICT = "conflict"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Corner:
    """One face corner using absolute, one-based OBJ indices.

    ``position``, ``texcoord`` and ``normal`` are resolved when the face line is
    read.  Negative source tokens therefore keep their original meaning even
    when more ``v``/``vt``/``vn`` records are appended later in the file.
    ``texcoord_raw`` and ``normal_raw`` preserve the optional slot spelling so
    a blank or zero slot imports the same way PyWavefront always imported it.
    """

    position: int
    texcoord: Optional[int] = None
    normal: Optional[int] = None
    token: str = ""
    texcoord_raw: Optional[str] = None
    normal_raw: Optional[str] = None
    imported_texcoord: Optional[Tuple[float, ...]] = None
    imported_normal: Optional[Tuple[float, ...]] = None

    def format_token(self) -> str:
        """Return a positive-index token preserving this corner's identity."""
        parts = [str(self.position)]
        if self.texcoord_raw is not None:
            parts.append(
                str(self.texcoord)
                if self.texcoord is not None and self.texcoord_raw not in ("", "0")
                else self.texcoord_raw
            )
        if self.normal_raw is not None:
            if len(parts) == 1:
                parts.append("")
            parts.append(
                str(self.normal)
                if self.normal is not None and self.normal_raw not in ("", "0")
                else self.normal_raw
            )
        return "/".join(parts)


@dataclass
class Face:
    """An original OBJ face before any triangulation."""

    order: int
    corners: Tuple[Corner, ...]
    line_number: int
    line_index: int
    object_name: Optional[str] = None
    material_name: Optional[str] = None
    locked: bool = False
    flip_allowed: bool = True
    cost: Number = 0

    @property
    def number(self) -> int:
        """One-based original face number."""
        return self.order + 1

    @property
    def is_triangle(self) -> bool:
        return len(self.corners) == 3

    @property
    def vertex_indices(self) -> Tuple[int, ...]:
        return tuple(corner.position for corner in self.corners)

    def edges(self) -> List[Tuple[int, int]]:
        if len(self.corners) < 2:
            return []
        indices = self.vertex_indices
        return [(indices[i], indices[(i + 1) % len(indices)])
                for i in range(len(indices))]

    def flipped_corners(self) -> Tuple[Corner, ...]:
        """Keep the original first corner and reverse the remaining ones."""
        if len(self.corners) < 3:
            return self.corners
        return (self.corners[0],) + tuple(reversed(self.corners[1:]))


@dataclass
class ObjDocument:
    """The parsed contents of an OBJ file, including untouched source lines."""

    lines: List[str]
    vertices: List[Tuple[float, ...]]
    texcoords: List[Tuple[float, ...]]
    normals: List[Tuple[float, ...]]
    faces: List[Face]
    source: Optional[Path] = None

    def face(self, number: int) -> Face:
        return self.faces[number - 1]

    @property
    def all_triangles(self) -> bool:
        return all(face.is_triangle for face in self.faces)


@dataclass
class FaceRecord:
    """The planned state of one original face."""

    face: Face
    flipped: bool
    status: FaceStatus
    reason: str = ""

    @property
    def number(self) -> int:
        return self.face.number

    @property
    def corners(self) -> Tuple[Corner, ...]:
        return self.face.flipped_corners() if self.flipped else self.face.corners

    @property
    def original_tokens(self) -> List[str]:
        return [corner.token for corner in self.face.corners]

    @property
    def normalized_tokens(self) -> List[str]:
        return [corner.format_token() for corner in self.corners]

    def to_dict(self) -> dict:
        return {
            "face": self.number,
            "flipped": self.flipped,
            "status": str(self.status),
            "reason": self.reason,
            "locked": self.face.locked,
            "cost": _json_number(self.face.cost),
            "original_corners": self.original_tokens,
            "corners": self.normalized_tokens,
        }


@dataclass
class EdgeConflict:
    """Two faces that cannot satisfy the orientation constraint on an edge."""

    vertex1: int
    vertex2: int
    face_numbers: Tuple[int, int]
    message: str

    @property
    def edge(self) -> Tuple[int, int]:
        return (self.vertex1, self.vertex2)

    def to_dict(self) -> dict:
        return {
            "edge": list(self.edge),
            "faces": list(self.face_numbers),
            "message": self.message,
        }


@dataclass
class PendingEdge:
    """An edge whose incident faces cannot be normalized automatically."""

    vertices: Tuple[int, int]
    face_numbers: Tuple[int, ...]
    reason: str

    def to_dict(self) -> dict:
        return {
            "edge": list(self.vertices),
            "faces": list(self.face_numbers),
            "reason": self.reason,
        }


@dataclass
class OrientationPlan:
    """Result of planning orientations for an entire OBJ document."""

    document: ObjDocument
    faces: List[FaceRecord]
    edges: Dict[Tuple[int, int], Tuple[int, ...]] = field(default_factory=dict)
    conflicts: List[EdgeConflict] = field(default_factory=list)
    pending_edges: List[PendingEdge] = field(default_factory=list)
    pending_faces: Set[int] = field(default_factory=set)
    selected_cost: Optional[Number] = None

    @property
    def flipped_numbers(self) -> List[int]:
        return sorted(record.number for record in self.faces if record.flipped)

    @property
    def normalized_numbers(self) -> List[int]:
        return sorted(record.number for record in self.faces
                      if record.status == FaceStatus.NORMALIZED)

    @property
    def pending_numbers(self) -> List[int]:
        return sorted(record.number for record in self.faces
                      if record.status == FaceStatus.PENDING)

    @property
    def conflict_numbers(self) -> List[int]:
        return sorted(record.number for record in self.faces
                      if record.status == FaceStatus.CONFLICT)

    @property
    def has_conflicts(self) -> bool:
        return bool(self.conflicts)

    @property
    def has_pending(self) -> bool:
        return bool(self.pending_numbers)

    @property
    def solved(self) -> bool:
        """True when every original face was normalized without conflict."""
        return not self.has_conflicts and not self.has_pending

    def record(self, number: int) -> FaceRecord:
        return self.faces[number - 1]

    def to_dict(self) -> dict:
        return {
            "solved": self.solved,
            "selected_cost": _json_number(self.selected_cost),
            "flipped_faces": self.flipped_numbers,
            "normalized_faces": self.normalized_numbers,
            "pending_faces": self.pending_numbers,
            "conflict_faces": self.conflict_numbers,
            "faces": [record.to_dict() for record in self.faces],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "pending_edges": [pending.to_dict() for pending in self.pending_edges],
        }


@dataclass
class NormalizationResult:
    """A plan together with the written copy and verification result."""

    plan: OrientationPlan
    output_path: Optional[Path]
    report: dict
    verification: dict

    @property
    def output(self) -> Optional[Path]:
        return self.output_path


def _json_number(value: Optional[Number]):
    if value is None:
        return None
    if isinstance(value, Fraction):
        if value.denominator == 1:
            return value.numerator
        return float(value)
    return value


def _resolve_index(raw: str, count: int, kind: str, optional: bool = False) -> Optional[int]:
    if raw == "":
        if optional:
            return None
        raise ObjIndexError("Missing {} index".format(kind))
    try:
        index = int(raw)
    except ValueError:
        raise ObjIndexError("Invalid {} index {!r}".format(kind, raw))
    if index == 0:
        if optional:
            # Wavefront readers traditionally treat zero optional indices as
            # unspecified.  Keep that behaviour, but never for positions.
            return None
        raise ObjIndexError("Zero is not a valid {} index".format(kind))
    if index < 0:
        resolved = count + index + 1
    else:
        resolved = index
    if resolved < 1 or resolved > count:
        raise ObjIndexError(
            "{} index {} resolves to {} but only {} records exist on this line".format(
                kind, raw, resolved, count))
    return resolved


def parse_obj(source: Union[str, Path]) -> ObjDocument:
    """Parse an OBJ file while resolving each face against counts at that line."""
    path = Path(source)
    with open(str(path), "r", encoding="utf-8") as handle:
        text = handle.read()
    return parse_obj_text(text, source=path)


def parse_obj_text(text: str, source: Optional[Path] = None) -> ObjDocument:
    """Parse OBJ text without losing the original face lines."""
    lines = text.splitlines(keepends=True)
    vertices: List[Tuple[float, ...]] = []
    texcoords: List[Tuple[float, ...]] = []
    normals: List[Tuple[float, ...]] = []
    faces: List[Face] = []
    object_name: Optional[str] = None
    material_name: Optional[str] = None
    # PyWavefront decides whether a consecutive ``f`` run has texture
    # coordinates and normals from its first face, then applies that format to
    # the whole run.  A blank (or zero) optional index falls back to the first
    # record.  Mirror this so imported corner attribution is exact.
    run_has_texcoord = False
    run_has_normal = False
    previous_was_face = False

    for line_index, line in enumerate(lines):
        values = line.split()
        if not values or values[0].startswith("#"):
            previous_was_face = False
            continue
        statement = values[0]
        if statement == "v":
            if len(values) == 7:
                vertices.append(tuple(float(value) for value in values[1:7]))
            elif len(values) >= 4:
                vertices.append(tuple(float(value) for value in values[1:4]))
            else:
                raise ObjIndexError(
                    "Invalid vertex statement on line {}".format(line_index + 1))
            previous_was_face = False
        elif statement == "vt":
            if len(values) < 3:
                raise ObjIndexError(
                    "Invalid texture coordinate on line {}".format(line_index + 1))
            texcoords.append(tuple(float(value) for value in values[1:3]))
            previous_was_face = False
        elif statement == "vn":
            if len(values) < 4:
                raise ObjIndexError(
                    "Invalid normal statement on line {}".format(line_index + 1))
            normals.append(tuple(float(value) for value in values[1:4]))
            previous_was_face = False
        elif statement == "o":
            object_name = " ".join(values[1:]) or None
            previous_was_face = False
        elif statement == "usemtl":
            material_name = " ".join(values[1:]) or None
            previous_was_face = False
        elif statement == "f":
            if len(values) < 4:
                raise ObjIndexError(
                    "Face {} on line {} has fewer than three corners".format(
                        len(faces) + 1, line_index + 1))
            if not previous_was_face:
                run_has_texcoord = False
                run_has_normal = False
                first_parts = values[1].split("/")
                if len(first_parts) == 2:
                    run_has_texcoord = True
                elif len(first_parts) == 3:
                    run_has_texcoord = first_parts[1] != ""
                    run_has_normal = True
            corners: List[Corner] = []
            for token in values[1:]:
                parts = token.split("/")
                if len(parts) > 3:
                    raise ObjIndexError(
                        "Invalid face token {!r} on line {}".format(token, line_index + 1))
                position = _resolve_index(parts[0], len(vertices), "vertex")
                raw_texcoord = parts[1] if len(parts) >= 2 else ""
                raw_normal = parts[2] if len(parts) == 3 else ""
                texcoord = None
                normal = None
                if run_has_texcoord:
                    if raw_texcoord == "":
                        texcoord = 1 if texcoords else None
                        imported_texcoord = texcoords[0] if texcoords else ()
                    elif raw_texcoord == "0":
                        texcoord = None
                        imported_texcoord = ()
                    else:
                        texcoord = _resolve_index(
                            raw_texcoord, len(texcoords), "texture")
                        imported_texcoord = texcoords[texcoord - 1]
                else:
                    imported_texcoord = ()
                if run_has_normal:
                    if raw_normal == "":
                        normal = 1 if normals else None
                        imported_normal = normals[0] if normals else ()
                    elif raw_normal == "0":
                        normal = None
                        imported_normal = ()
                    else:
                        normal = _resolve_index(raw_normal, len(normals), "normal")
                        imported_normal = normals[normal - 1]
                else:
                    imported_normal = ()
                corners.append(Corner(
                    position, texcoord, normal, token,
                    texcoord_raw=raw_texcoord if len(parts) >= 2 else None,
                    normal_raw=raw_normal if len(parts) == 3 else None,
                    imported_texcoord=imported_texcoord,
                    imported_normal=imported_normal,
                ))
            previous_was_face = True
            faces.append(Face(
                order=len(faces),
                corners=tuple(corners),
                line_number=line_index + 1,
                line_index=line_index,
                object_name=object_name,
                material_name=material_name,
            ))
        else:
            previous_was_face = False

    return ObjDocument(
        lines=lines,
        vertices=vertices,
        texcoords=texcoords,
        normals=normals,
        faces=faces,
        source=source,
    )


def _edge_key(first: int, second: int) -> Tuple[int, int]:
    return (first, second) if first < second else (second, first)


def _edge_direction(first: int, second: int) -> int:
    return 1 if first < second else -1


def _normalize_set(values) -> Set[int]:
    if values is None:
        return set()
    if isinstance(values, bool):
        return {1} if values else set()
    if isinstance(values, set):
        return set(values)
    if isinstance(values, Mapping):
        return {number for number, enabled in values.items() if enabled}
    return {int(value) for value in values}


def _read_cost(value) -> Number:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return Fraction(str(value))
    return Fraction(str(value))


def _cost_for(order: int, costs) -> Number:
    if costs is None:
        return 1
    if isinstance(costs, Mapping):
        number = order + 1
        if number in costs:
            return _read_cost(costs[number])
        if str(number) in costs:
            return _read_cost(costs[str(number)])
        return 0
    values = list(costs)
    if order < len(values):
        return _read_cost(values[order])
    return 0


def _is_locklocked(order: int, locked: Set[int]) -> bool:
    return (order + 1) in locked


def plan_orientation(document: Union[ObjDocument, str, Path],
                     locked: Iterable[int] = None,
                     costs=None,
                     allowed: Iterable[int] = None,
                     require_triangles: bool = True) -> OrientationPlan:
    """Plan flips for every original face.

    ``locked`` and ``allowed`` use one-based original face numbers.  ``costs``
    may be a mapping keyed by face number (one-based) or a sequence indexed by
    original face order.  ``allowed`` limits which faces may be flipped; all
    others are held in their original direction just like locked faces.
    """
    if isinstance(document, (str, Path)):
        document = parse_obj(document)
    faces = document.faces
    locked_set = _normalize_set(locked)
    allowed_set = None if allowed is None else _normalize_set(allowed)

    incidents: Dict[Tuple[int, int], List[Tuple[int, int, bool]]] = defaultdict(list)
    edge_faces: Dict[Tuple[int, int], Set[int]] = defaultdict(set)
    for face in faces:
        for index, (first, second) in enumerate(face.edges()):
            edge = _edge_key(first, second)
            direction = _edge_direction(first, second)
            incidents[edge].append((face.order, direction, first == second))
            edge_faces[edge].add(face.order)

    # Union any faces that share an edge with at least two incident faces.
    parent = list(range(len(faces)))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for edge, incident_faces in edge_faces.items():
        if len(incident_faces) >= 2:
            ordered = sorted(incident_faces)
            for other in ordered[1:]:
                union(ordered[0], other)

    components: Dict[int, List[int]] = defaultdict(list)
    for face in faces:
        components[find(face.order)].append(face.order)

    pending: Set[int] = set()
    pending_edges: List[PendingEdge] = []
    for edge, occurrences in incidents.items():
        unique_faces = sorted(edge_faces[edge])
        nonmanifold_reason = None
        if edge[0] == edge[1]:
            nonmanifold_reason = "self-edge faces"
        elif len(unique_faces) > 2:
            nonmanifold_reason = "more than two incident faces"
        elif len(occurrences) > 2:
            nonmanifold_reason = "edge occurs more than twice"
        elif len(unique_faces) == 2:
            face_orders = {occurrence[0] for occurrence in occurrences}
            if len(face_orders) < 2:
                nonmanifold_reason = "repeated edge in one face"
        if nonmanifold_reason:
            pending.add(find(unique_faces[0]))
            pending_edges.append(PendingEdge(
                edge, tuple(order + 1 for order in unique_faces), nonmanifold_reason))

    if require_triangles:
        for face in faces:
            if not face.is_triangle:
                pending.add(find(face.order))

    pending_faces: Set[int] = set()
    for root in pending:
        for order in components[root]:
            pending_faces.add(order + 1)

    records: List[FaceRecord] = []
    for face in faces:
        face.locked = _is_locklocked(face.order, locked_set)
        if allowed_set is not None:
            face.flip_allowed = face.number in allowed_set
        else:
            face.flip_allowed = not face.locked
        face.cost = _cost_for(face.order, costs)
        number = face.number
        if number in pending_faces:
            reason = "connected to a non-manifold or non-triangular patch"
            records.append(FaceRecord(face, False, FaceStatus.PENDING, reason))
        else:
            if face.locked:
                reason = "locked in original direction"
            elif not face.flip_allowed:
                reason = "not permitted to flip"
            else:
                reason = ""
            records.append(FaceRecord(face, False, FaceStatus.NORMALIZED, reason))

    conflicts: List[EdgeConflict] = []
    selected_cost: Number = Fraction(0)

    # Constraint graph uses only edges with exactly two incident faces.
    adjacency: Dict[int, List[Tuple[int, int, Tuple[int, int]]]] = defaultdict(list)
    for edge, occurrences in incidents.items():
        unique_faces = sorted(edge_faces[edge])
        if len(unique_faces) != 2 or len(occurrences) != 2:
            continue
        first_face, first_direction, first_self = occurrences[0]
        second_face, second_direction, second_self = occurrences[1]
        if first_self or second_self:
            continue
        parity = 1 if first_direction == second_direction else 0
        adjacency[first_face].append((second_face, parity, edge))
        adjacency[second_face].append((first_face, parity, edge))

    # Solve each component of the bivalent-edge constraint graph.
    constraint_roots: Dict[int, List[int]] = defaultdict(list)
    for face in faces:
        root = find(face.order)
        if root in pending:
            continue
        constraint_roots[root].append(face.order)

    solved_roots: Dict[int, int] = {}
    conflict_roots: Set[int] = set()
    for root, orders in constraint_roots.items():
        relative: Dict[int, int] = {}
        queue: List[int] = []
        start = orders[0]
        relative[start] = 0
        queue.append(start)
        contradiction: Optional[EdgeConflict] = None
        while queue and contradiction is None:
            current = queue.pop()
            for neighbor, parity, edge in adjacency[current]:
                expected = relative[current] ^ parity
                if neighbor in relative:
                    if relative[neighbor] != expected:
                        contradiction = EdgeConflict(
                            edge[0], edge[1],
                            tuple(sorted((faces[current].number, faces[neighbor].number))),
                            "inconsistent winding constraints around a cycle",
                        )
                        break
                else:
                    relative[neighbor] = expected
                    queue.append(neighbor)

        if contradiction is not None:
            conflict_roots.add(root)
            conflicts.append(contradiction)
            for order in orders:
                records[order].status = FaceStatus.CONFLICT
                records[order].reason = "unsatisfiable winding constraints"
            continue

        def is_fixed(record: FaceRecord) -> bool:
            return record.face.locked or not record.face.flip_allowed

        fixed_values = set()
        for order in orders:
            if is_fixed(records[order]):
                fixed_values.add(relative[order])
        if len(fixed_values) > 1:
            # Two or more faces that must keep their original direction
            # require different global complements.  Find an actual edge on a
            # path between two such faces so the report names original faces
            # and the original edge that blocks them, even when they are not
            # directly adjacent.
            fixed_orders = [order for order in orders if is_fixed(records[order])]
            target = None
            source = None
            for first in fixed_orders:
                for second in fixed_orders:
                    if relative[first] != relative[second]:
                        source, target = first, second
                        break
                if source is not None:
                    break
            parent_face: Dict[int, Tuple[int, Optional[Tuple[int, int]]]] = {
                source: (source, None)}
            queue = [source]
            while queue and target not in parent_face:
                current = queue.pop(0)
                for neighbor, unused_parity, edge in adjacency[current]:
                    if neighbor not in parent_face:
                        parent_face[neighbor] = (current, edge)
                        queue.append(neighbor)
            blocking_edge = (faces[source].vertex_indices[0],
                             faces[source].vertex_indices[1])
            blocking_faces = (source + 1, source + 1)
            if target in parent_face:
                previous, path_edge = parent_face[target]
                if path_edge is not None:
                    blocking_edge = path_edge
                blocking_faces = tuple(sorted((target + 1, faces[previous].number)))
            both_locked = (records[source].face.locked and
                           records[target].face.locked)
            conflicts.append(EdgeConflict(
                blocking_edge[0], blocking_edge[1], blocking_faces,
                "two connected faces are locked in incompatible directions"
                if both_locked else
                "two connected faces are required to keep incompatible directions",
            ))
            for order in orders:
                records[order].status = FaceStatus.CONFLICT
                records[order].reason = "required original directions are incompatible"
            conflict_roots.add(root)
            continue

        root_value: int
        if fixed_values:
            root_value = next(iter(fixed_values))
            cost = sum(
                (faces[order].cost for order in orders
                 if relative[order] ^ root_value),
                Fraction(0),
            )
        else:
            zero_flips = sum(
                (faces[order].cost for order in orders if relative[order] != 0),
                Fraction(0),
            )
            one_flips = sum(
                (faces[order].cost for order in orders if relative[order] ^ 1),
                Fraction(0),
            )
            zero_first = relative[min(orders)] == 0
            if zero_flips < one_flips:
                root_value = 0
            elif one_flips < zero_flips:
                root_value = 1
            else:
                # Equal price: keep the earliest original face unflipped.
                root_value = 0 if zero_first else 1
            cost = min(zero_flips, one_flips)

        solved_roots[root] = root_value
        selected_cost += cost
        for order in orders:
            record = records[order]
            record.flipped = bool(relative[order] ^ root_value)
            if record.flipped:
                record.reason = "flipped to oppose shared-edge direction"
            elif record.face.locked:
                record.reason = "locked in original direction"
            elif not record.face.flip_allowed:
                record.reason = "not permitted to flip"
            elif relative[order] ^ root_value:
                record.reason = "fixed by a required face"
            else:
                record.reason = "already opposed or open boundary"

    # Faces outside constraint components (isolated) stay in original order.
    for root, orders in constraint_roots.items():
        if root in solved_roots or root in conflict_roots:
            continue
        if root not in pending:
            for order in orders:
                record = records[order]
                record.status = FaceStatus.NORMALIZED
                record.flipped = False
                if record.face.locked:
                    record.reason = "locked in original direction"
                elif not record.face.flip_allowed:
                    record.reason = "not permitted to flip"
                else:
                    record.reason = "no shared-edge constraints"

    plan = OrientationPlan(
        document=document,
        faces=records,
        edges={edge: tuple(sorted(order + 1 for order in edge_faces[edge]))
               for edge in edge_faces},
        conflicts=conflicts,
        pending_edges=pending_edges,
        pending_faces=pending_faces,
        selected_cost=selected_cost,
    )
    return plan


# Convenience aliases for callers using different vocabulary.
OrientationPlanner = plan_orientation
repair_orientation = plan_orientation


def final_direction(record: FaceRecord, edge: Tuple[int, int]) -> Optional[int]:
    """Return the direction a face traverses ``edge`` after planned flipping."""
    indices = [corner.position for corner in record.corners]
    if len(indices) < 2:
        return None
    for index in range(len(indices)):
        first = indices[index]
        second = indices[(index + 1) % len(indices)]
        if _edge_key(first, second) == _edge_key(edge[0], edge[1]):
            return _edge_direction(first, second)
    return None


def check_plan(plan: OrientationPlan) -> List[dict]:
    """Check structural invariants of a plan without trusting the solver."""
    violations: List[dict] = []
    for edge, face_numbers in plan.edges.items():
        if len(face_numbers) != 2:
            continue
        first = plan.record(face_numbers[0])
        second = plan.record(face_numbers[1])
        if first.status != FaceStatus.NORMALIZED or second.status != FaceStatus.NORMALIZED:
            continue
        first_direction = final_direction(first, edge)
        second_direction = final_direction(second, edge)
        if first_direction is None or second_direction is None:
            violations.append({
                "edge": list(edge),
                "faces": list(face_numbers),
                "reason": "edge missing from a face",
            })
        elif first_direction == second_direction:
            violations.append({
                "edge": list(edge),
                "faces": list(face_numbers),
                "reason": "directions do not oppose each other",
            })
    return violations


def _replacement_line(source_line: str, tokens: Sequence[str]) -> str:
    newline = ""
    if source_line.endswith("\r\n"):
        newline = "\r\n"
    elif source_line.endswith("\n"):
        newline = "\n"
    elif source_line.endswith("\r"):
        newline = "\r"
    body = source_line[:len(source_line) - len(newline)] if newline else source_line
    leading = body[:len(body) - len(body.lstrip())]
    trailing = ""
    comment_at = body.find("#")
    if comment_at >= 0:
        trailing = " " + body[comment_at:]
        body = body[:comment_at]
    return "{}{} {}{}{}".format(
        leading, "f", " ".join(tokens), trailing, newline)


def write_normalized(plan: OrientationPlan, output_path: Union[str, Path]) -> Path:
    """Write a reopenable OBJ copy with normalized faces.

    Faces marked pending or conflicting keep their original corner order. Only
    normalized faces may be flipped.
    """
    output = Path(output_path)
    lines = list(plan.document.lines)
    for record in plan.faces:
        if record.status != FaceStatus.NORMALIZED:
            continue
        new_tokens = [corner.format_token() for corner in record.corners]
        original_tokens = [corner.token for corner in record.face.corners]
        if new_tokens == original_tokens:
            continue
        lines[record.face.line_index] = _replacement_line(
            plan.document.lines[record.face.line_index], new_tokens)
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(str(output), "w", encoding="utf-8", newline="") as handle:
        handle.write("".join(lines))
    return output


def _corner_payload(corner: Corner, document: ObjDocument) -> Tuple[float, ...]:
    """Build interleaved floats for a corner in PyWavefront's emit order."""
    position = document.vertices[corner.position - 1]
    has_color = len(position) == 6
    pos = position[0:3]
    color = position[3:6] if has_color else ()
    uv = corner.imported_texcoord if corner.imported_texcoord is not None else ()
    normal = corner.imported_normal if corner.imported_normal is not None else ()
    return tuple(uv) + tuple(color) + tuple(normal) + tuple(pos)


def _material_for_face(record: FaceRecord):
    name = record.face.material_name
    if name is None:
        return None
    return name


def _corner_identity(corner: Corner) -> Tuple[int, Optional[int], Optional[int]]:
    return (corner.position, corner.texcoord, corner.normal)


def _corner_identity_matches(planned: Corner, imported: Corner) -> bool:
    if _corner_identity(planned) != _corner_identity(imported):
        return False
    # Blank and zero optional slots intentionally import the same payload.
    return (planned.imported_texcoord == imported.imported_texcoord
            and planned.imported_normal == imported.imported_normal)


def verify_with_pywavefront(plan: OrientationPlan, output_path: Union[str, Path]) -> dict:
    """Re-import the written OBJ and compare each original face's corners.

    PyWavefront is the actual ingestion path.  Each material's interleaved
    vertex stream is consumed face by face using the corner payloads recorded
    when planning.  The triangulated ``mesh.faces`` order is deliberately not
    used as the source of truth.
    """
    import pywavefront

    output = Path(output_path)
    scene = pywavefront.Wavefront(
        str(output), create_materials=True, collect_faces=True)
    reparsed = parse_obj(output)

    corner_mismatches: List[dict] = []
    for record, imported in zip(plan.faces, reparsed.faces):
        if len(record.corners) != len(imported.corners) or not all(
                _corner_identity_matches(planned, actual)
                for planned, actual in zip(record.corners, imported.corners)):
            corner_mismatches.append({
                "face": record.number,
                "expected": [corner.format_token() for corner in record.corners],
                "imported": [corner.format_token() for corner in imported.corners],
            })
    if len(plan.faces) != len(reparsed.faces):
        corner_mismatches.append({
            "face": None,
            "expected": len(plan.faces),
            "imported": len(reparsed.faces),
        })

    faces_by_material: Dict[Optional[str], List[FaceRecord]] = defaultdict(list)
    for record in plan.faces:
        faces_by_material[_material_for_face(record)].append(record)

    stream_mismatches: List[dict] = []
    verified_faces: List[int] = []
    skipped_polygons: List[int] = []
    for material_name, records in faces_by_material.items():
        if material_name is None:
            candidates = [material for material in scene.materials.values()
                          if material.is_default]
            material = candidates[0] if candidates else None
        else:
            material = scene.materials.get(material_name)
        if material is None or not material.vertex_format:
            stream_mismatches.append({
                "material": material_name,
                "reason": "material missing after import",
            })
            continue
        if any(not record.face.is_triangle for record in records):
            # PyWavefront triangulates original polygons while emitting, so the
            # interleaved stream is not a linear copy of the original corners.
            # The original corner record is authoritative for face flips; the
            # triangulated order is not compared here.
            for record in records:
                if not record.face.is_triangle:
                    skipped_polygons.append(record.number)
            continue
        offset = 0
        python_vertices = list(material.vertices)
        for record in records:
            expected: List[float] = []
            for corner in record.corners:
                expected.extend(_corner_payload(corner, plan.document))
            imported = python_vertices[offset:offset + len(expected)]
            if len(imported) != len(expected) or expected != imported:
                stream_mismatches.append({
                    "face": record.number,
                    "expected": expected,
                    "imported": imported,
                })
            else:
                verified_faces.append(record.number)
            offset += len(expected)
        if offset != len(python_vertices):
            stream_mismatches.append({
                "material": material_name,
                "reason": "unconsumed vertex data after planned faces",
                "consumed": offset,
                "available": len(python_vertices),
            })

    return {
        "ok": not corner_mismatches and not stream_mismatches,
        "python_parser_corner_mismatches": corner_mismatches,
        "vertex_stream_mismatches": stream_mismatches,
        "verified_faces": sorted(verified_faces),
        "skipped_polygons": sorted(skipped_polygons),
    }


def normalize_obj(source: Union[str, Path],
                  output_path: Union[str, Path],
                  locked: Iterable[int] = None,
                  costs=None,
                  allowed: Iterable[int] = None,
                  require_triangles: bool = True,
                  verify: bool = True) -> NormalizationResult:
    """Parse, plan, write and optionally verify a normalized OBJ copy."""
    document = parse_obj(source)
    plan = plan_orientation(
        document, locked=locked, costs=costs, allowed=allowed,
        require_triangles=require_triangles)
    output = write_normalized(plan, output_path)
    violations = check_plan(plan)
    verification = verify_with_pywavefront(plan, output) if verify else {}
    report = plan.to_dict()
    report["output"] = str(output)
    report["source"] = str(Path(source))
    report["invariant_violations"] = violations
    report["verification"] = verification
    if verify and verification and not verification.get("ok"):
        raise OrientationVerificationError(
            "Re-import verification failed for {}. See report for details.".format(output))
    if violations:
        raise OrientationVerificationError(
            "Plan invariant violations remain for {}.".format(output))
    return NormalizationResult(plan, output, report, verification)


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Normalize shared-edge winding in triangular OBJ faces.")
    parser.add_argument("source")
    parser.add_argument("-o", "--output", required=True)
    parser.add_argument("--locked", default="",
                        help="comma separated one-based original face numbers")
    parser.add_argument("--allowed", default=None,
                        help="comma separated faces allowed to flip (default all)")
    parser.add_argument("--costs", default=None,
                        help="JSON mapping or comma separated face costs")
    parser.add_argument("--no-verify", action="store_true")
    arguments = parser.parse_args(argv)
    locked = [int(value) for value in arguments.locked.split(",") if value.strip()]
    allowed = None
    if arguments.allowed:
        allowed = [int(value) for value in arguments.allowed.split(",") if value.strip()]
    costs = None
    if arguments.costs:
        try:
            costs = json.loads(arguments.costs)
        except ValueError:
            costs = [value.strip() for value in arguments.costs.split(",")]
    result = normalize_obj(arguments.source, arguments.output, locked=locked,
                           costs=costs, allowed=allowed,
                           verify=not arguments.no_verify)
    print(json.dumps(result.report, indent=2, ensure_ascii=False))
    return 0 if result.plan.solved else 3


if __name__ == "__main__":
    sys.exit(_main())
