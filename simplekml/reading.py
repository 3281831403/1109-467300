"""Reconcile several survey-team ``reading`` KML tables into one fixed public table.

Each incoming KML file calls its extension table ``reading`` and references it
through a file-local ``schemaUrl="#reading"``.  Those fragment identifiers are
only valid inside the file that declares the ``<Schema id="reading">``; when the
files are merged the schema ids must be namespaced per source and every
``schemaUrl`` must point at a declaration that actually exists in the merged
document.

The merged product contains:

* exactly one fixed public :class:`simplekml.Schema` (the issued finished
  table) whose column names, KML types and field positions come from a
  :class:`PublicContract`; every approved public value is written through
  :class:`simplekml.SchemaData` against that single schema;
* one private :class:`simplekml.Schema` per source table, mirroring that
  source's original ``reading`` declaration and raw values, so fields without
  an approved conversion stay attached as source evidence and never occupy a
  public column.

Approval semantics implemented here:

* a source field may only feed a public column when its source policy allows
  the field/type/unit and an active sign-off ticket approves the concrete
  conversion;
* gx array fields are only written to the public table when the number of
  array values equals the number of track points (``gx:coord`` entries);
* when several active signed conversions for one feature/column produce
  disagreeing results the public column is withheld from every candidate;
* a later effective replacement ticket that supersedes the conflicting tickets
  resolves the ambiguity using only the replacement version; the fixed public
  declaration and its reading convention are never changed;
* output is deterministic: sources are canonicalised by stable source id, so
  swapping the order of the incoming files does not change the approved public
  columns.

The reader uses only ordinary ``xml.etree.ElementTree`` parsing (no KML writer
dependency) so the same module can also drive an independent XML checker.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Optional
import xml.etree.ElementTree as ET

from simplekml import Kml
from simplekml.base import Kmlable

READING_PUBLIC_SCHEMA_ID = "reading_public"
CONFLICT_EPS = Decimal("0.000001")
INTEGER_TYPES = {"int", "uint", "short", "ushort", "long", "ulong"}
ACTIVE_TICKET_STATUSES = {"valid", "approved", "signed", "active", "effective"}


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class ColumnSpec:
    """One reserved column of the fixed public finished table."""

    name: str
    type: str = "string"
    array: bool = False
    displayname: Optional[str] = None
    unit: Optional[str] = None
    position: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any], position: int = 0) -> "ColumnSpec":
        return cls(
            name=str(data["name"]),
            type=str(data.get("type", "string")),
            array=bool(data.get("array", False)),
            displayname=data.get("displayname") or data.get("displayName"),
            unit=data.get("unit"),
            position=int(data.get("position", position)),
        )


@dataclass
class PublicContract:
    """The single fixed public table declaration used by the validator."""

    schema_id: str = READING_PUBLIC_SCHEMA_ID
    schema_name: str = "reading_public"
    document_name: str = "Merged survey readings"
    version: str = "1"
    columns: list[ColumnSpec] = field(default_factory=list)

    def column(self, name: str) -> Optional[ColumnSpec]:
        for col in self.columns:
            if col.name == name:
                return col
        return None

    @property
    def scalar_columns(self) -> list[ColumnSpec]:
        return [c for c in self.columns if not c.array]

    @property
    def array_columns(self) -> list[ColumnSpec]:
        return [c for c in self.columns if c.array]

    def ordered_columns(self) -> list[ColumnSpec]:
        return sorted(self.columns, key=lambda c: (c.position, c.name))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PublicContract":
        if "contract" in data and isinstance(data["contract"], dict):
            data = data["contract"]
        raw_columns = data.get("columns") or data.get("fields") or []
        columns = [ColumnSpec.from_dict(col, index) for index, col in enumerate(raw_columns)]
        return cls(
            schema_id=str(data.get("schema_id") or data.get("schemaId") or READING_PUBLIC_SCHEMA_ID),
            schema_name=str(data.get("schema_name") or data.get("schemaName") or data.get("name") or "reading_public"),
            document_name=str(data.get("document_name") or data.get("documentName") or "Merged survey readings"),
            version=str(data.get("version", "1")),
            columns=columns,
        )


def default_contract() -> PublicContract:
    """Built-in fixed public contract matching the reading reconciliation scenario."""
    return PublicContract(
        schema_id=READING_PUBLIC_SCHEMA_ID,
        schema_name="reading_public",
        document_name="Survey reading merge (fixed public table)",
        version="1",
        columns=[
            ColumnSpec("load_kg", "float", False, "载荷(千克)", "kg", 0),
            ColumnSpec("observer", "string", False, "观测员", None, 1),
            ColumnSpec("temp_c", "float", True, "观测温度(摄氏度)", "degC", 2),
        ],
    )


@dataclass
class FieldDecl:
    """A field declared by a source ``<Schema>``."""

    name: str
    type: str = "string"
    array: bool = False
    displayname: Optional[str] = None


@dataclass
class SourceSchema:
    """A schema declaration found inside one source KML file."""

    schema_id: str
    name: Optional[str]
    fields: list[FieldDecl] = field(default_factory=list)


@dataclass
class DataBlock:
    """One ``<SchemaData>`` block of a source feature, with raw values."""

    schema_ref: str
    simple: list[tuple[str, str]] = field(default_factory=list)
    arrays: list[tuple[str, list[str]]] = field(default_factory=list)


@dataclass
class SourceFeature:
    """A Placemark/geometry carrier parsed from a source KML file."""

    source_id: str
    key: str
    name: str
    kind: str
    placemark_id: Optional[str]
    folder_path: list[str]
    whens: list[str]
    coords: list[tuple[float, float, float]]
    blocks: list[DataBlock] = field(default_factory=list)

    @property
    def point_count(self) -> int:
        return len(self.coords)

    def field_values(self, field_name: str) -> Optional[list[str]]:
        """Return raw values for a field across the primary reading block.

        Scalar fields return a one-element list; array fields return all
        ``gx:value`` texts.  ``None`` means the field is absent.
        """
        for block in self.blocks:
            for name, values in block.arrays:
                if name == field_name:
                    return list(values)
            for name, value in block.simple:
                if name == field_name:
                    return [value]
        return None


@dataclass
class TreeNode:
    """Ordinary-XML tree node used to replay source container order."""

    kind: str  # "folder" or "feature"
    name: Optional[str] = None
    children: list["TreeNode"] = field(default_factory=list)
    feature: Optional[SourceFeature] = None


@dataclass
class SourceBundle:
    """One incoming KML file with its file-local ``reading`` declarations."""

    source_id: str
    label: str
    path: str
    order_index: int
    schemas: dict[str, SourceSchema]
    features: list[SourceFeature]
    tree: list[TreeNode]
    document_name: Optional[str] = None


@dataclass
class Ticket:
    """A signed approval (sign-off ticket) for one source conversion."""

    ticket_id: str
    source: str
    field: str
    column: str
    conversion: dict[str, Any] = field(default_factory=lambda: {"kind": "identity"})
    status: str = "valid"
    seq: int = 0
    replaces: list[str] = field(default_factory=list)
    effective: bool = True
    unit_from: Optional[str] = None
    feature: Optional[str] = None
    note: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Ticket":
        return cls(
            ticket_id=str(data["ticket_id"] or data["id"]),
            source=str(data["source"] or data["source_id"]),
            field=str(data["field"] or data["source_field"]),
            column=str(data["column"] or data["public_column"] or data["target"]),
            conversion=dict(data.get("conversion") or {"kind": "identity"}),
            status=str(data.get("status", "valid")),
            seq=int(data.get("seq", data.get("sequence", 0)) or 0),
            replaces=[str(x) for x in (data.get("replaces") or data.get("supersedes") or [])],
            effective=bool(data.get("effective", True)),
            unit_from=data.get("unit_from") or data.get("from_unit"),
            feature=data.get("feature") or data.get("feature_key") or data.get("track"),
            note=data.get("note"),
        )

    def is_active(self) -> bool:
        return bool(self.effective) and self.status.strip().lower() in ACTIVE_TICKET_STATUSES


@dataclass
class FieldPolicy:
    """Allowed field name/type/unit for one source table."""

    name: str
    type: str = "string"
    array: bool = False
    unit: Optional[str] = None
    conversion: Optional[dict[str, Any]] = None
    ticket_id: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FieldPolicy":
        return cls(
            name=str(data["name"] or data["field"]),
            type=str(data.get("type", "string")),
            array=bool(data.get("array", False)),
            unit=data.get("unit"),
            conversion=data.get("conversion"),
            ticket_id=data.get("ticket") or data.get("ticket_id"),
        )


@dataclass
class SourcePolicy:
    source_id: str
    label: str
    file: Optional[str] = None
    match: Optional[str] = None
    allowed_fields: dict[str, FieldPolicy] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, source_id: str, data: dict[str, Any]) -> "SourcePolicy":
        raw_fields = data.get("allowed_fields") or data.get("fields") or []
        return cls(
            source_id=source_id,
            label=str(data.get("label") or data.get("name") or source_id),
            file=data.get("file") or data.get("path"),
            match=data.get("match") or data.get("contains"),
            allowed_fields={
                fp.name: fp for fp in (FieldPolicy.from_dict(f) for f in raw_fields)
            },
        )


class PolicySet:
    def __init__(self, sources: dict[str, SourcePolicy]):
        self.sources = sources

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PolicySet":
        if "policies" in data and isinstance(data["policies"], dict):
            data = data["policies"]
        raw_sources = data.get("sources", data)
        if isinstance(raw_sources, list):
            sources = {}
            for item in raw_sources:
                sid = str(item.get("source_id") or item.get("id") or item.get("source"))
                sources[sid] = SourcePolicy.from_dict(sid, item)
        else:
            sources = {
                str(sid): SourcePolicy.from_dict(str(sid), payload or {})
                for sid, payload in raw_sources.items()
                if isinstance(payload, dict)
            }
        return cls(sources)

    @classmethod
    def load(cls, path: str | Path) -> "PolicySet":
        return cls.from_dict(load_json(path))

    def match_source_id(self, path: str | Path) -> Optional[str]:
        name = Path(path).name
        stem = Path(path).stem
        for sid, policy in self.sources.items():
            if policy.file and Path(policy.file).name == name:
                return sid
        for sid, policy in self.sources.items():
            if policy.match and policy.match in name:
                return sid
        for sid, policy in self.sources.items():
            if sid in stem or stem == policy.file:
                return sid
        return None

    def field_policy(self, source_id: str, field_name: str) -> Optional[FieldPolicy]:
        source = self.sources.get(source_id)
        if source is None:
            return None
        return source.allowed_fields.get(field_name)


def load_json(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def tickets_from_data(data: Any) -> list[Ticket]:
    if isinstance(data, list):
        raw_tickets = data
    elif isinstance(data, dict):
        raw_tickets = data.get("tickets") or data.get("signoffs") or data.get("approvals") or []
    else:
        raw_tickets = []
    return [Ticket.from_dict(item) for item in raw_tickets if isinstance(item, dict)]


def load_tickets(path: str | Path) -> list[Ticket]:
    return tickets_from_data(load_json(path))


# ---------------------------------------------------------------------------
# Ordinary XML reading of source KML files
# ---------------------------------------------------------------------------

def _local_name(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _direct_children(elem: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in list(elem) if _local_name(child.tag) == name]


def _first_direct_child(elem: ET.Element, name: str) -> Optional[ET.Element]:
    children = _direct_children(elem, name)
    return children[0] if children else None


def _descendants(elem: ET.Element, name: str) -> list[ET.Element]:
    return [node for node in elem.iter() if _local_name(node.tag) == name]


def _child_text(elem: ET.Element, name: str) -> Optional[str]:
    child = _first_direct_child(elem, name)
    if child is None or child.text is None:
        return None
    return child.text.strip() or None


def parse_coordinate_text(text: Optional[str]) -> list[tuple[float, float, float]]:
    """Parse KML ``coordinates`` (comma separated) or gx:coord (space separated)."""
    if not text:
        return []
    tokens = text.split()
    if "," in text:
        coordinates = []
        for token in tokens:
            parts = token.split(",")
            if len(parts) < 2 or not parts[0] or not parts[1]:
                continue
            longitude = float(parts[0])
            latitude = float(parts[1])
            altitude = float(parts[2]) if len(parts) > 2 and parts[2] else 0.0
            coordinates.append((longitude, latitude, altitude))
        return coordinates
    if len(tokens) >= 2:
        return [(float(tokens[0]), float(tokens[1]), float(tokens[2]) if len(tokens) > 2 else 0.0)]
    return []


def _parse_feature(placemark: ET.Element, source_id: str, folder_path: list[str], ordinal: int) -> SourceFeature:
    placemark_id = placemark.get("id")
    name = _child_text(placemark, "name") or placemark_id or f"feature-{ordinal}"

    track = None
    for candidate in _descendants(placemark, "Track"):
        track = candidate
        break

    whens: list[str] = []
    coords: list[tuple[float, float, float]] = []
    kind = "other"
    if track is not None:
        kind = "track"
        for when in _direct_children(track, "when"):
            if when.text:
                whens.append(when.text.strip())
        for coord in _direct_children(track, "coord"):
            coords.extend(parse_coordinate_text(coord.text))
    else:
        point = None
        line = None
        for candidate in _descendants(placemark, "Point"):
            point = candidate
            break
        for candidate in _descendants(placemark, "LineString"):
            line = candidate
            break
        geometry = point if point is not None else line
        if geometry is not None:
            coord_text_el = _first_direct_child(geometry, "coordinates")
            if coord_text_el is not None:
                coords = parse_coordinate_text(coord_text_el.text)
            kind = "point" if point is not None else "linestring"

    blocks: list[DataBlock] = []
    for schema_data in _descendants(placemark, "SchemaData"):
        ref = SchemaData_normalize(schema_data.get("schemaUrl"))
        simple: list[tuple[str, str]] = []
        for simple_data in _direct_children(schema_data, "SimpleData"):
            field_name = simple_data.get("name")
            if field_name is not None:
                simple.append((field_name, simple_data.text or ""))
        arrays: list[tuple[str, list[str]]] = []
        for array_data in _direct_children(schema_data, "SimpleArrayData"):
            field_name = array_data.get("name")
            if field_name is None:
                continue
            values = [value.text or "" for value in _direct_children(array_data, "value")]
            arrays.append((field_name, values))
        blocks.append(DataBlock(schema_ref=ref or "reading", simple=simple, arrays=arrays))

    # Globally unique stable key: source id is namespaced onto the original
    # placemark id so the same source-local id (e.g. "PM-1" in every team
    # file) can never collide in the merged document or report.
    local_key = placemark_id or f"feature-{ordinal}"
    key = f"{source_id}__{local_key}"
    return SourceFeature(
        source_id=source_id,
        key=key,
        name=name,
        kind=kind,
        placemark_id=placemark_id,
        folder_path=list(folder_path),
        whens=whens,
        coords=coords,
        blocks=blocks,
    )


def SchemaData_normalize(url: Optional[str]) -> str:
    if url is None:
        return ""
    bare = str(url).strip()
    while bare.startswith("#"):
        bare = bare[1:]
    return bare


def _parse_container(elem: ET.Element, source_id: str, ancestor_names: list[str], ordinal_counter: list[int]) -> TreeNode:
    container_name = _child_text(elem, "name")
    chain = list(ancestor_names)
    if container_name:
        chain.append(container_name)
    nodes: list[TreeNode] = []
    for child in list(elem):
        local = _local_name(child.tag)
        if local in ("Folder", "Document"):
            nodes.append(_parse_container(child, source_id, chain, ordinal_counter))
        elif local == "Placemark":
            ordinal_counter[0] += 1
            feature = _parse_feature(child, source_id, chain, ordinal_counter[0])
            nodes.append(TreeNode(kind="feature", name=feature.name, feature=feature))
    return TreeNode(kind="folder", name=container_name, children=nodes)


def _iter_feature_nodes(nodes: Iterable[TreeNode]) -> Iterable[TreeNode]:
    for node in nodes:
        if node.kind == "feature" and node.feature is not None:
            yield node
        else:
            yield from _iter_feature_nodes(node.children)


def read_source(path: str | Path, source_id: Optional[str] = None, label: Optional[str] = None,
               order_index: int = 0) -> SourceBundle:
    """Read one source KML file with ordinary XML parsing.

    The file is parsed in isolation: its ``#reading`` fragment identifiers are
    bound only to the ``<Schema>`` declarations found in this same file.
    """
    path = Path(path)
    root = ET.fromstring(path.read_bytes())
    sid = source_id or path.stem

    schemas: dict[str, SourceSchema] = {}
    for schema_elem in _descendants(root, "Schema"):
        schema_id = schema_elem.get("id") or schema_elem.get("name") or f"schema-{len(schemas)}"
        fields: list[FieldDecl] = []
        for field_elem in list(schema_elem):
            local = _local_name(field_elem.tag)
            if local == "SimpleField":
                fields.append(FieldDecl(
                    name=str(field_elem.get("name", "")),
                    type=str(field_elem.get("type", "string")),
                    array=False,
                    displayname=_child_text(field_elem, "displayName"),
                ))
            elif local == "SimpleArrayField":
                fields.append(FieldDecl(
                    name=str(field_elem.get("name", "")),
                    type=str(field_elem.get("type", "string")),
                    array=True,
                    displayname=_child_text(field_elem, "displayName"),
                ))
        schemas[schema_id] = SourceSchema(schema_id=schema_id, name=schema_elem.get("name"), fields=fields)

    top_containers = [child for child in list(root) if _local_name(child.tag) in ("Document", "Folder")]
    tree: list[TreeNode] = []
    document_name: Optional[str] = None
    ordinal_counter = [0]
    if not top_containers:
        parsed = _parse_container(root, sid, [], ordinal_counter)
        tree = parsed.children
        document_name = parsed.name
    else:
        for container in top_containers:
            parsed = _parse_container(container, sid, [], ordinal_counter)
            if document_name is None:
                document_name = parsed.name
            tree.extend(parsed.children)

    features = [node.feature for node in _iter_feature_nodes(tree) if node.feature is not None]
    return SourceBundle(
        source_id=sid,
        label=label or document_name or path.stem,
        path=str(path),
        order_index=order_index,
        schemas=schemas,
        features=features,
        tree=tree,
        document_name=document_name,
    )


def read_sources(paths: Iterable[str | Path], policies: Optional[PolicySet] = None) -> list[SourceBundle]:
    bundles = []
    for index, path in enumerate(paths):
        source_id = policies.match_source_id(path) if policies is not None else None
        label = None
        if policies is not None and source_id is not None and source_id in policies.sources:
            label = policies.sources[source_id].label
        bundles.append(read_source(path, source_id=source_id, label=label, order_index=index))
    return bundles


# ---------------------------------------------------------------------------
# Conversions and reconciliation
# ---------------------------------------------------------------------------

def convert_decimal(raw: Any, conversion: dict[str, Any]) -> Decimal:
    """Apply a signed unit conversion to one raw numeric value."""
    value = Decimal(str(raw).strip())
    kind = str(conversion.get("kind", "identity")).lower()
    if kind in ("identity", "none", "direct"):
        return value
    if kind == "scale":
        return value * Decimal(str(conversion.get("factor", 1)))
    if kind == "affine":
        return value * Decimal(str(conversion.get("scale", 1))) + Decimal(str(conversion.get("offset", 0)))
    if kind in ("fahrenheit_to_celsius", "f_to_c", "ftoc"):
        return (value - Decimal("32")) * Decimal("5") / Decimal("9")
    if kind in ("celsius_to_fahrenheit", "c_to_f", "ctof"):
        return value * Decimal("9") / Decimal("5") + Decimal("32")
    raise ValueError(f"unsupported conversion kind: {kind!r}")


def format_canonical(value: Decimal, target_type: str) -> str:
    """Render a converted value using the lexical form expected by the declaration."""
    target = (target_type or "string").lower()
    if target in INTEGER_TYPES:
        integral = value.to_integral_value()
        if integral != value:
            raise ValueError(f"integer column {target!r} received non-integral value {value}")
        return str(int(integral))
    if target in ("float", "double", "decimal"):
        return format(value, "f")
    return str(value)


@dataclass
class Candidate:
    ticket: Ticket
    field_name: str
    is_array: bool
    raw_values: list[str]
    converted: list[Any]  # Decimal for numeric columns, raw str for string columns
    ok: bool
    reason: Optional[str] = None

    def audit(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket.ticket_id,
            "source_field": self.field_name,
            "is_array": self.is_array,
            "raw": self.raw_values,
            "converted": [value if isinstance(value, str) else format(value, "f") for value in self.converted],
            "ok": self.ok,
            "reason": self.reason,
        }


@dataclass
class ColumnDecision:
    column: str
    status: str  # approved | withheld | absent
    reason: Optional[str] = None
    ticket_ids: list[str] = field(default_factory=list)
    value: Optional[str] = None
    array: Optional[list[str]] = None
    candidates: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class FeatureResult:
    feature: SourceFeature
    decisions: dict[str, ColumnDecision] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class MergeResult:
    contract: PublicContract
    bundles: list[SourceBundle]
    feature_results: list[FeatureResult]
    events: list[dict[str, Any]]

    def feature_result(self, key: str) -> Optional[FeatureResult]:
        for result in self.feature_results:
            if result.feature.key == key:
                return result
        return None

    def public_content(self) -> dict[str, dict[str, Any]]:
        """Canonical approved public column content keyed by stable feature key."""
        content: dict[str, dict[str, Any]] = {}
        for result in self.feature_results:
            entry: dict[str, Any] = {}
            for column, decision in result.decisions.items():
                if decision.status == "approved":
                    entry[column] = {"scalar": decision.value} if decision.value is not None else {"array": decision.array}
            content[result.feature.key] = entry
        return content


def _evaluate_candidate(feature: SourceFeature, column: ColumnSpec, ticket: Ticket,
                       policies: Optional[PolicySet]) -> Candidate:
    raw = feature.field_values(ticket.field)
    if raw is None:
        return Candidate(ticket, ticket.field, column.array, [], [], False, "source_field_missing")
    if policies is not None and feature.source_id in policies.sources and ticket.field not in policies.sources[feature.source_id].allowed_fields:
        return Candidate(ticket, ticket.field, column.array, list(raw), [], False, "field_not_allowed_by_source_policy")

    is_array = column.array
    if is_array:
        expected = feature.point_count
        if len(raw) != expected:
            return Candidate(
                ticket, ticket.field, True, list(raw), [], False,
                f"array_length_mismatch: {len(raw)} values for {expected} points",
            )
        try:
            converted = [convert_decimal(item, ticket.conversion) for item in raw]
        except (InvalidOperation, ValueError) as exc:
            return Candidate(ticket, ticket.field, True, list(raw), [], False, f"unconvertible_value: {exc}")
        if any(not d.is_finite() for d in converted):
            return Candidate(ticket, ticket.field, True, list(raw), [], False, "non_finite_conversion")
        return Candidate(ticket, ticket.field, True, list(raw), converted, True)

    raw_value = raw[0]
    if column.type.lower() == "string":
        return Candidate(ticket, ticket.field, False, [raw_value], [raw_value], True)
    try:
        converted_scalar = convert_decimal(raw_value, ticket.conversion)
    except (InvalidOperation, ValueError) as exc:
        return Candidate(ticket, ticket.field, False, [raw_value], [], False, f"unconvertible_value: {exc}")
    if not converted_scalar.is_finite():
        return Candidate(ticket, ticket.field, False, [raw_value], [], False, "non_finite_conversion")
    return Candidate(ticket, ticket.field, False, [raw_value], [converted_scalar], True)


def _is_number(text: str) -> bool:
    try:
        Decimal(str(text).strip())
        return True
    except (InvalidOperation, ValueError):
        return False


def _sequences_conflict(valid: list[Candidate], column: ColumnSpec) -> bool:
    if column.array:
        sequences = [c.converted for c in valid]
        length = len(sequences[0])
        if any(len(seq) != length for seq in sequences):
            return True
        for index in range(length):
            if any(abs(seq[index] - sequences[0][index]) > CONFLICT_EPS for seq in sequences[1:]):
                return True
        return False
    values = [c.converted[0] for c in valid]
    if all(isinstance(value, Decimal) for value in values):
        return any(abs(value - values[0]) > CONFLICT_EPS for value in values[1:])
    return any(value != values[0] for value in values[1:])


def reconcile(bundles: list[SourceBundle], contract: PublicContract,
              tickets: list[Ticket], policies: Optional[PolicySet] = None) -> MergeResult:
    """Apply the approval/replacement/array rules and produce per-feature decisions."""
    # Canonical order is the stable source id, never the order in which the
    # incoming files were listed or passed: swapped delivery order must yield
    # identical approved public columns.
    canonical_bundles = sorted(bundles, key=lambda b: b.source_id)
    active_tickets = [ticket for ticket in tickets if ticket.is_active()]
    replaced_ids = {
        replaced
        for ticket in active_tickets
        for replaced in ticket.replaces
    }
    replacement_ticket_ids = {ticket.ticket_id for ticket in active_tickets if ticket.replaces}

    feature_results: list[FeatureResult] = []
    events: list[dict[str, Any]] = []

    for bundle in canonical_bundles:
        for feature in bundle.features:
            result = FeatureResult(feature=feature)
            for column in contract.ordered_columns():
                matching = [
                    ticket for ticket in active_tickets
                    if ticket.source == feature.source_id
                    and ticket.column == column.name
                    and (not ticket.feature or ticket.feature == feature.key)
                ]
                candidates_tickets = [
                    ticket for ticket in sorted(matching, key=lambda t: (t.seq, t.ticket_id))
                    if ticket.ticket_id not in replaced_ids
                ]
                if not candidates_tickets:
                    result.decisions[column.name] = ColumnDecision(
                        column=column.name, status="absent", reason="no_active_signoff",
                        ticket_ids=[t.ticket_id for t in matching],
                    )
                    continue

                candidates = [_evaluate_candidate(feature, column, ticket, policies) for ticket in candidates_tickets]
                valid = [candidate for candidate in candidates if candidate.ok]
                ticket_ids = [ticket.ticket_id for ticket in candidates_tickets]

                if not valid:
                    # A feature that simply does not carry this source field has
                    # nothing to publish for the column; that is "absent", not a
                    # withholding.  Existing-but-invalid data (short arrays,
                    # conflicts, unconvertible values, policy denials) withholds.
                    if candidates and all(candidate.reason == "source_field_missing" for candidate in candidates):
                        result.decisions[column.name] = ColumnDecision(
                            column=column.name, status="absent", reason="source_field_absent",
                            ticket_ids=ticket_ids,
                        )
                        continue
                    reason = candidates[0].reason if candidates else "no_valid_candidate"
                    decision = ColumnDecision(
                        column=column.name, status="withheld", reason=reason,
                        ticket_ids=ticket_ids, candidates=[c.audit() for c in candidates],
                    )
                    result.decisions[column.name] = decision
                    event = {"feature": feature.key, "source": feature.source_id, "column": column.name,
                             "outcome": "withheld", "reason": reason, "tickets": ticket_ids}
                    result.events.append(event)
                    events.append(event)
                    continue

                if _sequences_conflict(valid, column):
                    decision = ColumnDecision(
                        column=column.name, status="withheld", reason="conflicting_conversions",
                        ticket_ids=ticket_ids, candidates=[c.audit() for c in valid],
                    )
                    result.decisions[column.name] = decision
                    event = {"feature": feature.key, "source": feature.source_id, "column": column.name,
                             "outcome": "withheld", "reason": "conflicting_conversions", "tickets": ticket_ids,
                             "candidates": [c.audit() for c in valid]}
                    result.events.append(event)
                    events.append(event)
                    continue

                chosen = valid[0]
                used_replacement = chosen.ticket.ticket_id in replacement_ticket_ids or any(
                    chosen.ticket.ticket_id in ticket.replaces for ticket in candidates_tickets
                )
                if column.array:
                    try:
                        rendered = [format_canonical(value, column.type) for value in chosen.converted]
                    except ValueError as exc:
                        decision = ColumnDecision(
                            column=column.name, status="withheld", reason=f"type_render_error: {exc}",
                            ticket_ids=ticket_ids, candidates=[c.audit() for c in candidates],
                        )
                        result.decisions[column.name] = decision
                        events.append({"feature": feature.key, "column": column.name, "outcome": "withheld",
                                       "reason": decision.reason})
                        continue
                    decision = ColumnDecision(
                        column=column.name, status="approved",
                        reason="replacement_applied" if used_replacement else "approved",
                        ticket_ids=ticket_ids, array=rendered, candidates=[c.audit() for c in valid],
                    )
                else:
                    try:
                        rendered = format_canonical(chosen.converted[0], column.type)
                    except ValueError as exc:
                        decision = ColumnDecision(
                            column=column.name, status="withheld", reason=f"type_render_error: {exc}",
                            ticket_ids=ticket_ids, candidates=[c.audit() for c in candidates],
                        )
                        result.decisions[column.name] = decision
                        events.append({"feature": feature.key, "column": column.name, "outcome": "withheld",
                                       "reason": decision.reason})
                        continue
                    decision = ColumnDecision(
                        column=column.name, status="approved",
                        reason="replacement_applied" if used_replacement else "approved",
                        ticket_ids=ticket_ids, value=rendered, candidates=[c.audit() for c in valid],
                    )
                result.decisions[column.name] = decision
                if used_replacement:
                    event = {"feature": feature.key, "source": feature.source_id, "column": column.name,
                             "outcome": "approved_replacement", "ticket": chosen.ticket.ticket_id,
                             "tickets": ticket_ids}
                    result.events.append(event)
                    events.append(event)

            feature_results.append(result)

    return MergeResult(contract=contract, bundles=canonical_bundles,
                       feature_results=feature_results, events=events)


# ---------------------------------------------------------------------------
# simplekml writing
# ---------------------------------------------------------------------------

def private_schema_id(source_id: str, local_schema_id: str) -> str:
    if local_schema_id == "reading":
        return f"reading_private_{source_id}"
    return f"reading_private_{source_id}_{local_schema_id}"


def _reset_kml_ids() -> None:
    # Pinned semantic schema ids already guarantee cross-document uniqueness;
    # resetting the auto counter makes rebuilds byte-stable regardless of how
    # many Kml objects were created earlier in the process.
    Kmlable._globalid = 0


def build_merged_kml(result: MergeResult) -> Kml:
    """Build the merged KML document through simplekml SchemaData writing."""
    _reset_kml_ids()
    contract = result.contract
    kml = Kml(name=contract.document_name, open=1)
    document = kml.document

    public_schema = document.newschema(name=contract.schema_name, id=contract.schema_id)
    for column in contract.ordered_columns():
        if column.array:
            public_schema.newgxsimplearrayfield(column.name, column.type, column.displayname)
        else:
            public_schema.newsimplefield(column.name, column.type, column.displayname)

    private_ids: dict[tuple[str, str], str] = {}
    for bundle in result.bundles:
        for local_id, source_schema in bundle.schemas.items():
            pid = private_schema_id(bundle.source_id, local_id)
            private_ids[(bundle.source_id, local_id)] = pid
            private_schema = document.newschema(
                name=source_schema.name or f"reading_{bundle.source_id}", id=pid,
            )
            for field in source_schema.fields:
                if field.array:
                    private_schema.newgxsimplearrayfield(field.name, field.type, field.displayname)
                else:
                    private_schema.newsimplefield(field.name, field.type, field.displayname)

    results_by_source: dict[str, dict[str, FeatureResult]] = {}
    for feature_result in result.feature_results:
        results_by_source.setdefault(feature_result.feature.source_id, {})[feature_result.feature.key] = feature_result

    for bundle in result.bundles:
        source_folder = document.newfolder(name=bundle.label or bundle.source_id)
        source_results = results_by_source.get(bundle.source_id, {})
        _build_tree_nodes(source_folder, bundle.tree, bundle, source_results, private_ids, contract)

    return kml


def _build_tree_nodes(parent_folder: Any, nodes: list[TreeNode], bundle: SourceBundle,
                      source_results: dict[str, FeatureResult], private_ids: dict[tuple[str, str], str],
                      contract: PublicContract) -> None:
    for node in nodes:
        if node.kind == "folder":
            folder = parent_folder.newfolder(name=node.name or "folder")
            _build_tree_nodes(folder, node.children, bundle, source_results, private_ids, contract)
        elif node.feature is not None:
            feature_result = source_results.get(node.feature.key)
            _recreate_feature(parent_folder, node.feature, feature_result, bundle, private_ids, contract)


def _recreate_feature(folder: Any, feature: SourceFeature, result: Optional[FeatureResult],
                       bundle: SourceBundle, private_ids: dict[tuple[str, str], str],
                       contract: PublicContract) -> None:
    if feature.kind == "track":
        geometry = folder.newgxtrack(name=feature.name)
        if feature.whens:
            geometry.newwhen(list(feature.whens))
        if feature.coords:
            geometry.newgxcoord([tuple(coord) for coord in feature.coords])
    elif feature.kind == "point":
        if feature.coords:
            geometry = folder.newpoint(name=feature.name, coords=[tuple(feature.coords[0])])
        else:
            geometry = folder.newpoint(name=feature.name)
    elif feature.kind == "linestring":
        if feature.coords:
            geometry = folder.newlinestring(name=feature.name, coords=[tuple(coord) for coord in feature.coords])
        else:
            geometry = folder.newlinestring(name=feature.name)
    elif feature.kind == "other":
        geometry = folder.newplacemark(name=feature.name)

    # Carry the globally unique, source-namespaced stable feature key as the
    # output Placemark id so the finished product can be joined back to the
    # original source placemark without relying on renamed containers.
    placemark = getattr(geometry, "_placemark", geometry)
    if hasattr(placemark, "_id"):
        placemark._id = feature.key

    extended_data = geometry.extendeddata

    # The single fixed public table: always the primary SchemaData block and
    # always referencing the pinned public schema id.
    public_data = extended_data.schemadata
    public_data.schemaurl = contract.schema_id
    if result is not None:
        for column in contract.ordered_columns():
            decision = result.decisions.get(column.name)
            if decision is None or decision.status != "approved":
                continue
            if column.array:
                if decision.array is not None:
                    public_data.newgxsimplearraydata(column.name, list(decision.array))
            else:
                if decision.value is not None:
                    public_data.newsimpledata(column.name, decision.value)

    # Private source tables: one additional SchemaData per source block,
    # mirroring the original declaration and raw field values.
    for block in feature.blocks:
        pid = private_ids.get((feature.source_id, block.schema_ref))
        if pid is None:
            only_schema = next(iter(bundle.schemas.values()), None)
            pid = private_ids.get((feature.source_id, only_schema.schema_id)) if only_schema else None
        if pid is None:
            continue
        private_data = extended_data.newschemadata(pid)
        for field_name, raw_value in block.simple:
            private_data.newsimpledata(field_name, raw_value)
        for field_name, raw_values in block.arrays:
            private_data.newgxsimplearraydata(field_name, list(raw_values))


def build_report(result: MergeResult, source_paths: Optional[list[str]] = None,
                 ticket_paths: Optional[list[str]] = None) -> dict[str, Any]:
    return {
        "public_contract": {
            "schema_id": result.contract.schema_id,
            "schema_name": result.contract.schema_name,
            "version": result.contract.version,
            "columns": [
                {"name": c.name, "type": c.type, "array": c.array, "position": c.position,
                 "displayname": c.displayname, "unit": c.unit}
                for c in result.contract.ordered_columns()
            ],
        },
        "source_order": [b.source_id for b in result.bundles],
        "source_paths": source_paths or [b.path for b in result.bundles],
        "ticket_paths": ticket_paths or [],
        "features": [
            {
                "key": fr.feature.key,
                "source": fr.feature.source_id,
                "name": fr.feature.name,
                "kind": fr.feature.kind,
                "points": fr.feature.point_count,
                "folder_path": fr.feature.folder_path,
                "decisions": {
                    name: {
                        "status": decision.status,
                        "reason": decision.reason,
                        "tickets": decision.ticket_ids,
                        "value": decision.value,
                        "array": decision.array,
                    }
                    for name, decision in fr.decisions.items()
                },
                "events": fr.events,
            }
            for fr in result.feature_results
        ],
        "events": result.events,
    }


@dataclass
class MergeOutcome:
    result: MergeResult
    kml: Kml
    xml: str
    report: dict[str, Any]


def merge_reading_sources(
    source_paths: Iterable[str | Path],
    contract: Optional[PublicContract] = None,
    tickets: Optional[list[Ticket]] = None,
    policies: Optional[PolicySet] = None,
    output_path: Optional[str | Path] = None,
    report_path: Optional[str | Path] = None,
) -> MergeOutcome:
    """End-to-end merge: read sources, reconcile, write the merged KML.

    Source files may be supplied in any order; source identity is derived from
    the policy file match or the file stem, and all deterministic output is
    ordered by stable source id.
    """
    paths = [Path(p) for p in source_paths]
    bundles = read_sources(paths, policies=policies)

    resolved_contract = contract or default_contract()
    resolved_tickets = tickets or []
    result = reconcile(bundles, resolved_contract, resolved_tickets, policies)
    kml = build_merged_kml(result)
    xml = kml.kml(format=True)

    report = build_report(result, source_paths=[str(p) for p in paths])
    if output_path is not None:
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(xml, encoding="utf-8")
    if report_path is not None:
        report_file = Path(report_path)
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    return MergeOutcome(result=result, kml=kml, xml=xml, report=report)


# ---------------------------------------------------------------------------
# Command line entry point
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent


def discover_input_dir() -> Path:
    env_dir = Path(os.environ["READING_INPUT_DIR"]) if os.environ.get("READING_INPUT_DIR") else None
    candidates = [
        env_dir,
        Path.cwd() / "inputs",
        Path.cwd() / "sources",
        Path.cwd() / "fixtures" / "sources",
        REPO_ROOT / "fixtures" / "sources",
        REPO_ROOT / "inputs",
        REPO_ROOT / "sources",
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_dir() and any(candidate.glob("*.kml")):
            return candidate
    return REPO_ROOT / "fixtures" / "sources"


def resolve_asset(explicit: Optional[str], input_dir: Path, name: str) -> Optional[Path]:
    if explicit:
        path = Path(explicit)
        return path if path.is_file() else None
    candidates = [
        input_dir / name,
        input_dir.parent / name,
        Path.cwd() / name,
        REPO_ROOT / "fixtures" / name,
        REPO_ROOT / name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def discover_source_files(input_dir: Path, explicit_sources: Optional[list[str]] = None) -> list[Path]:
    if explicit_sources:
        return [Path(item) for item in explicit_sources]
    if input_dir.is_file():
        return [input_dir]
    files = sorted(input_dir.glob("*.kml"))
    sources_subdir = input_dir / "sources"
    if not files and sources_subdir.is_dir():
        files = sorted(sources_subdir.glob("*.kml"))
    return files


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="simplekml.reading",
        description="Merge survey reading KML sources into one fixed public SchemaData table.",
    )
    parser.add_argument("input_dir", nargs="?", help="directory containing source *.kml files")
    parser.add_argument("output", nargs="?", help="output merged KML path")
    parser.add_argument("--input-dir", dest="input_dir_opt", help="directory containing source *.kml files")
    parser.add_argument("--output-path", dest="output_opt", help="output merged KML path")
    parser.add_argument("--source", action="append", help="explicit source KML file (repeatable)")
    parser.add_argument("--contract", help="public contract JSON (fixed columns/declaration/order)")
    parser.add_argument("--tickets", help="sign-off tickets JSON")
    parser.add_argument("--policies", help="per-source allowed fields/types/conversions JSON")
    parser.add_argument("--report", help="merge report JSON output path")
    parser.add_argument("--no-report", action="store_true", help="do not write a report JSON")
    args = parser.parse_args(argv)

    input_dir = Path(args.input_dir_opt or args.input_dir or discover_input_dir())
    output_path = Path(args.output_opt or args.output or (REPO_ROOT / "output" / "merged.kml"))

    def resolve_optional(explicit: Optional[str], default_name: str) -> Optional[Path]:
        if explicit:
            path = Path(explicit)
            if not path.is_file():
                print(f"error: {default_name} file not found: {path}", flush=True)
                raise SystemExit(2)
            return path
        return resolve_asset(None, input_dir, default_name)

    contract_path = resolve_optional(args.contract, "contract.json")
    tickets_path = resolve_optional(args.tickets, "tickets.json")
    policies_path = resolve_optional(args.policies, "policies.json")

    contract = PublicContract.from_dict(load_json(contract_path)) if contract_path else default_contract()
    tickets = load_tickets(tickets_path) if tickets_path else []
    policies = PolicySet.load(policies_path) if policies_path else None

    source_files = discover_source_files(input_dir, args.source)
    missing_sources = [path for path in source_files if not path.is_file()]
    if missing_sources:
        print(f"error: source KML not found: {', '.join(map(str, missing_sources))}", flush=True)
        return 2
    if not source_files:
        print(f"error: no source .kml files found in {input_dir}", flush=True)
        return 2

    report_path = None if args.no_report else (Path(args.report) if args.report else output_path.with_suffix(".report.json"))

    outcome = merge_reading_sources(
        source_files,
        contract=contract,
        tickets=tickets,
        policies=policies,
        output_path=output_path,
        report_path=report_path,
    )

    approved = sum(
        1 for result in outcome.result.feature_results
        for decision in result.decisions.values() if decision.status == "approved"
    )
    withheld = sum(
        1 for result in outcome.result.feature_results
        for decision in result.decisions.values() if decision.status == "withheld"
    )
    print(f"sources: {', '.join(b.source_id for b in outcome.result.bundles)}")
    print(f"features: {len(outcome.result.feature_results)}; approved columns: {approved}; withheld: {withheld}")
    print(f"merged KML: {output_path}")
    if report_path:
        print(f"report: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
