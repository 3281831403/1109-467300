# -*- coding: utf-8 -*-
from __future__ import absolute_import, division, print_function, unicode_literals

"""
Confirmation-provenance inspection tables for submitted EDN.

``edn_format`` parses ``^{:checked true} value`` into
:class:`~edn_format.edn_lex.MetadataValue`, but metadata is transparent to
value equality: two readings that carry the same number compare equal and a
naive ``value -> row`` table collapses them into one credential.  In an
inspection batch those two readings may however have different confirmation
histories: one inherited the container's default ``:checked true`` while the
other had that default explicitly retracted with ``^{:checked nil}``.

This module implements the material convention used by the inspection
table:

* metadata on a container supplies a default ``:checked`` for every entry
  beneath it;
* metadata on an entry (or directly on a reading) overrides the default;
* an explicit ``:checked nil`` retracts the inherited default (the reading
  goes back to re-inspection);
* a metadata map that omits ``:checked`` leaves the inheritance chain
  untouched;
* when several ``^`` layers are stacked on the same value, the declaration
  closest to the bare value wins.

Every resolved reading keeps the :class:`MetaSite` of the metadata layer that
actually decided it, so a query can report the exact structural metadata
location (a stable EDN path plus the stacked layer) that was inherited or
cleared.  Resolution walks the parsed object tree only, so compact and
pretty-printed submissions produce identical judgments.

The old :func:`edn_format.loads` / :func:`edn_format.dumps` metadata
structure is untouched; this module is an additional read-only layer on top
of it.
"""

import argparse
import csv
import datetime
import decimal
import fractions
import io
import json
import os
import sys

from .compat import basestring, unicode
from .edn_dump import dump as edn_dumps
from .edn_lex import Keyword, MetadataValue, Symbol
from .edn_parse import parse as loads, parse_all as loads_all
from .immutable_dict import ImmutableDict
from .immutable_list import ImmutableList

CHECKED_KEY = Keyword("checked")

CONFIRMED = "confirmed"
RECHECK = "recheck"
REJECTED = "rejected"
UNMARKED = "unmarked"

VERDICT_LABELS = {
    CONFIRMED: "通过",
    RECHECK: "复检",
    REJECTED: "不通过",
    UNMARKED: "无标记",
}

VERDICT_ZH = {
    CONFIRMED: "已确认通过",
    RECHECK: "需复检",
    REJECTED: "未通过",
    UNMARKED: "无确认标记",
}

ORIGIN_OWN = "own"
ORIGIN_RECORD = "record"
ORIGIN_CONTAINER = "container"
ORIGIN_NONE = "none"

ORIGIN_LABELS = {
    ORIGIN_OWN: "读数自身",
    ORIGIN_RECORD: "条目级",
    ORIGIN_CONTAINER: "容器默认",
    ORIGIN_NONE: "无来源",
}

DEFAULT_RECORD_ID_KEYS = (
    "observation",
    "obs",
    "observation-id",
    "record",
    "record-id",
    "record_id",
    "sample",
    "sample-id",
    "sample_id",
    "id",
    "code",
)

FIXTURE_FILENAME = "confirmation_submission.edn"


class _Undeclared(object):
    """Sentinel for a metadata layer that does not mention the key."""

    def __repr__(self):
        return "<UNDECLARED>"


UNDECLARED = _Undeclared()


def key_name(key):
    """Return the plain string name of a map key (keywords lose the ``:``)."""
    if isinstance(key, Keyword):
        return key.name
    return unicode(key)


def format_path(segments):
    """
    Render a structural EDN path as a readable locator.

    Keyword/map-key segments render as ``.name`` when they are simple
    identifiers and as ``["name"]`` otherwise; integer segments render as
    ``[i]``.  The empty path (the document root) renders as ``$``.
    """
    text = "$"
    for segment in segments:
        if isinstance(segment, bool):
            text += "[" + ("true" if segment else "false") + "]"
        elif isinstance(segment, int):
            text += "[{}]".format(segment)
        else:
            name = key_name(segment)
            if name and all(
                ch.isalnum() or ch in "_-" for ch in name
            ) and not name[0].isdigit():
                text += "." + name
            else:
                text += "[" + json.dumps(name, ensure_ascii=False) + "]"
    return text


def json_key(key):
    """Convert a map key to a JSON object key (keywords lose the leading ``:``)."""
    if isinstance(key, Keyword):
        return key.name
    if isinstance(key, (basestring, int, float, bool)) or key is None:
        return unicode(key)
    return unicode(key)


def jsonable(value):
    """Convert EDN/Python values into JSON-serializable plain data."""
    if value is UNDECLARED:
        return None
    if isinstance(value, MetadataValue):
        return jsonable(value.value)
    if isinstance(value, (ImmutableDict, dict)):
        return {json_key(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (ImmutableList, list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [jsonable(item) for item in sorted(value, key=repr)]
    if isinstance(value, Keyword):
        return ":{}".format(value.name)
    if isinstance(value, Symbol):
        return unicode(value)
    if isinstance(value, (datetime.date, decimal.Decimal, fractions.Fraction)):
        if isinstance(value, datetime.date):
            return value.isoformat()
        return unicode(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, (basestring, int, float, bool)) or value is None:
        return value
    return unicode(value)


def display_value(value):
    """Render a reading value for table cells."""
    if value is UNDECLARED:
        return ""
    if isinstance(value, MetadataValue):
        return display_value(value.value)
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Keyword) or isinstance(value, Symbol):
        return unicode(value)
    if isinstance(value, basestring):
        return value
    if isinstance(value, (int, float)):
        return unicode(value)
    return edn_dumps(value)


class MetaSite(object):
    """
    One ``^metadata`` layer located in the parsed EDN tree.

    ``path`` is the structural path to the node that the annotation wraps
    (the node in front of which the ``^`` is written).  ``layer`` is the
    stacking depth at that node: ``0`` is the layer closest to the bare
    value, and it grows outward for repeatedly wrapped values.
    """

    __slots__ = (
        "path",
        "path_text",
        "layer",
        "metadata",
        "declared",
        "declares_key",
        "role",
    )

    def __init__(self, path, layer, metadata, declared, declares_key, role="ancestor"):
        self.path = tuple(path)
        self.path_text = format_path(self.path)
        self.layer = layer
        self.metadata = metadata
        self.declared = declared
        self.declares_key = declares_key
        self.role = role

    @property
    def locator(self):
        if self.layer:
            return "{}#layer{}".format(self.path_text, self.layer)
        return self.path_text

    def to_dict(self):
        return {
            "path": [_segment_to_json(segment) for segment in self.path],
            "location": self.locator,
            "path_text": self.path_text,
            "layer": self.layer,
            "role": self.role,
            "metadata": jsonable(self.metadata),
            "declared": jsonable(self.declared),
            "declares_key": self.declares_key,
        }

    def __repr__(self):
        return "MetaSite(location={!r}, layer={}, declared={!r})".format(
            self.locator, self.layer, self.declared
        )

    def __eq__(self, other):
        if not isinstance(other, MetaSite):
            return NotImplemented
        return (
            self.path == other.path
            and self.layer == other.layer
            and self.metadata == other.metadata
            and self.declared == other.declared
        )


def _segment_to_json(segment):
    if isinstance(segment, Keyword):
        return segment.name
    return segment


class CheckResolution(object):
    """The resolved ``:checked`` state of one reading plus its provenance."""

    __slots__ = ("key", "path", "path_text", "verdict", "checked", "source", "chain")

    def __init__(self, key, path, verdict, checked, source, chain):
        self.key = key
        self.path = tuple(path)
        self.path_text = format_path(self.path)
        self.verdict = verdict
        self.checked = checked
        self.source = source
        self.chain = list(chain)

    @property
    def confirmed(self):
        return self.verdict == CONFIRMED

    @property
    def needs_recheck(self):
        return self.verdict == RECHECK

    @property
    def passed(self):
        return self.verdict == CONFIRMED

    @property
    def origin(self):
        if self.source is None:
            return ORIGIN_NONE
        return role_to_origin(self.source.role)

    def to_dict(self):
        return {
            "key": key_name(self.key),
            "path": [_segment_to_json(segment) for segment in self.path],
            "path_text": self.path_text,
            "verdict": self.verdict,
            "status_label": VERDICT_ZH.get(self.verdict, self.verdict),
            "checked": jsonable(self.checked),
            "origin": self.origin,
            "source": self.source.to_dict() if self.source is not None else None,
            "chain": [site.to_dict() for site in self.chain],
        }

    def __repr__(self):
        return "CheckResolution(path={!r}, verdict={}, source={!r})".format(
            self.path_text, self.verdict, self.source
        )


def role_to_origin(role):
    if role == "cell":
        return ORIGIN_OWN
    if role == "record":
        return ORIGIN_RECORD
    if role in ("container", "root", "ancestor"):
        return ORIGIN_CONTAINER
    return ORIGIN_NONE


def _metadata_layers(node):
    """
    Strip stacked :class:`MetadataValue` wrappers.

    Returns ``(bare_value, layers)`` where ``layers`` runs from the
    outermost ``^`` wrapper to the innermost one as
    ``(metadata, depth_from_bare_value)`` with depth ``0`` on the layer
    nearest the value.
    """
    outermost_first = []
    current = node
    while isinstance(current, MetadataValue):
        outermost_first.append(current.metadata)
        current = current.value

    count = len(outermost_first)
    layers = [
        (metadata, count - 1 - index)
        for index, metadata in enumerate(outermost_first)
    ]
    return current, layers


def _metadata_declaration(metadata, key):
    """
    Return ``(declares, value)`` for ``key`` in one metadata layer.

    A metadata map may use the keyword key directly or its string name
    (when tables are assembled by hand).  A bare keyword metadata is the
    EDN shorthand ``^{:checked}`` meaning ``{:checked true}``.
    """
    if isinstance(metadata, (ImmutableDict, dict)):
        if key in metadata:
            return True, metadata[key]
        if isinstance(key, Keyword):
            string_key = key.name
            if string_key in metadata:
                return True, metadata[string_key]
        return False, UNDECLARED
    if isinstance(metadata, Keyword):
        if metadata == key or (
            isinstance(key, Keyword) and metadata.name == key.name
        ):
            return True, True
    return False, UNDECLARED


def _descend(container, segment):
    """Descend one structural path segment through parsed EDN values."""
    if isinstance(container, (ImmutableDict, dict)):
        if segment in container:
            return container[segment]
        if isinstance(segment, basestring):
            keyword = Keyword(segment)
            if keyword in container:
                return container[keyword]
        raise KeyError(segment)
    if isinstance(container, (ImmutableList, list, tuple)):
        index = int(segment) if isinstance(segment, basestring) else segment
        return container[index]
    raise TypeError(
        "cannot descend into {!r} with segment {!r}".format(type(container), segment)
    )


def verdict_for_declared(value):
    if value is True:
        return CONFIRMED
    if value is False:
        return REJECTED
    if value is None:
        return RECHECK
    return UNMARKED


def resolve_sites(sites, key=CHECKED_KEY, target_path=()):
    """
    Resolve ``key`` from an ordered provenance chain.

    ``sites`` must be ordered from the outermost/farthest layer to the
    innermost/nearest one.  The nearest layer that explicitly mentions the
    key wins; an explicit ``nil`` is a real declaration that retracts
    farther defaults.
    """
    declaring = [site for site in sites if site.declares_key]
    if not declaring:
        return CheckResolution(key, target_path, UNMARKED, UNDECLARED, None, sites)
    winner = declaring[-1]
    verdict = verdict_for_declared(winner.declared)
    return CheckResolution(
        key, target_path, verdict, winner.declared, winner, sites
    )


def resolve_path(root, segments, key=CHECKED_KEY):
    """
    Resolve the ``:checked`` convention for the value at ``segments``.

    ``segments`` is a structural path: integer indices for vectors/lists and
    keyword or string keys for maps, e.g. ``(0, Keyword("pressure"))`` or
    ``["records", 0, "pressure"]``.  The returned :class:`CheckResolution`
    carries the winning :class:`MetaSite` (the metadata location actually
    inherited or cleared) and the full audit chain.
    """
    segments = tuple(segments)
    sites = []

    node = root
    path = ()
    bare, layers = _metadata_layers(node)
    for metadata, layer_depth in layers:
        declares, declared = _metadata_declaration(metadata, key)
        sites.append(
            MetaSite(path, layer_depth, metadata, declared, declares, role="root")
        )
    node = bare

    for segment in segments:
        node = _descend(node, segment)
        path = path + (segment,)
        bare, layers = _metadata_layers(node)
        for metadata, layer_depth in layers:
            declares, declared = _metadata_declaration(metadata, key)
            sites.append(
                MetaSite(path, layer_depth, metadata, declared, declares, role="ancestor")
            )
        node = bare

    resolution = resolve_sites(sites, key=key, target_path=segments)
    for site in resolution.chain:
        if site.path == segments:
            site.role = "cell"
        elif len(site.path) == 0:
            site.role = "container"
    return resolution


class Reading(object):
    """One measurement column of one observation record."""

    __slots__ = ("field", "field_key", "value", "path", "resolution")

    def __init__(self, field, field_key, value, path, resolution):
        self.field = field
        self.field_key = field_key
        self.value = value
        self.path = tuple(path)
        self.resolution = resolution

    @property
    def verdict(self):
        return self.resolution.verdict

    @property
    def path_text(self):
        return format_path(self.path)

    @property
    def status_label(self):
        return VERDICT_ZH.get(self.verdict, self.verdict)

    @property
    def source(self):
        return self.resolution.source

    def to_dict(self):
        data = self.resolution.to_dict()
        data.update(
            {
                "field": self.field,
                "value": jsonable(self.value),
                "path": [_segment_to_json(segment) for segment in self.path],
                "path_text": format_path(self.path),
            }
        )
        return data

    def __repr__(self):
        return "Reading({!r}={!r}, verdict={})".format(
            self.field, display_value(self.value), self.verdict
        )


class InspectionRecord(object):
    """One original observation; equal-valued readings stay distinct records."""

    __slots__ = ("row", "record_id", "path", "columns", "raw", "status")

    def __init__(self, row, record_id, path, columns, raw, status):
        self.row = row
        self.record_id = record_id
        self.path = tuple(path)
        self.columns = columns
        self.raw = raw
        self.status = status

    def cell(self, field):
        if field in self.columns:
            return self.columns[field]
        raise KeyError("no column {!r} in record {}".format(field, self.record_id))

    def get(self, field):
        return self.columns.get(field)

    def to_dict(self):
        return {
            "row": self.row,
            "record_id": self.record_id,
            "path": [_segment_to_json(segment) for segment in self.path],
            "path_text": format_path(self.path),
            "status": self.status,
            "status_label": VERDICT_ZH.get(self.status, self.status),
            "readings": [reading.to_dict() for reading in self.columns.values()],
        }

    def __repr__(self):
        return "InspectionRecord(row={}, record_id={!r}, columns={})".format(
            self.row, self.record_id, list(self.columns)
        )


def _is_record_map(value):
    bare, _ = _metadata_layers(value)
    return isinstance(bare, (ImmutableDict, dict))


def _is_record_sequence(value):
    bare, _ = _metadata_layers(value)
    return isinstance(bare, (ImmutableList, list, tuple)) and len(bare) > 0 and all(
        _is_record_map(element) for element in bare
    )


def _find_record_group(root):
    """
    Locate the sequence of observation maps in a parsed submission.

    The literal batch shape is an annotated group vector
    (``^{:checked true} [obs ...]``), i.e. the root itself is the group.
    A root map with a ``:records``/``:readings``/... sequence is also
    accepted.  Returns ``(group_path, group_bare_value)``.
    """
    bare_root, _ = _metadata_layers(root)

    if isinstance(bare_root, (ImmutableList, list, tuple)):
        return (), bare_root

    if isinstance(bare_root, (ImmutableDict, dict)):
        preferred_names = (
            "records",
            "readings",
            "observations",
            "measurements",
            "entries",
            "items",
            "group",
            "batch",
        )
        for name in preferred_names:
            keyword = Keyword(name)
            if keyword in bare_root:
                candidate = bare_root[keyword]
                if _is_record_sequence(candidate):
                    return (keyword,), _metadata_layers(candidate)[0]
            if name in bare_root and _is_record_sequence(bare_root[name]):
                return (name,), _metadata_layers(bare_root[name])[0]

        for key, value in bare_root.items():
            if _is_record_sequence(value):
                return (key,), _metadata_layers(value)[0]

    raise ValueError(
        "could not find a group of observation maps in the EDN value; "
        "expected an annotated vector of maps or a map containing a "
        "sequence of maps"
    )


def _extract_record_id(record_map, record_id_keys):
    for key in record_id_keys:
        if isinstance(key, Keyword):
            if key in record_map:
                return record_map[key]
        else:
            keyword = Keyword(key)
            if keyword in record_map:
                return record_map[keyword]
            if key in record_map:
                return record_map[key]
    return None


def _tag_chain_roles(resolution, cell_path, record_path, group_path):
    for site in resolution.chain:
        if site.path == cell_path:
            site.role = "cell"
        elif site.path == record_path:
            site.role = "record"
        elif site.path == group_path or len(site.path) == 0:
            site.role = "container"
        else:
            site.role = "ancestor"
    # The winning site is the same object held in the chain, so its role
    # is updated by the loop above.


class InspectionTable(object):
    """
    The provenance-preserving inspection table.

    Rows are observation records; every measurement column is a
    :class:`Reading` with its own :class:`CheckResolution`.  Equal values in
    different records never merge because identity follows the structural
    path/ordinal rather than value equality.
    """

    def __init__(self, records, fields, root=None, key=CHECKED_KEY,
                 source_name=None, document_index=0):
        self.records = records
        self.fields = fields
        self.root = root
        self.key = key
        self.source_name = source_name
        self.document_index = document_index

    def __len__(self):
        return len(self.records)

    def __iter__(self):
        return iter(self.records)

    def query(self, record_id=None, row=None, field=None):
        """
        Return the :class:`CheckResolution` for one reading.

        Identify the record by ``record_id`` (the ``:observation``/``:id``
        value) or 1-based ``row`` ordinal, and the column by ``field`` name.
        """
        if field is None:
            raise ValueError("field is required")
        record = None
        if row is not None:
            record = self.records[row - 1]
        elif record_id is not None:
            for candidate in self.records:
                if candidate.record_id == record_id or unicode(candidate.record_id) == unicode(record_id):
                    record = candidate
                    break
            if record is None:
                raise KeyError("no record with id {!r}".format(record_id))
        else:
            raise ValueError("provide record_id or row")

        reading = record.cell(field)
        return reading.resolution

    def query_reading(self, record_id=None, row=None, field=None):
        if field is None:
            raise ValueError("field is required")
        record = None
        if row is not None:
            record = self.records[row - 1]
        elif record_id is not None:
            for candidate in self.records:
                if candidate.record_id == record_id or unicode(candidate.record_id) == unicode(record_id):
                    record = candidate
                    break
            if record is None:
                raise KeyError("no record with id {!r}".format(record_id))
        else:
            raise ValueError("provide record_id or row")
        return record.cell(field)

    def query_path(self, segments):
        """Resolve a full structural path (e.g. ``(0, "pressure")``)."""
        if self.root is None:
            raise ValueError("table was built without a parsed root; use resolve_path directly")
        return resolve_path(self.root, segments, key=self.key)

    def long_rows(self):
        """
        Return one flat dict per reading -- the inspection table grain.

        Each row carries the value, verdict, effective ``:checked`` value,
        origin and the exact winning metadata location.  Duplicate values
        produce distinct rows because ``row``/``record_path`` differ.
        """
        rows = []
        for record in self.records:
            for field_name in self.fields:
                reading = record.columns[field_name]
                resolution = reading.resolution
                source = resolution.source
                rows.append(
                    {
                        "row": record.row,
                        "record_id": record.record_id,
                        "record_path": format_path(record.path),
                        "field": field_name,
                        "value": reading.value,
                        "path": reading.path_text,
                        "verdict": resolution.verdict,
                        "status_label": VERDICT_ZH.get(resolution.verdict, resolution.verdict),
                        "checked": resolution.checked if resolution.checked is not UNDECLARED else None,
                        "checked_declared": source is not None,
                        "origin": resolution.origin,
                        "origin_label": ORIGIN_LABELS.get(resolution.origin, resolution.origin),
                        "source_location": source.path_text if source else "",
                        "source_layer": source.layer if source else None,
                        "source_stack_size": (
                            sum(1 for site in resolution.chain if site.path == source.path)
                            if source else 0
                        ),
                        "source_locator": source.locator if source else "",
                        "source_metadata": jsonable(source.metadata) if source else None,
                    }
                )
        return rows

    def wide_rows(self):
        """Return one dict per record with per-field verdict/status."""
        result = []
        for record in self.records:
            row = {
                "row": record.row,
                "record_id": record.record_id,
                "record_path": format_path(record.path),
                "status": record.status,
                "status_label": VERDICT_ZH.get(record.status, record.status),
            }
            for field_name in self.fields:
                reading = record.columns[field_name]
                row[field_name] = reading.value
                row[field_name + "__verdict"] = reading.verdict
                row[field_name + "__status"] = reading.status_label
                row[field_name + "__source"] = (
                    reading.source.locator if reading.source else ""
                )
            result.append(row)
        return result

    def summary(self):
        counts = {verdict: 0 for verdict in VERDICT_LABELS}
        for row in self.long_rows():
            counts[row["verdict"]] += 1
        record_statuses = {}
        for record in self.records:
            record_statuses[record.status] = record_statuses.get(record.status, 0) + 1
        return {
            "records": len(self.records),
            "fields": list(self.fields),
            "readings": sum(counts.values()),
            "readings_by_verdict": counts,
            "records_by_status": record_statuses,
        }

    def to_dict(self):
        return {
            "source": self.source_name,
            "key": key_name(self.key),
            "summary": self.summary(),
            "fields": list(self.fields),
            "records": [record.to_dict() for record in self.records],
            "rows": self.long_rows(),
        }

    def to_csv(self):
        output = io.StringIO()
        headers = [
            "row",
            "record_id",
            "record_path",
            "field",
            "value",
            "path",
            "verdict",
            "status_label",
            "checked",
            "checked_declared",
            "origin",
            "origin_label",
            "source_location",
            "source_layer",
            "source_stack_size",
            "source_locator",
            "source_metadata",
        ]
        writer = csv.DictWriter(output, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        for row in self.long_rows():
            csv_row = dict(row)
            csv_row["value"] = display_value(row["value"])
            csv_row["checked"] = (
                "nil" if row["checked"] is None and row["checked_declared"]
                else ("true" if row["checked"] is True
                      else "false" if row["checked"] is False
                      else "")
            )
            csv_row["source_metadata"] = (
                json.dumps(row["source_metadata"], ensure_ascii=False, sort_keys=True)
                if row["source_metadata"] is not None
                else ""
            )
            writer.writerow(csv_row)
        return output.getvalue()

    def to_markdown(self):
        """Render the long provenance table as a Markdown table."""
        headers = [
            "行",
            "观测ID",
            "字段",
            "读数",
            "结论",
            "生效标记",
            "来源方式",
            "来源位置",
            "声明层",
            "来源元数据",
        ]
        lines = ["| " + " | ".join(headers) + " |"]
        lines.append("| " + " | ".join("---" for _ in headers) + " |")

        def escape(cell):
            text = unicode(cell)
            return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")

        for row in self.long_rows():
            if row["checked_declared"]:
                checked_text = "nil" if row["checked"] is None else (
                    "true" if row["checked"] else "false"
                )
            else:
                checked_text = "缺失"
            if row["source_layer"] is not None and row["source_stack_size"] > 1:
                position = "最近" if row["source_layer"] == 0 else "外层"
                layer_text = "{}L{}（共{}层）".format(
                    position, row["source_layer"], row["source_stack_size"]
                )
            else:
                layer_text = "—"
            source_meta = ""
            if row["source_metadata"] is not None:
                source_meta = edn_dumps(_dict_from_jsonable(row["source_metadata"]))
            cells = [
                row["row"],
                row["record_id"] if row["record_id"] is not None else "",
                row["field"],
                display_value(row["value"]),
                row["status_label"],
                checked_text,
                row["origin_label"],
                row["source_location"],
                layer_text,
                source_meta,
            ]
            lines.append("| " + " | ".join(escape(cell) for cell in cells) + " |")

        return "\n".join(lines)

    def to_wide_markdown(self):
        """Render one row per observation with per-field value/verdict."""
        headers = ["行", "观测ID", "记录结论"] + [
            "{}（读数/结论/来源）".format(field_name) for field_name in self.fields
        ]
        lines = ["| " + " | ".join(headers) + " |"]
        lines.append("| " + " | ".join("---" for _ in headers) + " |")

        def escape(cell):
            return unicode(cell).replace("|", "\\|").replace("\n", " ")

        for record in self.records:
            cells = [
                record.row,
                record.record_id if record.record_id is not None else "",
                VERDICT_ZH.get(record.status, record.status),
            ]
            for field_name in self.fields:
                reading = record.columns[field_name]
                source = reading.source
                source_text = source.path_text if source else "—"
                cells.append(
                    "{} / {} / {}".format(
                        display_value(reading.value),
                        reading.status_label,
                        source_text,
                    )
                )
            lines.append("| " + " | ".join(escape(cell) for cell in cells) + " |")
        return "\n".join(lines)

    def __repr__(self):
        return "InspectionTable(records={}, fields={!r})".format(
            len(self.records), self.fields
        )


def _dict_from_jsonable(data):
    """Best-effort rebuild of an ImmutableDict-shaped metadata for dumping."""
    if isinstance(data, dict):
        return ImmutableDict({Keyword(k) if isinstance(k, str) else k: _dict_from_jsonable(v)
                              for k, v in data.items()})
    if isinstance(data, list):
        return [_dict_from_jsonable(item) for item in data]
    return data


def build_table(source, key=CHECKED_KEY, record_id_keys=DEFAULT_RECORD_ID_KEYS,
                source_name=None, document_index=0):
    """
    Build the :class:`InspectionTable` for one parsed EDN document or text.

    See the module docstring for the confirmation convention.
    """
    if isinstance(source, (basestring, bytes)):
        root = loads(source)
        if source_name is None and isinstance(source, basestring):
            source_name = "<edn-text>"
    else:
        root = source

    group_path, group_node = _find_record_group(root)

    records = []
    fields = []
    seen_fields = set()

    for ordinal, element in enumerate(group_node):
        record_path = group_path + (ordinal,)
        record_map, _ = _metadata_layers(element)
        if not isinstance(record_map, (ImmutableDict, dict)):
            continue

        record_id = _extract_record_id(record_map, record_id_keys)
        columns = {}

        for field_key, cell_node in record_map.items():
            field_name = key_name(field_key)
            if field_name in DEFAULT_RECORD_ID_KEYS or field_key in record_id_keys:
                continue
            if field_name not in seen_fields:
                seen_fields.add(field_name)
                fields.append(field_name)

            cell_path = record_path + (field_key,)
            resolution = resolve_path(root, cell_path, key=key)
            _tag_chain_roles(resolution, cell_path, record_path, group_path)

            columns[field_name] = Reading(
                field=field_name,
                field_key=field_key,
                value=_metadata_layers(cell_node)[0],
                path=cell_path,
                resolution=resolution,
            )

        record_status = _rollup_status(columns)
        records.append(
            InspectionRecord(
                row=len(records) + 1,
                record_id=record_id,
                path=record_path,
                columns=columns,
                raw=record_map,
                status=record_status,
            )
        )

    return InspectionTable(
        records=records,
        fields=fields,
        root=root,
        key=key,
        source_name=source_name,
        document_index=document_index,
    )


def _rollup_status(columns):
    verdicts = [reading.verdict for reading in columns.values()]
    if RECHECK in verdicts:
        return RECHECK
    if REJECTED in verdicts:
        return REJECTED
    if verdicts and all(verdict == CONFIRMED for verdict in verdicts):
        return CONFIRMED
    return UNMARKED


def build_tables(text, key=CHECKED_KEY, record_id_keys=DEFAULT_RECORD_ID_KEYS,
                 source_name=None):
    """Build one :class:`InspectionTable` per top-level EDN form in ``text``."""
    forms = loads_all(text)
    return [
        build_table(
            form,
            key=key,
            record_id_keys=record_id_keys,
            source_name=source_name,
            document_index=index,
        )
        for index, form in enumerate(forms)
    ]


def default_fixture_path():
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "fixtures",
        FIXTURE_FILENAME,
    )


def load_default_fixture_text():
    with open(default_fixture_path(), "r", encoding="utf-8") as handle:
        return handle.read()


def build_default_table(**kwargs):
    """Build the inspection table for the bundled narrative submission."""
    path = default_fixture_path()
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    return build_table(text, source_name=path, **kwargs)


def locate_check(text_or_root, path, key=CHECKED_KEY):
    """
    Query the provenance of one reading directly.

    Accepts EDN text or a parsed value and a structural path.  Returns the
    :class:`CheckResolution` with the winning metadata location.
    """
    if isinstance(text_or_root, (basestring, bytes)):
        root = loads(text_or_root)
    else:
        root = text_or_root
    return resolve_path(root, path, key=key)


def _parse_query_spec(spec):
    if ":" in spec:
        identifier, field = spec.rsplit(":", 1)
        if identifier.isdigit():
            return {"row": int(identifier), "field": field}
        return {"record_id": identifier, "field": field}
    raise argparse.ArgumentTypeError(
        "query spec must be 'RECORD_ID:FIELD' or 'ROW:FIELD', got {!r}".format(spec)
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Build a confirmation-provenance inspection table from submitted EDN."
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="EDN submission file(s); defaults to the bundled fixture.",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "wide", "csv", "json"),
        default="markdown",
        help="output table format (default: markdown long table).",
    )
    parser.add_argument(
        "--query",
        action="append",
        default=[],
        type=_parse_query_spec,
        metavar="ID:FIELD",
        help="print provenance JSON for one reading; repeatable.",
    )
    args = parser.parse_args(argv)

    paths = args.files or [default_fixture_path()]
    exit_code = 0

    for path in paths:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        tables = build_tables(text, source_name=path)

        if args.query:
            for table in tables:
                for spec in args.query:
                    try:
                        resolution = table.query(**spec)
                    except (KeyError, IndexError, ValueError) as error:
                        print("query failed for {}: {}".format(spec, error), file=sys.stderr)
                        exit_code = 1
                        continue
                    print(json.dumps(
                        resolution.to_dict(), ensure_ascii=False, indent=2, default=jsonable))
            continue

        for index, table in enumerate(tables):
            if len(paths) > 1 or len(tables) > 1:
                print("# {} (document {})".format(path, index + 1))
            if args.format == "markdown":
                print(table.to_markdown())
            elif args.format == "wide":
                print(table.to_wide_markdown())
            elif args.format == "csv":
                print(table.to_csv(), end="")
            elif args.format == "json":
                print(json.dumps(
                    table.to_dict(), ensure_ascii=False, indent=2, default=jsonable))
            print()

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
