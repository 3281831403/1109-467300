"""
Offline audit of a volume stitched together from several encoded segments.

A backup machine concatenated several files into one volume.  The seam
journal lists suspicious positions; each one may be the start of a new
encoding segment, or merely a transmission break inside the segment that is
already being decoded.  This module replays the volume against that journal
and reports which seam layouts decode strictly, stay inside the site's
encoding table and change budget, and agree with the copied business fields.

The audit is offline and replayable: every conclusion it reports can be
re-derived from the original volume blocks without any cached decoder state.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterator

from .constant import IANA_SUPPORTED
from .utils import iana_name

logger = logging.getLogger("charset_normalizer")

NEW_SEGMENT = "new_segment"
TRANSMISSION_BREAK = "transmission_break"
AMBIGUOUS = "ambiguous"
UNDETERMINED = "undetermined"

_KINDS = frozenset({NEW_SEGMENT, TRANSMISSION_BREAK})

__all__ = (
    "NEW_SEGMENT",
    "TRANSMISSION_BREAK",
    "AMBIGUOUS",
    "UNDETERMINED",
    "SeamMark",
    "FieldCopy",
    "VolumeSpec",
    "ByteSource",
    "Segment",
    "SeamLayout",
    "FieldResolution",
    "FieldAmbiguity",
    "SeamVerdict",
    "VolumeAudit",
    "audit_volume",
    "verify_volume",
    "load_volume_spec",
    "audit_spec_file",
    "main",
)


@dataclass(frozen=True)
class SeamMark:
    """One entry of the seam journal.

    ``offset`` is the boundary position in the stitched volume.  ``kind`` is
    the journal's note: ``"new_segment"`` when it suspects a new encoding
    segment starts there, ``"transmission_break"`` when it suspects the same
    segment merely stopped and resumed.  The audit verifies the note; it
    never takes it for granted.  ``encodings`` optionally narrows which
    encodings may start a new segment at this position.
    """

    offset: int
    kind: str = TRANSMISSION_BREAK
    encodings: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.offset, int) or isinstance(self.offset, bool):
            raise TypeError("SeamMark.offset must be an int")
        if self.offset < 0:
            raise ValueError("SeamMark.offset must be >= 0")
        if self.kind not in _KINDS:
            raise ValueError(
                "SeamMark.kind must be one of {}, got {!r}".format(
                    sorted(_KINDS), self.kind
                )
            )
        if self.encodings is not None:
            object.__setattr__(
                self,
                "encodings",
                tuple(iana_name(encoding, False) for encoding in self.encodings),
            )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"offset": self.offset, "kind": self.kind}
        if self.encodings is not None:
            data["encodings"] = list(self.encodings)
        return data


@dataclass(frozen=True)
class FieldCopy:
    """A business field that was copied between two byte ranges of the volume.

    Both ranges are original byte ranges of the stitched volume.  A pair is
    only comparable when both ends decode to a complete field in the same
    candidate layout.
    """

    first: tuple[int, int]
    second: tuple[int, int]
    field_id: str = ""

    def __post_init__(self) -> None:
        for name in ("first", "second"):
            start, stop = getattr(self, name)
            if not isinstance(start, int) or not isinstance(stop, int):
                raise TypeError("FieldCopy.{} must hold two ints".format(name))
            if start < 0 or stop < start:
                raise ValueError("FieldCopy.{} is not a byte range".format(name))
        if not isinstance(self.field_id, str):
            raise TypeError("FieldCopy.field_id must be a str")

    def to_dict(self) -> dict[str, Any]:
        return {
            "first": list(self.first),
            "second": list(self.second),
            "field_id": self.field_id,
        }


@dataclass(frozen=True)
class VolumeSpec:
    """Everything the site provides for an offline audit.

    ``raw`` is the stitched volume.  ``allowed_encodings`` is the closed
    table the site permits; an empty table means every IANA-supported
    encoding is allowed.  ``max_changes`` caps how many times the encoding
    changes between consecutive segments across the volume.  ``field_copies``
    are the copied business fields, given as original byte ranges.
    ``max_layouts`` bounds how many layouts the audit enumerates; reaching
    it marks the audit truncated and it never claims uniqueness.
    """

    raw: bytes
    seams: tuple[SeamMark, ...] = ()
    allowed_encodings: tuple[str, ...] = ()
    max_changes: int | None = None
    field_copies: tuple[FieldCopy, ...] = ()
    max_layouts: int | None = 100_000

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", bytes(self.raw))
        object.__setattr__(self, "seams", tuple(self.seams))
        object.__setattr__(self, "field_copies", tuple(self.field_copies))

        if self.allowed_encodings:
            normalised = tuple(
                dict.fromkeys(
                    iana_name(encoding, False) for encoding in self.allowed_encodings
                )
            )
        else:
            normalised = tuple(IANA_SUPPORTED)
        object.__setattr__(self, "allowed_encodings", normalised)

        if self.max_changes is not None and self.max_changes < 0:
            raise ValueError("VolumeSpec.max_changes must be >= 0")
        if self.max_layouts is not None and self.max_layouts < 1:
            raise ValueError("VolumeSpec.max_layouts must be >= 1")

        offsets = [mark.offset for mark in self.seams]
        if len(set(offsets)) != len(offsets):
            raise ValueError("SeamMark offsets must be unique")
        for offset in offsets:
            if offset > len(self.raw):
                raise ValueError(
                    "seam offset {} is outside the volume ({} bytes)".format(
                        offset, len(self.raw)
                    )
                )

        for copy in self.field_copies:
            for name in ("first", "second"):
                start, stop = getattr(copy, name)
                if stop > len(self.raw):
                    raise ValueError(
                        "FieldCopy.{} range {}..{} is outside the volume "
                        "({} bytes)".format(name, start, stop, len(self.raw))
                    )

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], base_dir: str | Path | None = None
    ) -> "VolumeSpec":
        """Build a spec from the JSON-friendly mapping used by the CLI."""
        if not isinstance(data, dict):
            raise TypeError("VolumeSpec.from_dict expects a mapping")

        raw = data.get("raw")
        if raw is None and data.get("raw_hex") is not None:
            raw = bytes.fromhex(str(data["raw_hex"]))
        if raw is None and data.get("raw_base64") is not None:
            raw = base64.b64decode(str(data["raw_base64"]))
        if raw is None:
            source = data.get("volume", data.get("path"))
            if source is None:
                raise ValueError(
                    "volume spec needs one of: raw, raw_hex, raw_base64, volume"
                )
            source_path = Path(source)
            if base_dir is not None and not source_path.is_absolute():
                source_path = Path(base_dir) / source_path
            raw = source_path.read_bytes()
        if not isinstance(raw, (bytes, bytearray)):
            raise TypeError("volume bytes must be bytes-like")

        seams_data = data.get("seams", data.get("seam_marks", data.get("marks", ())))
        if seams_data is None:
            seams_data = ()
        seams: list[SeamMark] = []
        for entry in seams_data:
            if isinstance(entry, SeamMark):
                seams.append(entry)
            elif isinstance(entry, int):
                seams.append(SeamMark(entry))
            else:
                seams.append(
                    SeamMark(
                        int(entry["offset"]),
                        entry.get("kind", TRANSMISSION_BREAK),
                        tuple(entry["encodings"]) if entry.get("encodings") else None,
                    )
                )

        copies_data = data.get("field_copies", data.get("copies", ()))
        if copies_data is None:
            copies_data = ()
        copies: list[FieldCopy] = []
        for entry in copies_data:
            if isinstance(entry, FieldCopy):
                copies.append(entry)
            else:
                copies.append(
                    FieldCopy(
                        tuple(entry["first"]),
                        tuple(entry["second"]),
                        entry.get("field_id", ""),
                    )
                )

        allowed = data.get(
            "allowed_encodings", data.get("encodings", data.get("encoding_table", ()))
        )
        if allowed is None:
            allowed = ()

        return cls(
            raw=raw,
            seams=tuple(seams),
            allowed_encodings=tuple(allowed),
            max_changes=data.get("max_changes", data.get("max_recodings")),
            max_layouts=data.get("max_layouts", 100_000),
            field_copies=tuple(copies),
        )

    @classmethod
    def from_json(
        cls, payload: str, base_dir: str | Path | None = None
    ) -> "VolumeSpec":
        return cls.from_dict(json.loads(payload), base_dir=base_dir)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_hex": bytes(self.raw).hex(),
            "seams": [mark.to_dict() for mark in self.seams],
            "allowed_encodings": list(self.allowed_encodings),
            "max_changes": self.max_changes,
            "field_copies": [copy.to_dict() for copy in self.field_copies],
            "max_layouts": self.max_layouts,
        }


@dataclass(frozen=True)
class ByteSource:
    """Where a decoded character or field took its bytes.

    ``spans`` lists ``(block_index, start, stop)`` triples against the
    original volume blocks.  ``seam_offsets`` lists the seams that the
    borrowed range straddles.  A Shift-JIS character whose lead byte lives
    before a transmission break and whose trail byte lives after it therefore
    reports two blocks and a non-empty ``seam_offsets``.
    """

    spans: tuple[tuple[int, int, int], ...]
    seam_offsets: tuple[int, ...] = ()

    @property
    def crosses_seam(self) -> bool:
        return len(self.seam_offsets) > 0

    @property
    def block_indices(self) -> tuple[int, ...]:
        return tuple(sorted({span[0] for span in self.spans}))

    @property
    def byte_ranges(self) -> tuple[tuple[int, int], ...]:
        return tuple((start, stop) for _, start, stop in self.spans)

    def to_dict(self) -> dict[str, Any]:
        return {
            "spans": [list(span) for span in self.spans],
            "seam_offsets": list(self.seam_offsets),
        }


@dataclass(frozen=True)
class Segment:
    """One maximal encoding segment of a layout.

    ``inner_breaks`` lists the transmission-break offsets *inside* the
    segment.  The decoder keeps its state across those breaks; a character
    split there belongs to this segment as a whole.  ``closed`` records
    whether the segment ends with nothing pending in its decoder.
    """

    index: int
    start: int
    stop: int
    encoding: str
    text: str
    inner_breaks: tuple[int, ...] = ()
    closed: bool = True

    @property
    def byte_range(self) -> tuple[int, int]:
        return (self.start, self.stop)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start": self.start,
            "stop": self.stop,
            "encoding": self.encoding,
            "text": self.text,
            "inner_breaks": list(self.inner_breaks),
            "closed": self.closed,
        }


@dataclass(frozen=True)
class SeamLayout:
    """One candidate seam layout.

    ``fresh`` says, for each journal mark in offset order, whether the audit
    treats it as the start of a new encoding segment (``True``) or as a
    transmission break that keeps the current segment and its decoder state
    (``False``).
    """

    id: str
    fresh: tuple[bool, ...]
    segments: tuple[Segment, ...]
    score: float = 0.0
    coherence: float = 0.0
    detector_rank: int = 0

    @property
    def encodings(self) -> tuple[str, ...]:
        return tuple(segment.encoding for segment in self.segments)

    @property
    def text(self) -> str:
        return "".join(segment.text for segment in self.segments)

    @property
    def changes(self) -> int:
        encodings = self.encodings
        return sum(
            1
            for index in range(1, len(encodings))
            if encodings[index] != encodings[index - 1]
        )

    def replay(self, raw: bytes) -> str:
        """Strictly re-decode this layout from the original volume bytes."""
        return self.replay_blocks(raw, ())

    def replay_blocks(self, raw: bytes, seams: tuple[SeamMark, ...]) -> str:
        """Replay block by block, carrying decoder state across breaks.

        A ``Segment`` carries its own ``inner_breaks``; when a caller also
        supplies the seam journal, only the marks that fall inside the
        segment are used.  Either way the same decoder consumes every block,
        so a character split by a transmission break is restored intact.
        """
        parts: list[str] = []
        for segment in self.segments:
            decoder = _incremental_decoder(segment.encoding)
            if decoder is None:
                raise LookupError("codec not available: {}".format(segment.encoding))
            if segment.inner_breaks:
                inner = list(segment.inner_breaks)
            else:
                inner = [
                    mark.offset
                    for mark in seams
                    if segment.start < mark.offset < segment.stop
                ]
            boundaries = [segment.start] + inner + [segment.stop]
            for index in range(len(boundaries) - 1):
                block = raw[boundaries[index] : boundaries[index + 1]]
                parts.append(decoder.decode(block, False))
            parts.append(decoder.decode(b"", True))
        return "".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "fresh": list(self.fresh),
            "encodings": list(self.encodings),
            "changes": self.changes,
            "score": self.score,
            "coherence": self.coherence,
            "detector_rank": self.detector_rank,
            "segments": [segment.to_dict() for segment in self.segments],
        }


@dataclass(frozen=True)
class FieldResolution:
    """How one copy of a business field decoded in one candidate layout."""

    layout_id: str
    field_id: str
    side: str
    byte_range: tuple[int, int]
    encoding: str | None
    complete: bool
    text: str | None
    sources: tuple[ByteSource, ...] = ()
    error: str | None = None

    @property
    def readable(self) -> bool:
        return self.complete and self.text is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout": self.layout_id,
            "field_id": self.field_id,
            "side": self.side,
            "byte_range": list(self.byte_range),
            "encoding": self.encoding,
            "complete": self.complete,
            "text": self.text,
            "sources": [source.to_dict() for source in self.sources],
            "error": self.error,
        }


@dataclass(frozen=True)
class FieldAmbiguity:
    """A business field whose decoded text is not unique.

    ``readings`` pairs a candidate-layout id with the text that layout gives
    the field.  ``bases`` names two full-volume layouts that produce
    different texts; each can be replayed from the original bytes.
    """

    field_id: str
    byte_range: tuple[int, int]
    readings: tuple[tuple[str, str], ...]
    bases: tuple[str, str]

    @property
    def texts(self) -> tuple[str, ...]:
        return tuple(sorted({text for _, text in self.readings}))

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_id": self.field_id,
            "byte_range": list(self.byte_range),
            "readings": [
                {"layout": layout_id, "text": text}
                for layout_id, text in self.readings
            ],
            "bases": list(self.bases),
        }


@dataclass(frozen=True)
class SeamVerdict:
    """The audit's conclusion for one seam journal entry."""

    offset: int
    declared_kind: str
    resolved_kind: str
    proven: bool
    encoding_before: str | None
    encoding_after: str | None
    candidate_count: int
    fresh_votes: int
    continue_votes: int
    reason: str

    @property
    def backward_borrow(self) -> bool | None:
        """Whether bytes may be borrowed backwards across this seam.

        ``True`` only for a proven transmission break, ``False`` for a proven
        new segment, ``None`` while the audit cannot decide.
        """
        if not self.proven:
            return None
        return self.resolved_kind == TRANSMISSION_BREAK

    def to_dict(self) -> dict[str, Any]:
        return {
            "offset": self.offset,
            "declared_kind": self.declared_kind,
            "resolved_kind": self.resolved_kind,
            "proven": self.proven,
            "encoding_before": self.encoding_before,
            "encoding_after": self.encoding_after,
            "candidate_count": self.candidate_count,
            "fresh_votes": self.fresh_votes,
            "continue_votes": self.continue_votes,
            "backward_borrow": self.backward_borrow,
            "reason": self.reason,
        }


@dataclass
class VolumeAudit:
    """The complete offline result for one volume."""

    spec: VolumeSpec
    layouts: tuple[SeamLayout, ...]
    rejected: tuple[tuple[SeamLayout, str], ...]
    verdicts: tuple[SeamVerdict, ...]
    resolutions: tuple[FieldResolution, ...]
    ambiguities: tuple[FieldAmbiguity, ...]
    block_offsets: tuple[int, ...]
    truncated: bool = False

    @property
    def candidates(self) -> tuple[SeamLayout, ...]:
        return self.layouts

    @property
    def assignments(self) -> tuple[SeamLayout, ...]:
        return self.layouts

    @property
    def unique(self) -> bool:
        """True only when exactly one sound seam layout survived.

        A single field reading is *not* enough to claim uniqueness: several
        seam layouts may produce identical field text while disagreeing on
        where the encoding boundary lies.  A truncated audit never claims
        uniqueness.
        """
        return len(self.layouts) == 1 and not self.truncated

    @property
    def ambiguous_seams(self) -> tuple[SeamVerdict, ...]:
        return tuple(
            verdict
            for verdict in self.verdicts
            if verdict.resolved_kind in {AMBIGUOUS, UNDETERMINED}
        )

    @property
    def ambiguous_fields(self) -> tuple[FieldAmbiguity, ...]:
        return self.ambiguities

    @property
    def best(self) -> SeamLayout | None:
        return self.layouts[0] if self.layouts else None

    def _select(self, layout: SeamLayout | str | None) -> SeamLayout:
        if layout is None:
            if not self.layouts:
                raise LookupError("no sound seam layout to replay")
            return self.layouts[0]
        if isinstance(layout, SeamLayout):
            return layout
        for candidate in self.layouts:
            if candidate.id == layout:
                return candidate
        raise LookupError("unknown layout id {!r}".format(layout))

    def replay(self, layout: SeamLayout | str | None = None) -> str:
        """Re-decode a surviving layout strictly from the original bytes."""
        return self._select(layout).replay(self.spec.raw)

    def replay_blocks(self, layout: SeamLayout | str | None = None) -> str:
        """Replay a surviving layout block by block from the original blocks."""
        returned = self._select(layout)
        return returned.replay_blocks(self.spec.raw, self.spec.seams)

    def replay_all(self) -> tuple[str, ...]:
        return tuple(layout.replay(self.spec.raw) for layout in self.layouts)

    def basis(self, ambiguity: FieldAmbiguity) -> tuple[SeamLayout, SeamLayout]:
        """Return the two full-volume layouts behind a field ambiguity."""
        return (self._select(ambiguity.bases[0]), self._select(ambiguity.bases[1]))

    def to_dict(self) -> dict[str, Any]:
        return {
            "unique": self.unique,
            "layout_count": len(self.layouts),
            "truncated": self.truncated,
            "block_offsets": list(self.block_offsets),
            "layouts": [layout.to_dict() for layout in self.layouts],
            "rejected": [
                {"layout": layout.to_dict(), "reason": reason}
                for layout, reason in self.rejected
            ],
            "seams": [verdict.to_dict() for verdict in self.verdicts],
            "ambiguous_fields": [
                ambiguity.to_dict() for ambiguity in self.ambiguities
            ],
        }

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=True, indent=indent)


def _incremental_decoder(encoding: str) -> Any | None:
    import codecs

    try:
        factory = codecs.getincrementaldecoder(encoding)
        return factory("strict") if factory is not None else None
    except (LookupError, TypeError):
        return None


def _decode_range_open(
    raw: bytes, start: int, stop: int, encoding: str
) -> tuple[str | None, bool]:
    """Decode without flushing; return (text, has_pending_bytes).

    ``text`` is None when the bytes are invalid.  A pending tail is not an
    error: at a transmission break the same decoder continues with the next
    block.  Callers that close a segment must use :func:`_decode_range_strict`
    instead.
    """
    if stop <= start:
        return "", False
    decoder = _incremental_decoder(encoding)
    if decoder is None:
        return None, False
    try:
        text = decoder.decode(raw[start:stop], False)
    except (UnicodeError, LookupError):
        return None, False
    pending, _ = decoder.getstate()
    return text, len(pending) > 0


def _decode_range_strict(raw: bytes, start: int, stop: int, encoding: str) -> str:
    if stop <= start:
        return ""
    decoder = _incremental_decoder(encoding)
    if decoder is None:
        raise LookupError("codec not available: {}".format(encoding))
    decoded: str = decoder.decode(raw[start:stop], True)
    return decoded


def _spans_for_raw(
    start: int, stop: int, block_offsets: tuple[int, ...]
) -> tuple[tuple[int, int, int], ...]:
    if stop <= start:
        return ()
    spans = []
    for index in range(len(block_offsets) - 1):
        block_start = block_offsets[index]
        block_stop = block_offsets[index + 1]
        local_start = max(start, block_start)
        local_stop = min(stop, block_stop)
        if local_stop > local_start:
            spans.append((index, local_start - block_start, local_stop - block_start))
    return tuple(spans)


def _seams_crossed(
    start: int, stop: int, seams: tuple[SeamMark, ...]
) -> tuple[int, ...]:
    return tuple(mark.offset for mark in seams if start < mark.offset < stop)


def _decode_with_sources(
    raw: bytes,
    start: int,
    stop: int,
    encoding: str,
    state: Any,
    block_offsets: tuple[int, ...],
    seams: tuple[SeamMark, ...],
) -> tuple[str, tuple[ByteSource, ...]]:
    """Decode a byte range one byte at a time, attributing each character.

    A character is attributed to the bytes the decoder consumed for it, so a
    multibyte character split by a transmission break yields a span that
    covers both original blocks.
    """
    decoder = _incremental_decoder(encoding)
    if decoder is None:
        raise LookupError("codec not available: {}".format(encoding))
    if state is not None:
        decoder.setstate(state)

    parts: list[str] = []
    sources: list[ByteSource] = []
    chunk_start = start

    for position in range(start, stop):
        out = decoder.decode(raw[position : position + 1], False)
        if not out:
            continue
        pending_after = len(decoder.getstate()[0])
        chunk_stop = position + 1 - pending_after
        span = _spans_for_raw(chunk_start, chunk_stop, block_offsets)
        crossed = _seams_crossed(chunk_start, chunk_stop, seams)
        for character in out:
            parts.append(character)
            sources.append(ByteSource(span, crossed))
        chunk_start = chunk_stop

    tail = decoder.decode(b"", True)
    if tail:
        span = _spans_for_raw(chunk_start, stop, block_offsets)
        crossed = _seams_crossed(chunk_start, stop, seams)
        for character in tail:
            parts.append(character)
            sources.append(ByteSource(span, crossed))

    return "".join(parts), tuple(sources)


def _state_at(raw: bytes, seg_start: int, offset: int, encoding: str) -> Any:
    decoder = _incremental_decoder(encoding)
    if decoder is None:
        raise LookupError("codec not available: {}".format(encoding))
    decoder.decode(raw[seg_start:offset], False)
    return decoder.getstate()


def _decode_field(
    raw: bytes,
    seg_start: int,
    start: int,
    stop: int,
    encoding: str,
    block_offsets: tuple[int, ...],
    seams: tuple[SeamMark, ...],
) -> tuple[bool, str | None, tuple[ByteSource, ...], str | None]:
    """Decode one field copy inside a segment, or report why it is incomplete."""
    if stop < start:
        return False, None, (), "invalid field range"
    if stop == start:
        return True, "", (), None
    try:
        state = _state_at(raw, seg_start, start, encoding)
        pending, _ = state
        if pending:
            return False, None, (), "field starts inside a multibyte character"
        text, sources = _decode_with_sources(
            raw, start, stop, encoding, state, block_offsets, seams
        )
    except (UnicodeError, LookupError) as error:
        return False, None, (), "{}: {}".format(type(error).__name__, error)
    return True, text, sources, None


def _layout_id(fresh: tuple[bool, ...], encodings: tuple[str, ...]) -> str:
    flags = "".join("1" if value else "0" for value in fresh) or "0"
    return "{}-{}".format(flags, "+".join(encodings))


def _segment_lookup(
    segments: tuple[Segment, ...], offset: int
) -> Segment | None:
    for segment in segments:
        if segment.start <= offset < segment.stop:
            return segment
    if segments and offset == segments[-1].stop:
        return segments[-1]
    return None


def _segment_score(text: str) -> tuple[float, float]:
    from .cd import coherence_ratio
    from .md import mess_ratio

    if not text:
        return 0.0, 0.0
    chaos = mess_ratio(text)
    coherence = 0.0
    if len(text) >= 32:
        try:
            ratios = coherence_ratio(text)
        except Exception:  # Defensive: coherence is a hint, never a constraint.
            ratios = []
        if ratios:
            coherence = ratios[0][1]
    return chaos, coherence


def _detector_order(raw: bytes, start: int, stop: int) -> tuple[str, ...]:
    """Charset Normalizer's candidate ordering for one block range."""
    from .api import from_bytes

    try:
        matches = from_bytes(raw[start:stop])
    except Exception:  # Defensive: ordering is a hint, never a constraint.
        return ()
    return tuple(match.encoding for match in matches)


class _Context:
    """Per-audit decode and scoring caches.

    A range that ends at a transmission break may leave a multibyte
    character half read.  Such a range is *open*: the bytes read so far are
    strictly valid and the pending state belongs to the continuation.
    Only the final segment, or a range that closes at a new segment, must
    flush without leftovers.
    """

    def __init__(self, spec: VolumeSpec, marks: tuple[SeamMark, ...]):
        self.spec = spec
        self.raw = spec.raw
        self.marks = marks
        self.block_offsets = tuple(
            sorted({0, len(self.raw)} | {mark.offset for mark in marks})
        )
        self._text: dict[tuple[int, int, str], str | None] = {}
        self._score: dict[tuple[int, int, str], tuple[float, float]] = {}
        self._order: dict[tuple[int, int], tuple[str, ...]] = {}

    def text(self, start: int, stop: int, encoding: str) -> str | None:
        key = (start, stop, encoding)
        if key not in self._text:
            self._text[key] = _decode_range_open(
                self.raw, start, stop, encoding
            )[0]
        return self._text[key]

    def strict(self, start: int, stop: int, encoding: str) -> bool:
        """True when the bytes are valid, ignoring a pending tail character.

        Continuation across a transmission break is judged by the decoder
        state, not by flushing the range in isolation.
        """
        return self.text(start, stop, encoding) is not None

    def closed(self, start: int, stop: int, encoding: str) -> bool:
        """True when the range also flushes cleanly (no pending character)."""
        text, pending = _decode_range_open(self.raw, start, stop, encoding)
        return text is not None and not pending

    def score(self, start: int, stop: int, encoding: str) -> tuple[float, float]:
        key = (start, stop, encoding)
        if key not in self._score:
            text = self.text(start, stop, encoding) or ""
            self._score[key] = _segment_score(text)
        return self._score[key]

    def order(self, start: int, stop: int) -> tuple[str, ...]:
        key = (start, stop)
        if key not in self._order:
            self._order[key] = _detector_order(self.raw, start, stop)
        return self._order[key]


def _candidate_encodings(
    spec: VolumeSpec, mark: SeamMark | None
) -> tuple[str, ...]:
    if mark is not None and mark.encodings:
        return tuple(
            encoding
            for encoding in mark.encodings
            if encoding in spec.allowed_encodings
        )
    return spec.allowed_encodings


def _enumerate(
    context: _Context,
    spec: VolumeSpec,
) -> Iterator[tuple[tuple[bool, ...], tuple[tuple[int, int, str], ...]]]:
    """Enumerate seam layouts that decode strictly at every segment.

    A decoding failure prunes a branch immediately, so only strictly
    decodable layouts surface.  At a journal mark both readings are tried:
    continuing the current segment (decoder state carries over) and closing
    it to start a new segment.
    """
    marks = context.marks
    raw = context.raw

    def recursion(
        mark_index: int,
        seg_start: int,
        encoding: str | None,
        fresh: list[bool],
        closed: list[tuple[int, int, str]],
    ) -> Iterator[tuple[tuple[bool, ...], tuple[tuple[int, int, str], ...]]]:
        if encoding is None:
            for candidate in spec.allowed_encodings:
                yield from recursion(mark_index, seg_start, candidate, fresh, closed)
            return

        if mark_index == len(marks):
            if context.closed(seg_start, len(raw), encoding):
                yield tuple(fresh), tuple(closed + [(seg_start, len(raw), encoding)])
            return

        mark = marks[mark_index]
        if mark.offset == seg_start:
            # A mark that falls exactly on the current segment start adds no
            # byte boundary.  It can still be a new segment marker.
            yield from recursion(
                mark_index + 1, seg_start, encoding, fresh + [True], closed
            )
            return

        # Transmission break: the current segment continues and its decoder
        # state carries over into the next block.  A half-read character at
        # the boundary is left pending, not flushed.
        if context.strict(seg_start, mark.offset, encoding):
            yield from recursion(
                mark_index + 1, seg_start, encoding, fresh + [False], closed
            )

        # New segment: the current segment must close cleanly at this mark.
        if context.closed(seg_start, mark.offset, encoding):
            closed_next = closed + [(seg_start, mark.offset, encoding)]
            for candidate in _candidate_encodings(spec, mark):
                yield from recursion(
                    mark_index + 1, mark.offset, candidate, fresh + [True], closed_next
                )

    if not marks:
        for candidate in spec.allowed_encodings:
            if context.strict(0, len(raw), candidate):
                yield (), ((0, len(raw), candidate),)
        return

    yield from recursion(0, 0, None, [], [])


def _materialise(
    context: _Context,
    fresh: tuple[bool, ...],
    segments_raw: tuple[tuple[int, int, str], ...],
) -> SeamLayout | None:
    segments: list[Segment] = []
    marks = context.marks
    for start, stop, encoding in segments_raw:
        if stop <= start:
            continue
        inner = tuple(
            mark.offset
            for mark in marks
            if start < mark.offset < stop
        )
        text = None
        closed = True
        if inner:
            # Replay the block boundaries with one decoder so a character
            # split by a transmission break is restored intact.
            decoder = _incremental_decoder(encoding)
            if decoder is None:
                return None
            parts: list[str] = []
            boundaries = [start] + list(inner) + [stop]
            try:
                for index in range(len(boundaries) - 1):
                    block = context.raw[boundaries[index] : boundaries[index + 1]]
                    parts.append(decoder.decode(block, False))
                pending, _ = decoder.getstate()
                closed = len(pending) == 0
                if closed:
                    parts.append(decoder.decode(b"", True))
            except (UnicodeError, LookupError):
                return None
            text = "".join(parts)
        else:
            text = context.text(start, stop, encoding)
            if text is None:
                return None
            closed = context.closed(start, stop, encoding)
        segments.append(
            Segment(
                len(segments),
                start,
                stop,
                encoding,
                text,
                inner_breaks=inner,
                closed=closed,
            )
        )
    if not segments:
        return None
    encodings = tuple(segment.encoding for segment in segments)
    return SeamLayout(
        id=_layout_id(fresh, encodings),
        fresh=fresh,
        segments=tuple(segments),
    )


@dataclass(frozen=True)
class _Finding:
    """Internal record of one field end decodings inside one layout."""

    field_id: str
    side: str
    encoding: str | None
    byte_range: tuple[int, int]
    complete: bool
    text: str | None
    sources: tuple[ByteSource, ...] = ()
    error: str | None = None

    @property
    def readable(self) -> bool:
        return self.complete and self.text is not None


def _evaluate_fields(
    context: _Context,
    layout: SeamLayout,
) -> tuple[list[_Finding], str | None]:
    """Check every copied field for one layout.

    Returns ``(findings, conflict)``.  ``conflict`` is a rejection reason when
    a pair whose two ends are *both complete* disagrees.  An incomplete end is
    reported but never compared.
    """
    findings: list[_Finding] = []
    conflict = None

    for field_index, copy in enumerate(context.spec.field_copies):
        field_id = copy.field_id or "field_{}".format(field_index)
        readings: dict[str, tuple[bool, str | None]] = {}

        for side, byte_range in (("first", copy.first), ("second", copy.second)):
            start, stop = byte_range
            segment = (
                _segment_lookup(layout.segments, start)
                if start < len(context.raw)
                else None
            )
            end_segment = (
                _segment_lookup(layout.segments, stop - 1) if stop > start else segment
            )
            if (
                segment is None
                or end_segment is None
                or segment.index != end_segment.index
            ):
                findings.append(
                    _Finding(
                        field_id=field_id,
                        side=side,
                        encoding=segment.encoding if segment else None,
                        byte_range=byte_range,
                        complete=False,
                        text=None,
                        error="field crosses a resolved seam",
                    )
                )
                readings[side] = (False, None)
                continue

            complete, text, sources, error = _decode_field(
                context.raw,
                segment.start,
                start,
                stop,
                segment.encoding,
                context.block_offsets,
                context.marks,
            )
            findings.append(
                _Finding(
                    field_id=field_id,
                    side=side,
                    encoding=segment.encoding,
                    byte_range=byte_range,
                    complete=complete,
                    text=text,
                    sources=sources,
                    error=error,
                )
            )
            readings[side] = (complete, text)

        first_ok, first_text = readings["first"]
        second_ok, second_text = readings["second"]
        if (
            conflict is None
            and first_ok
            and second_ok
            and first_text is not None
            and second_text is not None
            and first_text != second_text
        ):
            conflict = "copied field {} reads {!r} and {!r}".format(
                field_id, first_text, second_text
            )

    return findings, conflict


def _score_layout(context: _Context, layout: SeamLayout) -> SeamLayout:
    chaos_sum = 0.0
    coherence_sum = 0.0
    total = 0
    detector_rank = 0
    for segment in layout.segments:
        chaos, coherence = context.score(segment.start, segment.stop, segment.encoding)
        weight = segment.stop - segment.start
        chaos_sum += chaos * weight
        coherence_sum += coherence * weight
        total += weight
        order = context.order(segment.start, segment.stop)
        if segment.encoding in order:
            detector_rank += order.index(segment.encoding)
        elif order:
            detector_rank += len(order)
    score = round(chaos_sum / total, 4) if total else 0.0
    coherence = round(coherence_sum / total, 4) if total else 0.0
    return replace(
        layout,
        score=score,
        coherence=coherence,
        detector_rank=detector_rank,
    )


def _verdicts(
    marks: tuple[SeamMark, ...], layouts: tuple[SeamLayout, ...]
) -> tuple[SeamVerdict, ...]:
    verdicts = []
    for index, mark in enumerate(marks):
        fresh_votes = sum(1 for layout in layouts if layout.fresh[index])
        continue_votes = len(layouts) - fresh_votes

        if not layouts:
            resolved = UNDETERMINED
            reason = "no strictly decodable layout survived"
        elif fresh_votes == len(layouts):
            resolved = NEW_SEGMENT
            reason = "every surviving layout starts a new segment here"
        elif continue_votes == len(layouts):
            resolved = TRANSMISSION_BREAK
            reason = "every surviving layout keeps the current segment here"
        else:
            resolved = AMBIGUOUS
            reason = "{} layout(s) start a new segment, {} continue".format(
                fresh_votes, continue_votes
            )

        before_values: set[str] = set()
        after_values: set[str] = set()
        for layout in layouts:
            before = (
                _segment_lookup(layout.segments, mark.offset - 1)
                if mark.offset > 0
                else None
            )
            after = _segment_lookup(layout.segments, mark.offset)
            if before is not None:
                before_values.add(before.encoding)
            if after is not None:
                after_values.add(after.encoding)

        verdicts.append(
            SeamVerdict(
                offset=mark.offset,
                declared_kind=mark.kind,
                resolved_kind=resolved,
                proven=resolved in {NEW_SEGMENT, TRANSMISSION_BREAK},
                encoding_before=(
                    next(iter(before_values)) if len(before_values) == 1 else None
                ),
                encoding_after=(
                    next(iter(after_values)) if len(after_values) == 1 else None
                ),
                candidate_count=len(layouts),
                fresh_votes=fresh_votes,
                continue_votes=continue_votes,
                reason=reason,
            )
        )
    return tuple(verdicts)


def _ambiguities(
    field_copies: tuple[FieldCopy, ...],
    layouts: tuple[SeamLayout, ...],
    findings: dict[str, list[_Finding]],
) -> tuple[FieldAmbiguity, ...]:
    """Fields that decode completely but to different texts across layouts."""
    ambiguities = []
    for field_index, copy in enumerate(field_copies):
        field_id = copy.field_id or "field_{}".format(field_index)
        readings: list[tuple[str, str]] = []
        first_layout_for_text: dict[str, str] = {}

        for layout in layouts:
            resolved_text = None
            for finding in findings.get(layout.id, []):
                if finding.field_id != field_id:
                    continue
                if finding.readable:
                    resolved_text = finding.text
                    break
            if resolved_text is None:
                continue
            readings.append((layout.id, resolved_text))
            first_layout_for_text.setdefault(resolved_text, layout.id)

        if len(first_layout_for_text) < 2:
            continue
        texts = sorted(first_layout_for_text)
        bases = (
            first_layout_for_text[texts[0]],
            first_layout_for_text[texts[1]],
        )
        ambiguities.append(
            FieldAmbiguity(
                field_id=field_id,
                byte_range=copy.first,
                readings=tuple(readings),
                bases=bases,
            )
        )
    return tuple(ambiguities)


def audit_volume(spec: VolumeSpec) -> VolumeAudit:
    """Audit a stitched volume against its seam journal.

    Every seam layout is enumerated.  A layout survives only when every
    segment decodes strictly, the encoding-change count stays within
    ``spec.max_changes``, and every comparable copied-field pair agrees.
    The surviving layouts are ordered by Charset Normalizer's candidate
    ranking and noise/coherence score, but a low score never disqualifies a
    layout that is strictly decodable and consistent with every record.
    """
    if not isinstance(spec, VolumeSpec):
        raise TypeError("audit_volume expects a VolumeSpec")

    marks = tuple(sorted(spec.seams, key=lambda mark: mark.offset))
    context = _Context(spec, marks)

    survivors: list[SeamLayout] = []
    rejected: list[tuple[SeamLayout, str]] = []
    findings_by_layout: dict[str, list[_Finding]] = {}

    seen_ids: set[str] = set()
    truncated = False
    enumerated = 0

    for fresh, segments_raw in _enumerate(context, spec):
        if spec.max_layouts is not None and enumerated >= spec.max_layouts:
            truncated = True
            break
        enumerated += 1
        layout = _materialise(context, fresh, segments_raw)
        if layout is None or layout.id in seen_ids:
            continue
        seen_ids.add(layout.id)

        if spec.max_changes is not None and layout.changes > spec.max_changes:
            rejected.append(
                (
                    _score_layout(context, layout),
                    "encoding changes {} exceed max_changes {}".format(
                        layout.changes, spec.max_changes
                    ),
                )
            )
            continue

        findings, conflict = _evaluate_fields(context, layout)
        findings_by_layout[layout.id] = findings
        if conflict is not None:
            rejected.append((_score_layout(context, layout), conflict))
            continue

        survivors.append(_score_layout(context, layout))

    survivors.sort(
        key=lambda item: (
            item.score,
            -item.coherence,
            item.detector_rank,
            len(item.segments),
            item.id,
        )
    )
    ordered = tuple(survivors)

    return VolumeAudit(
        spec=spec,
        layouts=ordered,
        rejected=tuple(rejected),
        verdicts=_verdicts(marks, ordered),
        resolutions=tuple(
            FieldResolution(
                layout_id=layout.id,
                field_id=finding.field_id,
                side=finding.side,
                byte_range=finding.byte_range,
                encoding=finding.encoding,
                complete=finding.complete,
                text=finding.text,
                sources=finding.sources,
                error=finding.error,
            )
            for layout in ordered
            for finding in findings_by_layout.get(layout.id, [])
        ),
        ambiguities=_ambiguities(spec.field_copies, ordered, findings_by_layout),
        block_offsets=context.block_offsets,
        truncated=truncated,
    )


verify_volume = audit_volume


def load_volume_spec(path: str | Path) -> VolumeSpec:
    """Load a volume spec from a JSON file next to its volume data."""
    path = Path(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    return VolumeSpec.from_dict(payload, base_dir=path.parent)


def audit_spec_file(path: str | Path) -> VolumeAudit:
    return audit_volume(load_volume_spec(path))


def main(argv: list[str] | None = None) -> int:
    """Offline command-line entry: ``python -m charset_normalizer.seams spec``."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Offline audit of a stitched volume against its seam journal."
    )
    parser.add_argument("spec", help="JSON volume spec")
    parser.add_argument(
        "-o", "--output", help="Write the audit JSON to this path instead of stdout"
    )
    args = parser.parse_args(argv)

    audit = audit_spec_file(args.spec)
    payload = audit.to_json(indent=2)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    return 0 if audit.layouts else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
