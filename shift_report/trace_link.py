"""Elastic APM trace-context linkage for the offline shift report.

The shift report must decide, for every retained row, which sampling *root*
it belongs to:

* A subtask that genuinely continues the root sampling decision carries the
  same W3C ``trace_id`` in its ``traceparent``; the root's sampled decision is
  propagated in the trace-flags ``recorded`` bit (the Python agent does
  ``is_sampled = bool(trace_parent.trace_options.recorded)`` when continuing
  an incoming traceparent, see ``elasticapm/traces.py`` ``Tracer.begin_transaction``
  and ``elasticapm/utils/disttracing.py``).  Such rows count as the same root
  occurrence.
* A causal ``links`` entry (serialized by the agent as
  ``{"trace_id": ..., "span_id": ...}``) only preserves the row relationship.
  When the continuation strategy restarts a trace, the old traceparent is
  appended to ``links`` and a fresh ``trace_id`` is minted -- the linked row is
  a different root and must not inherit the old root's sampling occurrence.

This module parses the original ``traceparent`` / ``tracestate`` strings with
the same field layout as :class:`elasticapm.utils.disttracing.TraceParent`
(``version-trace_id(32)-span_id(16)-flags(2)``, flag bit 0 = recorded) and
resolves row -> root identity plus link-only relations.  It is stdlib only so
the offline report can run without importing the agent package.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

TRACEPARENT_RE = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
TRACESTATE_ES_RE = re.compile(r"(?:,|^)\s*es=([^,]*?)\s*(?:,|$)")


@dataclass(frozen=True)
class TraceParentInfo:
    version: int
    trace_id: str
    span_id: str
    flags: int
    recorded: bool

    def to_string(self) -> str:
        return "{:02x}-{}-{}-{:02x}".format(self.version, self.trace_id, self.span_id, self.flags)


@dataclass(frozen=True)
class LinkRef:
    """A pure causal link (agent-serialized shape ``{"trace_id", "span_id"}``)."""

    trace_id: str
    span_id: Optional[str] = None
    raw: Any = None

    @classmethod
    def from_any(cls, value: Any) -> "LinkRef":
        if isinstance(value, LinkRef):
            return value
        if isinstance(value, str):
            info = parse_traceparent(value)
            if info is None:
                raise ValueError("cannot parse link traceparent %r" % value)
            return cls(trace_id=info.trace_id, span_id=info.span_id, raw=value)
        if isinstance(value, dict):
            trace_id = str(value.get("trace_id") or "")
            span_id = value.get("span_id")
            if not trace_id:
                tp = value.get("traceparent")
                if tp:
                    info = parse_traceparent(str(tp))
                    if info is not None:
                        return cls(trace_id=info.trace_id, span_id=info.span_id, raw=value)
            return cls(trace_id=trace_id, span_id=str(span_id) if span_id else None, raw=value)
        raise TypeError("unsupported link reference %r" % (value,))


def parse_traceparent(traceparent: str) -> Optional[TraceParentInfo]:
    """Parse a W3C traceparent string; return ``None`` if malformed.

    Mirrors the validation in
    :meth:`elasticapm.utils.disttracing.TraceParent.from_string`.
    """
    if not isinstance(traceparent, str):
        return None
    match = TRACEPARENT_RE.match(traceparent.strip())
    if not match:
        return None
    version_hex, trace_id, span_id, flags_hex = match.groups()
    version = int(version_hex, 16)
    if version == 0xFF:
        return None
    flags = int(flags_hex, 16)
    return TraceParentInfo(
        version=version,
        trace_id=trace_id.lower(),
        span_id=span_id.lower(),
        flags=flags,
        recorded=bool(flags & 0x01),
    )


def parse_tracestate_es(tracestate: Optional[str]) -> Dict[str, str]:
    """Parse the ``es=k:v;k:v`` vendor section of a tracestate header.

    Mirrors :meth:`TraceParent._parse_tracestate` (the agent stores the
    root sample rate under the ``s`` key, see
    ``elasticapm.conf.constants.TRACESTATE.SAMPLE_RATE``).
    """
    if not tracestate or "es=" not in tracestate:
        return {}
    match = TRACESTATE_ES_RE.search(tracestate)
    if not match:
        return {}
    result: Dict[str, str] = {}
    for keyval in match.group(1).split(";"):
        if not keyval:
            continue
        key, _, val = keyval.partition(":")
        result[key] = val
    return result


@dataclass
class OfflineTraceRecord:
    """One offline report row carrying the original APM trace context."""

    row_id: str
    traceparent: Optional[str] = None
    tracestate: Optional[str] = None
    links: List[LinkRef] = field(default_factory=list)
    role: str = "row"  # "root" | "subtask" | "row"
    duration: Optional[float] = None
    note: str = ""
    trace: Optional[TraceParentInfo] = field(default=None, repr=False)
    es_state: Dict[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OfflineTraceRecord":
        tp = data.get("traceparent")
        trace = parse_traceparent(tp) if tp else None
        raw_links = data.get("links", []) or []
        links = [LinkRef.from_any(link) for link in raw_links]
        return cls(
            row_id=str(data["row_id"]),
            traceparent=tp,
            tracestate=data.get("tracestate"),
            links=links,
            role=str(data.get("role", "row")),
            duration=data.get("duration"),
            note=data.get("note", ""),
            trace=trace,
            es_state=parse_tracestate_es(data.get("tracestate")),
        )


def load_records_jsonl(path: str) -> List[OfflineTraceRecord]:
    records: List[OfflineTraceRecord] = []
    with open(path, "r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError("%s:%d invalid JSON: %s" % (path, line_no, exc)) from exc
            records.append(OfflineTraceRecord.from_dict(payload))
    return records


@dataclass
class LinkRelation:
    source_row: str
    linked_trace_id: str
    linked_span_id: Optional[str]
    same_root_as_source: bool


@dataclass
class RootResolution:
    """Result of resolving offline rows to sampling roots."""

    row_root: Dict[str, str]
    root_trace_ids: Dict[str, str]
    inheritance_groups: Dict[str, List[str]]
    link_relations: List[LinkRelation]
    link_only_rows: List[str]
    malformed: List[str]

    def root_of(self, row_id: str) -> Optional[str]:
        return self.row_root.get(row_id)

    def summary(self) -> str:
        lines = ["roots: %d" % len(self.root_trace_ids)]
        for root, trace_id in sorted(self.root_trace_ids.items()):
            rows = self.inheritance_groups.get(root, [])
            lines.append("  - %s trace=%s rows=%s" % (root, trace_id[:16] + "...", rows))
        if self.link_relations:
            lines.append("link-only relations (do not merge roots):")
            for rel in self.link_relations:
                lines.append(
                    "  - row %s -> trace %s%s"
                    % (
                        rel.source_row,
                        rel.linked_trace_id[:16] + "...",
                        (" span " + rel.linked_span_id) if rel.linked_span_id else "",
                    )
                )
        if self.malformed:
            lines.append("malformed trace context rows: %s" % self.malformed)
        return "\n".join(lines)


def resolve_root_records(
    records: Sequence[OfflineTraceRecord],
    root_trace_map: Optional[Dict[str, str]] = None,
) -> RootResolution:
    """Resolve each row to its sampling root.

    Root identity for *inheritance* is the W3C ``trace_id`` of the row's own
    ``traceparent``: rows sharing it are continuations/subtasks of the same
    root sampling decision.  ``links`` never change a row's root; they are
    recorded as :class:`LinkRelation` rows for the row-relationship table.

    ``root_trace_map`` optionally maps pool root labels (``"r1"`` ...) to the
    32-hex trace ids of the canonical root traces, so the quantitative pool
    can be joined to the resolved trace rows.
    """
    root_trace_map = {k: v.lower() for k, v in (root_trace_map or {}).items()}
    trace_to_label: Dict[str, str] = {trace_id: label for label, trace_id in root_trace_map.items()}

    row_root: Dict[str, str] = {}
    root_trace_ids: Dict[str, str] = {}
    inheritance_groups: Dict[str, List[str]] = {}
    link_relations: List[LinkRelation] = []
    link_only_rows: List[str] = []
    malformed: List[str] = []

    for record in records:
        if record.trace is None:
            if record.traceparent:
                malformed.append(record.row_id)
            # Rows without trace context can still participate via links only.
            row_root[record.row_id] = "row:" + record.row_id
            inheritance_groups.setdefault("row:" + record.row_id, []).append(record.row_id)
        else:
            trace_id = record.trace.trace_id
            label = trace_to_label.get(trace_id, "trace:" + trace_id)
            row_root[record.row_id] = label
            root_trace_ids.setdefault(label, trace_id)
            inheritance_groups.setdefault(label, []).append(record.row_id)
            if record.role in ("linked", "link_only") or not record.trace:
                link_only_rows.append(record.row_id)

        source_trace = record.trace.trace_id if record.trace else None
        for link in record.links:
            same_root = source_trace is not None and link.trace_id == source_trace
            link_relations.append(
                LinkRelation(
                    source_row=record.row_id,
                    linked_trace_id=link.trace_id,
                    linked_span_id=link.span_id,
                    same_root_as_source=same_root,
                )
            )
            if not same_root and record.row_id not in link_only_rows:
                # A row whose causal context is only a cross-trace link is a
                # link-only relationship for the report's row table.
                if record.role == "linked":
                    link_only_rows.append(record.row_id)

    return RootResolution(
        row_root=row_root,
        root_trace_ids=root_trace_ids,
        inheritance_groups=inheritance_groups,
        link_relations=link_relations,
        link_only_rows=sorted(set(link_only_rows)),
        malformed=malformed,
    )
