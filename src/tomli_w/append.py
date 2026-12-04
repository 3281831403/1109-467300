"""Append-only planner for sealed TOML configuration.

The sealed document is never rewritten: every original byte is preserved and
the planner only emits a suffix that is directly continuable at the end of
the file.

An approval item names the atomic object (a table, an array-of-tables element
or a new tree) it is allowed to write to and the writing methods it permits
(``active_scope`` bare key/value lines, ``dotted`` keys, a new ``header``
table or an ``aot_item`` appended to an array of tables).  The planner models
TOML scope and table declaration rules symbolically, chooses the joint plan
with the smallest UTF-8 appended byte count, and validates the assembled
document with a single whole-document parse.

Value rendering delegates to Tomli-W's own writer primitives, so the
formatting keeps the same convention as ``tomli_w.dumps`` producing a whole
document from an empty mapping.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from tomli_w._writer import Context, format_key_part, format_literal

try:  # pragma: no cover - import branch depends on the environment
    import tomli as _tomli

    _PARSER_NAME = "tomli"

    def _parse_toml(text: str) -> dict[str, Any]:
        return _tomli.loads(text)
except ImportError:  # pragma: no cover
    import tomllib as _tomllib

    _PARSER_NAME = "tomllib"

    def _parse_toml(text: str) -> dict[str, Any]:
        return _tomllib.loads(text)


__all__ = [
    "AppendReport",
    "ConstraintFailure",
    "PlanError",
    "analyze_sealed",
    "load_approvals",
    "plan_append",
    "plan_append_files",
    "main",
]


class PlanError(ValueError):
    """The input specification or sealed document cannot be planned against."""


# Approval constraint codes (stable strings consumed by callers/verifiers).
CODE_SEALED_INVALID = "SEALED_DOCUMENT_INVALID"
CODE_BAD_SPEC = "INVALID_APPROVAL_SPEC"
CODE_UNKNOWN_METHOD = "UNKNOWN_WRITE_METHOD"
CODE_METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
CODE_TARGET_UNREACHABLE = "TARGET_UNREACHABLE"
CODE_AOT_INDEX_UNREACHABLE = "AOT_INDEX_UNREACHABLE"
CODE_HEADER_ALREADY_DECLARED = "HEADER_ALREADY_DECLARED"
CODE_TARGET_PATH_BLOCKED = "TARGET_PATH_BLOCKED"
CODE_TARGET_NOT_AOT = "TARGET_NOT_ARRAY_OF_TABLES"
CODE_KEY_ALREADY_PRESENT = "KEY_ALREADY_PRESENT"
CODE_KEY_CONFLICT = "KEY_CONFLICT"
CODE_VALUE_NOT_SERIALIZABLE = "VALUE_NOT_SERIALIZABLE"
CODE_JOINT_DECLARATION_CONFLICT = "JOINT_DECLARATION_CONFLICT"
CODE_PARSE_FAILED = "JOINT_PARSE_FAILED"
CODE_LOCATION_MISMATCH = "LOCATION_MISMATCH"

METHOD_ACTIVE = "active_bare"
METHOD_DOTTED = "dotted"
METHOD_HEADER = "header"
METHOD_AOT = "aot_item"

_METHOD_ALIASES: dict[str, str] = {
    "active": METHOD_ACTIVE,
    "active_scope": METHOD_ACTIVE,
    "active_bare": METHOD_ACTIVE,
    "scope": METHOD_ACTIVE,
    "bare": METHOD_ACTIVE,
    "bare_key_value": METHOD_ACTIVE,
    "current_scope": METHOD_ACTIVE,
    "in_place": METHOD_ACTIVE,
    "dotted": METHOD_DOTTED,
    "dotted_key": METHOD_DOTTED,
    "dotted_keys": METHOD_DOTTED,
    "dot": METHOD_DOTTED,
    "header": METHOD_HEADER,
    "table": METHOD_HEADER,
    "table_header": METHOD_HEADER,
    "new_table": METHOD_HEADER,
    "new_header": METHOD_HEADER,
    "open_table": METHOD_HEADER,
    "explicit_table": METHOD_HEADER,
    "aot": METHOD_AOT,
    "aot_item": METHOD_AOT,
    "aot_items": METHOD_AOT,
    "array_item": METHOD_AOT,
    "array_items": METHOD_AOT,
    "append_array_item": METHOD_AOT,
    "array_of_tables": METHOD_AOT,
    "append_aot": METHOD_AOT,
}


def _canonical_method_name(candidate: str) -> str | None:
    normalized = candidate.strip().lower().replace("-", "_").replace(" ", "_")
    return _METHOD_ALIASES.get(normalized)


_KEY_INITIAL = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_\"'"
)
_BARE_KEY_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
)

_MISSING = object()


Segment = str | int
Coord = tuple[Segment, ...]
TextPath = tuple[str, ...]


@dataclass(frozen=True)
class ConstraintFailure:
    """One approval constraint that could not be satisfied."""

    code: str
    message: str
    item_id: str | None = None
    constraint: str | None = None
    expected: Any = None
    actual: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "item_id": self.item_id,
            "constraint": self.constraint,
            "expected": _jsonable(self.expected),
            "actual": _jsonable(self.actual),
        }


@dataclass
class HeaderEvent:
    line: int
    aot: bool
    path: TextPath
    raw: str


@dataclass
class ScanInfo:
    headers: list[HeaderEvent]
    declared: set[TextPath]
    eof_header: TextPath
    eof_header_line: int | None


@dataclass
class SealedInfo:
    original_bytes: bytes
    text: str
    data: dict[str, Any]
    scan: ScanInfo
    parser_name: str


@dataclass
class ApprovalItem:
    index: int
    item_id: str
    coord: Coord
    text_path: TextPath
    payload: dict[str, Any]
    methods: frozenset[str]
    required: bool


@dataclass
class Fragment:
    node_coord: Coord
    item_ids: tuple[str, ...]
    kind: str
    text: str
    declares: frozenset[TextPath] = frozenset()
    aot_headers: frozenset[TextPath] = frozenset()

    @property
    def byte_cost(self) -> int:
        return len(self.text.encode("utf-8"))


@dataclass
class Node:
    coord: Coord
    text_path: TextPath
    literals: dict[str, Any]
    item_ids: list[str]
    methods: set[str]
    required: bool
    item_indexes: list[int] = field(default_factory=list)
    field_owners: dict[str, str] = field(default_factory=dict)


@dataclass
class AppendReport:
    status: str
    ok: bool
    original_bytes: int
    appended_bytes: int
    patch: str
    patch_sha256: str | None
    augmented_sha256: str | None
    parse_ok: bool
    parser: str
    locations: dict[str, list[dict[str, Any]]]
    first_failure: dict[str, Any] | None
    failures: list[dict[str, Any]]
    blocks: list[dict[str, Any]]
    plans_considered: int
    preserved: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ok": self.ok,
            "original_bytes": self.original_bytes,
            "appended_bytes": self.appended_bytes,
            "patch": self.patch,
            "patch_sha256": self.patch_sha256,
            "augmented_sha256": self.augmented_sha256,
            "parse_ok": self.parse_ok,
            "parser": self.parser,
            "locations": self.locations,
            "first_failure": self.first_failure,
            "failures": self.failures,
            "blocks": self.blocks,
            "plans_considered": self.plans_considered,
            "preserved": self.preserved,
        }


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return repr(value)


def _skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t":
        pos += 1
    return pos


def _parse_key_at(  # noqa: C901 - key grammar has several quoted/bare branches
    text: str, pos: int
) -> tuple[tuple[str, ...], int]:
    """Parse a dotted key (bare or quoted) starting at ``pos``."""
    parts: list[str] = []
    while True:
        pos = _skip_ws(text, pos)
        if pos >= len(text):
            raise ValueError("unexpected end of key")
        char = text[pos]
        if char in _BARE_KEY_CHARS:
            start = pos
            while pos < len(text) and text[pos] in _BARE_KEY_CHARS:
                pos += 1
            parts.append(text[start:pos])
        elif char == '"':
            start = pos
            pos += 1
            while pos < len(text):
                if text[pos] == "\\":
                    pos += 2
                    continue
                if text[pos] == '"':
                    pos += 1
                    break
                pos += 1
            token = text[start:pos]
            try:
                parts.append(json.loads(token))
            except json.JSONDecodeError:
                parts.append(token[1:-1])
        elif char == "'":
            end = text.find("'", pos + 1)
            if end == -1:
                raise ValueError("unterminated literal key")
            parts.append(text[pos + 1 : end])
            pos = end + 1
        else:
            raise ValueError(f"invalid key start {char!r}")
        pos = _skip_ws(text, pos)
        if pos < len(text) and text[pos] == ".":
            pos += 1
            continue
        return tuple(parts), pos


def _backslash_escaped(line: str, quote_pos: int) -> bool:
    backslashes = 0
    pos = quote_pos - 1
    while pos >= 0 and line[pos] == "\\":
        backslashes += 1
        pos -= 1
    return backslashes % 2 == 1


def _walk_line_state(  # noqa: C901 - string/comment/bracket state machine
    line: str, state: dict[str, Any]
) -> None:
    """Advance the carried string/bracket state for one physical line."""
    pos = 0
    length = len(line)
    while pos < length:
        char = line[pos]
        multiline = state["multiline"]
        if multiline is not None:
            if line.startswith(multiline, pos):
                if multiline == '"""' and _backslash_escaped(line, pos):
                    pos += 1
                    continue
                state["multiline"] = None
                pos += 3
                continue
            pos += 1
            continue
        if char == "#":
            break
        if char == '"':
            if line.startswith('"""', pos):
                state["multiline"] = '"""'
                pos += 3
                continue
            pos += 1
            while pos < length:
                if line[pos] == "\\":
                    pos += 2
                    continue
                if line[pos] == '"':
                    pos += 1
                    break
                pos += 1
            continue
        if char == "'":
            if line.startswith("'''", pos):
                state["multiline"] = "'''"
                pos += 3
                continue
            end = line.find("'", pos + 1)
            pos = length if end == -1 else end + 1
            continue
        if char == "[":
            state["depth"] += 1
        elif char == "]" and state["depth"] > 0:
            state["depth"] -= 1
        pos += 1


def scan_structure(text: str) -> ScanInfo:  # noqa: C901 - single-pass TOML scan
    """Single-pass structural scan: headers, declared paths and EOF scope.

    This mirrors the declaration rules of a TOML 1.0 parser closely enough
    for append planning; the assembled suffix is still re-parsed once with
    the real parser as the final gate.
    """
    normalized = text.replace("\r\n", "\n")
    lines = normalized.split("\n")
    headers: list[HeaderEvent] = []
    declared: set[TextPath] = set()
    current_header: TextPath = ()
    eof_header: TextPath = ()
    eof_header_line: int | None = None
    state: dict[str, Any] = {"multiline": None, "depth": 0}

    for line_number, line in enumerate(lines, start=1):
        if state["multiline"] is None and state["depth"] == 0:
            stripped = line.lstrip(" \t")
            if stripped and not stripped.startswith("#"):
                if stripped.startswith("["):
                    try:
                        is_aot = stripped.startswith("[[")
                        key_pos = 2 if is_aot else 1
                        path, _ = _parse_key_at(stripped, key_pos)
                        headers.append(
                            HeaderEvent(line_number, is_aot, path, line.strip())
                        )
                        declared.add(path)
                        current_header = path
                        eof_header = path
                        eof_header_line = line_number
                    except ValueError:
                        pass
                elif stripped[0] in _KEY_INITIAL:
                    try:
                        key, after = _parse_key_at(stripped, 0)
                        if after < len(stripped) and stripped[after] == "=":
                            for prefix_len in range(1, len(key)):
                                declared.add(current_header + key[:prefix_len])
                    except ValueError:
                        pass
        _walk_line_state(line, state)

    return ScanInfo(
        headers=headers,
        declared=declared,
        eof_header=eof_header,
        eof_header_line=eof_header_line,
    )


def analyze_sealed(original: bytes | str | Path) -> SealedInfo:
    if isinstance(original, Path):
        original_bytes = original.read_bytes()
        text = original_bytes.decode("utf-8")
    elif isinstance(original, bytes):
        original_bytes = original
        text = original.decode("utf-8")
    else:
        original_bytes = original.encode("utf-8")
        text = original
    try:
        data = _parse_toml(text)
    except Exception as exc:  # noqa: BLE001 - report any parser failure uniformly
        raise PlanError(f"sealed TOML document cannot be parsed: {exc}") from exc
    scan = scan_structure(text)
    return SealedInfo(original_bytes, text, data, scan, _PARSER_NAME)


def parse_path_spec(spec: Any) -> Coord:  # noqa: C901 - accepts several path shapes
    if isinstance(spec, str):
        try:
            parts, end = _parse_key_at(spec, 0)
        except ValueError as exc:
            raise PlanError(f"invalid target path {spec!r}: {exc}") from exc
        if end != len(spec.strip()):
            raise PlanError(f"invalid target path {spec!r}")
        return tuple(parts)
    if isinstance(spec, Sequence) and not isinstance(spec, (bytes, str)):
        segments: list[Segment] = []
        for part in spec:
            if isinstance(part, bool):
                raise PlanError(f"boolean is not a valid path segment: {part!r}")
            if isinstance(part, int):
                segments.append(part)
            elif isinstance(part, str):
                segments.append(part)
            else:
                raise PlanError(f"invalid path segment {part!r}")
        return tuple(segments)
    if isinstance(spec, Mapping):
        for key in ("path", "target", "coordinate", "at"):
            if key in spec:
                return parse_path_spec(spec[key])
    raise PlanError(f"cannot interpret target path {spec!r}")


def _normalize_methods(raw: Any, item_id: str) -> frozenset[str]:
    if raw is None:
        return frozenset({METHOD_ACTIVE, METHOD_DOTTED, METHOD_HEADER, METHOD_AOT})
    if isinstance(raw, str):
        candidates = [raw]
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, str)):
        candidates = list(raw)
    else:
        raise PlanError(f"item {item_id!r}: methods must be a string or list")
    methods: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, str):
            raise PlanError(f"item {item_id!r}: method {candidate!r} is not a string")
        canonical = _canonical_method_name(candidate)
        if canonical is None:
            raise PlanError(
                f"item {item_id!r}: unknown write method {candidate!r}; "
                "expected one of active_scope, dotted, header, aot_item"
            )
        methods.add(canonical)
    return frozenset(methods)


_PAYLOAD_KEYS = ("fields", "values", "data", "attrs", "properties", "writes")
_TREE_KEYS = ("tree", "payload", "content", "body", "object_tree")
_TARGET_KEYS = ("target", "path", "location", "object", "at", "table")


def _extract_item(  # noqa: C901 - tolerant approval schema normalization
    raw: Mapping[str, Any], index: int
) -> ApprovalItem:
    if not isinstance(raw, Mapping):
        raise PlanError(f"approval item #{index} must be an object, got {type(raw)!r}")
    item_id = str(
        raw.get("id")
        or raw.get("name")
        or raw.get("key")
        or f"item-{index + 1}"
    )

    target_spec = None
    for key in _TARGET_KEYS:
        if key in raw:
            target_spec = raw[key]
            break
    if target_spec is None:
        raise PlanError(f"approval item {item_id!r} is missing a target path")
    coord = parse_path_spec(target_spec)
    text_path = tuple(segment for segment in coord if isinstance(segment, str))

    payload: dict[str, Any] | None = None
    for key in _PAYLOAD_KEYS:
        value = raw.get(key)
        if isinstance(value, Mapping):
            payload = dict(value)
            break
    if payload is None:
        for key in _TREE_KEYS:
            value = raw.get(key)
            if isinstance(value, Mapping):
                payload = dict(value)
                break
    if payload is None and isinstance(raw.get("value"), Mapping):
        payload = dict(raw["value"])
    if payload is None:
        if "key" in raw and "value" in raw:
            payload = {str(raw["key"]): raw["value"]}
        elif "field" in raw and "value" in raw:
            payload = {str(raw["field"]): raw["value"]}
        else:
            raise PlanError(
                f"approval item {item_id!r} is missing its fields/tree mapping"
            )

    methods_raw = None
    for key in ("methods", "write", "writes", "modes", "allowed", "allow", "styles"):
        if key in raw:
            methods_raw = raw[key]
            break
    methods = _normalize_methods(methods_raw, item_id)
    required = bool(raw.get("required", True))
    return ApprovalItem(index, item_id, coord, text_path, payload, methods, required)


def load_approvals(spec: Any) -> list[ApprovalItem]:
    """Normalize an approval specification (dict/list/JSON string) to items."""
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except json.JSONDecodeError as exc:
            raise PlanError(f"approvals JSON is invalid: {exc}") from exc
    if isinstance(spec, Mapping):
        for key in ("items", "approvals", "entries", "tasks", "rules"):
            if key in spec:
                spec = spec[key]
                break
        else:
            # Mapping of id -> item specification.
            spec = list(spec.values())
    if isinstance(spec, Mapping):
        spec = list(spec.values())
    if not isinstance(spec, Sequence) or isinstance(spec, (bytes, str)):
        raise PlanError(
            "approvals must be a list of item objects or an object with 'items'"
        )
    return [_extract_item(raw, index) for index, raw in enumerate(spec)]


def _coord_display(coord: Coord) -> str:
    parts: list[str] = []
    for segment in coord:
        if isinstance(segment, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{segment}]"
            else:
                parts.append(f"[{segment}]")
        else:
            rendered = format_key_part(segment)
            if parts:
                parts.append(rendered)
            else:
                parts.append(rendered)
    return ".".join(parts)


def _walk_coord(data: Any, coord: Coord) -> Any:
    current = data
    for segment in coord:
        if isinstance(segment, int):
            if not isinstance(current, list) or not 0 <= segment < len(current):
                return _MISSING
            current = current[segment]
        else:
            if isinstance(current, list):
                if not current:
                    return _MISSING
                current = current[-1]
            if not isinstance(current, Mapping) or segment not in current:
                return _MISSING
            current = current[segment]
    return current


def _header_anchor(data: Mapping[str, Any], text_path: TextPath) -> dict[str, Any]:
    """Resolve a header path with TOML's list-last AoT descent rules.

    Missing intermediate tables are not blockers: a table header creates the
    whole implicit chain.  Only an existing component that is not a table
    (scalar, inline table or plain array) makes the path unreachable.
    """
    coord: list[Segment] = []
    current: Any = data
    for position, segment in enumerate(text_path):
        if isinstance(current, list):
            if not current:
                return {"status": "blocked", "reason": "empty array of tables"}
            coord.append(len(current) - 1)
            current = current[-1]
        if not isinstance(current, Mapping):
            return {"status": "blocked", "reason": "parent is not a table"}
        if segment not in current:
            remaining = text_path[position:]
            return {
                "status": "creatable",
                "coord": tuple(coord) + tuple(remaining),
            }
        coord.append(segment)
        current = current[segment]
    if isinstance(current, list):
        coord.append(len(current) - 1)
        current = current[-1]
    return {"status": "exists", "coord": tuple(coord), "value": current}


def _resolve_array_path(data: Mapping[str, Any], text_path: TextPath) -> Any:
    """Resolve a path that names an array (of tables), keeping the array itself.

    Unlike :func:`_header_anchor`, the final value is not descended into when
    it is a list; earlier AoT components still resolve to their latest
    element, matching ``[[a.b]]`` header semantics.
    """
    current: Any = data
    for segment in text_path:
        if isinstance(current, list):
            if not current:
                return _MISSING
            current = current[-1]
        if not isinstance(current, Mapping) or segment not in current:
            return _MISSING
        current = current[segment]
    return current


def _explicit_indices_land(data: Mapping[str, Any], coord: Coord) -> str | None:
    """Return an error code/message when explicit AoT indices cannot be the
    target of a suffix header (headers always address the latest element)."""
    current: Any = data
    text_prefix: TextPath = ()
    for segment in coord:
        if isinstance(segment, int):
            if not isinstance(current, list):
                return (
                    f"target {_coord_display(coord)} names index {segment} of a "
                    f"non-array path {_coord_display(text_prefix)}"
                )
            latest = len(current) - 1
            if segment != latest:
                return (
                    f"target {_coord_display(coord)} addresses array-of-tables "
                    f"element [{segment}], but a suffix header "
                    f"{_coord_display(text_prefix)} resolves to the latest "
                    f"element [{latest}]; TOML append syntax cannot address an "
                    "earlier element and appending [[...]] would create a new one"
                )
            current = current[segment]
        else:
            text_prefix = text_prefix + (segment,)
            if isinstance(current, list):
                if not current:
                    return "empty array of tables"
                current = current[-1]
            if isinstance(current, Mapping) and segment in current:
                current = current[segment]
            # Missing segments are fine for a creatable target.
    return None


def _render_value(value: Any, ctx: Context) -> str:
    try:
        return format_literal(value, ctx)
    except TypeError as exc:
        raise PlanError(
            f"value of type {type(value).__name__} is not TOML serializable: {exc}"
        ) from exc


def _render_body(literals: Mapping[str, Any], ctx: Context) -> str:
    lines: list[str] = []
    for key, value in literals.items():
        if not isinstance(key, str):
            raise PlanError(f"field key must be a string, got {type(key).__name__}")
        lines.append(f"{format_key_part(key)} = {_render_value(value, ctx)}\n")
    return "".join(lines)


def _render_header_line(text_path: TextPath) -> str:
    return "[" + ".".join(format_key_part(part) for part in text_path) + "]\n"


def _canonical_coord(item: ApprovalItem, sealed: SealedInfo) -> Coord:
    """Resolve a target spelling to its concrete object coordinate.

    Dotted/string paths descend into the latest element of any array-of-tables
    they cross *before* the terminal key (TOML header semantics), while a
    terminal path that names an array stays the array itself so an
    ``aot_item`` approval can append to it.  Explicit integer segments name a
    concrete element and are preserved so an unreachable earlier job can be
    rejected instead of being silently redirected.
    """
    if any(isinstance(segment, int) for segment in item.coord):
        return item.coord
    coord: list[Segment] = []
    current: Any = sealed.data
    for position, segment in enumerate(item.text_path):
        if isinstance(current, list):
            if not current:
                return item.coord
            coord.append(len(current) - 1)
            current = current[-1]
        if not isinstance(current, Mapping) or segment not in current:
            return tuple(coord) + tuple(item.text_path[position:])
        coord.append(segment)
        current = current[segment]
    return tuple(coord)


def _is_eof_active_node(node: Node, sealed: SealedInfo) -> bool:
    if node.text_path != sealed.scan.eof_header:
        return False
    return _explicit_indices_land(sealed.data, node.coord) is None


def _build_nodes(
    items: Sequence[ApprovalItem],
    sealed: SealedInfo,
    failures: list[ConstraintFailure],
) -> dict[Coord, Node]:
    nodes: dict[Coord, Node] = {}

    def ingest(
        item: ApprovalItem,
        coord: Coord,
        text_path: TextPath,
        payload: Mapping[str, Any],
    ) -> None:
        node = nodes.get(coord)
        if node is None:
            node = Node(
                coord=coord,
                text_path=text_path,
                literals={},
                item_ids=[],
                methods=set(item.methods),
                required=item.required,
                item_indexes=[item.index],
            )
            nodes[coord] = node
        else:
            node.methods &= set(item.methods)
            node.required = node.required or item.required
            if item.index not in node.item_indexes:
                node.item_indexes.append(item.index)
        if item.item_id not in node.item_ids:
            node.item_ids.append(item.item_id)
        for key, value in payload.items():
            key_str = str(key)
            child_coord = coord + (key_str,)
            child_text = text_path + (key_str,)
            if isinstance(value, Mapping):
                ingest(item, child_coord, child_text, value)
                continue
            if key_str in node.literals:
                if node.literals[key_str] != value:
                    failures.append(
                        ConstraintFailure(
                            CODE_KEY_CONFLICT,
                            f"field {key_str!r} at {_coord_display(coord)} is "
                            "approved with conflicting values",
                            item_id=item.item_id,
                            constraint=f"field:{key_str}",
                            expected=node.literals[key_str],
                            actual=value,
                        )
                    )
                continue
            node.literals[key_str] = value
            node.field_owners[key_str] = item.item_id

    for item in items:
        ingest(item, item.coord, item.text_path, item.payload)
    return nodes


def _make_options(  # noqa: C901 - one branch per approved write method
    node: Node,
    sealed: SealedInfo,
    ctx: Context,
) -> list[Fragment]:
    scan = sealed.scan
    data = sealed.data
    options: list[Fragment] = []
    seen_texts: set[str] = set()

    def add(fragment: Fragment | None) -> None:
        if fragment is None or fragment.text in seen_texts:
            return
        seen_texts.add(fragment.text)
        options.append(fragment)

    anchor = _header_anchor(data, node.text_path)

    # Strategy 1: bare key/value lines in the original EOF active scope.
    if METHOD_ACTIVE in node.methods and _is_eof_active_node(node, sealed):
        blocked_key = _existing_key_conflict(data, node.coord, node.literals)
        if blocked_key is None:
            text = _render_body(node.literals, ctx)
            add(
                Fragment(
                    node_coord=node.coord,
                    item_ids=tuple(node.item_ids),
                    kind=METHOD_ACTIVE,
                    text=text,
                )
            )

    # Strategy 2: a new absolute table header followed by the fields.
    if METHOD_HEADER in node.methods:
        failure = _header_option_blocker(node, anchor, scan, data)
        if failure is None:
            body = _render_body(node.literals, ctx)
            text = _render_header_line(node.text_path) + body
            add(
                Fragment(
                    node_coord=node.coord,
                    item_ids=tuple(node.item_ids),
                    kind=METHOD_HEADER,
                    text=text,
                    declares=frozenset({node.text_path}),
                )
            )

    # Strategy 3: dotted keys relative to the original EOF scope.
    if METHOD_DOTTED in node.methods:
        rel = _dotted_relative(scan.eof_header, node.text_path)
        blocker = _dotted_option_blocker(node, rel, data)
        if rel is not None and blocker is None:
            lines: list[str] = []
            for key, value in node.literals.items():
                key_segments = rel + (key,)
                dotted_key = ".".join(format_key_part(part) for part in key_segments)
                lines.append(f"{dotted_key} = {_render_value(value, ctx)}\n")
            text = "".join(lines)
            declares: set[TextPath] = set()
            for key in node.literals:
                key_tuple = rel + (key,)
                for prefix_len in range(1, len(key_tuple)):
                    declares.add(scan.eof_header + key_tuple[:prefix_len])
            add(
                Fragment(
                    node_coord=node.coord,
                    item_ids=tuple(node.item_ids),
                    kind=METHOD_DOTTED,
                    text=text,
                    declares=frozenset(declares),
                )
            )

    # Strategy 4: append a new element to an array of tables.
    if METHOD_AOT in node.methods:
        explicit = [segment for segment in node.coord if isinstance(segment, int)]
        array_value = _resolve_array_path(data, node.text_path)
        is_existing_aot = isinstance(array_value, list) and bool(array_value) and all(
            isinstance(element, Mapping) for element in array_value
        )
        if not explicit and (array_value is _MISSING or is_existing_aot):
            header_key = ".".join(format_key_part(part) for part in node.text_path)
            header = f"[[{header_key}]]\n"
            text = header + _render_body(node.literals, ctx)
            add(
                Fragment(
                    node_coord=node.coord,
                    item_ids=tuple(node.item_ids),
                    kind=METHOD_AOT,
                    text=text,
                    aot_headers=frozenset({node.text_path}),
                )
            )

    return options


def _existing_key_conflict(
    data: Mapping[str, Any], coord: Coord, literals: Mapping[str, Any]
) -> str | None:
    table = _walk_coord(data, coord)
    if not isinstance(table, Mapping):
        return "target table does not exist"
    for key in literals:
        if key in table:
            return key
    return None


def _header_option_blocker(
    node: Node,
    anchor: Mapping[str, Any],
    scan: ScanInfo,
    data: Mapping[str, Any],
) -> ConstraintFailure | None:
    item_id = node.item_ids[0] if node.item_ids else None
    display = _coord_display(node.coord)
    if node.text_path in scan.declared:
        return ConstraintFailure(
            CODE_HEADER_ALREADY_DECLARED,
            f"cannot open header [{'.'.join(node.text_path)}]: that table path was "
            "already declared in the sealed document (by an explicit header or by "
            "dotted keys), so appending the header would redeclare it",
            item_id=item_id,
            constraint=f"method:{METHOD_HEADER}",
            expected="undeclared table path",
            actual="already declared",
        )
    if anchor["status"] == "blocked":
        return ConstraintFailure(
            CODE_TARGET_PATH_BLOCKED,
            f"target {display} is blocked: {anchor.get('reason')}",
            item_id=item_id,
            constraint=f"target:{display}",
        )
    if anchor["status"] == "exists" and not isinstance(anchor.get("value"), Mapping):
        return ConstraintFailure(
            CODE_TARGET_PATH_BLOCKED,
            f"target {display} resolves to a {type(anchor.get('value')).__name__}, "
            "not a table that a header can write to",
            item_id=item_id,
            constraint=f"target:{display}",
        )
    index_problem = _explicit_indices_land(data, node.coord)
    if index_problem is not None:
        return ConstraintFailure(
            CODE_AOT_INDEX_UNREACHABLE,
            index_problem + "; the only legal suffix move for the last job is to "
            "fill its existing inputs scope first and then open [job.result] for "
            "the latest element",
            item_id=item_id,
            constraint=f"target:{display}",
        )
    if anchor["status"] == "exists":
        blocker_key = _existing_key_conflict(data, anchor["coord"], node.literals)
        if blocker_key is not None:
            return ConstraintFailure(
                CODE_KEY_ALREADY_PRESENT,
                f"field {blocker_key!r} already exists at "
                f"{_coord_display(anchor['coord'])}; "
                "appending it again would be a duplicate key",
                item_id=item_id,
                constraint=f"field:{blocker_key}",
            )
    return None


def _dotted_relative(eof_header: TextPath, target_text: TextPath) -> TextPath | None:
    if target_text[: len(eof_header)] == eof_header:
        return target_text[len(eof_header) :]
    return None


def _dotted_option_blocker(
    node: Node, rel: TextPath | None, data: Mapping[str, Any]
) -> str | None:
    if rel is None:
        return "target is not reachable by a relative dotted key from the EOF scope"
    # Walk the container chain the dotted lines would create/traverse.
    current: Any = data
    chain: TextPath = ()
    for segment in node.text_path:
        chain = chain + (segment,)
        if isinstance(current, list):
            if not current:
                return "empty array of tables in dotted path"
            current = current[-1]
        if isinstance(current, Mapping):
            if segment in current:
                current = current[segment]
            else:
                return None  # new chain; created implicitly by the dotted key
        else:
            return f"path segment {segment!r} is not a table"
    table = current
    if isinstance(table, Mapping):
        for key in node.literals:
            if key in table:
                return f"field {key!r} already exists at {_coord_display(node.coord)}"
    return None


def _node_failure(
    node: Node, options: Sequence[Fragment], sealed: SealedInfo
) -> ConstraintFailure:
    item_id = node.item_ids[0] if node.item_ids else None
    display = _coord_display(node.coord)
    data = sealed.data
    scan = sealed.scan
    anchor = _header_anchor(data, node.text_path)

    if METHOD_HEADER in node.methods:
        blocker = _header_option_blocker(node, anchor, scan, data)
        if blocker is not None:
            return blocker
    if any(kind == METHOD_AOT for kind in node.methods):
        array_value = _resolve_array_path(data, node.text_path)
        is_aot = isinstance(array_value, list) and all(
            isinstance(element, Mapping) for element in array_value
        )
        if array_value is not _MISSING and not is_aot:
            return ConstraintFailure(
                CODE_TARGET_NOT_AOT,
                f"target {display} is not an array of tables and no new "
                "array-of-tables approval is applicable",
                item_id=item_id,
                constraint=f"target:{display}",
            )
    index_problem = _explicit_indices_land(data, node.coord)
    if index_problem is not None:
        return ConstraintFailure(
            CODE_AOT_INDEX_UNREACHABLE,
            index_problem,
            item_id=item_id,
            constraint=f"target:{display}",
        )
    if not node.methods:
        return ConstraintFailure(
            CODE_METHOD_NOT_ALLOWED,
            f"no permitted write method for target {display}",
            item_id=item_id,
            constraint="methods",
        )
    return ConstraintFailure(
        CODE_TARGET_UNREACHABLE,
        f"no approved append-only writing path reaches the approved object {display} "
        f"(allowed methods: {sorted(node.methods)})",
        item_id=item_id,
        constraint=f"target:{display}",
        expected="an append-reachable table/element",
        actual=display,
    )


def _sequence_valid(
    fragments: Sequence[Fragment], initial_declared: set[TextPath]
) -> bool:
    closed = set(initial_declared)
    emitted_headers: set[TextPath] = set()
    for fragment in fragments:
        if fragment.kind == METHOD_HEADER:
            for path in fragment.declares:
                if path in closed or path in emitted_headers:
                    return False
                emitted_headers.add(path)
                closed.add(path)
        elif fragment.kind == METHOD_AOT:
            emitted_headers.update(fragment.aot_headers)
        else:
            closed.update(fragment.declares)
    return True


def _layer_key(fragment: Fragment, node_order: dict[Coord, int]) -> tuple[int, int]:
    layer = {
        METHOD_ACTIVE: 0,
        METHOD_DOTTED: 0,
        METHOD_HEADER: 1,
        METHOD_AOT: 2,
    }[fragment.kind]
    return layer, node_order.get(fragment.node_coord, 0)


def plan_append(  # noqa: C901 - joint optimization and reporting pipeline
    original: bytes | str | Path,
    approvals: Any,
    *,
    indent: int = 4,
    multiline_strings: bool = False,
) -> AppendReport:
    """Compute the minimum-byte append-only supplement for *original*.

    *approvals* is an approval specification (see :func:`load_approvals`).
    Returns an :class:`AppendReport` with the exact patch, appended byte
    count, re-parsed object locations and the first failed approval
    constraint.
    """
    if indent < 0:
        raise PlanError("indent must be non-negative")
    sealed = analyze_sealed(original)
    raw_items = load_approvals(approvals)
    items = [
        ApprovalItem(
            index=item.index,
            item_id=item.item_id,
            coord=_canonical_coord(item, sealed),
            text_path=item.text_path,
            payload=item.payload,
            methods=item.methods,
            required=item.required,
        )
        for item in raw_items
    ]
    ctx = Context(multiline_strings, indent)

    failures: list[ConstraintFailure] = []
    nodes = _build_nodes(items, sealed, failures)

    node_order = {coord: index for index, coord in enumerate(nodes)}
    node_options: dict[Coord, list[Fragment]] = {}
    node_failures: dict[Coord, ConstraintFailure] = {}
    for coord, node in nodes.items():
        options = _make_options(node, sealed, ctx)
        node_options[coord] = options
        if not options:
            node_failures[coord] = _node_failure(node, options, sealed)
            failures.append(node_failures[coord])

    placeable = [coord for coord in nodes if coord not in node_failures]

    # Enumerate rendering choices per node (each node has only a handful of
    # strategies) and pick the cheapest symbolically-consistent joint plan.
    # No candidate full document is re-read or re-parsed here.
    choice_lists = [node_options[coord] for coord in placeable]
    combos: list[tuple[Fragment, ...]] = []
    if choice_lists:
        product_size = 1
        for options in choice_lists:
            product_size *= len(options)
        if product_size <= 256:
            def enumerate_choices(index: int, current: list[Fragment]) -> None:
                if index == len(choice_lists):
                    combos.append(tuple(current))
                    return
                for option in choice_lists[index]:
                    current.append(option)
                    enumerate_choices(index + 1, current)
                    current.pop()

            enumerate_choices(0, [])
        else:
            combos.append(tuple(min(options, key=lambda fragment: fragment.byte_cost)
                                for options in choice_lists))
    plans_considered = len(combos)

    boundary = "" if sealed.text.endswith("\n") else "\n"

    best: tuple[int, tuple[Fragment, ...], str] | None = None
    for combo in combos:
        ordered = tuple(
            sorted(combo, key=lambda fragment: _layer_key(fragment, node_order))
        )
        if not _sequence_valid(ordered, sealed.scan.declared):
            continue
        suffix = "".join(fragment.text for fragment in ordered)
        patch_text = boundary + suffix
        cost = len(patch_text.encode("utf-8"))
        if best is None or cost < best[0]:
            best = (cost, ordered, patch_text)

    if placeable and best is None:
        failures.append(
            ConstraintFailure(
                CODE_JOINT_DECLARATION_CONFLICT,
                "the permitted renderings cannot be combined into one "
                "scope-consistent append sequence",
                constraint="joint-plan",
            )
        )

    # The sealed document already parsed successfully in analyze_sealed; an
    # empty suffix is therefore valid as well. Only the chosen non-empty
    # assembly needs the single whole-document verification parse.
    parse_ok = True
    reparsed: dict[str, Any] | None = sealed.data
    parse_error: str | None = None
    patch_text = ""
    chosen_fragments: tuple[Fragment, ...] = ()
    chosen_coords: set[Coord] = set()
    if best is not None:
        _, chosen_fragments, patch_text = best
        chosen_coords = {fragment.node_coord for fragment in chosen_fragments}
        if patch_text:
            full_text = sealed.text + patch_text
            try:
                reparsed = _parse_toml(full_text)
                parse_ok = True
            except Exception as exc:  # noqa: BLE001
                parse_ok = False
                parse_error = f"{type(exc).__name__}: {exc}"
                failures.append(
                    ConstraintFailure(
                        CODE_PARSE_FAILED,
                        f"assembled document failed whole-TOML parsing: {parse_error}",
                        constraint="whole-document-parse",
                    )
                )

    locations: dict[str, list[dict[str, Any]]] = {}
    chosen_by_coord = {fragment.node_coord: fragment for fragment in chosen_fragments}
    if parse_ok and reparsed is not None:
        for item in items:
            entries: list[dict[str, Any]] = []
            for coord, node in nodes.items():
                if item.index not in node.item_indexes or coord not in chosen_coords:
                    continue
                chosen_fragment = chosen_by_coord.get(coord)
                display_coord: Coord = coord
                table = _walk_coord(reparsed, coord)
                if chosen_fragment is not None and chosen_fragment.kind == METHOD_AOT:
                    array_value = table
                    if isinstance(array_value, list) and array_value:
                        table = array_value[-1]
                        display_coord = coord + (len(array_value) - 1,)
                    else:
                        table = _MISSING
                elif isinstance(table, list):
                    # A table-writing target spelled as an AoT path addresses
                    # the latest element (the active scope after [[...]]).
                    if table:
                        display_coord = coord + (len(table) - 1,)
                        table = table[-1]
                    else:
                        table = _MISSING
                field_locations: dict[str, str] = {}
                verified = True
                own_keys = [
                    key
                    for key in node.literals
                    if node.field_owners.get(key) == item.item_id
                ]
                if isinstance(table, Mapping):
                    for key in own_keys:
                        value = node.literals[key]
                        field_path = (
                            f"{_coord_display(display_coord)}."
                            f"{format_key_part(key)}"
                        )
                        field_locations[key] = field_path
                        if key not in table or table[key] != value:
                            verified = False
                else:
                    verified = False
                entries.append(
                    {
                        "coordinate": [_jsonable(segment) for segment in display_coord],
                        "toml_path": _coord_display(display_coord),
                        "fields": field_locations,
                        "verified": verified,
                    }
                )
                if not verified:
                    failures.append(
                        ConstraintFailure(
                            CODE_LOCATION_MISMATCH,
                            f"approved object {_coord_display(coord)} was not found "
                            "with the expected values after re-parsing",
                            item_id=item.item_id,
                            constraint=f"target:{_coord_display(coord)}",
                        )
                    )
            locations[item.item_id] = entries

    # Order failures by approval item order for the "first failed constraint".
    failures.sort(
        key=lambda failure: next(
            (item.index for item in items if item.item_id == failure.item_id),
            len(items),
        )
    )

    required_failures = [
        failure
        for failure in failures
        if any(
            item.item_id == failure.item_id and item.required
            for item in items
        )
        or failure.item_id is None
    ]
    complete = parse_ok and not required_failures

    if not parse_ok:
        status = "parse_error"
    elif failures:
        status = "infeasible"
    else:
        status = "ok"

    patch_bytes = patch_text.encode("utf-8")
    augmented_bytes = sealed.original_bytes + patch_bytes
    preserved = augmented_bytes[: len(sealed.original_bytes)] == sealed.original_bytes

    blocks = [
        {
            "node": _coord_display(fragment.node_coord),
            "item_ids": list(fragment.item_ids),
            "method": fragment.kind,
            "bytes": fragment.byte_cost,
            "text": fragment.text,
        }
        for fragment in chosen_fragments
    ]

    return AppendReport(
        status=status,
        ok=complete,
        original_bytes=len(sealed.original_bytes),
        appended_bytes=len(patch_bytes),
        patch=patch_text,
        patch_sha256=hashlib.sha256(patch_bytes).hexdigest() if patch_bytes else None,
        augmented_sha256=hashlib.sha256(augmented_bytes).hexdigest(),
        parse_ok=parse_ok,
        parser=sealed.parser_name,
        locations=locations,
        first_failure=failures[0].to_dict() if failures else None,
        failures=[failure.to_dict() for failure in failures],
        blocks=blocks,
        plans_considered=plans_considered,
        preserved=preserved,
    )


def plan_append_files(
    toml_path: str | Path,
    approvals_path: str | Path,
    *,
    indent: int = 4,
    multiline_strings: bool = False,
) -> AppendReport:
    toml_path = Path(toml_path)
    approvals_path = Path(approvals_path)
    original = toml_path.read_bytes()
    approvals = json.loads(approvals_path.read_text(encoding="utf-8"))
    return plan_append(
        original,
        approvals,
        indent=indent,
        multiline_strings=multiline_strings,
    )


# Convenience aliases for callers that prefer a verb-oriented entry point.
plan = plan_append
append_plan = plan_append
compute_append_plan = plan_append
solve_append = plan_append


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(
        prog="python -m tomli_w.append",
        description="Plan a byte-minimal append-only TOML supplement from approvals.",
    )
    parser.add_argument("--toml", "-t", required=True, help="sealed TOML file path")
    parser.add_argument(
        "--approvals",
        "-a",
        help="approval specification JSON (default: sibling approvals.json)",
    )
    parser.add_argument("--report", "-o", help="write the JSON report to this path")
    parser.add_argument("--write", dest="write_path", help="write augmented TOML here")
    parser.add_argument("--indent", type=int, default=4, help="tomli-w array indent")
    parser.add_argument(
        "--multiline-strings",
        action="store_true",
        help="allow tomli-w multiline strings",
    )
    parser.add_argument(
        "--pretty", action="store_true", help="pretty-print JSON report"
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit with code 2 when the plan is not fully satisfiable",
    )
    args = parser.parse_args(argv)

    toml_path = Path(args.toml)
    if args.approvals:
        approvals_path = Path(args.approvals)
    else:
        approvals_path = toml_path.parent / "approvals.json"
    try:
        report = plan_append_files(
            toml_path,
            approvals_path,
            indent=args.indent,
            multiline_strings=args.multiline_strings,
        )
    except PlanError as exc:
        error = {"status": "error", "ok": False, "error": str(exc)}
        print(json.dumps(error, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    report_dict = report.to_dict()
    json_indent = 2 if args.pretty else None
    output = json.dumps(report_dict, ensure_ascii=False, indent=json_indent)
    print(output)
    if args.report:
        Path(args.report).write_text(output + "\n", encoding="utf-8")
    if args.write_path:
        augmented = toml_path.read_bytes() + report.patch.encode("utf-8")
        Path(args.write_path).write_bytes(augmented)
    if args.strict and not report.ok:
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
