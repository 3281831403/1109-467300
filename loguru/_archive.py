"""Resumable, byte-accurate reader for the legacy ticket-wrapped Loguru archive.

The archive collection stores plain Loguru files in a legacy envelope format in
which every offline record is wrapped by a pair of top-level marker lines that
carry the same ticket number::

    === TICKET START: WO-2026-001 ===
    2026-12-04 03:00:00.123 | INFO     | worker | hello
    === TICKET END: WO-2026-001 ===

Marker-shaped lines that are printed verbatim inside a message body (for example
a ticket header embedded in an error stack trace) are protected with a single
convention escape prefix (a backslash by default)::

    \\=== TICKET START: WO-OTHER ===

Only unescaped marker lines that start at column zero delimit records.  An
indented line that merely looks like a closing marker is body text.

The reader is designed to be resumed across interrupted reads, process
restarts and log rotation:

* every position is a byte offset into the original source file and is never
  derived from decoded fields or re-joined message newlines;
* completed records keep a stable physical occurrence identity (source
  coordinates plus content digest), so the same ticket number reopened as a
  new physical occurrence is never deduplicated by ticket number alone;
* :class:`Checkpoint` serializes delivered identities, unfinished tail segments
  and per-generation cursors;
* :class:`DeliveryLedger` provides occurrence-idempotent delivery and durable
  acknowledgements;
* :class:`ArchiveBundle` models two rotation generations with an exact
  overlapping byte interval, canonicalizes coordinates across the overlap and
  reports byte-level duplication conflicts instead of silently merging them.

The field regex and ``cast`` conversion of :meth:`loguru.logger.parse` can be
applied to every complete envelope through :meth:`ArchiveRecord.parse_fields`
or the module-level :func:`parse_archive`.
"""

import dataclasses
import hashlib
import io
import json
import os
import re
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from ._logger import Logger

PathLike = Union[str, "os.PathLike[str]"]
SourceLike = Union["Generation", str, PathLike, bytes, Any]

DEFAULT_ESCAPE_PREFIX = "\\"
DEFAULT_CHUNK_SIZE = 2**16
CHECKPOINT_VERSION = 1

OPEN_TAIL_REASONS = ("eof", "cut", "budget")

_START_KEYWORDS = (
    "start",
    "starts",
    "started",
    "open",
    "opens",
    "opened",
    "begin",
    "begins",
    "beginning",
    "header",
    "head",
    "init",
    "initial",
    "create",
    "created",
    "new",
    "起始",
    "开始",
    "开头",
    "開頭",
    "起",
    "创建",
    "新建",
    "建立",
)
_CLOSE_KEYWORDS = (
    "end",
    "ends",
    "ended",
    "close",
    "closes",
    "closed",
    "closing",
    "stop",
    "stops",
    "stopped",
    "finish",
    "finished",
    "complete",
    "completed",
    "done",
    "closure",
    "关闭",
    "關閉",
    "结束",
    "結束",
    "完结",
    "完結",
    "完成",
    "收尾",
    "闭包",
    "閉包",
)
_MARKER_NOUNS = (
    "ticket",
    "tickets",
    "workorder",
    "work-order",
    "work_order",
    "order",
    "wo",
    "工单",
    "工單",
    "派工单",
    "派工單",
    "单号",
    "單號",
)
_DECORATION_CHARS = "=\\-#*~·.:：|/[]【】「」『』<>()（）\"'` \t"
_TIMESTAMP_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/\-]*|[一-鿿][一-鿿0-9A-Za-z._/\-]*")
_FILLER_WORDS = {
    "of",
    "the",
    "a",
    "an",
    "to",
    "for",
    "in",
    "on",
    "at",
    "by",
    "with",
    "archive",
    "archives",
    "record",
    "records",
    "entry",
    "entries",
    "log",
    "logs",
    "segment",
    "envelope",
    "header",
    "marker",
    "line",
    "block",
    "section",
    "file",
    "generation",
    "gen",
    "id",
    "no",
    "number",
    "num",
}
_KEYWORD_RE_CACHE: Dict[str, re.Pattern] = {}


def _keyword_pattern(words: Sequence[str]) -> re.Pattern:
    key = "|".join(words)
    if key not in _KEYWORD_RE_CACHE:
        english = [w for w in words if w.isascii()]
        cjk = [w for w in words if not w.isascii()]
        alternatives = []
        if english:
            alternatives.append(r"(?<![A-Za-z])(?:" + "|".join(english) + r")(?![A-Za-z])")
        if cjk:
            alternatives.append("(?:" + "|".join(re.escape(w) for w in cjk) + ")")
        _KEYWORD_RE_CACHE[key] = re.compile("|".join(alternatives), re.IGNORECASE)
    return _KEYWORD_RE_CACHE[key]


_START_KEYWORD_RE = _keyword_pattern(_START_KEYWORDS)
_CLOSE_KEYWORD_RE = _keyword_pattern(_CLOSE_KEYWORDS)
_NOUN_RE = _keyword_pattern(_MARKER_NOUNS)


def _normalize_token(value: str) -> str:
    return re.sub(r"[^0-9a-z一-鿿]", "", value.lower())


_STOPWORDS = {_normalize_token(word) for word in _START_KEYWORDS + _CLOSE_KEYWORDS + _MARKER_NOUNS}
_MARKER_WORDS_LOWER = [word.lower() for word in _START_KEYWORDS + _CLOSE_KEYWORDS + _MARKER_NOUNS]


def _ticket_from_match(match: re.Match) -> Optional[str]:
    for name in ("ticket", "ticket_id", "ticket_no", "ticket_number", "order", "order_id", "id"):
        try:
            value = match.group(name)
        except IndexError:
            value = None
        if value:
            return value.strip()
    if match.groups():
        return match.group(1).strip()
    return None


@dataclasses.dataclass(frozen=True)
class ByteLine:
    """A single source line with exact byte coordinates.

    ``start``/``end`` cover the line content (excluding the line terminator),
    ``term_end`` covers the terminator as well, so ``term_end`` is the offset at
    which the next line starts.
    """

    content: bytes
    start: int
    end: int
    terminator: bytes
    term_end: int

    @property
    def raw(self) -> bytes:
        return self.content + self.terminator

    def decode(self, encoding: str = "utf-8", errors: str = "strict") -> str:
        return self.content.decode(encoding, errors=errors)


def iter_byte_lines(data: bytes, base: int = 0, include_final: bool = False) -> Iterator[ByteLine]:
    """Yield complete lines with absolute offsets.

    Lines are split on ``\\n``; a trailing fragment without a newline is only
    yielded when ``include_final`` is set (true EOF of the material).  Chunked
    readers should keep the fragment buffered instead, because a read cut can
    end in the middle of a multi-byte UTF-8 character.
    """
    position = 0
    length = len(data)
    while True:
        newline = data.find(b"\n", position)
        if newline == -1:
            if include_final and position < length:
                yield ByteLine(
                    content=data[position:length],
                    start=base + position,
                    end=base + length,
                    terminator=b"",
                    term_end=base + length,
                )
            break
        content_end = newline
        terminator = b"\n"
        if newline > position and data[newline - 1] == 0x0D:
            content_end = newline - 1
            terminator = b"\r\n"
        yield ByteLine(
            content=data[position:content_end],
            start=base + position,
            end=base + content_end,
            terminator=terminator,
            term_end=base + newline + 1,
        )
        position = newline + 1


class LineFeed:
    """Feed arbitrary byte chunks and emit complete :class:`ByteLine` objects.

    This is the streaming-friendly counterpart of :func:`iter_byte_lines`; chunk
    boundaries may split a UTF-8 sequence and no partial line is decoded.
    """

    def __init__(self, base: int = 0) -> None:
        self._buffer = b""
        self._base = base
        self._consumed = 0

    def feed(self, chunk: bytes) -> List[ByteLine]:
        self._buffer += chunk
        lines: List[ByteLine] = []
        while True:
            newline = self._buffer.find(b"\n")
            if newline == -1:
                break
            content_end = newline
            terminator = b"\n"
            if newline > 0 and self._buffer[newline - 1] == 0x0D:
                content_end = newline - 1
                terminator = b"\r\n"
            lines.append(
                ByteLine(
                    content=self._buffer[:content_end],
                    start=self._base + self._consumed,
                    end=self._base + self._consumed + content_end,
                    terminator=terminator,
                    term_end=self._base + self._consumed + newline + 1,
                )
            )
            self._buffer = self._buffer[newline + 1 :]
            self._consumed += newline + 1
        return lines

    @property
    def pending_bytes(self) -> bytes:
        return self._buffer


@dataclasses.dataclass
class MarkerHit:
    """Result of classifying one physical line."""

    kind: str
    ticket: str
    text: str
    prefix: Optional[str] = None
    inner_text: Optional[str] = None
    match: Optional[re.Match] = None

    @property
    def escaped(self) -> bool:
        return self.prefix is not None


def heuristic_marker(text: str) -> Optional[MarkerHit]:
    """Recognize common marker dialects without an explicit regex.

    The heuristic requires a marker noun (``TICKET``/``工单``/...), a start or
    close keyword and a single ticket-like token, and rejects ordinary Loguru
    lines (timestamps or many tokens).
    """
    if not text or text[0] in " \t":
        return None
    if _TIMESTAMP_PREFIX.match(text):
        return None
    start_match = _START_KEYWORD_RE.search(text)
    close_match = _CLOSE_KEYWORD_RE.search(text)
    if not start_match and not close_match:
        return None
    if not _NOUN_RE.search(text):
        return None
    tokens = _TOKEN_RE.findall(text)
    if len(tokens) > 8:
        return None
    cjk_marker_words = [word for word in _MARKER_WORDS_LOWER if not word.isascii()]
    filler_normalized = {_normalize_token(word) for word in _FILLER_WORDS}
    candidates: List[str] = []
    for token in tokens:
        cleaned = token.strip(".:：/\\|")
        if not cleaned:
            continue
        normalized = _normalize_token(cleaned)
        if not normalized or normalized in _STOPWORDS or normalized in filler_normalized:
            continue
        if any(word in cleaned for word in cjk_marker_words):
            continue
        parts = [part for part in re.split(r"[-_:/.:]+", cleaned) if part]
        if parts and all(
            _normalize_token(part) in _STOPWORDS or _normalize_token(part) in filler_normalized
            for part in parts
        ):
            continue
        candidates.append(cleaned)
    if not candidates:
        return None
    digit_candidates = [
        candidate for candidate in candidates if any(char.isdigit() for char in candidate)
    ]
    ticket = digit_candidates[0] if digit_candidates else candidates[0]
    if start_match and close_match:
        kind = "start" if start_match.start() <= close_match.start() else "close"
    elif start_match:
        kind = "start"
    else:
        kind = "close"
    return MarkerHit(kind=kind, ticket=ticket, text=text)


class MarkerSyntax:
    """Marker grammar and escape convention for an archive dialect.

    Parameters
    ----------
    start_pattern, close_pattern:
        Optional regexes (strings or compiled patterns) matching a top-level
        start/header and close line.  They should expose a ``ticket`` named
        group (any of ``ticket``/``ticket_id``/``ticket_no``/``order_id`` is
        accepted, otherwise group 1 is used).  When omitted, a lenient
        built-in heuristic recognizes common English and Chinese marker shapes.
    escape_prefixes:
        Literal prefixes that mark a marker-shaped line embedded in a body.
        The first matching prefix is stripped exactly once when the line is
        recovered as payload.
    encoding:
        Source text encoding (Loguru file sinks default to UTF-8).
    """

    def __init__(
        self,
        start_pattern: Union[str, "re.Pattern[str]", None] = None,
        close_pattern: Union[str, "re.Pattern[str]", None] = None,
        escape_prefixes: Sequence[str] = (DEFAULT_ESCAPE_PREFIX, "!", "ESC:"),
        encoding: str = "utf-8",
    ) -> None:
        self.start_pattern = _compile_pattern(start_pattern)
        self.close_pattern = _compile_pattern(close_pattern)
        self.escape_prefixes = tuple(prefix for prefix in escape_prefixes if prefix)
        self.encoding = encoding

    @classmethod
    def default(cls) -> "MarkerSyntax":
        """Lenient dialect covering decorated English/Chinese ticket markers."""
        return cls()

    @classmethod
    def canonical(cls, escape_prefix: str = DEFAULT_ESCAPE_PREFIX) -> "MarkerSyntax":
        """The explicit ``=== TICKET START: <id> ===`` convention."""
        return cls(
            start_pattern=r"^=== TICKET START: (?P<ticket>[^=]+?) ===$",
            close_pattern=r"^=== TICKET END: (?P<ticket>[^=]+?) ===$",
            escape_prefixes=(escape_prefix,),
        )

    def classify_line(self, line: ByteLine) -> Optional[MarkerHit]:
        try:
            text = line.decode(self.encoding)
        except UnicodeDecodeError:
            return None
        return self.classify_text(text)

    def classify_text(self, text: str) -> Optional[MarkerHit]:
        if not text or text[0] in " \t":
            return None
        for prefix in self.escape_prefixes:
            if text.startswith(prefix):
                inner = text[len(prefix) :]
                inner_hit = self._match_direct(inner)
                if inner_hit is not None:
                    return MarkerHit(
                        kind=inner_hit.kind,
                        ticket=inner_hit.ticket,
                        text=text,
                        prefix=prefix,
                        inner_text=inner,
                        match=inner_hit.match,
                    )
                return None
        return self._match_direct(text)

    def _match_direct(self, text: str) -> Optional[MarkerHit]:
        if self.start_pattern is not None:
            match = self.start_pattern.match(text)
            if match is not None:
                ticket = _ticket_from_match(match)
                if ticket:
                    return MarkerHit(kind="start", ticket=ticket, text=text, match=match)
        if self.close_pattern is not None:
            match = self.close_pattern.match(text)
            if match is not None:
                ticket = _ticket_from_match(match)
                if ticket:
                    return MarkerHit(kind="close", ticket=ticket, text=text, match=match)
        return heuristic_marker(text)

    def payload_text(self, line: ByteLine) -> str:
        """Return the payload text of a body line, removing one escape layer."""
        hit = self.classify_line(line)
        if hit is not None and hit.prefix is not None and hit.inner_text is not None:
            return hit.inner_text
        return line.decode(self.encoding, errors="replace")


def _compile_pattern(pattern: Union[str, "re.Pattern[str]", None]) -> Optional["re.Pattern[str]"]:
    if pattern is None:
        return None
    if isinstance(pattern, str):
        return re.compile(pattern)
    return pattern


@dataclasses.dataclass
class SourceSpan:
    """Byte range of a record or marker inside one generation file."""

    generation: str
    start: int
    end: int
    source: Optional[str] = None
    close_start: Optional[int] = None
    header_start: Optional[int] = None
    canonical_start: Optional[int] = None
    canonical_end: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SourceSpan":
        return cls(
            **{
                field.name: data[field.name]
                for field in dataclasses.fields(cls)
                if field.name in data
            }
        )


@dataclasses.dataclass
class Conflict:
    """A structural or source-material conflict that an operator must review."""

    kind: str
    message: str
    ticket_expected: Optional[str] = None
    ticket_actual: Optional[str] = None
    generation: Optional[str] = None
    source: Optional[str] = None
    offset: Optional[int] = None
    end: Optional[int] = None
    line_number: Optional[int] = None
    span: Optional[SourceSpan] = None
    details: Dict[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = dataclasses.asdict(self)
        if self.span is not None:
            data["span"] = self.span.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Conflict":
        data = dict(data)
        span = data.pop("span", None)
        if isinstance(span, dict):
            span = SourceSpan.from_dict(span)
        return cls(
            span=span,
            **{
                key: value
                for key, value in data.items()
                if key in {f.name for f in dataclasses.fields(cls)}
            },
        )


class ArchiveConflict(Exception):
    """Raised when strict conflict handling is enabled."""

    def __init__(self, conflict: Conflict) -> None:
        self.conflict = conflict
        super().__init__(conflict.message)


@dataclasses.dataclass
class ArchiveRecord:
    """One complete, physically occurring ticket envelope."""

    occurrence_id: str
    ticket: str
    text: str
    digest: str
    spans: List[SourceSpan]
    generation: str
    source: Optional[str] = None
    header_line: Optional[ByteLine] = None
    close_line: Optional[ByteLine] = None
    line_number: Optional[int] = None
    conflicts: List[Conflict] = dataclasses.field(default_factory=list)
    delivery: Optional[str] = None
    delivery_replays: int = 0

    # -- convenient aliases used by callers/tests --
    @property
    def id(self) -> str:
        return self.occurrence_id

    @property
    def ticket_id(self) -> str:
        return self.ticket

    @property
    def ticket_no(self) -> str:
        return self.ticket

    @property
    def message(self) -> str:
        return self.text

    @property
    def body(self) -> str:
        return self.text

    @property
    def start_offset(self) -> int:
        return self.spans[0].start

    @property
    def end_offset(self) -> int:
        return self.spans[0].end

    @property
    def close_offset(self) -> Optional[int]:
        return self.spans[0].close_start

    @property
    def generation_id(self) -> str:
        return self.generation

    def primary_span(self) -> SourceSpan:
        return self.spans[0]

    def parse_fields(
        self,
        pattern: Union[str, "re.Pattern[str]"],
        cast: Union[Dict[str, Callable[..., Any]], Callable[[Dict[str, Any]], None], None] = None,
    ) -> List[Dict[str, Any]]:
        """Apply the original :meth:`Logger.parse` regex and cast to this record.

        The whole envelope payload (markers excluded, one escape layer removed)
        is parsed as a single complete Loguru entry.  Returns every matched
        group dict (usually exactly one).
        """
        caster = {} if cast is None else cast
        return list(Logger.parse(io.StringIO(self.text), pattern, cast=caster))

    def parse(
        self,
        pattern: Union[str, "re.Pattern[str]"],
        cast: Union[Dict[str, Callable[..., Any]], Callable[[Dict[str, Any]], None], None] = None,
    ) -> List[Dict[str, Any]]:
        """Alias of :meth:`parse_fields` (materialized ``logger.parse`` result)."""
        return self.parse_fields(pattern, cast)

    def first_field(
        self,
        pattern: Union[str, "re.Pattern[str]"],
        cast: Union[Dict[str, Callable[..., Any]], Callable[[Dict[str, Any]], None], None] = None,
    ) -> Optional[Dict[str, Any]]:
        matches = self.parse_fields(pattern, cast)
        return matches[0] if matches else None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "ticket": self.ticket,
            "text": self.text,
            "digest": self.digest,
            "generation": self.generation,
            "source": self.source,
            "spans": [span.to_dict() for span in self.spans],
            "line_number": self.line_number,
            "delivery": self.delivery,
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
        }


@dataclasses.dataclass
class UnfinishedSegment:
    """A tail segment whose closing line has not been observed yet."""

    ticket: Optional[str]
    generation: str
    header_start: int
    reason: str
    source: Optional[str] = None
    header_end: Optional[int] = None
    line_number: Optional[int] = None
    conflict_kinds: List[str] = dataclasses.field(default_factory=list)
    conflicts: List[Conflict] = dataclasses.field(default_factory=list)
    target_generation: Optional[str] = None
    carry: Optional[Dict[str, Any]] = None

    @property
    def start_offset(self) -> int:
        return self.header_start

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ticket": self.ticket,
            "generation": self.generation,
            "source": self.source,
            "header_start": self.header_start,
            "header_end": self.header_end,
            "line_number": self.line_number,
            "reason": self.reason,
            "conflict_kinds": list(self.conflict_kinds),
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "target_generation": self.target_generation,
            "carry": self.carry,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UnfinishedSegment":
        data = dict(data)
        conflicts = [Conflict.from_dict(item) for item in data.pop("conflicts", [])]
        return cls(
            conflicts=conflicts,
            **{
                key: value
                for key, value in data.items()
                if key in {f.name for f in dataclasses.fields(cls)}
            },
        )


@dataclasses.dataclass
class DeliveredIdentity:
    """The original physical identity of a produced/confirmed record."""

    occurrence_id: str
    ticket: str
    digest: str
    generation: str
    start: int
    end: int
    status: str = "offered"
    source: Optional[str] = None
    close_start: Optional[int] = None
    spans: List[SourceSpan] = dataclasses.field(default_factory=list)
    replays: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "ticket": self.ticket,
            "digest": self.digest,
            "generation": self.generation,
            "source": self.source,
            "start": self.start,
            "end": self.end,
            "close_start": self.close_start,
            "status": self.status,
            "replays": self.replays,
            "spans": [span.to_dict() for span in self.spans],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DeliveredIdentity":
        data = dict(data)
        spans = [SourceSpan.from_dict(item) for item in data.pop("spans", [])]
        return cls(
            spans=spans,
            **{
                key: value
                for key, value in data.items()
                if key in {f.name for f in dataclasses.fields(cls)}
            },
        )


@dataclasses.dataclass
class Checkpoint:
    """Persistent resumable state / handoff for an archive ingestion run.

    The three handoff sections required by the archive station are:

    * ``delivered`` -- already produced original identities (with ack status);
    * ``unfinished`` -- open tail segments and their exact header positions;
    * ``source_descriptors`` -- per-generation files and overlap ranges.
    """

    version: int = CHECKPOINT_VERSION
    bundle_id: Optional[str] = None
    cursors: Dict[str, int] = dataclasses.field(default_factory=dict)
    delivered: List[DeliveredIdentity] = dataclasses.field(default_factory=list)
    unfinished: List[UnfinishedSegment] = dataclasses.field(default_factory=list)
    conflicts: List[Conflict] = dataclasses.field(default_factory=list)
    source_descriptors: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    last_generation: Optional[str] = None

    def cursor_for(self, generation: str, default: int = 0) -> int:
        return self.cursors.get(generation, default)

    def resume_offset(self, generation: str) -> int:
        """Byte offset to rescan from.

        The cursor is normally a line boundary just after the last consumed
        line.  An open tail segment (material ended or the read was cut while
        its envelope was still open) pulls the offset back to its header so the
        whole segment is replayed and completed.  Segments already closed out
        by a later header (for example a ticket left unresolved after a close
        conflict) remain hand-off reports but do not rewind the cursor, so
        confirmed history is never re-claimed.
        """
        offset = self.cursor_for(generation, 0)
        for segment in self.unfinished:
            if (
                segment.generation == generation
                and segment.reason in OPEN_TAIL_REASONS
                and segment.header_start is not None
            ):
                offset = min(offset, segment.header_start)
        return max(offset, 0)

    def delivered_index(self) -> Dict[str, DeliveredIdentity]:
        return {item.occurrence_id: item for item in self.delivered}

    def mark_confirmed(self, occurrence_id: str) -> Optional[DeliveredIdentity]:
        """Record that the receiver acknowledged ``occurrence_id`` durably."""
        identity = self.delivered_index().get(occurrence_id)
        if identity is not None:
            identity.status = "confirmed"
        return identity

    def remember_record(self, record: ArchiveRecord) -> DeliveredIdentity:
        index = self.delivered_index()
        existing = index.get(record.occurrence_id)
        if existing is not None:
            existing.replays += record.delivery_replays or 0
            return existing
        identity = DeliveredIdentity(
            occurrence_id=record.occurrence_id,
            ticket=record.ticket,
            digest=record.digest,
            generation=record.generation,
            source=record.source,
            start=record.start_offset,
            end=record.end_offset,
            close_start=record.close_offset,
            status=record.delivery or "offered",
            spans=list(record.spans),
        )
        self.delivered.append(identity)
        return identity

    def reconcile_unfinished(
        self,
        segments: Sequence[UnfinishedSegment],
        resolved_keys: Optional[Sequence[Tuple[str, int]]] = None,
    ) -> None:
        """Merge this scan's unresolved segments into the hand-off state.

        Segments whose header was completed by a record in this scan
        (``resolved_keys`` as ``(generation, header_start)``) are dropped; keys
        re-reported by this scan replace previous entries; all other historical
        unfinished reports (for example a conflicted segment superseded by a
        later header) are retained for the operator hand-off.
        """

        resolved = set(resolved_keys or ())
        new_keys = {(segment.generation, segment.header_start) for segment in segments}
        kept = [
            item
            for item in self.unfinished
            if (item.generation, item.header_start) not in resolved
            and (item.generation, item.header_start) not in new_keys
        ]
        self.unfinished = kept + list(segments)

    def remember_conflicts(self, conflicts: Sequence[Conflict]) -> None:
        known = {(item.kind, item.generation, item.offset) for item in self.conflicts}
        for conflict in conflicts:
            key = (conflict.kind, conflict.generation, conflict.offset)
            if key not in known:
                self.conflicts.append(conflict)
                known.add(key)

    def remember_sources(
        self, sources: Sequence["Generation"], overlaps: Sequence["Overlap"] = ()
    ) -> None:
        self.source_descriptors = [source.descriptor() for source in sources]
        if overlaps:
            self.source_descriptors.append(
                {"overlaps": [overlap.to_dict() for overlap in overlaps]}
            )

    def handoff(self) -> Dict[str, Any]:
        """Plain JSON-serializable handoff payload."""
        return self.to_dict()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "bundle_id": self.bundle_id,
            "cursors": dict(self.cursors),
            "last_generation": self.last_generation,
            "delivered": [item.to_dict() for item in self.delivered],
            "unfinished": [item.to_dict() for item in self.unfinished],
            "conflicts": [item.to_dict() for item in self.conflicts],
            "source_descriptors": list(self.source_descriptors),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Checkpoint":
        return cls(
            version=int(data.get("version", CHECKPOINT_VERSION)),
            bundle_id=data.get("bundle_id"),
            cursors=dict(data.get("cursors", {})),
            last_generation=data.get("last_generation"),
            delivered=[DeliveredIdentity.from_dict(item) for item in data.get("delivered", [])],
            unfinished=[UnfinishedSegment.from_dict(item) for item in data.get("unfinished", [])],
            conflicts=[Conflict.from_dict(item) for item in data.get("conflicts", [])],
            source_descriptors=list(data.get("source_descriptors", [])),
        )

    def save(self, path: PathLike) -> None:
        with open(str(path), "w", encoding="utf-8") as handle:
            json.dump(self.to_dict(), handle, ensure_ascii=False, indent=2, sort_keys=True)

    @classmethod
    def load(cls, path: PathLike) -> "Checkpoint":
        with open(str(path), "r", encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))


@dataclasses.dataclass
class DeliveryOutcome:
    status: str
    occurrence_id: str
    receipt: Optional["DeliveryReceipt"] = None
    conflict: Optional[Conflict] = None

    @property
    def delivered(self) -> bool:
        return self.status == "delivered"

    @property
    def replayed(self) -> bool:
        return self.status == "replayed"


@dataclasses.dataclass
class DeliveryReceipt:
    occurrence_id: str
    ticket: str
    digest: str
    status: str = "offered"
    replays: int = 0
    sources: List[Dict[str, Any]] = dataclasses.field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DeliveryReceipt":
        return cls(
            **{
                key: value
                for key, value in data.items()
                if key in {f.name for f in dataclasses.fields(cls)}
            }
        )


class DeliveryLedger:
    """Receiver-side idempotency ledger keyed by original occurrence identity.

    Re-offering the same occurrence id with the same content digest is a
    replay and never creates a second delivery.  ``confirm`` durably records
    the acknowledgement; after confirmation a resumed reader only advances to
    later physical records.
    """

    def __init__(self, path: Optional[PathLike] = None) -> None:
        self.path = str(path) if path is not None else None
        self.receipts: Dict[str, DeliveryReceipt] = {}
        if self.path is not None and os.path.exists(self.path):
            self._load()

    def offer(
        self,
        occurrence_id: str,
        ticket: str,
        digest: str,
        sources: Optional[Sequence[SourceSpan]] = None,
    ) -> DeliveryOutcome:
        existing = self.receipts.get(occurrence_id)
        source_dicts = [span.to_dict() for span in (sources or [])]
        if existing is None:
            receipt = DeliveryReceipt(
                occurrence_id=occurrence_id,
                ticket=ticket,
                digest=digest,
                status="offered",
                sources=source_dicts,
            )
            self.receipts[occurrence_id] = receipt
            self._persist()
            return DeliveryOutcome("delivered", occurrence_id, receipt)
        if existing.digest != digest:
            conflict = Conflict(
                kind="occurrence_identity_mismatch",
                message=(
                    "Occurrence %s was replayed with different original bytes "
                    "(digest %s != %s)" % (occurrence_id, digest[:12], existing.digest[:12])
                ),
                ticket_expected=existing.ticket,
                ticket_actual=ticket,
                details={
                    "occurrence_id": occurrence_id,
                    "digest": digest,
                    "known_digest": existing.digest,
                },
            )
            return DeliveryOutcome("conflict", occurrence_id, existing, conflict)
        existing.replays += 1
        self._persist()
        return DeliveryOutcome("replayed", occurrence_id, existing)

    def offer_record(self, record: ArchiveRecord) -> DeliveryOutcome:
        outcome = self.offer(record.occurrence_id, record.ticket, record.digest, record.spans)
        record.delivery = outcome.status
        record.delivery_replays = outcome.receipt.replays if outcome.receipt else 0
        if outcome.conflict is not None:
            record.conflicts.append(outcome.conflict)
        return outcome

    def confirm(self, occurrence_id: str) -> DeliveryReceipt:
        receipt = self.receipts.get(occurrence_id)
        if receipt is None:
            raise KeyError("Cannot confirm unknown occurrence: %s" % occurrence_id)
        receipt.status = "confirmed"
        self._persist()
        return receipt

    def is_confirmed(self, occurrence_id: str) -> bool:
        receipt = self.receipts.get(occurrence_id)
        return receipt is not None and receipt.status == "confirmed"

    def confirmed_ids(self) -> List[str]:
        return [oid for oid, receipt in self.receipts.items() if receipt.status == "confirmed"]

    def pending_ids(self) -> List[str]:
        return [oid for oid, receipt in self.receipts.items() if receipt.status != "confirmed"]

    def save(self, path: Optional[PathLike] = None) -> None:
        target = str(path) if path is not None else self.path
        if target is None:
            raise ValueError("Ledger has no persistence path")
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "version": CHECKPOINT_VERSION,
                    "receipts": [r.to_dict() for r in self.receipts.values()],
                },
                handle,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )

    def _persist(self) -> None:
        if self.path is not None:
            self.save(self.path)

    def _load(self) -> None:
        assert self.path is not None
        with open(self.path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        for item in data.get("receipts", []):
            receipt = DeliveryReceipt.from_dict(item)
            self.receipts[receipt.occurrence_id] = receipt

    @classmethod
    def load(cls, path: PathLike) -> "DeliveryLedger":
        return cls(path=path)


@dataclasses.dataclass(frozen=True)
class Overlap:
    """Exact overlapping byte interval between two rotation generations.

    Coordinates are file-relative byte offsets into each generation.  The two
    intervals must have equal length and identical bytes for a genuine copy.
    """

    old_generation: str
    new_generation: str
    old_start: int
    old_end: int
    new_start: int
    new_end: int

    def length(self) -> int:
        return self.old_end - self.old_start

    def map_old_to_new(self, offset: int) -> int:
        return offset - self.old_start + self.new_start

    def map_new_to_old(self, offset: int) -> int:
        return offset - self.new_start + self.old_start

    def verify(self, old_data: bytes, new_data: bytes) -> bool:
        if self.old_end - self.old_start != self.new_end - self.new_start:
            return False
        return old_data[self.old_start : self.old_end] == new_data[self.new_start : self.new_end]

    def conflict(self, old_data: bytes, new_data: bytes) -> Conflict:
        old_slice = old_data[self.old_start : self.old_end]
        new_slice = new_data[self.new_start : self.new_end]
        return Conflict(
            kind="overlap_bytes_mismatch",
            message=(
                "Overlap between generations %s and %s claims copied bytes but the "
                "original byte ranges differ" % (self.old_generation, self.new_generation)
            ),
            generation=self.new_generation,
            offset=self.new_start,
            end=self.new_end,
            details={
                "old_generation": self.old_generation,
                "new_generation": self.new_generation,
                "old_range": [self.old_start, self.old_end],
                "new_range": [self.new_start, self.new_end],
                "old_digest": hashlib.sha256(old_slice).hexdigest(),
                "new_digest": hashlib.sha256(new_slice).hexdigest(),
                "old_bytes_preview": old_slice[:64].decode("utf-8", "replace"),
                "new_bytes_preview": new_slice[:64].decode("utf-8", "replace"),
            },
        )

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class Generation:
    """One archived rotation file with its generation identity."""

    generation: str
    source: SourceLike = None
    data: Optional[bytes] = None
    name: Optional[str] = None

    def __post_init__(self) -> None:
        if self.source is None and self.data is None:
            raise TypeError("Generation requires either source path/file-like or data bytes")

    @property
    def label(self) -> str:
        return self.name or str(self.generation)

    def read_bytes(self) -> bytes:
        if self.data is not None:
            return self.data
        return read_source_bytes(self.source)

    def descriptor(self) -> Dict[str, Any]:
        size = len(self.data) if self.data is not None else None
        if (
            size is None
            and isinstance(self.source, (str, os.PathLike))
            and os.path.exists(str(self.source))
        ):
            size = os.path.getsize(str(self.source))
        return {
            "generation": self.generation,
            "name": self.name
            or (str(self.source) if isinstance(self.source, (str, os.PathLike)) else None),
            "size": size,
        }


def coerce_generation(source: SourceLike) -> Generation:
    if isinstance(source, Generation):
        return source
    if isinstance(source, bytes):
        return Generation(generation="default", data=source)
    if isinstance(source, (str, os.PathLike)):
        return Generation(generation=os.path.basename(str(source)), source=source, name=str(source))
    if hasattr(source, "read") and callable(source.read):
        return Generation(generation="fileobj", source=source)
    raise TypeError("Invalid archive source: %r" % type(source).__name__)


def read_source_bytes(source: SourceLike) -> bytes:
    if isinstance(source, bytes):
        return source
    if isinstance(source, Generation):
        return source.read_bytes()
    if isinstance(source, (str, os.PathLike)):
        with open(str(source), "rb") as handle:
            return handle.read()
    if hasattr(source, "read") and callable(source.read):
        data = source.read()
        if isinstance(data, str):
            return data.encode("utf-8")
        return bytes(data)
    raise TypeError("Invalid archive source: %r" % type(source).__name__)


@dataclasses.dataclass
class CarriedSegment:
    """An open envelope carried from one generation into the next."""

    ticket: str
    generation: str
    header_span: SourceSpan
    body_text: str
    spans: List[SourceSpan]
    conflict_kinds: List[str] = dataclasses.field(default_factory=list)
    conflicts: List[Conflict] = dataclasses.field(default_factory=list)
    resume_offset: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ticket": self.ticket,
            "generation": self.generation,
            "header_span": self.header_span.to_dict(),
            "body_text": self.body_text,
            "spans": [span.to_dict() for span in self.spans],
            "conflict_kinds": list(self.conflict_kinds),
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "resume_offset": self.resume_offset,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CarriedSegment":
        return cls(
            ticket=data["ticket"],
            generation=data["generation"],
            header_span=SourceSpan.from_dict(data["header_span"]),
            body_text=data.get("body_text", ""),
            spans=[SourceSpan.from_dict(item) for item in data.get("spans", [])],
            conflict_kinds=list(data.get("conflict_kinds", [])),
            conflicts=[Conflict.from_dict(item) for item in data.get("conflicts", [])],
            resume_offset=data.get("resume_offset"),
        )


@dataclasses.dataclass
class ScanResult:
    """Outcome of scanning one source generation from a checkpoint."""

    generation: str
    records: List[ArchiveRecord]
    conflicts: List[Conflict]
    unfinished: List[UnfinishedSegment]
    position: int
    complete: bool
    carried: Optional[CarriedSegment] = None
    paused: bool = False
    pause_reason: Optional[str] = None

    @property
    def new_records(self) -> List[ArchiveRecord]:
        return [record for record in self.records if record.delivery == "delivered"]

    @property
    def replayed_records(self) -> List[ArchiveRecord]:
        return [record for record in self.records if record.delivery == "replayed"]

    def tickets(self) -> List[str]:
        return [record.ticket for record in self.records]


class _OpenEnvelope:
    def __init__(
        self,
        ticket: str,
        generation: str,
        source: Optional[str],
        header: ByteLine,
        header_hit: MarkerHit,
        carried: Optional[CarriedSegment] = None,
    ) -> None:
        self.ticket = ticket
        self.generation = generation
        self.source = source
        self.header = header
        self.header_hit = header_hit
        self.body: List[ByteLine] = []
        self.conflicts: List[Conflict] = list(carried.conflicts if carried else [])
        self.carried = carried
        self.line_number = 1


class EnvelopeScanner:
    """State machine turning :class:`ByteLine` objects into envelopes."""

    def __init__(
        self,
        syntax: MarkerSyntax,
        *,
        generation: str,
        source: Optional[str] = None,
        bundle_id: Optional[str] = None,
        canonicalizer: Optional[Callable[[int, int], Tuple[int, int]]] = None,
        id_factory: Optional[Callable[..., str]] = None,
        carried: Optional[CarriedSegment] = None,
    ) -> None:
        self.syntax = syntax
        self.generation = generation
        self.source = source
        self.bundle_id = bundle_id
        self.canonicalizer = canonicalizer
        self.id_factory = id_factory or default_occurrence_id
        self.records: List[ArchiveRecord] = []
        self.conflicts: List[Conflict] = []
        self.unfinished: List[UnfinishedSegment] = []
        self.open: Optional[_OpenEnvelope] = None
        self.last_consumed_end = 0
        self.line_number = 0
        if carried is not None:
            header = ByteLine(
                content=b"",
                start=carried.header_span.header_start or carried.header_span.start,
                end=carried.header_span.header_start or carried.header_span.start,
                terminator=b"\n",
                term_end=carried.header_span.start,
            )
            self.open = _OpenEnvelope(
                carried.ticket,
                carried.generation,
                carried.header_span.source,
                header,
                MarkerHit("start", carried.ticket, ""),
                carried=carried,
            )

    def feed(self, line: ByteLine) -> None:
        self.line_number += 1
        self.last_consumed_end = line.term_end
        hit = self.syntax.classify_line(line)

        if hit is None or hit.escaped:
            if self.open is not None:
                self.open.body.append(line)
            return

        if hit.kind == "start":
            if self.open is not None:
                self._finalize_unfinished(self.open, reason="superseded_by_header")
            self.open = _OpenEnvelope(hit.ticket, self.generation, self.source, line, hit)
            return

        # Top-level close line.
        if self.open is None:
            self.conflicts.append(
                Conflict(
                    kind="orphan_close",
                    message="Closing marker for ticket %s has no matching open header" % hit.ticket,
                    ticket_actual=hit.ticket,
                    generation=self.generation,
                    source=self.source,
                    offset=line.start,
                    end=line.term_end,
                    line_number=self.line_number,
                )
            )
            return

        if hit.ticket != self.open.ticket:
            conflict = Conflict(
                kind="close_ticket_mismatch",
                message=(
                    "Close line ticket %s does not match open header ticket %s"
                    % (hit.ticket, self.open.ticket)
                ),
                ticket_expected=self.open.ticket,
                ticket_actual=hit.ticket,
                generation=self.generation,
                source=self.source,
                offset=line.start,
                end=line.term_end,
                line_number=self.line_number,
            )
            self.conflicts.append(conflict)
            self.open.conflicts.append(conflict)
            return

        self._complete(self.open, line, hit)
        self.open = None

    def finish(self, reason: str = "eof") -> None:
        if self.open is not None:
            self._finalize_unfinished(self.open, reason=reason)

    def _finalize_unfinished(self, open_envelope: _OpenEnvelope, *, reason: str) -> None:
        kinds = sorted({conflict.kind for conflict in open_envelope.conflicts})
        carry = self._build_carry(open_envelope)
        segment = UnfinishedSegment(
            ticket=open_envelope.ticket,
            generation=open_envelope.generation,
            source=open_envelope.source,
            header_start=open_envelope.header.start,
            header_end=open_envelope.header.term_end,
            line_number=open_envelope.line_number,
            reason=reason,
            conflict_kinds=kinds,
            conflicts=list(open_envelope.conflicts),
            carry=carry.to_dict() if carry is not None else None,
        )
        self.unfinished.append(segment)

    def _payload_text(self, open_envelope: _OpenEnvelope) -> str:
        parts: List[str] = []
        if open_envelope.carried is not None and open_envelope.carried.body_text:
            parts.append(open_envelope.carried.body_text)
        for line in open_envelope.body:
            parts.append(self.syntax.payload_text(line) + "\n")
        return "".join(parts)

    def _build_carry(self, open_envelope: _OpenEnvelope) -> Optional[CarriedSegment]:
        if not open_envelope.body and open_envelope.carried is None:
            return None
        spans = list(open_envelope.carried.spans if open_envelope.carried else [])
        header_span = SourceSpan(
            generation=open_envelope.generation,
            source=open_envelope.source,
            start=open_envelope.header.start,
            end=open_envelope.header.term_end,
            header_start=open_envelope.header.start,
        )
        spans.append(header_span)
        return CarriedSegment(
            ticket=open_envelope.ticket,
            generation=open_envelope.generation,
            header_span=header_span,
            body_text=self._payload_text(open_envelope),
            spans=spans,
            conflict_kinds=sorted({c.kind for c in open_envelope.conflicts}),
            conflicts=list(open_envelope.conflicts),
        )

    def _complete(
        self, open_envelope: _OpenEnvelope, close_line: ByteLine, close_hit: MarkerHit
    ) -> None:
        body_text = self._payload_text(open_envelope)
        envelope_bytes = (
            open_envelope.header.raw
            + b"".join(line.raw for line in open_envelope.body)
            + close_line.raw
        )
        if open_envelope.carried is not None:
            envelope_bytes = (
                open_envelope.carried.body_text.encode("utf-8")
                + b"".join(line.raw for line in open_envelope.body)
                + close_line.raw
            )
        digest = hashlib.sha256(envelope_bytes).hexdigest()

        spans: List[SourceSpan] = list(open_envelope.carried.spans if open_envelope.carried else [])
        primary = SourceSpan(
            generation=self.generation,
            source=self.source,
            start=open_envelope.header.start,
            end=close_line.term_end,
            close_start=close_line.start,
            header_start=open_envelope.header.start,
        )
        if self.canonicalizer is not None:
            primary.canonical_start, primary.canonical_end = self.canonicalizer(
                primary.start, primary.end
            )
        spans.append(primary)

        occurrence_id = self.id_factory(
            ticket=open_envelope.ticket,
            digest=digest,
            spans=spans,
            bundle_id=self.bundle_id,
            generation=self.generation,
        )
        record = ArchiveRecord(
            occurrence_id=occurrence_id,
            ticket=open_envelope.ticket,
            text=body_text,
            digest=digest,
            spans=spans,
            generation=self.generation,
            source=self.source,
            header_line=open_envelope.header,
            close_line=close_line,
            line_number=open_envelope.line_number,
            conflicts=list(open_envelope.conflicts),
        )
        self.records.append(record)


def default_occurrence_id(
    *,
    ticket: str,
    digest: str,
    spans: Sequence[SourceSpan],
    bundle_id: Optional[str] = None,
    generation: Optional[str] = None,
) -> str:
    """Derive a stable physical occurrence identity from original coordinates.

    The identity uses canonical (overlap-mapped) coordinates when available, so
    the same physical envelope read from either rotation generation yields the
    same id, while two distinct pairs carrying the same ticket number get
    distinct ids.
    """
    primary = spans[-1]
    start = primary.canonical_start if primary.canonical_start is not None else primary.start
    end = primary.canonical_end if primary.canonical_end is not None else primary.end
    namespace = bundle_id or primary.generation or generation or "archive"
    return "%s|%s|%d-%d|%s" % (namespace, ticket, start, end, digest[:12])


class ArchiveReader:
    """Resumable envelope scanner for one source generation.

    Parameters
    ----------
    source:
        Path, ``bytes``, binary/text file-like object or :class:`Generation`.
    syntax:
        Marker grammar; defaults to :meth:`MarkerSyntax.default`.
    checkpoint:
        Shared :class:`Checkpoint`; cursors and unfinished segments drive
        resume positions and are updated after the scan.
    ledger:
        Optional :class:`DeliveryLedger` used for occurrence idempotency.
    generation:
        Generation label used in state and spans (defaults to the source
        descriptor's generation or ``"default"``).
    bundle/canonicalizer:
        Optional :class:`ArchiveBundle` / coordinate mapping for rotation
        overlap recovery.
    """

    def __init__(
        self,
        source: SourceLike,
        *,
        syntax: Optional[MarkerSyntax] = None,
        checkpoint: Optional[Checkpoint] = None,
        ledger: Optional[DeliveryLedger] = None,
        generation: Optional[str] = None,
        bundle: Optional["ArchiveBundle"] = None,
        canonicalizer: Optional[Callable[[int, int], Tuple[int, int]]] = None,
        id_factory: Optional[Callable[..., str]] = None,
        encoding: str = "utf-8",
    ) -> None:
        if isinstance(source, Generation):
            self.generation_object = source
            self.data = source.read_bytes()
            self.source_name = source.name
            self.generation = generation or source.generation
        else:
            self.generation_object = coerce_generation(source)
            self.data = read_source_bytes(source)
            self.source_name = self.generation_object.name
            self.generation = generation or self.generation_object.generation
        self.syntax = syntax or MarkerSyntax.default()
        self.checkpoint = checkpoint or Checkpoint()
        self.ledger = ledger
        self.bundle = bundle
        self.canonicalizer = canonicalizer
        if canonicalizer is None and bundle is not None:
            self.canonicalizer = bundle.canonicalizer_for(self.generation)
        self.id_factory = id_factory
        self.encoding = encoding

    def run(
        self,
        *,
        max_bytes: Optional[int] = None,
        carry: Optional[CarriedSegment] = None,
        strict: bool = False,
    ) -> ScanResult:
        """Scan from the checkpoint resume offset and update state.

        ``max_bytes`` limits the number of source bytes considered from the
        resume offset (used to simulate a read cut while half a UTF-8
        character is in flight).  Complete line boundaries only are fed to the
        state machine.
        """
        start_offset = self.checkpoint.resume_offset(self.generation)
        payload = self.data[start_offset:]
        if max_bytes is not None:
            payload = payload[: max(0, max_bytes)]

        scanner = EnvelopeScanner(
            self.syntax,
            generation=self.generation,
            source=self.source_name,
            bundle_id=self.checkpoint.bundle_id,
            canonicalizer=self.canonicalizer,
            id_factory=self.id_factory,
            carried=carry,
        )
        for line in iter_byte_lines(payload, base=start_offset, include_final=True):
            scanner.feed(line)
        scanner.finish(reason="cut" if max_bytes is not None else "eof")

        if self.ledger is not None:
            for record in scanner.records:
                if self.ledger.is_confirmed(record.occurrence_id):
                    receipt = self.ledger.receipts.get(record.occurrence_id)
                    record.delivery = "confirmed"
                    record.delivery_replays = receipt.replays if receipt is not None else 0
                    continue
                outcome = self.ledger.offer_record(record)
                if outcome.conflict is not None and strict:
                    raise ArchiveConflict(outcome.conflict)

        if scanner.records:
            last = scanner.records[-1]
            self.checkpoint.cursors[self.generation] = last.end_offset
        else:
            self.checkpoint.cursors[self.generation] = scanner.last_consumed_end
        self.checkpoint.last_generation = self.generation

        resolved_keys: List[Tuple[str, int]] = []
        for record in scanner.records:
            for span in record.spans:
                if span.header_start is not None:
                    resolved_keys.append((span.generation, span.header_start))
            resolved_keys.append((record.generation, record.start_offset))
        self.checkpoint.reconcile_unfinished(scanner.unfinished, resolved_keys)
        self.checkpoint.remember_conflicts(scanner.conflicts)
        for record in scanner.records:
            identity = self.checkpoint.remember_record(record)
            if self.ledger is not None:
                receipt = self.ledger.receipts.get(record.occurrence_id)
                if receipt is not None:
                    identity.status = receipt.status
                    identity.replays = receipt.replays

        carried_next = None
        if scanner.open is not None:
            carried_next = scanner._build_carry(scanner.open)

        result = ScanResult(
            generation=self.generation,
            records=scanner.records,
            conflicts=scanner.conflicts,
            unfinished=scanner.unfinished,
            position=scanner.last_consumed_end,
            complete=scanner.open is None,
            carried=carried_next,
        )
        return result

    def iter_records(self) -> Iterator[ArchiveRecord]:
        result = self.run()
        yield from result.records

    def parse(
        self,
        pattern: Union[str, "re.Pattern[str]"],
        cast: Union[Dict[str, Callable[..., Any]], Callable[[Dict[str, Any]], None], None] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Run :meth:`Logger.parse` with ``pattern``/``cast`` on each record."""
        result = self.run()
        for record in result.records:
            yield from record.parse_fields(pattern, cast)


class ArchiveBundle:
    """Ordered rotation generations with exact overlap coordinates.

    The bundle scans generations in order, verifies every declared overlap by
    comparing the original byte ranges and canonicalizes record coordinates
    into one physical frame so overlap copies of the same envelope share an
    occurrence identity.
    """

    def __init__(
        self,
        generations: Sequence[SourceLike],
        overlaps: Sequence[Overlap] = (),
        *,
        bundle_id: Optional[str] = None,
        syntax: Optional[MarkerSyntax] = None,
        checkpoint: Optional[Checkpoint] = None,
        ledger: Optional[DeliveryLedger] = None,
    ) -> None:
        self.generations: List[Generation] = [coerce_generation(item) for item in generations]
        self.overlaps: List[Overlap] = list(overlaps)
        self.bundle_id = bundle_id or "archive-bundle"
        self.syntax = syntax or MarkerSyntax.default()
        self.checkpoint = checkpoint or Checkpoint(bundle_id=self.bundle_id)
        self.checkpoint.bundle_id = self.bundle_id
        self.ledger = ledger
        self._canonical_maps: Dict[str, List[Tuple[int, int, int]]] = {}
        self._build_layout()
        self.checkpoint.remember_sources(self.generations, self.overlaps)

    def generation(self, label: str) -> Generation:
        for generation in self.generations:
            if generation.generation == label:
                return generation
        raise KeyError("Unknown generation: %s" % label)

    def _build_layout(self) -> None:
        """Build local-offset -> canonical-offset interval maps.

        The rotation junction model is: the oldest generation contributes its
        whole bytes to the canonical frame; a newer generation contributes the
        byte ranges outside its declared overlap (the overlap copy is already
        represented by the older generation).  The overlap interval itself is
        mapped onto the older coordinates so the same physical envelope read
        from either file gets one canonical identity.
        """
        maps: Dict[str, List[Tuple[int, int, int]]] = {}
        if not self.generations:
            self._canonical_maps = maps
            return
        first = self.generations[0]
        maps[first.generation] = [(0, len(first.read_bytes()), 0)]
        logical_length = len(first.read_bytes())
        pair_overlaps = {
            (overlap.old_generation, overlap.new_generation): overlap for overlap in self.overlaps
        }
        for previous, generation in zip(self.generations, self.generations[1:]):
            data = generation.read_bytes()
            overlap = pair_overlaps.get((previous.generation, generation.generation))
            intervals: List[Tuple[int, int, int]] = []
            if overlap is not None:
                intervals.append((overlap.new_start, overlap.new_end, overlap.old_start))
                if overlap.new_start > 0:
                    intervals.append((0, overlap.new_start, logical_length))
                    logical_length += overlap.new_start
                if overlap.new_end < len(data):
                    intervals.append((overlap.new_end, len(data), logical_length))
                    logical_length += len(data) - overlap.new_end
            else:
                intervals.append((0, len(data), logical_length))
                logical_length += len(data)
            maps[generation.generation] = intervals
        self._canonical_maps = maps

    def canonicalizer_for(self, generation_label: str) -> Callable[[int, int], Tuple[int, int]]:
        intervals = self._canonical_maps.get(generation_label, [(0, None, 0)])

        def canonicalize(start: int, end: int) -> Tuple[int, int]:
            for local_start, local_end, canonical_start in intervals:
                if local_start <= start and (local_end is None or start < local_end):
                    shift = canonical_start - local_start
                    return start + shift, end + shift
            return start, end

        return canonicalize

    def verify_overlaps(self) -> List[Conflict]:
        conflicts: List[Conflict] = []
        data_cache = {
            generation.generation: generation.read_bytes() for generation in self.generations
        }
        for overlap in self.overlaps:
            old_data = data_cache.get(overlap.old_generation)
            new_data = data_cache.get(overlap.new_generation)
            if old_data is None or new_data is None:
                conflicts.append(
                    Conflict(
                        kind="overlap_generation_missing",
                        message="Overlap references unknown generation",
                        details={"overlap": overlap.to_dict()},
                    )
                )
                continue
            if not overlap.verify(old_data, new_data):
                conflicts.append(overlap.conflict(old_data, new_data))
        self.checkpoint.remember_conflicts(conflicts)
        return conflicts

    def run(
        self,
        *,
        pattern: Union[str, "re.Pattern[str]", None] = None,
        cast: Union[Dict[str, Callable[..., Any]], Callable[[Dict[str, Any]], None], None] = None,
        only: Optional[str] = None,
        max_bytes: Optional[int] = None,
        strict: bool = False,
    ) -> "BundleResult":
        """Scan all (or one) generations in order with overlap recovery."""
        conflicts = self.verify_overlaps()
        if any(conflict.kind == "overlap_bytes_mismatch" for conflict in conflicts):
            return BundleResult(
                paused=True,
                conflicts=conflicts,
                results=[],
                checkpoint=self.checkpoint,
                pause_reason="overlap_bytes_mismatch",
            )

        results: List[ScanResult] = []
        carry: Optional[CarriedSegment] = None
        for generation in self.generations:
            if only is not None and generation.generation != only:
                continue
            incoming_overlap = next(
                (
                    overlap
                    for overlap in self.overlaps
                    if overlap.new_generation == generation.generation
                ),
                None,
            )
            start_offset = None
            if carry is not None and incoming_overlap is not None:
                # The overlap prefix of the new generation was already consumed
                # from the older file; continue after the mapped interval.
                start_offset = incoming_overlap.new_end
                self.checkpoint.cursors[generation.generation] = start_offset
            reader = ArchiveReader(
                generation,
                syntax=self.syntax,
                checkpoint=self.checkpoint,
                ledger=self.ledger,
                bundle=self,
            )
            result = reader.run(max_bytes=max_bytes, carry=carry, strict=strict)
            results.append(result)
            carry = result.carried
            if carry is not None and incoming_overlap is not None:
                carry.resume_offset = incoming_overlap.new_end
            if strict and result.conflicts:
                raise ArchiveConflict(result.conflicts[0])

        records = [record for result in results for record in result.records]
        all_conflicts = conflicts + [
            conflict for result in results for conflict in result.conflicts
        ]
        unfinished = [segment for result in results for segment in result.unfinished]
        parsed: List[Tuple[ArchiveRecord, List[Dict[str, Any]]]] = []
        if pattern is not None:
            for record in records:
                parsed.append((record, record.parse_fields(pattern, cast)))
        return BundleResult(
            paused=False,
            results=results,
            records=records,
            conflicts=all_conflicts,
            unfinished=unfinished,
            parsed=parsed,
            checkpoint=self.checkpoint,
        )

    def handoff(self) -> Dict[str, Any]:
        return self.checkpoint.handoff()


@dataclasses.dataclass
class BundleResult:
    paused: bool
    conflicts: List[Conflict]
    results: List[ScanResult]
    records: List[ArchiveRecord] = dataclasses.field(default_factory=list)
    unfinished: List[UnfinishedSegment] = dataclasses.field(default_factory=list)
    parsed: List[Tuple[ArchiveRecord, List[Dict[str, Any]]]] = dataclasses.field(
        default_factory=list
    )
    checkpoint: Optional[Checkpoint] = None
    pause_reason: Optional[str] = None

    @property
    def new_records(self) -> List[ArchiveRecord]:
        return [record for record in self.records if record.delivery == "delivered"]

    @property
    def replayed_records(self) -> List[ArchiveRecord]:
        return [record for record in self.records if record.delivery == "replayed"]

    def tickets(self) -> List[str]:
        return [record.ticket for record in self.records]


def parse_archive(
    source: SourceLike,
    pattern: Union[str, "re.Pattern[str]", None] = None,
    *,
    cast: Union[Dict[str, Callable[..., Any]], Callable[[Dict[str, Any]], None], None] = None,
    syntax: Optional[MarkerSyntax] = None,
    checkpoint: Optional[Checkpoint] = None,
    ledger: Optional[DeliveryLedger] = None,
    generation: Optional[str] = None,
) -> Iterator[Union[Dict[str, Any], ArchiveRecord]]:
    """Parse complete ticket envelopes with the existing ``logger.parse`` logic.

    With ``pattern`` given, yield the cast group dicts produced by parsing each
    complete envelope payload (one dict per regex match, exactly like
    :meth:`loguru.logger.parse`).  Without a pattern, yield
    :class:`ArchiveRecord` objects.
    """
    reader = ArchiveReader(
        source,
        syntax=syntax,
        checkpoint=checkpoint,
        ledger=ledger,
        generation=generation,
    )
    result = reader.run()
    if pattern is None:
        yield from result.records
        return
    caster = {} if cast is None else cast
    for record in result.records:
        yield from record.parse_fields(pattern, caster)


def iter_archive_records(
    source: SourceLike,
    *,
    syntax: Optional[MarkerSyntax] = None,
    checkpoint: Optional[Checkpoint] = None,
    ledger: Optional[DeliveryLedger] = None,
    generation: Optional[str] = None,
) -> List[ArchiveRecord]:
    """Convenience helper returning all complete records from one source."""
    reader = ArchiveReader(
        source,
        syntax=syntax,
        checkpoint=checkpoint,
        ledger=ledger,
        generation=generation,
    )
    return reader.run().records


def scan_archive(
    source: SourceLike,
    *,
    syntax: Optional[MarkerSyntax] = None,
    checkpoint: Optional[Checkpoint] = None,
    max_bytes: Optional[int] = None,
) -> ScanResult:
    """Scan one source and return the full :class:`ScanResult`."""
    reader = ArchiveReader(source, syntax=syntax, checkpoint=checkpoint)
    return reader.run(max_bytes=max_bytes)


# -- Compatibility aliases for alternative naming conventions ---------------

ArchiveParser = ArchiveReader
ResumableParser = ArchiveReader
ResumableReader = ArchiveReader
ResumableArchiveReader = ArchiveReader
TicketReader = ArchiveReader
TicketArchiveReader = ArchiveReader
EnvelopeReader = ArchiveReader
ArchiveStream = ArchiveReader
CheckpointState = Checkpoint
ResumeState = Checkpoint
ArchiveState = Checkpoint
ArchiveCheckpoint = Checkpoint
HandoffState = Checkpoint
TicketRecord = ArchiveRecord
EnvelopeRecord = ArchiveRecord
Record = ArchiveRecord
ArchiveConflictReport = Conflict
ArchiveParseConflict = Conflict
ParseConflict = Conflict
ArchiveSource = Generation
GenerationSource = Generation
SourceFile = Generation
TicketGeneration = Generation
ByteSpan = SourceSpan
Span = SourceSpan
OverlapRegion = Overlap
ByteOverlap = Overlap
AckLedger = DeliveryLedger
IdempotentReceiver = DeliveryLedger
ArchivePipeline = ArchiveBundle
ArchiveIngestor = ArchiveBundle
ResumableArchive = ArchiveBundle
ArchiveBundleReader = ArchiveBundle


def read_archive(
    source: SourceLike,
    pattern: Union[str, "re.Pattern[str]", None] = None,
    *,
    cast: Union[Dict[str, Callable[..., Any]], Callable[[Dict[str, Any]], None], None] = None,
    syntax: Optional[MarkerSyntax] = None,
) -> List[Any]:
    """Materialized variant of :func:`parse_archive`."""
    return list(parse_archive(source, pattern, cast=cast, syntax=syntax))


def build_handoff(
    sources: Sequence[SourceLike],
    *,
    overlaps: Sequence[Overlap] = (),
    checkpoint: Optional[Checkpoint] = None,
    bundle_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the operator handoff: delivered identities, unfinished segments,
    and cross-file source ranges.
    """
    bundle = ArchiveBundle(sources, overlaps=overlaps, bundle_id=bundle_id, checkpoint=checkpoint)
    return bundle.handoff()


# -- Additional vocabulary aliases used by alternative integrations ---------

ResumableLogParser = ArchiveReader
ResumableArchiveParser = ArchiveReader
TicketArchiveParser = ArchiveReader
ArchiveLogReader = ArchiveReader
ResumeCheckpoint = Checkpoint
Handoff = Checkpoint
TicketEnvelope = ArchiveRecord
ArchiveEntry = ArchiveRecord
CloseConflict = Conflict
OverlapConflict = Conflict
AckStore = DeliveryLedger
ConfirmationLedger = DeliveryLedger
ArchiveFile = Generation
RotationGeneration = Generation
OverlapRange = Overlap
parse_resumable = parse_archive
iter_resumable_records = iter_archive_records


def load_checkpoint(path: PathLike) -> Checkpoint:
    """Load a :class:`Checkpoint` previously persisted with ``Checkpoint.save``."""

    return Checkpoint.load(path)


def resume_archive(
    source: SourceLike,
    checkpoint: Optional[Checkpoint] = None,
    *,
    checkpoint_path: Optional[PathLike] = None,
    syntax: Optional[MarkerSyntax] = None,
    ledger: Optional[DeliveryLedger] = None,
    generation: Optional[str] = None,
    max_bytes: Optional[int] = None,
    carry: Optional[CarriedSegment] = None,
    strict: bool = False,
) -> ScanResult:
    """Convenience entry point for one resumable scan of a single generation.

    A checkpoint is either passed directly or loaded from ``checkpoint_path``;
    the returned :class:`ScanResult` carries the records, conflicts and the
    updated checkpoint state.
    """

    if checkpoint is None and checkpoint_path is not None:
        checkpoint = Checkpoint.load(checkpoint_path)
    reader = ArchiveReader(
        source,
        syntax=syntax,
        checkpoint=checkpoint,
        ledger=ledger,
        generation=generation,
    )
    return reader.run(max_bytes=max_bytes, carry=carry, strict=strict)
