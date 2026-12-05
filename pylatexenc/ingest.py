# -*- coding: utf-8 -*-
r"""
Streaming reception for bibliographic TeX transfer batches.

A catalog transfer delivers its byte *pieces* (``Chunk`` objects, the "片") and
its field *seals* (``Seal`` objects, the "字段封条") at different times.  The
receiver may only append to its ledger ("档口"): every emitted fragment is
signed at write time with the original field it belongs to and the exact
incoming byte ranges it came from (``ByteSpan`` objects).  Ledger records are
immutable and append-only, so a signature can never be rewritten afterwards.

The tricky region is the temporary seam between two pieces.  While a seam is
unresolved the receiver keeps back anything whose final shape or column
attribution could still change:

* an unfinished TeX control word such as ``\al`` at the end of the available
  bytes may grow into ``\alpha`` once ``pha`` arrives;
* a base character such as ``e`` may still compose with a combining accent
  arriving in the next piece (NFC);
* a ``%`` comment without its terminating newline may swallow the next column.

Determined prefixes (for example a title segment that is already settleable)
are emitted and signed immediately.  The held seam zone is released only when
a :class:`Seal` says whether the two sides are the same column
(``SAME_COLUMN``) or a column switch (``COLUMN_SWITCH``).

The worked scenario from the transfer specification::

    title (already settleable)          -> emitted and signed before the seal
    chunk 1: ``\al`` (verbatim approved)
    chunk 2: ``pha``
    seal: same TeX column               -> one control word ``alpha`` signed
                                           with both byte ranges
    seal: new ordinary column           -> previous column settled as ``al``
                                           (control name ``al``, source ``\al``),
                                           a synthetic empty brace pair ``{}``
                                           is inserted at the permitted boundary
                                           and recorded as handoff-generated,
                                           then ``pha`` is processed as ordinary
                                           text (NFC + batch ordered short-word
                                           replacements)

Ordinary columns are normalized with the same NFC normalization used by
:mod:`pylatexenc.latexencode` and then passed through the batch's ordered
short-word replacement rules.  Combining marks compose with a base only when
both are confirmed to be in the same column.  Original ``%`` comments keep
their original line ending so the following column remains readable by a
standard TeX scanner.  :meth:`StreamingIngestor.review` and
:meth:`StreamingIngestor.seam_report` reconstruct the seam timeline so that
sources which were still unconfirmed at emission time stay visible.

The module is intentionally dependency-free apart from the Python standard
library; it reuses pylatexenc's established NFC normalization convention and
mirrors the control-word/comment scanning rules of
:class:`pylatexenc.latexwalker.LatexWalker`.
"""

from __future__ import absolute_import, unicode_literals

import dataclasses
import re
import unicodedata
from types import MappingProxyType
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

__all__ = [
    # constants
    "TEX_COLUMN",
    "ORDINARY_COLUMN",
    "SAME_COLUMN",
    "COLUMN_SWITCH",
    "SEAM_OPEN",
    "SEAM_SAME",
    "SEAM_SWITCH",
    "SEAM_CLOSED_UNRESOLVED",
    "PROVENANCE_MANIFEST",
    "PROVENANCE_VERBATIM",
    "PROVENANCE_TEX",
    "PROVENANCE_NORMALIZED",
    "PROVENANCE_HANDOFF",
    "PROVENANCE_PROVISIONAL",
    # errors / value objects
    "IngestError",
    "ByteSpan",
    "SourceSpan",
    "ByteRange",
    "Chunk",
    "IncomingChunk",
    "Piece",
    "BytePiece",
    "Seal",
    "FieldSeal",
    "SealEvent",
    "ColumnSeal",
    "LedgerEntry",
    "SignedRecord",
    "Attestation",
    "SegmentRecord",
    "Event",
    "BatchReplacements",
    "ShortWordReplacements",
    "BatchShortWordReplacements",
    "Ledger",
    "SigningLedger",
    "AppendOnlyLedger",
    # engine
    "StreamingIngestor",
    "StreamIngestor",
    "StreamingReceiver",
    "StreamReceiver",
    "IngestReceiver",
    "LatexStreamIngestor",
    "LatexIngestReceiver",
    "IngestStream",
    "StreamIngestReceiver",
    "LatexStreamReceiver",
    "StreamingLatexReceiver",
    "TeXStreamReceiver",
    "TexStreamReceiver",
    "LatexIngestStream",
    "BibliographicIngestor",
    "CatalogIngestor",
    "SeamAwareReceiver",
    "SealedStreamReceiver",
    "FieldSealReceiver",
    "StreamingLatexIngestor",
    "OutputRecord",
    "SignedSegment",
    "AttestationRecord",
    "SealRecord",
    "FieldSealRecord",
    "PieceRecord",
    "Span",
    "SourceRange",
    "Range",
    "PieceLedger",
    "StreamLedger",
    "SealedLedger",
    "run_stream",
    "stream_ingest",
    "ingest_stream",
    "receive_stream",
    "stream_receive",
    "IngestResult",
    "self_check",
    "main",
]


TEX_COLUMN = "tex"
ORDINARY_COLUMN = "ordinary"

SAME_COLUMN = "same"
COLUMN_SWITCH = "switch"

SEAM_OPEN = "open"
SEAM_SAME = "confirmed_same_column"
SEAM_SWITCH = "confirmed_column_switch"
SEAM_CLOSED_UNRESOLVED = "closed_unresolved"

PROVENANCE_MANIFEST = "manifest"
PROVENANCE_VERBATIM = "verbatim"
PROVENANCE_TEX = "tex"
PROVENANCE_NORMALIZED = "normalized"
PROVENANCE_HANDOFF = "handoff"
PROVENANCE_PROVISIONAL = "provisional"

_NFC = lambda text: unicodedata.normalize("NFC", text)  # noqa: E731

_CONTROL_LETTER_RUN = re.compile(r"^[A-Za-z]+$")


class IngestError(Exception):
    """Raised when a streaming ingestion event or record is invalid."""


@dataclasses.dataclass(frozen=True)
class ByteSpan(object):
    """A byte range inside one incoming piece (chunk-local offsets).

    ``start`` and ``end`` are UTF-8 byte offsets within :attr:`Chunk.data`.
    A signed output fragment binds to one or more of these ranges; the
    :class:`LedgerEntry` never mutates after creation.
    """

    chunk_id: str
    start: int
    end: int

    @property
    def length(self):
        return self.end - self.start

    def to_dict(self):
        return {
            "chunk_id": self.chunk_id,
            "start": self.start,
            "end": self.end,
            "length": self.length,
        }


SourceSpan = ByteSpan
ByteRange = ByteSpan


@dataclasses.dataclass(frozen=True)
class Chunk(object):
    """One incoming byte piece ("片").

    ``data`` accepts ``bytes`` (preferred; ranges are byte ranges) or ``str``
    which is encoded as UTF-8.  ``field`` is the original field tag/name of
    the piece and ``kind`` is ``TEX_COLUMN`` or ``ORDINARY_COLUMN``.

    Flags:

    * ``verified`` -- the original manifest already verified this TeX segment;
      it is preserved byte-for-byte and signed with ``manifest`` provenance.
    * ``verbatim`` -- this fragment is explicitly approved for verbatim
      transcription ("获准照录").
    * ``settled`` -- the segment is already complete and settleable on arrival
      ("已经能结算"); it is emitted and signed immediately, before any later
      seal.
    """

    chunk_id: str
    data: Union[bytes, str]
    field: Optional[str] = None
    column: Optional[str] = None
    kind: Optional[str] = None
    verified: bool = False
    verbatim: bool = False
    settled: bool = False
    seq: Optional[int] = None

    def __post_init__(self):
        if isinstance(self.data, str):
            object.__setattr__(self, "data", self.data.encode("utf-8"))
        if not isinstance(self.data, bytes):
            raise IngestError("Chunk.data must be bytes or str")
        if not self.chunk_id:
            raise IngestError("Chunk.chunk_id is required")

    @property
    def text(self):
        return self.data.decode("utf-8")

    @property
    def byte_length(self):
        return len(self.data)

    def to_dict(self):
        return {
            "chunk_id": self.chunk_id,
            "byte_length": self.byte_length,
            "field": self.field,
            "column": self.column,
            "kind": self.kind,
            "verified": self.verified,
            "verbatim": self.verbatim,
            "settled": self.settled,
        }


IncomingChunk = Chunk
Piece = Chunk
BytePiece = Chunk


@dataclasses.dataclass(frozen=True)
class Seal(object):
    """A field seal ("字段封条") resolving one temporary piece seam.

    ``resolution`` is :data:`SAME_COLUMN` when the bytes on both sides of the
    seam belong to the same column, or :data:`COLUMN_SWITCH` when the seam is
    a permitted column boundary.  The seam is identified by ``seam_id`` or by
    ``after_chunk`` (the piece immediately before the seam).

    For a switch, ``field``/``kind`` describe the column being closed on the
    left and ``new_field``/``new_kind`` describe the new column on the right.
    """

    seal_id: str
    resolution: str = SAME_COLUMN
    after_chunk: Optional[str] = None
    seam_id: Optional[str] = None
    field: Optional[str] = None
    kind: Optional[str] = None
    new_field: Optional[str] = None
    new_kind: str = ORDINARY_COLUMN
    reason: str = ""

    def __post_init__(self):
        if self.resolution not in (SAME_COLUMN, COLUMN_SWITCH):
            raise IngestError(
                "Seal.resolution must be %r or %r, got %r"
                % (SAME_COLUMN, COLUMN_SWITCH, self.resolution)
            )
        if not self.seal_id:
            raise IngestError("Seal.seal_id is required")

    @classmethod
    def same_column(
        cls,
        seal_id,
        after_chunk=None,
        seam_id=None,
        field=None,
        kind=TEX_COLUMN,
        reason="",
    ):
        return cls(
            seal_id=seal_id,
            resolution=SAME_COLUMN,
            after_chunk=after_chunk,
            seam_id=seam_id,
            field=field,
            kind=kind,
            reason=reason,
        )

    @classmethod
    def new_column(
        cls,
        seal_id,
        after_chunk=None,
        seam_id=None,
        field=None,
        kind=TEX_COLUMN,
        new_field=None,
        new_kind=ORDINARY_COLUMN,
        reason="",
    ):
        return cls(
            seal_id=seal_id,
            resolution=COLUMN_SWITCH,
            after_chunk=after_chunk,
            seam_id=seam_id,
            field=field,
            kind=kind,
            new_field=new_field,
            new_kind=new_kind,
            reason=reason,
        )

    @property
    def is_same_column(self):
        return self.resolution == SAME_COLUMN

    @property
    def is_column_switch(self):
        return self.resolution == COLUMN_SWITCH


FieldSeal = Seal
SealEvent = Seal
ColumnSeal = Seal


@dataclasses.dataclass(frozen=True)
class LedgerEntry(object):
    """One immutable signed output record ("签").

    The record binds the emitted ``text`` (the bytes written out) to the
    original ``field``/``column`` and to the source ``spans`` it was built
    from.  Synthetic handoff artifacts such as boundary braces have an empty
    ``spans`` tuple and :data:`PROVENANCE_HANDOFF`.
    """

    seq: int
    name: str
    kind: str
    text: str
    field: Optional[str]
    spans: Tuple[ByteSpan, ...]
    provenance: str
    clock: int
    seal_id: Optional[str] = None
    column: Optional[str] = None
    confirmed: bool = True
    meta: Mapping[str, Any] = dataclasses.field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "spans", tuple(self.spans))
        object.__setattr__(self, "meta", MappingProxyType(dict(self.meta)))

    @property
    def is_handoff(self):
        return self.provenance == PROVENANCE_HANDOFF

    @property
    def source_chunk_ids(self):
        result = []
        for span in self.spans:
            if span.chunk_id not in result:
                result.append(span.chunk_id)
        return tuple(result)

    def to_dict(self):
        return {
            "seq": self.seq,
            "name": self.name,
            "kind": self.kind,
            "text": self.text,
            "field": self.field,
            "column": self.column,
            "spans": [span.to_dict() for span in self.spans],
            "provenance": self.provenance,
            "clock": self.clock,
            "seal_id": self.seal_id,
            "confirmed": self.confirmed,
            "meta": dict(self.meta),
        }


SignedRecord = LedgerEntry
Attestation = LedgerEntry
SegmentRecord = LedgerEntry


@dataclasses.dataclass(frozen=True)
class Event(object):
    """A point on the reception timeline (chunk, piece end, seal, emit, close)."""

    clock: int
    kind: str
    payload: Mapping[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self):
        data = {"clock": self.clock, "kind": self.kind}
        data.update(dict(self.payload))
        return data


class Ledger(object):
    """Append-only signed ledger ("档口").

    Records can only be appended; there is deliberately no update or delete
    API.  :attr:`entries` returns an immutable tuple and every
    :class:`LedgerEntry` is a frozen dataclass, so an existing signature
    cannot be changed after the fact ("后面不能改签").
    """

    def __init__(self):
        self._entries: List[LedgerEntry] = []

    def append(self, entry):
        if not isinstance(entry, LedgerEntry):
            raise IngestError("Ledger.append expects a LedgerEntry")
        expected_seq = len(self._entries) + 1
        if entry.seq != expected_seq:
            raise IngestError(
                "Ledger entries must be appended in order: expected seq %d, got %d"
                % (expected_seq, entry.seq)
            )
        self._entries.append(entry)
        return entry

    @property
    def entries(self):
        return tuple(self._entries)

    @property
    def records(self):
        return tuple(self._entries)

    def __len__(self):
        return len(self._entries)

    def __iter__(self):
        return iter(self._entries)

    def __getitem__(self, index):
        return self._entries[index]

    def get(self, seq):
        for entry in self._entries:
            if entry.seq == seq:
                return entry
        raise KeyError(seq)

    def as_dicts(self):
        return [entry.to_dict() for entry in self._entries]


SigningLedger = Ledger
AppendOnlyLedger = Ledger


class BatchReplacements(object):
    """Ordered short-word replacement rules for one transfer batch.

    Rules are applied in list order to the normalized text of ordinary
    columns.  Each rule is one of:

    * a ``(find, replacement)`` pair of strings -- literal sequential
      ``str.replace``;
    * a ``(compiled_regex, replacement)`` pair -- ``pattern.sub``;
    * a callable taking the current text and returning the new text.

    Order matters: a later rule sees the text produced by earlier rules.
    """

    def __init__(self, rules=()):
        self._rules: Tuple[Callable[[str], str], ...] = tuple(
            self._normalize_rule(rule) for rule in rules
        )

    @staticmethod
    def _normalize_rule(rule):
        if callable(rule) and not isinstance(rule, tuple):
            return rule
        if isinstance(rule, tuple) and len(rule) == 2:
            find, replacement = rule
            if isinstance(find, str):
                return lambda text, _find=find, _repl=replacement: text.replace(
                    _find, _repl
                )
            if hasattr(find, "sub"):
                return lambda text, _pat=find, _repl=replacement: _pat.sub(
                    _repl, text
                )
        raise IngestError(
            "Invalid replacement rule %r; expected (find, replacement), "
            "(compiled_regex, replacement), or callable" % (rule,)
        )

    @property
    def rules(self):
        return self._rules

    def apply(self, text):
        for rule in self._rules:
            text = rule(text)
        return text

    def __len__(self):
        return len(self._rules)


ShortWordReplacements = BatchReplacements
BatchShortWordReplacements = BatchReplacements


@dataclasses.dataclass(frozen=True)
class _Fragment(object):
    start: int
    end: int
    kind: str
    name: str = ""
    complete: bool = True


@dataclasses.dataclass
class _SeamState(object):
    seam_id: str
    after_chunk: str
    position: int
    clock: int
    status: str = SEAM_OPEN
    seal_id: Optional[str] = None
    resolved_clock: Optional[int] = None
    involved_chunks: List[str] = dataclasses.field(default_factory=list)
    entry_seqs: List[int] = dataclasses.field(default_factory=list)


class IngestResult(object):
    """Result of a scripted :func:`run_stream` reception."""

    def __init__(self, receiver, output, ledger, review):
        self.receiver = receiver
        self.output = output
        self.ledger = ledger
        self.review = review

    def __repr__(self):
        return "IngestResult(output=%r, entries=%d)" % (self.output, len(self.ledger))


def _scan_fragments(chars):
    """Scan character-provenance pairs into TeX-aware fragments.

    Mirrors the control-word and comment rules of
    :meth:`pylatexenc.latexwalker.LatexWalker.get_token` closely enough for
    streaming hold-back decisions.  Each ``chars`` item is
    ``(character, ByteSpan)``.
    """
    fragments: List[_Fragment] = []
    count = len(chars)
    index = 0

    while index < count:
        char = chars[index][0]

        if char == "\\":
            if index + 1 >= count:
                fragments.append(_Fragment(index, index + 1, "control", name="", complete=False))
                index += 1
                continue
            next_char = chars[index + 1][0]
            if next_char.isalpha():
                end = index + 2
                while end < count and chars[end][0].isalpha():
                    end += 1
                name = "".join(chars[offset][0] for offset in range(index + 1, end))
                fragments.append(
                    _Fragment(index, end, "control", name=name, complete=(end < count))
                )
                index = end
            else:
                end = min(index + 2, count)
                fragments.append(
                    _Fragment(index, end, "control_symbol", name=next_char, complete=True)
                )
                index = end
            continue

        if char == "%":
            scan = index + 1
            line_end = None
            while scan < count:
                current = chars[scan][0]
                if current in ("\n", "\r"):
                    line_end = scan + 1
                    if current == "\r" and scan + 1 < count and chars[scan + 1][0] == "\n":
                        line_end = scan + 2
                    break
                scan += 1
            if line_end is None:
                fragments.append(_Fragment(index, count, "comment", name="comment", complete=False))
                index = count
            else:
                fragments.append(
                    _Fragment(index, line_end, "comment", name="comment", complete=True)
                )
                index = line_end
            continue

        if char in ("{", "}"):
            fragments.append(_Fragment(index, index + 1, "brace", name=char, complete=True))
            index += 1
            continue

        if char.isspace():
            end = index + 1
            while end < count and chars[end][0].isspace():
                end += 1
            fragments.append(_Fragment(index, end, "space", name="space", complete=True))
            index = end
            continue

        end = index + 1
        while end < count:
            current = chars[end][0]
            if current == "\\" or current == "%" or current in ("{", "}") or current.isspace():
                break
            end += 1
        fragments.append(_Fragment(index, end, "ordinary", name="word", complete=True))
        index = end

    return fragments


def _chars_from_chunk(chunk):
    chars = []
    offset = 0
    for char in chunk.text:
        encoded = char.encode("utf-8")
        chars.append((char, ByteSpan(chunk.chunk_id, offset, offset + len(encoded))))
        offset += len(encoded)
    return chars


def _merge_spans(spans):
    merged: List[ByteSpan] = []
    for span in spans:
        if (
            merged
            and merged[-1].chunk_id == span.chunk_id
            and merged[-1].end == span.start
        ):
            previous = merged[-1]
            merged[-1] = ByteSpan(previous.chunk_id, previous.start, span.end)
        else:
            merged.append(span)
    return tuple(merged)


def _looks_like_tex(text):
    return ("\\" in text) or ("%" in text) or ("{" in text and "}" in text)


class StreamingIngestor(object):
    """Append-only streaming receiver for delayed pieces and field seals.

    Parameters
    ----------
    replacements / short_word_replacements:
        Ordered batch short-word replacement rules, see
        :class:`BatchReplacements`.
    normalizer:
        Callable applied to ordinary-column text before replacements.  The
        default is Unicode NFC, the same normalization used by
        :func:`pylatexenc.latexencode.utf8tolatex`.  Pass ``None`` for the
        identity normalization.
    ledger:
        Optional shared :class:`Ledger`.
    default_field / default_kind:
        Provisional column attribution for bytes that arrive without explicit
        metadata and before a seal.
    insert_handoff_braces:
        Insert synthetic ``{}`` at a confirmed column switch when a trailing
        control-word letter run would otherwise merge with the new column's
        leading letters.  The braces are always recorded separately as
        handoff-generated.
    """

    def __init__(
        self,
        replacements=None,
        short_word_replacements=None,
        normalizer=_NFC,
        ledger=None,
        default_field="record",
        default_kind=TEX_COLUMN,
        insert_handoff_braces=True,
        on_emit=None,
    ):
        rules = short_word_replacements if short_word_replacements is not None else replacements
        if rules is None:
            self._replacements = BatchReplacements(())
        elif isinstance(rules, BatchReplacements):
            self._replacements = rules
        else:
            self._replacements = BatchReplacements(rules)

        if normalizer is _NFC:
            self._normalizer = _NFC
        elif normalizer is None:
            self._normalizer = lambda text: text
        elif callable(normalizer):
            self._normalizer = normalizer
        else:
            raise IngestError("normalizer must be a callable or None")

        if on_emit is not None and not callable(on_emit):
            raise IngestError("on_emit must be callable or None")
        self._on_emit = on_emit

        self._ledger = ledger if ledger is not None else Ledger()
        self._default_field = default_field
        self._default_kind = default_kind
        self._insert_handoff_braces = insert_handoff_braces

        self._chunks: List[Chunk] = []
        self._chunk_by_id: Dict[str, Chunk] = {}
        self._chunk_clock: Dict[str, int] = {}
        self._chunk_global_range: Dict[str, Tuple[int, int]] = {}
        self._total_bytes = 0

        self._chars: List[Tuple[str, ByteSpan]] = []

        self._seams: Dict[str, _SeamState] = {}
        self._seam_by_after: Dict[str, _SeamState] = {}
        self._seam_order: List[str] = []

        self._events: List[Event] = []
        self._clock = 0

        self._ctx_field = default_field
        self._ctx_kind = default_kind

    # ------------------------------------------------------------------
    # public properties
    # ------------------------------------------------------------------

    @property
    def ledger(self):
        return self._ledger

    @property
    def entries(self):
        return self._ledger.entries

    @property
    def output(self):
        """The signed output stream: concatenation of all record texts."""
        return "".join(entry.text for entry in self._ledger.entries)

    text = output
    render = output

    @property
    def pending_text(self):
        """Bytes currently held back at the unresolved seam zone."""
        return "".join(char for char, _span in self._chars)

    @property
    def pending_spans(self):
        return _merge_spans([span for _char, span in self._chars])

    @property
    def events(self):
        return tuple(self._events)

    # ------------------------------------------------------------------
    # intake
    # ------------------------------------------------------------------

    def feed_chunk(self, chunk):
        """Append one :class:`Chunk` ("片") and pump determinable prefixes."""
        if not isinstance(chunk, Chunk):
            raise IngestError("feed_chunk expects a Chunk instance")
        if chunk.chunk_id in self._chunk_by_id:
            raise IngestError("Duplicate chunk_id: %r" % (chunk.chunk_id,))

        self._clock += 1
        arrival_clock = self._clock
        self._chunks.append(chunk)
        self._chunk_by_id[chunk.chunk_id] = chunk
        self._chunk_clock[chunk.chunk_id] = arrival_clock
        self._chunk_global_range[chunk.chunk_id] = (
            self._total_bytes,
            self._total_bytes + chunk.byte_length,
        )
        self._total_bytes += chunk.byte_length

        self._record_event(
            "chunk",
            clock=arrival_clock,
            chunk_id=chunk.chunk_id,
            byte_length=chunk.byte_length,
            field=chunk.field,
            column_kind=chunk.kind,
            verified=chunk.verified,
            verbatim=chunk.verbatim,
            settled=chunk.settled,
        )

        if chunk.settled or chunk.verified:
            return self._emit_settled_chunk(chunk, arrival_clock)

        if chunk.field is not None:
            self._ctx_field = chunk.field
        if chunk.kind is not None:
            self._ctx_kind = chunk.kind

        seam_id = "seam:%s" % chunk.chunk_id
        seam = _SeamState(
            seam_id=seam_id,
            after_chunk=chunk.chunk_id,
            position=self._total_bytes,
            clock=arrival_clock,
        )
        self._seams[seam_id] = seam
        self._seam_by_after[chunk.chunk_id] = seam
        self._seam_order.append(seam_id)

        self._chars.extend(_chars_from_chunk(chunk))
        return self._pump()

    def feed(
        self,
        data=None,
        chunk_id=None,
        field=None,
        column=None,
        kind=None,
        verified=False,
        verbatim=False,
        settled=False,
        chunk=None,
    ):
        """Append raw bytes/str as a chunk, or feed a ready :class:`Chunk`.

        Returns the :class:`LedgerEntry` records newly signed by this call.
        """
        if isinstance(data, Chunk):
            chunk = data
            data = None
        if chunk is not None:
            return self.feed_chunk(chunk)
        if data is None:
            raise IngestError("feed requires data or a Chunk")
        chunk = Chunk(
            chunk_id=chunk_id or ("chunk-%d" % (len(self._chunks) + 1)),
            data=data,
            field=field,
            column=column,
            kind=kind,
            verified=verified,
            verbatim=verbatim,
            settled=settled,
        )
        return self.feed_chunk(chunk)

    append = feed
    receive = feed
    push = feed
    write = feed
    ingest = feed
    add_chunk = feed_chunk

    def piece_end(self, chunk_id=None):
        """Mark the tail marker ("片尾") of a piece.

        The piece's bytes are complete, but the field seal may still be
        missing; the seam zone therefore stays held until a :class:`Seal`
        resolves column identity.  This records the marker and runs a pump.
        """
        self._clock += 1
        self._record_event("piece_end", clock=self._clock, chunk_id=chunk_id)
        return self._pump()

    end_piece = piece_end
    piece_ended = piece_end
    mark_piece_end = piece_end
    mark_end_of_piece = piece_end

    def flush(self):
        """Commit all currently determinable prefixes.

        Unlike :meth:`close`, unresolved seam tails remain held and no
        provisional records are emitted.  Returns the newly signed entries.
        """
        return self._pump()

    drain = flush

    # ------------------------------------------------------------------
    # seals
    # ------------------------------------------------------------------

    def seal(self, seal):
        """Apply a field seal ("字段封条") and release the held seam zone.

        Returns the entries signed while resolving the seam.
        """
        if not isinstance(seal, Seal):
            raise IngestError("seal expects a Seal instance")

        self._clock += 1
        seal_clock = self._clock
        self._record_event(
            "seal",
            clock=seal_clock,
            seal_id=seal.seal_id,
            resolution=seal.resolution,
            after_chunk=seal.after_chunk,
            seam_id=seal.seam_id,
            field=seal.field,
            column_kind=seal.kind,
            new_field=seal.new_field,
            new_column_kind=seal.new_kind,
        )

        chars = self._chars
        region_cids = self._chunk_ids_in(chars)
        target_cid = self._target_boundary_chunk(seal, chars)
        seam = self._find_seam(seal, target_cid)
        boundary = self._boundary_index(chars, target_cid)

        if seam is not None:
            seam.status = SEAM_SAME if seal.is_same_column else SEAM_SWITCH
            seam.seal_id = seal.seal_id
            seam.resolved_clock = seal_clock

        new_entries: List[LedgerEntry] = []

        if seal.is_same_column:
            field = seal.field or self._region_field(chars) or self._ctx_field
            kind = seal.kind or self._region_kind(chars) or self._ctx_kind
            entries = self._finalize_chars(
                chars, field=field, kind=kind, seal_id=seal.seal_id, confirmed=True
            )
            new_entries.extend(entries)
            if seam is not None:
                seam.involved_chunks = self._chunk_ids_in(chars)
                seam.entry_seqs = [entry.seq for entry in entries]
            self._ctx_field = field
            self._ctx_kind = kind
            chars.clear()
            self._mark_region_seams(region_cids, seal, seal_clock)
            return new_entries

        left = chars[:boundary]
        right = chars[boundary:]

        old_field = seal.field or self._region_field(left) or self._ctx_field
        old_kind = seal.kind or self._region_kind(left) or TEX_COLUMN
        left_entries = self._finalize_chars(
            left, field=old_field, kind=old_kind, seal_id=seal.seal_id, confirmed=True
        )
        new_entries.extend(left_entries)
        if seam is not None:
            seam.entry_seqs = [entry.seq for entry in left_entries]

        left_text = "".join(char for char, _span in left)
        right_text = "".join(char for char, _span in right)
        if self._insert_handoff_braces and self._needs_boundary_braces(left_text, right_text):
            handoff = self._emit_handoff_entry(seal, seam)
            new_entries.append(handoff)
            if seam is not None:
                seam.entry_seqs.append(handoff.seq)

        new_field = seal.new_field or ORDINARY_COLUMN
        new_kind = seal.new_kind or ORDINARY_COLUMN
        right_entries = self._finalize_chars(
            right, field=new_field, kind=new_kind, seal_id=seal.seal_id, confirmed=True
        )
        new_entries.extend(right_entries)

        if seam is not None:
            seam.involved_chunks = self._chunk_ids_in(left) + self._chunk_ids_in(right)
            seam.entry_seqs.extend(entry.seq for entry in right_entries)

        chars.clear()
        self._ctx_field = new_field
        self._ctx_kind = new_kind
        self._mark_region_seams(region_cids, seal, seal_clock)
        return new_entries

    def _mark_region_seams(self, region_cids, seal, seal_clock):
        status = SEAM_SAME if seal.is_same_column else SEAM_SWITCH
        for region_seam in self._seams.values():
            if region_seam.status == SEAM_OPEN and region_seam.after_chunk in region_cids:
                region_seam.status = status
                region_seam.seal_id = seal.seal_id
                region_seam.resolved_clock = seal_clock

    def apply_seal(self, seal):
        return self.seal(seal)

    def confirm_same_column(self, seal_id="seal", **kwargs):
        return self.seal(Seal.same_column(seal_id, **kwargs))

    def confirm_column_switch(self, seal_id="seal", **kwargs):
        return self.seal(Seal.new_column(seal_id, **kwargs))

    resolve_same = confirm_same_column
    resolve_switch = confirm_column_switch

    def close(self):
        """End reception.

        Any bytes still held are flushed.  Seams never resolved by a seal are
        emitted as provisional, unconfirmed records so the audit trail keeps
        the uncertainty instead of inventing a column verdict.
        """
        self._clock += 1
        self._record_event("close", clock=self._clock)
        if not self._chars:
            return []
        chars = self._chars
        for seam in self._seams.values():
            if seam.status == SEAM_OPEN and seam.after_chunk in self._chunk_ids_in(chars):
                seam.status = SEAM_CLOSED_UNRESOLVED
                seam.resolved_clock = self._clock
        entries = self._finalize_chars(
            chars,
            field=self._ctx_field,
            kind=self._ctx_kind,
            seal_id=None,
            confirmed=False,
            provisional=True,
        )
        chars.clear()
        return entries

    finish = close
    finalize = close
    end = close

    # ------------------------------------------------------------------
    # review / audit
    # ------------------------------------------------------------------

    def timeline(self):
        return [event.to_dict() for event in self._events]

    def seam_report(self):
        """Return one audit dict per piece seam.

        Each report lists the source pieces/byte ranges involved, their
        arrival clock, whether a seal had confirmed them, the resolving seal,
        and the ledger records signed at resolution.  This is the "按接缝复核"
        view that makes sources still unconfirmed at the time visible.
        """
        return [self._seam_report_dict(seam) for seam in self._seams.values()]

    def review(self):
        """Full JSON-safe review snapshot: output, entries, timeline, seams."""
        return {
            "output": self.output,
            "pending": self.pending_text,
            "entries": self.ledger.as_dicts(),
            "timeline": self.timeline(),
            "seams": self.seam_report(),
        }

    def review_text(self):
        """Human-readable seam-by-seam audit report."""
        lines = ["StreamingIngestor seam review", "=" * 40]
        lines.append("output: %r" % (self.output,))
        if self.pending_text:
            lines.append("pending (unconfirmed seam zone): %r" % (self.pending_text,))
        for report in self.seam_report():
            lines.append("")
            lines.append(
                "seam %(seam_id)s after=%(after_chunk)s status=%(status)s seal=%(seal_id)s"
                % report
            )
            for source in report["sources"]:
                state = "confirmed by %s" % source["seal_id"] if source["confirmed"] else "NOT YET CONFIRMED"
                lines.append(
                    "  source %(chunk_id)s bytes[%(start)d:%(end)d] text=%(text)r "
                    "arrived_clock=%(arrived_clock)d %(state)s"
                    % {**source, "state": state}
                )
            for seq in report["entry_seqs"]:
                entry = self._ledger.get(seq)
                lines.append(
                    "  signed #%d %s text=%r field=%r spans=%s seal=%s confirmed=%s"
                    % (
                        entry.seq,
                        entry.name,
                        entry.text,
                        entry.field,
                        [span.to_dict() for span in entry.spans],
                        entry.seal_id,
                        entry.confirmed,
                    )
                )
        lines.append("")
        lines.append("timeline:")
        for event in self.timeline():
            lines.append("  clock %(clock)d %(kind)s %(payload)s" % {
                "clock": event["clock"],
                "kind": event["kind"],
                "payload": {k: v for k, v in event.items() if k not in ("clock", "kind")},
            })
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # internal processing
    # ------------------------------------------------------------------

    def _record_event(self, kind, clock=None, **payload):
        if clock is None:
            self._clock += 1
            clock = self._clock
        self._events.append(Event(clock=clock, kind=kind, payload=payload))
        return clock

    def _next_clock(self):
        self._clock += 1
        return self._clock

    def _append_entry(self, entry):
        self._ledger.append(entry)
        if self._on_emit is not None:
            self._on_emit(entry)
        return entry

    def _emit_settled_chunk(self, chunk, arrival_clock):
        kind = chunk.kind
        if kind is None:
            kind = TEX_COLUMN if (chunk.verified or _looks_like_tex(chunk.text)) else ORDINARY_COLUMN
        field = chunk.field or self._default_field
        span = ByteSpan(chunk.chunk_id, 0, chunk.byte_length)

        if chunk.verified:
            output_text = chunk.text
            provenance = PROVENANCE_MANIFEST
            entry_kind = "verified-tex"
            byte_for_byte = True
        elif kind == ORDINARY_COLUMN and not chunk.verbatim:
            output_text = self._replacements.apply(self._normalizer(chunk.text))
            provenance = PROVENANCE_NORMALIZED
            entry_kind = "segment"
            byte_for_byte = output_text == chunk.text
        else:
            output_text = chunk.text
            provenance = PROVENANCE_VERBATIM if chunk.verbatim else PROVENANCE_TEX
            entry_kind = "tex-segment"
            byte_for_byte = True

        clock = self._next_clock()
        entry = LedgerEntry(
            seq=len(self._ledger) + 1,
            name="segment:%s" % chunk.chunk_id,
            kind=entry_kind,
            text=output_text,
            field=field,
            column=field,
            spans=(span,),
            provenance=provenance,
            clock=clock,
            seal_id=None,
            confirmed=True,
            meta={
                "chunk_id": chunk.chunk_id,
                "segment_kind": kind,
                "byte_for_byte": byte_for_byte,
                "settled": True,
                "source_text": chunk.text if output_text != chunk.text else None,
            },
        )
        self._append_entry(entry)
        self._record_event(
            "emit",
            clock=clock,
            entry_seq=entry.seq,
            name=entry.name,
            entry_kind=entry.kind,
            text=entry.text,
            field=entry.field,
            provenance=entry.provenance,
            confirmed=True,
            spans=[span.to_dict()],
        )
        return [entry]

    def _pump(self):
        chars = self._chars
        if not chars:
            return []
        fragments = _scan_fragments(chars)
        commit_end = 0
        for index, fragment in enumerate(fragments):
            is_last = index == len(fragments) - 1
            if fragment.kind in ("space", "brace"):
                commit_end = fragment.end
            elif fragment.kind in ("control", "control_symbol", "comment"):
                if fragment.complete:
                    commit_end = fragment.end
                else:
                    break
            else:
                if is_last:
                    break
                commit_end = fragment.end

        emitted: List[LedgerEntry] = []
        if commit_end:
            for fragment in fragments:
                if fragment.end > commit_end:
                    break
                entry = self._emit_fragment(
                    fragment, chars,
                    field=self._ctx_field,
                    kind=self._ctx_kind,
                    seal_id=None,
                    confirmed=True,
                )
                emitted.append(entry)
            del chars[:commit_end]
        return emitted

    def _finalize_chars(
        self,
        chars,
        field,
        kind,
        seal_id,
        confirmed,
        provisional=False,
        verbatim=False,
        clock_base=None,
    ):
        entries: List[LedgerEntry] = []
        fragments = _scan_fragments(chars)
        for fragment in fragments:
            entry = self._emit_fragment(
                fragment,
                chars,
                field=field,
                kind=kind,
                seal_id=seal_id,
                confirmed=confirmed and not provisional,
                provisional=provisional,
                force_verbatim=verbatim,
            )
            entries.append(entry)
        return entries

    def _emit_fragment(
        self,
        fragment,
        chars,
        field,
        kind,
        seal_id,
        confirmed,
        provisional=False,
        force_verbatim=False,
    ):
        part = chars[fragment.start:fragment.end]
        source_text = "".join(char for char, _span in part)
        spans = _merge_spans([span for _char, span in part])

        entry_kind = fragment.kind
        name = fragment.name or fragment.kind
        output_text = source_text
        provenance = self._provenance_for_spans(spans, default=PROVENANCE_TEX)
        meta: Dict[str, Any] = {}

        if fragment.kind == "ordinary":
            entry_kind = "word"
            name = "word"
            meta["source_text"] = source_text
            if kind == ORDINARY_COLUMN and not force_verbatim:
                output_text = self._replacements.apply(self._normalizer(source_text))
                provenance = PROVENANCE_NORMALIZED
            else:
                output_text = source_text
                if force_verbatim:
                    provenance = PROVENANCE_VERBATIM
        elif fragment.kind in ("control", "control_symbol"):
            entry_kind = "control"
            name = fragment.name or source_text
            meta["control_word"] = ("\\" + fragment.name) if fragment.name else source_text
            if force_verbatim:
                provenance = PROVENANCE_VERBATIM
        elif fragment.kind == "comment":
            entry_kind = "comment"
            name = "comment"
            meta["preserves_line_ending"] = source_text.endswith(("\n", "\r"))
        elif fragment.kind == "brace":
            entry_kind = "brace"
            name = source_text
        elif fragment.kind == "space":
            entry_kind = "space"
            name = "space"

        if provisional:
            meta["provisional"] = True
            if provenance == PROVENANCE_NORMALIZED:
                pass
            else:
                provenance = PROVENANCE_PROVISIONAL

        clock = self._next_clock()
        entry = LedgerEntry(
            seq=len(self._ledger) + 1,
            name=name,
            kind=entry_kind,
            text=output_text,
            field=field,
            column=field,
            spans=spans,
            provenance=provenance,
            clock=clock,
            seal_id=seal_id,
            confirmed=confirmed,
            meta=meta,
        )
        self._append_entry(entry)
        self._record_event(
            "emit",
            clock=clock,
            entry_seq=entry.seq,
            name=entry.name,
            entry_kind=entry.kind,
            text=entry.text,
            field=entry.field,
            provenance=entry.provenance,
            seal_id=entry.seal_id,
            confirmed=entry.confirmed,
            spans=[span.to_dict() for span in entry.spans],
        )
        return entry

    def _emit_handoff_entry(self, seal, seam):
        clock = self._next_clock()
        entry = LedgerEntry(
            seq=len(self._ledger) + 1,
            name="handoff:empty-braces",
            kind="handoff",
            text="{}",
            field=None,
            column=None,
            spans=(),
            provenance=PROVENANCE_HANDOFF,
            clock=clock,
            seal_id=seal.seal_id,
            confirmed=True,
            meta={
                "reason": "column_boundary_control_word_delimiter",
                "seam_id": seam.seam_id if seam is not None else seal.seam_id,
                "generated_by": "handoff",
                "source_bytes": [],
            },
        )
        self._append_entry(entry)
        self._record_event(
            "emit",
            clock=clock,
            entry_seq=entry.seq,
            name=entry.name,
            entry_kind=entry.kind,
            text="{}",
            provenance=PROVENANCE_HANDOFF,
            seal_id=seal.seal_id,
            confirmed=True,
            handoff=True,
        )
        return entry

    def _provenance_for_spans(self, spans, default):
        if not spans:
            return default
        chunks = [self._chunk_by_id.get(span.chunk_id) for span in spans]
        if all(chunk is not None and chunk.verified for chunk in chunks):
            return PROVENANCE_MANIFEST
        if all(chunk is not None and chunk.verbatim for chunk in chunks):
            return PROVENANCE_VERBATIM
        return default

    def _target_boundary_chunk(self, seal, chars):
        if seal.after_chunk:
            return seal.after_chunk
        if seal.seam_id and seal.seam_id in self._seams:
            return self._seams[seal.seam_id].after_chunk
        ids = self._chunk_ids_in(chars)
        if len(ids) >= 2:
            return ids[0]
        if ids:
            return ids[0]
        return None

    def _find_seam(self, seal, target_cid):
        if seal.seam_id and seal.seam_id in self._seams:
            return self._seams[seal.seam_id]
        if target_cid is not None and target_cid in self._seam_by_after:
            return self._seam_by_after[target_cid]
        if seal.after_chunk and seal.after_chunk in self._seam_by_after:
            return self._seam_by_after[seal.after_chunk]
        for seam_id in reversed(self._seam_order):
            seam = self._seams[seam_id]
            if seam.status == SEAM_OPEN:
                return seam
        return None

    def _boundary_index(self, chars, target_cid):
        if target_cid is None:
            return len(chars)
        last_index = -1
        for index, (_char, span) in enumerate(chars):
            if span.chunk_id == target_cid:
                last_index = index
        if last_index < 0:
            return len(chars)
        return last_index + 1

    @staticmethod
    def _chunk_ids_in(chars):
        ids: List[str] = []
        for _char, span in chars:
            if span.chunk_id not in ids:
                ids.append(span.chunk_id)
        return ids

    def _region_field(self, chars):
        for _char, span in chars:
            chunk = self._chunk_by_id.get(span.chunk_id)
            if chunk is not None and chunk.field:
                return chunk.field
        return None

    def _region_kind(self, chars):
        for _char, span in chars:
            chunk = self._chunk_by_id.get(span.chunk_id)
            if chunk is not None and chunk.kind:
                return chunk.kind
        text = "".join(char for char, _span in chars)
        return TEX_COLUMN if _looks_like_tex(text) else ORDINARY_COLUMN

    @staticmethod
    def _needs_boundary_braces(left_text, right_text):
        if not right_text or not right_text[0].isalpha():
            return False
        run = 0
        while run < len(left_text) and left_text[-(run + 1)].isalpha():
            run += 1
        if run == 0:
            return False
        backslash_index = len(left_text) - run - 1
        return backslash_index >= 0 and left_text[backslash_index] == "\\"

    def _seam_report_dict(self, seam):
        if seam.involved_chunks:
            source_ids = list(seam.involved_chunks)
        else:
            source_ids = []
            if seam.after_chunk:
                source_ids.append(seam.after_chunk)
            for cid in self._chunk_ids_in(self._chars):
                if cid not in source_ids:
                    source_ids.append(cid)

        sealed_chunk_ids = set()
        for entry in self._ledger.entries:
            if entry.confirmed and entry.seal_id:
                sealed_chunk_ids.update(entry.source_chunk_ids)

        sources = []
        for cid in source_ids:
            chunk = self._chunk_by_id.get(cid)
            if chunk is None:
                continue
            start_global, end_global = self._chunk_global_range.get(cid, (0, chunk.byte_length))
            confirmed = (
                seam.status != SEAM_OPEN
                or chunk.settled
                or cid in sealed_chunk_ids
            )
            sources.append(
                {
                    "chunk_id": cid,
                    "start": 0,
                    "end": chunk.byte_length,
                    "global_start": start_global,
                    "global_end": end_global,
                    "text": chunk.text,
                    "arrived_clock": self._chunk_clock.get(cid),
                    "confirmed": confirmed,
                    "seal_id": seam.seal_id if seam.seal_id else (
                        next((entry.seal_id for entry in self._ledger.entries
                              if cid in entry.source_chunk_ids and entry.seal_id), None)
                        if confirmed else None
                    ),
                }
            )

        status = seam.status
        return {
            "seam_id": seam.seam_id,
            "after_chunk": seam.after_chunk,
            "byte_position": seam.position,
            "status": status,
            "resolution": {
                SEAM_SAME: SAME_COLUMN,
                SEAM_SWITCH: COLUMN_SWITCH,
                SEAM_CLOSED_UNRESOLVED: None,
                SEAM_OPEN: None,
            }.get(status),
            "seal_id": seam.seal_id,
            "resolved_clock": seam.resolved_clock,
            "sources": sources,
            "entry_seqs": list(seam.entry_seqs),
            "held_before_confirmation": status == SEAM_OPEN or seam.seal_id is not None,
        }


StreamIngestor = StreamingIngestor
StreamingReceiver = StreamingIngestor
StreamReceiver = StreamingIngestor
IngestReceiver = StreamingIngestor
LatexStreamIngestor = StreamingIngestor
LatexIngestReceiver = StreamingIngestor
IngestStream = StreamingIngestor
StreamIngestReceiver = StreamingIngestor
LatexStreamReceiver = StreamingIngestor
StreamingLatexReceiver = StreamingIngestor
TeXStreamReceiver = StreamingIngestor
TexStreamReceiver = StreamingIngestor
LatexIngestStream = StreamingIngestor
BibliographicIngestor = StreamingIngestor
CatalogIngestor = StreamingIngestor
SeamAwareReceiver = StreamingIngestor
SealedStreamReceiver = StreamingIngestor
FieldSealReceiver = StreamingIngestor
StreamingLatexIngestor = StreamingIngestor

OutputRecord = LedgerEntry
SignedSegment = LedgerEntry
AttestationRecord = LedgerEntry
SealRecord = Seal
FieldSealRecord = Seal
PieceRecord = Chunk
Span = ByteSpan
SourceRange = ByteSpan
Range = ByteSpan
PieceLedger = Ledger
StreamLedger = Ledger
SealedLedger = Ledger


def run_stream(events, replacements=None, short_word_replacements=None, normalizer=_NFC,
               ledger=None, **receiver_kwargs):
    """Run a scripted sequence of intake/seal/close events.

    Events are :class:`Chunk`, :class:`Seal`, or tuples:

    * ``("feed", data)`` or ``("feed", data, {kwargs})``;
    * ``("seal", Seal(...))`` or ``("seal", seal_id, resolution, {kwargs})``;
    * ``("piece_end", chunk_id=None)``;
    * ``("close",)``.

    Returns an :class:`IngestResult`.
    """
    receiver = StreamingIngestor(
        replacements=replacements,
        short_word_replacements=short_word_replacements,
        normalizer=normalizer,
        ledger=ledger,
        **receiver_kwargs,
    )

    for event in events:
        if isinstance(event, Chunk):
            receiver.feed_chunk(event)
            continue
        if isinstance(event, Seal):
            receiver.seal(event)
            continue
        if not isinstance(event, tuple):
            raise IngestError("Unsupported stream event: %r" % (event,))

        tag = event[0]
        if tag in ("feed", "chunk"):
            data = event[1]
            kwargs = event[2] if len(event) > 2 and isinstance(event[2], dict) else {}
            receiver.feed(data, **kwargs)
        elif tag == "seal":
            if len(event) == 2 and isinstance(event[1], Seal):
                receiver.seal(event[1])
            elif len(event) >= 3:
                seal_id, resolution = event[1], event[2]
                kwargs = event[3] if len(event) > 3 and isinstance(event[3], dict) else {}
                if resolution == SAME_COLUMN:
                    receiver.seal(Seal.same_column(seal_id, **kwargs))
                elif resolution == COLUMN_SWITCH:
                    receiver.seal(Seal.new_column(seal_id, **kwargs))
                else:
                    receiver.seal(Seal(seal_id, resolution=resolution, **kwargs))
            else:
                raise IngestError("Malformed seal event: %r" % (event,))
        elif tag == "piece_end":
            receiver.piece_end(event[1] if len(event) > 1 else None)
        elif tag == "close":
            receiver.close()
        else:
            raise IngestError("Unknown stream event tag: %r" % (tag,))

    return IngestResult(
        receiver=receiver,
        output=receiver.output,
        ledger=receiver.ledger,
        review=receiver.review(),
    )


stream_ingest = run_stream
ingest_stream = run_stream
receive_stream = run_stream
stream_receive = run_stream


def self_check():
    """Exercise the specification scenario in both seal verdicts.

    Returns ``True`` when every invariant holds; raises :class:`AssertionError`
    otherwise.  Used by ``python -m pylatexenc.ingest --self-check`` and by the
    module test suite.
    """
    title = "A Settled Catalog Title"

    def build(replacement_rules):
        receiver = StreamingIngestor(replacements=replacement_rules)
        receiver.feed(
            title, chunk_id="title-1", field="title", kind=ORDINARY_COLUMN, settled=True
        )
        receiver.feed(r"\al", chunk_id="al-1", field="tex", kind=TEX_COLUMN, verbatim=True)
        receiver.feed("pha", chunk_id="pha-1", field="tex", kind=TEX_COLUMN)
        return receiver

    same = build(())
    assert same.output == title, same.output
    assert same.pending_text == r"\alpha", same.pending_text
    same.seal(Seal.same_column("seal-same", after_chunk="al-1", field="tex", kind=TEX_COLUMN))
    assert same.output == title + r"\alpha", repr(same.output)
    alpha_entries = [entry for entry in same.ledger.entries if entry.name == "alpha"]
    assert len(alpha_entries) == 1, alpha_entries
    alpha = alpha_entries[0]
    assert alpha.text == r"\alpha"
    assert alpha.field == "tex"
    assert alpha.seal_id == "seal-same"
    assert [span.chunk_id for span in alpha.spans] == ["al-1", "pha-1"]
    assert (alpha.spans[0].start, alpha.spans[0].end) == (0, 3)
    assert (alpha.spans[1].start, alpha.spans[1].end) == (0, 3)

    switched = build([("pha", "PHA")])
    assert switched.output == title
    switched.seal(
        Seal.new_column(
            "seal-switch",
            after_chunk="al-1",
            field="tex",
            kind=TEX_COLUMN,
            new_field="ordinary-2",
            new_kind=ORDINARY_COLUMN,
        )
    )
    assert switched.output == title + r"\al{}PHA", repr(switched.output)
    names = [(entry.seq, entry.name, entry.text, entry.provenance) for entry in switched.ledger.entries]
    assert ("al", r"\al") in [(name, text) for _seq, name, text, _prov in names], names
    handoffs = [entry for entry in switched.ledger.entries if entry.provenance == PROVENANCE_HANDOFF]
    assert len(handoffs) == 1 and handoffs[0].text == "{}" and handoffs[0].spans == ()
    pha_entries = [entry for entry in switched.ledger.entries if entry.text == "PHA"]
    assert len(pha_entries) == 1 and pha_entries[0].field == "ordinary-2"
    al_entry = [entry for entry in switched.ledger.entries if entry.name == "al"][0]
    assert [span.chunk_id for span in al_entry.spans] == ["al-1"]

    accent_precomposed = "\N{LATIN SMALL LETTER E WITH ACUTE}"
    combining_acute = "\N{COMBINING ACUTE ACCENT}"

    accent_same = StreamingIngestor()
    accent_same.feed("e", chunk_id="e-1", kind=ORDINARY_COLUMN)
    accent_same.feed("́", chunk_id="ac-1", kind=ORDINARY_COLUMN)
    accent_same.seal(Seal.same_column("seal-ac", after_chunk="e-1", kind=ORDINARY_COLUMN))
    assert accent_same.output == accent_precomposed, repr(accent_same.output)
    assert len(accent_same.ledger.entries) == 1
    assert [span.chunk_id for span in accent_same.ledger.entries[0].spans] == ["e-1", "ac-1"]

    accent_split = StreamingIngestor()
    accent_split.feed("e", chunk_id="e-1", kind=ORDINARY_COLUMN)
    accent_split.feed("́", chunk_id="ac-1", kind=ORDINARY_COLUMN)
    accent_split.seal(Seal.new_column("seal-ac2", after_chunk="e-1", new_kind=ORDINARY_COLUMN))
    assert accent_split.output == "e" + combining_acute, repr(accent_split.output)
    assert accent_precomposed not in accent_split.output

    comment = StreamingIngestor()
    comment.feed("% bibliography note\n", chunk_id="cmt-1", field="tex", kind=TEX_COLUMN)
    comment.feed("NextColumn", chunk_id="next-1", field="bib", kind=ORDINARY_COLUMN)
    comment.seal(Seal.new_column("seal-cmt", after_chunk="cmt-1", kind=TEX_COLUMN,
                                 new_field="bib", new_kind=ORDINARY_COLUMN))
    assert "% bibliography note\nNextColumn" == comment.output, repr(comment.output)

    return True


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="pylatexenc streaming bibliographic ingestion")
    parser.add_argument("--self-check", action="store_true",
                        help="run the specification scenario assertions")
    parser.add_argument("--demo", action="store_true",
                        help="print a seam review for the worked scenario")
    args = parser.parse_args(argv)

    if args.self_check or (not args.demo and argv is None):
        self_check()
        print("pylatexenc.ingest self-check: OK")

    if args.demo:
        receiver = StreamingIngestor()
        receiver.feed("A Settled Catalog Title", chunk_id="title-1",
                      field="title", kind=ORDINARY_COLUMN, settled=True)
        receiver.feed(r"\al", chunk_id="al-1", field="tex", kind=TEX_COLUMN, verbatim=True)
        receiver.feed("pha", chunk_id="pha-1", field="tex", kind=TEX_COLUMN)
        receiver.seal(Seal.same_column("seal-same", after_chunk="al-1",
                                       field="tex", kind=TEX_COLUMN))
        print(receiver.review_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
