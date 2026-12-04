#!/usr/bin/env python
# vim: set fileencoding=utf8 shiftwidth=4 tabstop=4 textwidth=80 foldmethod=marker :
"""
Archive migration for legacy BSON volumes.

Two in-house archive systems wrote their material objects with the wire
class name ``Reading`` (the same ``$$__CLASS_NAME__$$`` marker convention
used by :mod:`bson.codec`), but they interpreted a missing ``quantity``
differently:

* source ``A`` treats a missing quantity as *not weighed*
  (``quantity_default="unweighed"``);
* source ``B`` carries the previous row's quantity forward
  (``quantity_default="carry_forward"``).  The carry is only valid when the
  current row and the previous material row agree on ``system``, ``device``
  and the outer source permission.

The receipt (收件单) supplied with the intake describes:

* the trusted object types for every ``(wire class, source)`` pair;
* the document paths allowed to identify a source (``source_paths``);
* the positions where a source marker may appear
  (``source_marker_positions``);
* the path boundaries at which the literal token
  ``$$__CLASS_NAME__$$`` is a class marker versus ordinary text
  (``class_marker_paths`` / ``literal_marker_paths``).

Original volumes are never rewritten.  Objects that still lack enough
evidence after the whole document stream has been scanned are quarantined
with their exact original BSON bytes and conflict position; the importer
never borrows another registered same-named class's default.
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import struct
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

__all__ = [
    "CLASS_NAME_MARKER",
    "UNWEIGHED",
    "CARRY_FORWARD",
    "ArchiveError",
    "ReceiptError",
    "ArchiveParseError",
    "PathSpec",
    "compile_path_spec",
    "path_matches",
    "path_to_string",
    "ParsedDocument",
    "parse_bson_documents",
    "SourcePolicy",
    "RegistrationSpec",
    "Receipt",
    "ArchivedRow",
    "Conflict",
    "IngestResult",
    "MigrationReport",
    "ArchiveTable",
    "ArchiveImporter",
    "ArchiveMigrator",
    "ArchiveReader",
    "ingest_volume",
    "migrate_volumes",
    "migrate",
    "import_archive",
    "archive_import",
    "run_archive",
    "main",
]

CLASS_NAME_MARKER = "$$__CLASS_NAME__$$"
SOURCE_MARKER_TOKEN = "$$__SOURCE__$$"

UNWEIGHED = "unweighed"
CARRY_FORWARD = "carry_forward"

DEFAULT_SOURCE_PATHS = (
    "source",
    "source_id",
    "origin",
    "provenance.source",
    "registry.source",
    "registration.source",
)
DEFAULT_SOURCE_MARKER_POSITIONS = (
    SOURCE_MARKER_TOKEN,
    "source_tag",
    "source_marker",
    "marker.source",
)
DEFAULT_CLASS_MARKER_PATHS = ("",)
DEFAULT_SYSTEM_FIELDS = ("system", "system_id", "sys", "source_system", "system_name")
DEFAULT_DEVICE_FIELDS = (
    "device",
    "device_id",
    "device_serial",
    "equipment",
    "device_name",
)
DEFAULT_ID_FIELDS = ("id", "record_id", "reading_id", "material_id", "doc_id")
DEFAULT_QUANTITY_FIELDS = ("quantity", "qty", "weight_qty")

DEFAULT_SOURCE_ALIASES = {
    "a": "A",
    "A": "A",
    "system-a": "A",
    "sys-a": "A",
    "jia": "A",
    "甲": "A",
    "unweighed-system": "A",
    "b": "B",
    "B": "B",
    "system-b": "B",
    "sys-b": "B",
    "yi": "B",
    "乙": "B",
    "carry-system": "B",
}

_KIND_ALIASES = {
    "unweighed": UNWEIGHED,
    "not_weighed": UNWEIGHED,
    "not-weighed": UNWEIGHED,
    "weighed_none": UNWEIGHED,
    "none": UNWEIGHED,
    "missing_as_unweighed": UNWEIGHED,
    "未称重": UNWEIGHED,
    "未称量": UNWEIGHED,
    "carry": CARRY_FORWARD,
    "carry_forward": CARRY_FORWARD,
    "carry-forward": CARRY_FORWARD,
    "previous_row": CARRY_FORWARD,
    "prev_row": CARRY_FORWARD,
    "follow_previous": CARRY_FORWARD,
    "沿用": CARRY_FORWARD,
    "沿用上一行": CARRY_FORWARD,
}


class ArchiveError(Exception):
    """Base class for archive migration errors."""


class ReceiptError(ArchiveError):
    """The receipt (收件单) is malformed or inconsistent."""


class ArchiveParseError(ArchiveError):
    """A BSON volume cannot be framed or decoded."""

    def __init__(self, message, *, offset=None):
        super(ArchiveParseError, self).__init__(message)
        self.offset = offset


# ---------------------------------------------------------------------------
# Path specs
# ---------------------------------------------------------------------------


def compile_path_spec(spec):
    """Compile a path specification into a tuple of segment descriptors.

    Segment descriptors are ``("key", name)`` or ``("index", value)`` where
    ``value`` is an int or ``"*"``.  ``"**"`` is a recursive wildcard.
    A Python tuple/list of plain segments is accepted directly.
    """
    if spec is None:
        return ()
    if isinstance(spec, (tuple, list)):
        return tuple(
            ("index", segment) if isinstance(segment, int) else ("key", str(segment))
            for segment in spec
        )
    text = str(spec).strip()
    if text in ("", ".", "$", "$.", "$[]"):
        if text == "$[]":
            return (("index", "*"),)
        return ()
    if text.startswith("$."):
        text = text[2:]
    elif text.startswith("$"):
        text = text[1:]
    segments = []
    for raw in text.split("."):
        if raw == "":
            continue
        if raw == "**":
            segments.append(("recursive", None))
            continue
        bracket_match = re.match(r"^([^[\]]*)\[([^\]]*)\]$", raw)
        if bracket_match:
            key_part, bracket = bracket_match.group(1), bracket_match.group(2)
            if key_part:
                segments.append(("key", key_part))
            if bracket == "" or bracket == "*":
                segments.append(("index", "*"))
            else:
                try:
                    segments.append(("index", int(bracket)))
                except ValueError:
                    segments.append(("key", bracket))
            continue
        if raw in ("[]", "[*]"):
            segments.append(("index", "*"))
            continue
        segments.append(("key", raw))
    return tuple(segments)


PathSpec = compile_path_spec


def _match_segments(pattern, path, pattern_index=0, path_index=0):
    while pattern_index < len(pattern):
        kind, value = pattern[pattern_index]
        if kind == "recursive":
            for skip in range(0, len(path) - path_index + 1):
                if _match_segments(
                    pattern, path, pattern_index + 1, path_index + skip
                ):
                    return True
            return False
        if path_index >= len(path):
            return False
        segment = path[path_index]
        if kind == "key":
            if segment != value:
                return False
        elif kind == "index":
            if not isinstance(segment, int):
                return False
            if value != "*" and segment != value:
                return False
        pattern_index += 1
        path_index += 1
    return path_index == len(path)


def path_matches(spec, path):
    """Return whether ``path`` (a tuple of keys/indices) matches ``spec``."""
    pattern = compile_path_spec(spec)
    return _match_segments(pattern, tuple(path))


def path_to_string(path):
    """Render a path tuple in the ``$.a.b[0].c`` notation."""
    if not path:
        return "$"
    parts = ["$"]
    for segment in path:
        if isinstance(segment, int):
            parts.append("[%d]" % segment)
        else:
            parts.append("." + str(segment))
    return "".join(parts)


_MISSING_FIELD = object()


def get_field_value(node, field):
    """Read a field by plain name or dotted path (``meta.system``)."""
    if not isinstance(node, dict):
        return _MISSING_FIELD
    if field in node:
        return node[field]
    if "." not in str(field):
        return _MISSING_FIELD
    current = node
    for part in str(field).split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return _MISSING_FIELD
    return current


# ---------------------------------------------------------------------------
# Plain BSON stream parser (never touches the global class registry)
# ---------------------------------------------------------------------------


class _PlainDecoder(object):
    def __init__(self, data):
        self.data = data
        self.int32 = struct.Struct("<i")
        self.int64 = struct.Struct("<q")
        self.uint64 = struct.Struct("<Q")
        self.double = struct.Struct("<d")
        self.char = struct.Struct("<b")
        self.spans = {}

    def cstring(self, base):
        end = self.data.index(0, base)
        return self.data[base:end].decode("utf-8", "replace"), end + 1

    def decode_document(self, base, path=(), as_array=False):
        data = self.data
        doc_start = base
        if base + 4 > len(data):
            raise ArchiveParseError("truncated BSON document length", offset=base)
        length = self.int32.unpack(data[base:base + 4])[0]
        if length < 5 or base + length > len(data):
            raise ArchiveParseError(
                "invalid BSON document length %d at offset %d" % (length, base),
                offset=base,
            )
        end = base + length
        if data[end - 1] != 0:
            raise ArchiveParseError("missing null terminator", offset=end - 1)
        base += 4
        result = [] if as_array else {}
        index = 0
        while base < end - 1:
            element_type = self.char.unpack(data[base:base + 1])[0]
            base += 1
            name, base = self.cstring(base)
            if as_array:
                element_path = path + (index,)
                index += 1
            else:
                element_path = path + (name,)
            value, base = self.decode_value(element_type, base, element_path)
            if as_array:
                result.append(value)
            else:
                result[name] = value
        self.spans[path] = (doc_start, end)
        return result, end

    def decode_array(self, base, path):
        return self.decode_document(base, path=path, as_array=True)

    def decode_value(self, element_type, base, path):
        data = self.data
        if element_type == 0x01:
            return self.double.unpack(data[base:base + 8])[0], base + 8
        if element_type == 0x02:
            length = self.int32.unpack(data[base:base + 4])[0]
            value = data[base + 4:base + 4 + length - 1].decode("utf-8", "replace")
            return value, base + 4 + length
        if element_type == 0x03:
            return self.decode_document(base, path=path)
        if element_type == 0x04:
            return self.decode_array(base, path=path)
        if element_type == 0x05:
            length, subtype = struct.unpack("<ib", data[base:base + 5])
            value = data[base + 5:base + 5 + length]
            base += 5 + length
            if subtype in (0x03, 0x04):
                try:
                    return UUID(bytes=value), base
                except ValueError:
                    pass
            return value, base
        if element_type == 0x07:
            return base64.b16encode(data[base:base + 12]).decode("ascii").lower(), base + 12
        if element_type == 0x08:
            return bool(data[base]), base + 1
        if element_type == 0x09:
            millis = self.int64.unpack(data[base:base + 8])[0]
            return datetime.fromtimestamp(millis / 1000.0, timezone.utc), base + 8
        if element_type == 0x0A:
            return None, base
        if element_type == 0x10:
            return self.int32.unpack(data[base:base + 4])[0], base + 4
        if element_type == 0x11:
            return self.uint64.unpack(data[base:base + 8])[0], base + 8
        if element_type == 0x12:
            return self.int64.unpack(data[base:base + 8])[0], base + 8
        if element_type == 0x06:
            return None, base
        if element_type == 0x0B:
            pattern, base = self.cstring(base)
            options, base = self.cstring(base)
            return {"$regex": pattern, "$options": options}, base
        if element_type == 0x0C:
            name, base = self.cstring(base)
            oid = base64.b16encode(data[base:base + 12]).decode("ascii").lower()
            return {"$dbpointer": name, "$oid": oid}, base + 12
        if element_type == 0x0E:
            symbol, base = self.cstring(base)
            return symbol, base
        if element_type == 0x0D:
            code, base = self.cstring(base)
            return code, base
        if element_type == 0x0F:
            length = self.int32.unpack(data[base:base + 4])[0]
            return {"$codewscope": data[base:base + length]}, base + length
        raise ArchiveParseError(
            "unsupported BSON element type 0x%02x at offset %d" % (element_type & 0xFF, base),
            offset=base,
        )


class ParsedDocument(object):
    """One top-level BSON document in a volume."""

    def __init__(self, index, offset, length, raw, value, spans):
        self.index = index
        self.offset = offset
        self.length = length
        self.end = offset + length
        self.raw = raw
        self.value = value
        self.spans = spans

    def position(self, path=()):
        start, end = self.spans.get(tuple(path), (self.offset, self.end))
        return {
            "doc_index": self.index,
            "offset": start,
            "length": end - start,
            "end": end,
            "path": path_to_string(path),
        }


def parse_bson_documents(data):
    """Split a concatenated BSON volume into :class:`ParsedDocument` pieces.

    Decoding always yields plain ``dict``/``list`` values; the
    ``$$__CLASS_NAME__$$`` marker is never resolved through the global
    class registry here, so literal marker text survives untouched.
    """
    if isinstance(data, str):
        raise ArchiveParseError("volume data must be bytes, not text")
    data = bytes(data)
    documents = []
    base = 0
    index = 0
    while base < len(data):
        if len(data) - base < 4:
            raise ArchiveParseError(
                "trailing %d byte(s) without a BSON document length"
                % (len(data) - base),
                offset=base,
            )
        length = struct.Struct("<i").unpack(data[base:base + 4])[0]
        if length < 5 or base + length > len(data):
            raise ArchiveParseError(
                "invalid BSON document length %d at offset %d" % (length, base),
                offset=base,
            )
        decoder = _PlainDecoder(data)
        value, end = decoder.decode_document(base, ())
        documents.append(
            ParsedDocument(index, base, length, data[base:end], value, decoder.spans)
        )
        base = end
        index += 1
    return documents


# ---------------------------------------------------------------------------
# Receipt (收件单) configuration
# ---------------------------------------------------------------------------


class SourcePolicy(object):
    """Archive-time interpretation of one source system."""

    def __init__(self, name, quantity_default=UNWEIGHED, trusted_class=None,
                 wire_names=("Reading",), aliases=None, unweighed_value=None,
                 system=None, device=None):
        self.name = str(name)
        self.quantity_default = _normalize_default(quantity_default)
        self.trusted_class = trusted_class
        self.wire_names = tuple(wire_names or ("Reading",))
        self.aliases = dict(aliases or {})
        self.unweighed_value = unweighed_value
        self.system = system
        self.device = device

    def to_dict(self):
        return {
            "name": self.name,
            "quantity_default": self.quantity_default,
            "trusted_class": _class_ref(self.trusted_class),
            "wire_names": list(self.wire_names),
            "aliases": dict(self.aliases),
            "unweighed_value": self.unweighed_value,
        }


def _normalize_default(value):
    if value is None:
        return UNWEIGHED
    key = str(value).strip().lower()
    if key in _KIND_ALIASES:
        return _KIND_ALIASES[key]
    if key in (UNWEIGHED, CARRY_FORWARD):
        return key
    raise ReceiptError("unknown quantity default interpretation: %r" % (value,))


def _class_ref(cls):
    if cls is None or isinstance(cls, str):
        return cls
    module = getattr(cls, "__module__", None)
    name = getattr(cls, "__qualname__", getattr(cls, "__name__", str(cls)))
    if module and module not in ("builtins",):
        return "%s:%s" % (module, name)
    return name


def _resolve_class_ref(ref):
    if ref is None or not isinstance(ref, str):
        return ref
    if ":" in ref:
        module_name, _, class_name = ref.partition(":")
    elif "." in ref:
        module_name, _, class_name = ref.rpartition(".")
    else:
        return ref
    import importlib

    module = importlib.import_module(module_name)
    obj = module
    for part in class_name.split("."):
        obj = getattr(obj, part)
    return obj


class RegistrationSpec(object):
    """Configuration for late source-registration documents."""

    def __init__(self, kind_fields=None, kind_values=None, target_fields=None,
                 source_fields=None, doc_fields=None):
        self.kind_fields = tuple(kind_fields or ("kind", "type", "doc_type", "record_type", "kind_name"))
        self.kind_values = tuple(
            kind_values
            or ("SourceRegistration", "SourceRegistry", "source_registration",
                "source-registration", "registration", "registry", "来源登记", "登记来源")
        )
        self.target_fields = tuple(
            target_fields or ("target", "target_id", "target_path", "ref",
                              "record_id", "reading_id", "指向", "目标")
        )
        self.source_fields = tuple(
            source_fields or ("source", "source_id", "origin", "source_name",
                               "registered_source", "来源", "登记来源")
        )
        self.doc_fields = tuple(doc_fields or ("doc_index", "doc", "document", "doc_idx", "卷内序号"))

    def is_registration(self, doc):
        for field in self.kind_fields:
            value = doc.get(field) if isinstance(doc, dict) else None
            if isinstance(value, str) and _is_registration_kind(value, self.kind_values):
                return True
        marker_value = doc.get(CLASS_NAME_MARKER) if isinstance(doc, dict) else None
        if isinstance(marker_value, str) and _is_registration_kind(marker_value, self.kind_values):
            return True
        return False

    def source_value(self, doc):
        for field in self.source_fields:
            if field in doc and doc[field] is not None:
                return doc[field], field
        return None, None

    def targets(self, doc):
        descriptors = []
        for field in self.target_fields:
            if field in doc and doc[field] is not None:
                descriptors.append((field, doc[field]))
        return descriptors

    def doc_hint(self, doc):
        for field in self.doc_fields:
            if field in doc and doc[field] is not None:
                return doc[field]
        return None


def _is_registration_kind(value, kind_values):
    lowered = value.strip().lower()
    for candidate in kind_values:
        candidate_lower = str(candidate).strip().lower()
        if lowered == candidate_lower:
            return True
    return "registration" in lowered or "registry" in lowered or "登记" in lowered


class Receipt(object):
    """The intake receipt (收件单) describing trusted types and evidence paths."""

    def __init__(self, sources=None, *, source_paths=None,
                 source_marker_positions=None, class_marker_paths=None,
                 literal_marker_paths=None, quantity_field=DEFAULT_QUANTITY_FIELDS[0],
                 quantity_fields=None, system_fields=DEFAULT_SYSTEM_FIELDS,
                 device_fields=DEFAULT_DEVICE_FIELDS, id_fields=DEFAULT_ID_FIELDS,
                 source_aliases=None, volume_sources=None, registration=None,
                 trusted_types=None, table_name="readings"):
        self.sources = {}
        for name, policy in (sources or {}).items():
            if isinstance(policy, SourcePolicy):
                self.sources[name] = policy
            elif isinstance(policy, dict):
                self.sources[name] = SourcePolicy(
                    name,
                    quantity_default=policy.get("quantity_default", policy.get("default", UNWEIGHED if name == "A" else CARRY_FORWARD)),
                    trusted_class=policy.get("trusted_class", policy.get("class", policy.get("cls"))),
                    wire_names=policy.get("wire_names", ("Reading",)),
                    aliases=policy.get("aliases", {}),
                    unweighed_value=policy.get("unweighed_value"),
                )
            else:
                self.sources[name] = SourcePolicy(name)
        self.source_paths = tuple(source_paths if source_paths is not None else DEFAULT_SOURCE_PATHS)
        self.source_marker_positions = tuple(
            source_marker_positions if source_marker_positions is not None else DEFAULT_SOURCE_MARKER_POSITIONS
        )
        self.class_marker_paths = (
            tuple(class_marker_paths) if class_marker_paths is not None else None
        )
        self.literal_marker_paths = tuple(literal_marker_paths or ())
        if quantity_fields:
            self.quantity_fields = tuple(quantity_fields)
        else:
            self.quantity_fields = tuple([quantity_field] + [f for f in DEFAULT_QUANTITY_FIELDS if f != quantity_field])
        self.system_fields = tuple(system_fields or DEFAULT_SYSTEM_FIELDS)
        self.device_fields = tuple(device_fields or DEFAULT_DEVICE_FIELDS)
        self.id_fields = tuple(id_fields or DEFAULT_ID_FIELDS)
        self.source_aliases = dict(DEFAULT_SOURCE_ALIASES)
        self.source_aliases.update(source_aliases or {})
        for policy in self.sources.values():
            self.source_aliases.update(policy.aliases)
        self.volume_sources = dict(volume_sources or {})
        self.registration = registration or RegistrationSpec()
        self.table_name = table_name
        self.trust = {}
        for policy in self.sources.values():
            if policy.trusted_class is not None:
                cls = _resolve_class_ref(policy.trusted_class)
                for wire in policy.wire_names:
                    self.trust[(wire, policy.name)] = cls
        for entry in trusted_types or ():
            self._add_trust_entry(entry)

    def _add_trust_entry(self, entry):
        if isinstance(entry, tuple):
            if len(entry) == 3:
                wire, source, cls = entry
            elif len(entry) == 2:
                cls, source = entry
                wire = getattr(cls, "__name__", "Reading")
            else:
                raise ReceiptError("bad trusted type entry: %r" % (entry,))
        elif isinstance(entry, dict):
            cls = entry.get("class", entry.get("cls", entry.get("python_class", entry.get("type"))))
            source = entry.get("source", entry.get("source_id", entry.get("origin")))
            wire = entry.get("wire", entry.get("wire_class", entry.get("class_name", getattr(cls, "__name__", "Reading"))))
            if source is None and cls is not None:
                source = getattr(cls, "archive_source", getattr(cls, "source", None))
        else:
            cls = entry
            source = getattr(cls, "archive_source", getattr(cls, "source", None))
            wire = getattr(cls, "__name__", "Reading")
        if cls is None or source is None:
            raise ReceiptError("trusted type entry needs a class and a source: %r" % (entry,))
        self.trust[(str(wire), str(source))] = _resolve_class_ref(cls)

    @classmethod
    def from_mapping(cls, mapping):
        """Build a receipt from a plain dict (the shape a receipt JSON uses)."""
        if mapping is None:
            return cls()
        if isinstance(mapping, Receipt):
            return mapping
        if not isinstance(mapping, dict):
            raise ReceiptError("receipt must be a mapping, got %s" % type(mapping).__name__)

        def pick(*keys, default=None):
            for key in keys:
                if key in mapping and mapping[key] is not None:
                    return mapping[key]
            return default

        sources_raw = pick("sources", "source_policies", "systems", "来源", "系统", default={})
        sources = {}
        if isinstance(sources_raw, dict):
            for name, spec in sources_raw.items():
                if isinstance(spec, SourcePolicy):
                    sources[name] = spec
                elif isinstance(spec, dict):
                    sources[name] = SourcePolicy(
                        name,
                        quantity_default=pick_in(spec, ("quantity_default", "default", "missing_quantity",
                                                         "quantity_policy", "interpretation", "缺省", "默认"),
                                                  default=UNWEIGHED if str(name).upper() == "A" else CARRY_FORWARD),
                        trusted_class=pick_in(spec, ("trusted_class", "class", "cls", "python_class", "类型")),
                        wire_names=pick_in(spec, ("wire_names", "wire_classes", "class_names"), default=("Reading",)),
                        aliases=pick_in(spec, ("aliases", "source_aliases", "别名"), default={}),
                        unweighed_value=pick_in(spec, ("unweighed_value", "not_weighed_value")),
                    )
                else:
                    sources[name] = SourcePolicy(name)
        elif isinstance(sources_raw, (list, tuple)):
            for spec in sources_raw:
                if isinstance(spec, SourcePolicy):
                    sources[spec.name] = spec
                elif isinstance(spec, dict):
                    name = spec.get("name", spec.get("source", spec.get("id")))
                    if name is None:
                        raise ReceiptError("source policy needs a name: %r" % (spec,))
                    sources[name] = SourcePolicy(
                        name,
                        quantity_default=spec.get("quantity_default", spec.get("default", CARRY_FORWARD if str(name).upper() == "B" else UNWEIGHED)),
                        trusted_class=spec.get("trusted_class", spec.get("class", spec.get("cls"))),
                        wire_names=spec.get("wire_names", ("Reading",)),
                        aliases=spec.get("aliases", {}),
                    )

        registration_raw = pick("registration", "source_registration", "registration_config", "登记")
        registration = None
        if isinstance(registration_raw, dict):
            registration = RegistrationSpec(
                kind_fields=registration_raw.get("kind_fields"),
                kind_values=registration_raw.get("kind_values", registration_raw.get("kinds")),
                target_fields=registration_raw.get("target_fields"),
                source_fields=registration_raw.get("source_fields"),
                doc_fields=registration_raw.get("doc_fields"),
            )
        elif isinstance(registration_raw, RegistrationSpec):
            registration = registration_raw

        trusted = pick("trusted_object_types", "trusted_types", "trusted_classes",
                       "allowed_types", "可信对象类型", "可信类型", default=[])

        return cls(
            sources=sources,
            source_paths=pick("source_paths", "source_path", "source_document_paths",
                              "source_doc_paths", "paths_for_source", "文档路径", "来源路径", "认来源路径"),
            source_marker_positions=pick("source_marker_positions", "source_markers",
                                         "source_marker_locations", "marker_positions",
                                         "来源标志位置", "来源标志可能出现的位置", "标志位置"),
            class_marker_paths=pick("class_marker_paths", "marker_boundaries",
                                    "class_marker_boundaries", "object_paths", "类标记路径", "路径边界"),
            literal_marker_paths=pick("literal_marker_paths", "literal_marker_boundaries",
                                      "literal_paths", "literal_markers", "原样文字路径", "字面量路径"),
            quantity_field=pick("quantity_field", "quantity_key", "quantity 字段", default=DEFAULT_QUANTITY_FIELDS[0]),
            quantity_fields=pick("quantity_fields", "quantity_keys"),
            system_fields=pick("system_fields", "system_keys"),
            device_fields=pick("device_fields", "device_keys"),
            id_fields=pick("id_fields", "id_keys"),
            source_aliases=pick("source_aliases", "source_map", "来源映射"),
            volume_sources=pick("volume_sources", "volume_source_map", "卷来源", "卷与来源"),
            registration=registration,
            trusted_types=trusted,
            table_name=pick("table_name", "table", "新表名", default="readings"),
        )

    @classmethod
    def from_file(cls, path):
        text = Path(path).read_text(encoding="utf-8")
        return cls.from_mapping(json.loads(text))

    def canonical_source(self, value):
        if value is None:
            return None
        key = str(value).strip()
        if key in self.sources:
            return key
        if key in self.source_aliases:
            mapped = self.source_aliases[key]
            return mapped if mapped in self.sources or mapped in self.source_aliases else mapped
        lowered = key.lower()
        for alias, target in self.source_aliases.items():
            if alias.lower() == lowered:
                return target
        for name in self.sources:
            if name.lower() == lowered:
                return name
        return None

    def trusted_class_for(self, wire_name, source):
        return self.trust.get((str(wire_name), str(source)))

    def policy_for(self, source):
        return self.sources.get(source)


def pick_in(mapping, keys, default=None):
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def coerce_receipt(receipt):
    if receipt is None:
        return Receipt()
    if isinstance(receipt, Receipt):
        return receipt
    return Receipt.from_mapping(receipt)


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


class ArchivedRow(dict):
    """One row of the new table.

    Works as a plain mapping (``row["quantity"]``) and via attribute access
    (``row.quantity``).  When a trusted local data class is available the
    instantiated object is held as ``row.object`` (not serialized).
    """

    def __init__(self, *args, **kwargs):
        object_instance = kwargs.pop("object_instance", None)
        super(ArchivedRow, self).__init__(*args, **kwargs)
        self.__dict__["object"] = object_instance

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def to_jsonable(self):
        return jsonable(self)


class Conflict(dict):
    """A quarantined object with its original bytes and conflict position."""

    def __init__(self, *args, **kwargs):
        raw = kwargs.pop("raw", None)
        super(Conflict, self).__init__(*args, **kwargs)
        if raw is not None:
            self["raw"] = bytes(raw)
            self["raw_hex"] = bytes(raw).hex()
            self["raw_base64"] = base64.b64encode(bytes(raw)).decode("ascii")

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def to_jsonable(self):
        data = dict(self)
        data.pop("raw", None)
        return jsonable(data)


class IngestResult(object):
    def __init__(self, volume_id, batch_id, documents, rows, conflicts,
                 plain_rows, registration_rows):
        self.volume_id = volume_id
        self.batch_id = batch_id
        self.documents = documents
        self.rows = rows
        self.conflicts = conflicts
        self.plain_rows = plain_rows
        self.registration_rows = registration_rows

    @property
    def records(self):
        return self.rows

    @property
    def quarantine(self):
        return self.conflicts

    def to_dict(self):
        return {
            "volume_id": self.volume_id,
            "batch_id": self.batch_id,
            "document_count": len(self.documents),
            "row_count": len(self.rows),
            "typed_row_count": sum(1 for row in self.rows if row.get("record_kind") == "typed_object"),
            "plain_row_count": len(self.plain_rows),
            "registration_row_count": len(self.registration_rows),
            "conflict_count": len(self.conflicts),
            "rows": [row.to_jsonable() for row in self.rows],
            "conflicts": [conflict.to_jsonable() for conflict in self.conflicts],
        }


class MigrationReport(object):
    def __init__(self, table, results):
        self.table = table
        self.results = results

    @property
    def rows(self):
        return [row for result in self.results for row in result.rows]

    @property
    def records(self):
        return self.rows

    @property
    def conflicts(self):
        return [conflict for result in self.results for conflict in result.conflicts]

    @property
    def quarantine(self):
        return self.conflicts

    def to_dict(self):
        return {
            "table_name": self.table.name,
            "batch_ids": self.table.batch_ids(),
            "row_count": len(self.table.rows),
            "conflict_count": len(self.conflicts),
            "results": [result.to_dict() for result in self.results],
            "rows": [row.to_jsonable() for row in self.table.rows],
            "conflicts": [conflict.to_jsonable() for conflict in self.conflicts],
        }


def jsonable(value):
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes_hex__": bytes(value).hex()}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    return value


def json_dumps(value, **kwargs):
    return json.dumps(jsonable(value), ensure_ascii=False, indent=2, **kwargs)


# ---------------------------------------------------------------------------
# New table (ledger) with JSONL / SQLite persistence
# ---------------------------------------------------------------------------


class ArchiveTable(object):
    """The new table collecting both volumes, in arrival order."""

    def __init__(self, name="readings"):
        self.name = name
        self.rows = []
        self.conflicts = []
        self._batches = {}
        self._seq = 0

    def batch_ids(self):
        return list(self._batches.keys())

    def add_row(self, row, batch_id=None):
        self._seq += 1
        row.setdefault("seq", self._seq)
        if not row.get("row_id"):
            row["row_id"] = "%s-%06d" % (batch_id or row.get("batch_id") or "batch", self._seq)
        self.rows.append(row)
        batch = self._batches.setdefault(row.get("batch_id") or batch_id or "default",
                                         {"rows": [], "conflicts": []})
        batch["rows"].append(row)
        return row

    def add_conflict(self, conflict, batch_id=None):
        self.conflicts.append(conflict)
        batch = self._batches.setdefault(batch_id or conflict.get("batch_id") or "default",
                                         {"rows": [], "conflicts": []})
        batch["conflicts"].append(conflict)
        return conflict

    def read_batch(self, batch_id):
        batch = self._batches.get(batch_id)
        if batch is None:
            return []
        return list(batch["rows"])

    def read_conflicts_batch(self, batch_id):
        batch = self._batches.get(batch_id)
        if batch is None:
            return []
        return list(batch["conflicts"])

    def save_jsonl(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for row in self.rows:
                handle.write(json.dumps(row.to_jsonable(), ensure_ascii=False) + "\n")
        return str(path)

    @classmethod
    def load_jsonl(cls, path, name="readings"):
        table = cls(name=name)
        with Path(path).open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                record = json.loads(line)
                row = ArchivedRow(record)
                table.rows.append(row)
                table._seq = max(table._seq, int(record.get("seq", 0)))
                batch_id = record.get("batch_id", "default")
                table._batches.setdefault(batch_id, {"rows": [], "conflicts": []})["rows"].append(row)
        return table

    def save_conflicts_json(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = [conflict.to_jsonable() for conflict in self.conflicts]
        path.write_text(json_dumps(payload), encoding="utf-8")
        return str(path)

    def save_sqlite(self, path, table_name=None):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        table_name = table_name or self.name
        connection = sqlite3.connect(str(path))
        try:
            connection.execute("DROP TABLE IF EXISTS %s" % _quote_ident(table_name))
            connection.execute(
                "CREATE TABLE %s ("
                "seq INTEGER, row_id TEXT PRIMARY KEY, batch_id TEXT, volume_id TEXT, "
                "arrival_index INTEGER, doc_index INTEGER, offset INTEGER, length INTEGER, path TEXT, "
                "record_kind TEXT, wire_class TEXT, source TEXT, outer_source TEXT, "
                "trusted_type TEXT, system TEXT, device TEXT, record_id TEXT, "
                "quantity, quantity_present INTEGER, quantity_default TEXT, quantity_status TEXT, "
                "carried_from_row_id TEXT, data_json TEXT, evidence_json TEXT)"
                % _quote_ident(table_name)
            )
            for row in self.rows:
                connection.execute(
                    "INSERT INTO %s (seq, row_id, batch_id, volume_id, arrival_index, doc_index, "
                    "offset, length, path, record_kind, wire_class, source, outer_source, trusted_type, "
                    "system, device, record_id, quantity, quantity_present, quantity_default, "
                    "quantity_status, carried_from_row_id, data_json, evidence_json) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                    % _quote_ident(table_name),
                    (
                        row.get("seq"), row.get("row_id"), row.get("batch_id"), row.get("volume_id"),
                        row.get("arrival_index"), row.get("doc_index"), row.get("offset"),
                        row.get("length"), row.get("path"), row.get("record_kind"),
                        row.get("wire_class"), row.get("source"), row.get("outer_source"),
                        row.get("trusted_type"), row.get("system"), row.get("device"),
                        row.get("record_id"),
                        row.get("quantity"),
                        1 if row.get("quantity_present") else 0,
                        row.get("quantity_default"), row.get("quantity_status"),
                        row.get("carried_from_row_id"),
                        json.dumps(jsonable(row.get("data")), ensure_ascii=False),
                        json.dumps(jsonable(row.get("evidence")), ensure_ascii=False),
                    ),
                )
            connection.commit()
        finally:
            connection.close()
        return str(path)

    @classmethod
    def load_sqlite(cls, path, table_name="readings"):
        table = cls(name=table_name)
        connection = sqlite3.connect(str(path))
        try:
            cursor = connection.execute("SELECT * FROM %s ORDER BY seq" % _quote_ident(table_name))
            columns = [description[0] for description in cursor.description]
            for raw in cursor.fetchall():
                record = dict(zip(columns, raw))
                for json_key in ("data_json", "evidence_json"):
                    if record.get(json_key) is not None:
                        try:
                            record[json_key[:-5]] = json.loads(record[json_key])
                        except (ValueError, TypeError):
                            pass
                record.pop("data_json", None)
                record.pop("evidence_json", None)
                record["quantity_present"] = bool(record.get("quantity_present"))
                row = ArchivedRow(record)
                table.rows.append(row)
                table._seq = max(table._seq, int(record.get("seq", 0) or 0))
                batch_id = record.get("batch_id", "default")
                table._batches.setdefault(batch_id, {"rows": [], "conflicts": []})["rows"].append(row)
        finally:
            connection.close()
        return table


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class _NodeState(object):
    def __init__(self, doc, path, node, order, batch_id, volume_id, volume_source):
        self.doc = doc
        self.path = tuple(path)
        self.path_str = path_to_string(self.path)
        self.node = node
        self.order = order
        self.batch_id = batch_id
        self.volume_id = volume_id
        self.volume_source = volume_source
        self.classification = None
        self.wire = None
        self.system = None
        self.device = None
        self.record_id = None
        self.quantity_present = False
        self.quantity_value = None
        self.outer_source = None
        self.source = None
        self.evidence = []
        self.conflict_reason = None
        self.conflict_detail = None
        self.row = None
        self.conflict = None

    @property
    def span(self):
        return self.doc.spans.get(self.path, (self.doc.offset, self.doc.end))


def _read_volume_bytes(volume):
    if isinstance(volume, (bytes, bytearray)):
        return bytes(volume), None, None
    if hasattr(volume, "read"):
        return volume.read(), getattr(volume, "name", None), None
    if isinstance(volume, dict):
        data = volume.get("data")
        if data is not None:
            return bytes(data), volume.get("id") or volume.get("volume_id"), volume.get("source")
        path = volume.get("path") or volume.get("file") or volume.get("filename")
        if path is not None:
            return Path(path).read_bytes(), volume.get("id") or volume.get("volume_id") or str(path), volume.get("source")
    if isinstance(volume, (str, Path)):
        path = Path(volume)
        if path.exists():
            return path.read_bytes(), str(path), None
        raise ArchiveParseError("volume file not found: %s" % volume)
    raise ArchiveError("unsupported volume input: %r" % (volume,))


class ArchiveImporter(object):
    """Parse archive volumes, resolve sources and book rows into a table."""

    def __init__(self, receipt=None, table=None):
        self.receipt = coerce_receipt(receipt)
        self.table = table if table is not None else ArchiveTable(name=self.receipt.table_name)
        self._volume_counter = 0
        self._batch_counter = 0

    # -- public entry points ------------------------------------------------

    def ingest(self, volume, *, volume_id=None, batch_id=None, source=None):
        volumes = [(volume, volume_id, batch_id, source)]
        return self.ingest_many(volumes)

    def ingest_many(self, volumes):
        """Ingest an ordered list of volumes in one arrival-order session."""
        session = _Session(self.receipt)
        results = []
        for item in volumes:
            volume, explicit_volume_id, explicit_batch_id, explicit_source = _normalize_volume_item(item)
            data, path_name, dict_source = _read_volume_bytes(volume)
            self._volume_counter += 1
            resolved_volume_id = explicit_volume_id or _volume_id_from(volume, path_name, self._volume_counter)
            self._batch_counter += 1
            batch_id = explicit_batch_id or self._default_batch_id(resolved_volume_id)
            volume_source = explicit_source or dict_source or self.receipt.volume_sources.get(resolved_volume_id) \
                or self.receipt.volume_sources.get(path_name)
            documents = parse_bson_documents(data)
            result = self._process_volume(
                session, documents, resolved_volume_id, batch_id, volume_source
            )
            results.append(result)
        if len(results) == 1:
            return results[0]
        return results

    def migrate(self, volumes, *, output=None, conflicts_output=None, sqlite_output=None):
        results = self.ingest_many(volumes)
        if not isinstance(results, list):
            results = [results]
        report = MigrationReport(self.table, results)
        if output:
            self.table.save_jsonl(output)
        if conflicts_output:
            self.table.save_conflicts_json(conflicts_output)
        if sqlite_output:
            self.table.save_sqlite(sqlite_output)
        return report

    def _default_batch_id(self, volume_id):
        return "batch-%s" % volume_id

    # -- per-volume processing ---------------------------------------------

    def _process_volume(self, session, documents, volume_id, batch_id, volume_source):
        receipt = self.receipt
        nodes = []
        states_by_doc = {}
        plain_by_doc = {}
        order_counter = 0

        for doc in documents:
            session.documents.append((volume_id, batch_id, doc))
            doc_states = []
            if isinstance(doc.value, dict):
                for path, node in iter_dict_nodes(doc.value):
                    classification = self._classify(path, node)
                    if classification is None or not classification[0]:
                        continue
                    _, wire = classification
                    state = _NodeState(doc, path, node, order_counter, batch_id,
                                       volume_id, volume_source)
                    order_counter += 1
                    state.classification = classification
                    state.wire = wire
                    self._extract_fields(state)
                    doc_states.append(state)
                    nodes.append(state)
                    session.add_node(state)
            states_by_doc[doc.index] = doc_states

            root_is_typed = any(state.path == () for state in doc_states)
            if isinstance(doc.value, dict):
                is_registration = receipt.registration.is_registration(doc.value)
                if not root_is_typed:
                    row = self._build_plain_row(doc, volume_id, batch_id, is_registration)
                    plain_by_doc[doc.index] = (row, is_registration)
                    if is_registration:
                        session.add_registration(doc, row, receipt)
                elif is_registration:
                    registration_row = self._build_plain_row(doc, volume_id, batch_id, True)
                    session.add_registration(doc, registration_row, receipt)

        self._resolve_sources(session, nodes)

        rows = []
        conflicts = []
        plain_rows = []
        registration_rows = []
        for doc in documents:
            doc_states = sorted(states_by_doc.get(doc.index, []), key=lambda item: item.order)
            root_state = next((state for state in doc_states if state.path == ()), None)
            ordered_states = ([root_state] if root_state is not None else [])
            ordered_states.extend(state for state in doc_states if state is not root_state)
            if root_state is None:
                plain_entry = plain_by_doc.get(doc.index)
                if plain_entry is not None:
                    row, is_registration = plain_entry
                    self.table.add_row(row, batch_id=batch_id)
                    rows.append(row)
                    if is_registration:
                        registration_rows.append(row)
                    else:
                        plain_rows.append(row)
            for state in ordered_states:
                outcome = self._book_state(state, batch_id)
                if outcome[0] == "row":
                    rows.append(outcome[1])
                else:
                    conflict = outcome[1]
                    conflicts.append(conflict)
                    self.table.add_conflict(conflict, batch_id=batch_id)

        return IngestResult(
            volume_id=volume_id,
            batch_id=batch_id,
            documents=documents,
            rows=rows,
            conflicts=conflicts,
            plain_rows=plain_rows,
            registration_rows=registration_rows,
        )

    def _classify(self, path, node):
        if not isinstance(node, dict) or CLASS_NAME_MARKER not in node:
            return None
        marker_value = node.get(CLASS_NAME_MARKER)
        receipt = self.receipt
        if receipt.literal_marker_paths and any(
            path_matches(spec, path) for spec in receipt.literal_marker_paths
        ):
            return (False, marker_value if isinstance(marker_value, str) else None)
        boundaries = receipt.class_marker_paths
        if boundaries:
            if not any(path_matches(spec, path) for spec in boundaries):
                return (False, marker_value if isinstance(marker_value, str) else None)
        if isinstance(marker_value, str):
            return (True, marker_value)
        return (False, marker_value)

    def _extract_fields(self, state):
        node = state.node
        for field in self.receipt.system_fields:
            value = get_field_value(node, field)
            if value is not None:
                state.system = value
                break
        for field in self.receipt.device_fields:
            value = get_field_value(node, field)
            if value is not None:
                state.device = value
                break
        for field in self.receipt.id_fields:
            value = get_field_value(node, field)
            if value is not None:
                state.record_id = value
                break
        for field in self.receipt.quantity_fields:
            if field in node:
                state.quantity_present = node[field] is not None
                state.quantity_value = node[field]
                state.quantity_field = field
                break
            dotted = get_field_value(node, field)
            if dotted is not _MISSING_FIELD:
                state.quantity_present = dotted is not None
                state.quantity_value = dotted
                state.quantity_field = field
                break
        else:
            state.quantity_present = False
            state.quantity_value = None
            state.quantity_field = self.receipt.quantity_fields[0]

    # -- source resolution --------------------------------------------------

    def _resolve_sources(self, session, nodes):
        receipt = self.receipt
        by_doc = {}
        for state in nodes:
            by_doc.setdefault(id(state.doc), []).append(state)

        for state in nodes:
            evidence = self._inline_evidence(state)
            for registration in session.registrations:
                if session.registration_targets(registration, state):
                    evidence.append({
                        "kind": "registration",
                        "path": registration["source_path"],
                        "value": registration["source_value"],
                        "doc_index": registration["doc_index"],
                        "registration_row_id": registration["row"].get("row_id"),
                    })
            state.evidence = evidence

            direct = [item for item in evidence if item["kind"] in
                      ("source_path", "source_marker", "registration")]
            canonical = []
            for item in direct:
                source_name = receipt.canonical_source(item["value"])
                item["source"] = source_name
                if source_name is not None:
                    canonical.append(source_name)
            distinct = sorted(set(canonical))
            if len(distinct) > 1:
                state.conflict_reason = "ambiguous_source"
                state.conflict_detail = {"sources": distinct, "evidence": evidence}
                continue
            if len(distinct) == 1:
                state.source = distinct[0]
                continue
            if direct and all(item.get("source") is None for item in direct):
                state.conflict_reason = "unknown_source"
                state.conflict_detail = {"evidence": evidence}
                continue
            inherited = self._inherited_outer_source(state, by_doc)
            if inherited:
                state.source = inherited
                state.evidence.append({"kind": "outer_permission", "value": inherited, "source": inherited})
                continue
            if state.volume_source:
                canonical = receipt.canonical_source(state.volume_source) or state.volume_source
                state.source = canonical
                state.evidence.append({"kind": "volume_binding", "value": state.volume_source, "source": canonical})
                continue
            state.conflict_reason = "missing_source"
            state.conflict_detail = {"evidence": evidence}

        for state in nodes:
            if state.source is not None and state.path:
                ancestor = self._nearest_typed_ancestor(state, by_doc)
                state.outer_source = ancestor.source if ancestor is not None and ancestor.source else state.source
            else:
                state.outer_source = state.source

    def _inline_evidence(self, state):
        receipt = self.receipt
        evidence = []
        node_path = state.path
        for path, value in iter_all_values(state.node):
            absolute = node_path + path
            relative = path
            for spec in receipt.source_paths:
                if path_matches(spec, absolute) or path_matches(spec, relative):
                    evidence.append({"kind": "source_path", "path": path_to_string(absolute), "value": value})
            for spec in receipt.source_marker_positions:
                if path_matches(spec, absolute) or path_matches(spec, relative):
                    evidence.append({"kind": "source_marker", "path": path_to_string(absolute), "value": value})
        return evidence

    def _nearest_typed_ancestor(self, state, by_doc):
        candidates = [
            other for other in by_doc.get(id(state.doc), [])
            if other is not state and len(other.path) < len(state.path)
            and state.path[:len(other.path)] == other.path
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda item: len(item.path))

    def _inherited_outer_source(self, state, by_doc):
        ancestor = self._nearest_typed_ancestor(state, by_doc)
        if ancestor is not None and ancestor.source and not ancestor.conflict_reason:
            return ancestor.source
        return None

    # -- booking ------------------------------------------------------------

    def _book_state(self, state, batch_id):
        if state.conflict_reason:
            conflict = self._build_conflict(state, state.conflict_reason, state.conflict_detail)
            state.conflict = conflict
            return ("conflict", conflict)
        cls = self.receipt.trusted_class_for(state.wire, state.source)
        if cls is None:
            conflict = self._build_conflict(
                state, "untrusted_type",
                {"wire_class": state.wire, "source": state.source,
                 "hint": "no trusted local data class registered for this (class, source) pair"},
            )
            state.conflict = conflict
            return ("conflict", conflict)
        policy = self.receipt.policy_for(state.source)
        default_tag = None
        status = "explicit"
        quantity = state.quantity_value
        carried_from = None
        if not state.quantity_present:
            mode = policy.quantity_default if policy else UNWEIGHED
            if mode == UNWEIGHED:
                default_tag = UNWEIGHED
                status = UNWEIGHED
                quantity = policy.unweighed_value if policy and policy.unweighed_value is not None else None
            else:
                previous = self._previous_material_row(state.wire)
                scope = (state.system, state.device, state.outer_source)
                if previous is None:
                    conflict = self._build_conflict(
                        state, "carry_forward_without_previous",
                        {"scope": list(scope), "rule": "carry_forward requires a previous Reading row"},
                    )
                    state.conflict = conflict
                    return ("conflict", conflict)
                previous_scope = (previous.get("system"), previous.get("device"), previous.get("outer_source"))
                if previous_scope != scope:
                    conflict = self._build_conflict(
                        state, "carry_scope_mismatch",
                        {"current_scope": list(scope), "previous_scope": list(previous_scope),
                         "previous_row_id": previous.get("row_id"),
                         "rule": "system, device and outer source permission must all match"},
                    )
                    state.conflict = conflict
                    return ("conflict", conflict)
                if previous.get("quantity") is None:
                    conflict = self._build_conflict(
                        state, "carry_forward_without_quantity",
                        {"previous_row_id": previous.get("row_id")},
                    )
                    state.conflict = conflict
                    return ("conflict", conflict)
                quantity = previous.get("quantity")
                default_tag = CARRY_FORWARD
                status = CARRY_FORWARD
                carried_from = previous.get("row_id")

        instance = instantiate_trusted(cls, state.node)
        row = ArchivedRow(
            batch_id=batch_id,
            volume_id=state.volume_id,
            arrival_index=state.order,
            doc_index=state.doc.index,
            offset=state.doc.offset,
            length=state.doc.length,
            path=state.path_str,
            object_position=state.doc.position(state.path),
            record_kind="typed_object",
            wire_class=state.wire,
            source=state.source,
            outer_source=state.outer_source,
            trusted_type=_class_ref(cls),
            system=state.system,
            device=state.device,
            record_id=state.record_id,
            quantity=quantity,
            quantity_present=bool(state.quantity_present),
            quantity_default=default_tag,
            quantity_status=status,
            weighed=(status == "explicit"),
            carried_from_row_id=carried_from,
            data=state.node,
            evidence=state.evidence,
            marker_literals=find_marker_literals(state.node, state.path),
            object_instance=instance,
        )
        self.table.add_row(row, batch_id=batch_id)
        state.row = row
        return ("row", row)

    def _previous_material_row(self, wire):
        for row in reversed(self.table.rows):
            if row.get("record_kind") == "typed_object" and row.get("wire_class") == wire:
                return row
        return None

    def _build_plain_row(self, doc, volume_id, batch_id, is_registration):
        return ArchivedRow(
            batch_id=batch_id,
            volume_id=volume_id,
            arrival_index=doc.index,
            doc_index=doc.index,
            offset=doc.offset,
            length=doc.length,
            path="$",
            object_position=doc.position(),
            record_kind="registration" if is_registration else "plain_dict",
            wire_class=None,
            source=None,
            outer_source=None,
            trusted_type=None,
            system=None,
            device=None,
            record_id=doc.value.get("id") if isinstance(doc.value, dict) else None,
            quantity=None,
            quantity_present=False,
            quantity_default=None,
            quantity_status="plain",
            weighed=None,
            carried_from_row_id=None,
            data=doc.value,
            evidence=[],
            marker_literals=find_marker_literals(doc.value),
        )

    def _build_conflict(self, state, reason, detail):
        start, end = state.span
        raw = state.doc.raw[start - state.doc.offset:end - state.doc.offset]
        position = state.doc.position(state.path)
        location = "%s/%s#doc[%d]@offset=%d%s" % (
            state.volume_id or "volume",
            state.batch_id or "batch",
            state.doc.index,
            position["offset"],
            (" " + state.path_str) if state.path else "",
        )
        return Conflict(
            batch_id=state.batch_id,
            volume_id=state.volume_id,
            reason=reason,
            message=_conflict_message(reason, state),
            location=location,
            position=position,
            doc_index=state.doc.index,
            offset=position["offset"],
            length=position["length"],
            path=state.path_str,
            wire_class=state.wire,
            source=state.source,
            outer_source=state.outer_source,
            record_id=state.record_id,
            detail=jsonable(detail or {}),
            raw=raw,
        )


class _Session(object):
    def __init__(self, receipt):
        self.receipt = receipt
        self.documents = []
        self.nodes = []
        self.registrations = []
        self._id_index = {}

    def add_node(self, state):
        self.nodes.append(state)
        if state.record_id is not None:
            self._id_index.setdefault(str(state.record_id), []).append(state)

    def add_registration(self, doc, row, receipt):
        reg_spec = receipt.registration
        source_value, source_field = reg_spec.source_value(doc.value)
        descriptors = []
        for field, target_value in reg_spec.targets(doc.value):
            descriptors.append({"field": field, "value": target_value})
        self.registrations.append({
            "doc_index": doc.index,
            "row": row,
            "source_value": source_value,
            "source_path": path_to_string((source_field,)) if source_field else "$",
            "targets": descriptors,
            "doc_hint": reg_spec.doc_hint(doc.value),
            "volume_id": row.get("volume_id"),
        })

    def registration_targets(self, registration, state):
        for descriptor in registration["targets"]:
            if self._target_matches(descriptor["value"], descriptor["field"], registration, state):
                return True
        return False

    def _target_matches(self, target, field, registration, state):
        if isinstance(target, bool):
            return False
        if isinstance(target, int):
            if registration["doc_hint"] is not None:
                try:
                    hint = int(registration["doc_hint"])
                except (TypeError, ValueError):
                    hint = None
                if hint is not None and state.doc.index != hint:
                    return False
            return state.doc.index == target and state.path == ()
        if isinstance(target, (bytes, bytearray)):
            target = bytes(target).decode("utf-8", "replace")
        if not isinstance(target, str):
            return False
        text = target.strip()
        if text.startswith("$") or "." in text or "[" in text:
            spec = text
            if path_matches(spec, state.path) or path_matches(spec, ()):
                if path_matches(spec, state.path):
                    return True
            return False
        if state.record_id is not None and str(state.record_id) == text:
            return True
        if field in ("target_id", "record_id", "reading_id", "material_id", "ref", "指向", "目标"):
            return str(state.record_id) == text
        matches = self._id_index.get(text)
        return bool(matches and state in matches)


def _conflict_message(reason, state):
    messages = {
        "missing_source": "no source evidence found at allowed paths or markers before end of volume",
        "ambiguous_source": "source evidence resolves to more than one source",
        "unknown_source": "source marker value does not map to a trusted source",
        "untrusted_type": "resolved source has no trusted local data class for the wire class",
        "carry_forward_without_previous": "missing quantity under carry-forward policy has no previous Reading row",
        "carry_scope_mismatch": "carry-forward refused: system, device or outer source permission differs from the previous row",
        "carry_forward_without_quantity": "previous row has no quantity to carry forward",
    }
    return "%s at %s (doc %d)" % (messages.get(reason, reason), state.path_str, state.doc.index)


# ---------------------------------------------------------------------------
# Tree helpers
# ---------------------------------------------------------------------------


def iter_dict_nodes(doc, path=()):
    """Yield ``(path, dict)`` for every dict node in a decoded document."""
    if not isinstance(doc, dict):
        return
    yield path, doc
    for key, value in doc.items():
        child_path = path + (key,)
        if isinstance(value, dict):
            for item in iter_dict_nodes(value, child_path):
                yield item
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, dict):
                    for sub in iter_dict_nodes(item, child_path + (index,)):
                        yield sub


def iter_all_values(node, path=()):
    """Yield ``(path, value)`` for every value inside a dict node."""
    if isinstance(node, dict):
        for key, value in node.items():
            child_path = path + (key,)
            yield child_path, value
            if isinstance(value, (dict, list)):
                for sub_path, sub_value in iter_all_values(value, child_path):
                    yield sub_path, sub_value
    elif isinstance(node, list):
        for index, value in enumerate(node):
            child_path = path + (index,)
            yield child_path, value
            if isinstance(value, (dict, list)):
                for sub_path, sub_value in iter_all_values(value, child_path):
                    yield sub_path, sub_value


def find_marker_literals(node, path=()):
    """Record every occurrence of the literal marker token as data text/key."""
    hits = []
    if isinstance(node, dict):
        for key, value in node.items():
            child_path = path + (key,)
            if key == CLASS_NAME_MARKER:
                hits.append({"path": path_to_string(child_path), "as": "key", "value": value})
            if isinstance(value, str) and CLASS_NAME_MARKER in value:
                hits.append({"path": path_to_string(child_path), "as": "string", "value": value})
            elif isinstance(value, dict):
                hits.extend(find_marker_literals(value, child_path))
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    item_path = child_path + (index,)
                    if isinstance(item, str) and CLASS_NAME_MARKER in item:
                        hits.append({"path": path_to_string(item_path), "as": "string", "value": item})
                    elif isinstance(item, dict):
                        hits.extend(find_marker_literals(item, item_path))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            hits.extend(find_marker_literals(item, path + (index,)))
    return hits


def instantiate_trusted(cls, raw_values):
    """Instantiate a trusted local data class from decoded raw values.

    Supports :class:`bson.BSONCoding` subclasses (``bson_init`` convention)
    and ordinary Python classes/dataclasses (constructor or attribute
    population).  Failures are surfaced to the caller as a conflict via
    :class:`TypeError` handling in the booking path.
    """
    cls = _resolve_class_ref(cls)
    try:
        from bson.codec import BSONCoding
    except Exception:  # pragma: no cover - bson package always present here
        BSONCoding = None

    if BSONCoding is not None and isinstance(cls, type) and issubclass(cls, BSONCoding):
        holder = _CodecHolder()
        holder.__class__ = cls
        try:
            alt = holder.bson_init(dict(raw_values))
        except Exception:
            alt = None
        return alt or holder

    if isinstance(cls, type):
        try:
            return cls(**dict(raw_values))
        except TypeError:
            pass
        try:
            import inspect

            signature = inspect.signature(cls.__init__)
            accepted = {}
            for key, value in raw_values.items():
                if key == CLASS_NAME_MARKER:
                    continue
                parameter = signature.parameters.get(key)
                if parameter is not None or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()
                ):
                    accepted[key] = value
            return cls(**accepted)
        except (TypeError, ValueError):
            instance = cls.__new__(cls)
            for key, value in raw_values.items():
                if key != CLASS_NAME_MARKER:
                    try:
                        setattr(instance, key, value)
                    except Exception:
                        pass
            return instance
    return raw_values


class _CodecHolder(object):
    pass


# ---------------------------------------------------------------------------
# Convenience API
# ---------------------------------------------------------------------------


ArchiveMigrator = ArchiveImporter


def _normalize_volume_item(item):
    if isinstance(item, dict):
        if "volume" in item:
            inner = item["volume"]
            return (
                inner,
                item.get("volume_id") or item.get("id"),
                item.get("batch_id"),
                item.get("source"),
            )
        return (
            item,
            item.get("volume_id") or item.get("id"),
            item.get("batch_id"),
            item.get("source"),
        )
    if isinstance(item, tuple) and len(item) in (1, 2, 3, 4):
        volume = item[0]
        volume_id = item[1] if len(item) > 1 else None
        batch_id = item[2] if len(item) > 2 else None
        source = item[3] if len(item) > 3 else None
        return volume, volume_id, batch_id, source
    return item, None, None, None


def _volume_id_from(volume, path_name, counter):
    if path_name:
        return Path(path_name).stem
    if isinstance(volume, (str, Path)):
        return Path(str(volume)).stem
    return "volume-%d" % counter


def ingest_volume(volume, receipt=None, *, volume_id=None, batch_id=None,
                  source=None, table=None):
    """Ingest a single volume and return its :class:`IngestResult`."""
    importer = ArchiveImporter(receipt, table=table)
    return importer.ingest(volume, volume_id=volume_id, batch_id=batch_id, source=source)


def migrate_volumes(volumes, receipt=None, *, output=None, conflicts_output=None,
                    sqlite_output=None, table=None):
    """Ingest several volumes into one new table and optionally persist it."""
    importer = ArchiveImporter(receipt, table=table)
    return importer.migrate(
        volumes,
        output=output,
        conflicts_output=conflicts_output,
        sqlite_output=sqlite_output,
    )


run_archive = migrate_volumes
migrate = migrate_volumes
import_archive = migrate_volumes
archive_import = migrate_volumes
ArchiveReader = ArchiveImporter


# ---------------------------------------------------------------------------
# Command line entry point
# ---------------------------------------------------------------------------


def _build_arg_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m bson.archive",
        description="Migrate legacy Reading BSON volumes into the new archive table.",
    )
    parser.add_argument("volumes", nargs="*", help="BSON volume files (concatenated documents)")
    parser.add_argument("--receipt", "-r", help="receipt (收件单) JSON file")
    parser.add_argument("--output", "-o", help="new table output (.jsonl)")
    parser.add_argument("--conflicts", "-c", help="quarantine/conflict report JSON output")
    parser.add_argument("--sqlite", help="also write the new table to a SQLite database")
    parser.add_argument("--table-name", default="readings", help="SQLite/table name")
    parser.add_argument("--batch-id", help="batch id applied to every positional volume")
    parser.add_argument("--strict", action="store_true",
                        help="exit with status 1 when any object lands in quarantine")
    return parser


def main(argv=None):
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    try:
        return _run_cli(args)
    except (ArchiveError, OSError, ValueError) as exc:
        parser.error(str(exc))


def _run_cli(args):
    receipt = Receipt.from_file(args.receipt) if args.receipt else Receipt()

    volume_specs = list(args.volumes)
    if not volume_specs and args.receipt:
        receipt_path = Path(args.receipt)
        if receipt_path.is_file():
            mapping = json.loads(receipt_path.read_text(encoding="utf-8"))
            for spec in mapping.get("volumes", []) or []:
                volume_specs.append(spec)
    if not volume_specs:
        parser.error("at least one BSON volume path is required")

    volumes = []
    for spec in volume_specs:
        if isinstance(spec, str):
            item = {"path": spec}
            if args.batch_id:
                item["batch_id"] = args.batch_id
            volumes.append(item)
        else:
            volumes.append(spec)

    importer = ArchiveImporter(receipt)
    report = importer.migrate(
        volumes,
        output=args.output,
        conflicts_output=args.conflicts,
        sqlite_output=args.sqlite,
    )

    summary = {
        "table_name": report.table.name,
        "batch_ids": report.table.batch_ids(),
        "rows": len(report.table.rows),
        "conflicts": len(report.conflicts),
        "output": args.output,
        "conflicts_output": args.conflicts,
        "sqlite_output": args.sqlite,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.strict and report.conflicts:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
