"""
Factory handover support for escaped-quote formatted RES volumes.

The factory handover convention reads formatted RES text in which a real
apostrophe inside a character cell is encoded as two consecutive single
quotes (Fortran character-literal escaping). Fields are separated by
whitespace and every other character -- including trailing business
spaces -- is significant.

This module provides the complete handover workflow described by the
factory specification:

* :class:`CharCursor` is a chunk-boundary-safe character cursor. Consecutive
  quotes may straddle two fed chunks, including a chunk that ends exactly
  on a quote whose meaning (escaped apostrophe versus closing delimiter)
  is only confirmed by the next chunk.
* :func:`parse_handover_text` / :func:`parse_handover_chunks` /
  :func:`read_handover` parse a volume into :class:`HandoverRecord`
  objects carrying the decoded effective values, the per-cell effective
  ASCII lengths, the original record offsets and the declared-width
  space-right-padded binary character members.
* :class:`EffectiveLengthTable` is the length register keyed by
  ``(record occurrence number, field index)`` that ships with a delivery
  and corresponds one-to-one with the binary character members. It is
  never reconstructed by stripping padding bytes.
* :class:`HandoverManifest` is the approved delivery sheet (交割单) with
  the approved record start offsets used for reopen verification and for
  damage recovery; recovery never speculatively re-synchronizes on a
  keyword-looking line inside a damaged value.
* :func:`write_handover_text` writes text using the same doubled-quote
  convention so the result is re-readable.
* :func:`verify_delivery` reopens a delivery and checks the true record
  count, the manifest anchors and the length-table/binary correspondence.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from os import PathLike
from pathlib import Path
from typing import IO, Any, Iterable, Iterator, List, Optional, Sequence, Union

import numpy as np

import resfo.types as res_types
from resfo._formatted.escape import quote_field
from resfo.errors import (
    ResfoFieldError,
    ResfoParsingError,
    ResfoWriteError,
    SourcePosition,
)

__all__ = [
    "CharCursor",
    "HandoverReader",
    "HandoverCell",
    "HandoverRecord",
    "HandoverVolume",
    "DamageEvent",
    "RecordAnchor",
    "HandoverManifest",
    "LengthEntry",
    "EffectiveLengthTable",
    "VerificationReport",
    "character_member_bytes",
    "character_binary_array",
    "recover_effective_value",
    "parse_handover_text",
    "parse_handover_chunks",
    "parse_handover",
    "read_handover",
    "iter_handover_records",
    "format_handover_record",
    "write_handover_text",
    "write_handover",
    "write_length_table",
    "read_length_table",
    "write_manifest",
    "read_manifest",
    "build_verification_report",
    "verify_handover_text",
    "verify_handover_file",
    "verify_delivery",
    "reopen_and_verify",
    "recover_handover",
    "handover_to_unformatted_bytes",
]

_DEFAULT_CHUNK_SIZE = 4096
_TABLE_FORMAT = "resfo-effective-length-table/v1"
_MANIFEST_FORMAT = "resfo-handover-manifest/v1"


# ---------------------------------------------------------------------------
# Source cursor: chunk safe, position tracked in logical characters
# ---------------------------------------------------------------------------


class CharCursor:
    """
    A forward-only character cursor over an iterable of text chunks.

    The cursor concatenates chunks logically while keeping a one-character
    lookahead, so a quote split across a chunk boundary is interpreted
    identically to the same stream read as one piece. ``offset``,
    ``line`` and ``column`` count characters of the logical concatenated
    stream and are therefore independent of the chosen chunking.
    """

    def __init__(self, chunks: Iterable[Union[str, bytes]]) -> None:
        def _as_text(chunk: Union[str, bytes]) -> str:
            return chunk.decode("ascii") if isinstance(chunk, bytes) else chunk

        self._chunks = iter(_as_text(chunk) for chunk in chunks)
        self._chunk = ""
        self._index = 0
        self._lookahead: Optional[str] = None
        self.offset = 0
        self.line = 1
        self.column = 1
        self._last_position = SourcePosition(offset=0, line=1, column=1)

    def _pull(self) -> str:
        while True:
            if self._index < len(self._chunk):
                char = self._chunk[self._index]
                self._index += 1
                return char
            try:
                self._chunk = next(self._chunks)
            except StopIteration:
                self._chunk = ""
                self._index = 0
                return ""
            self._index = 0
            if not self._chunk:
                continue

    def peek(self) -> str:
        """Return the next character without consuming it (``""`` at EOF)."""
        if self._lookahead is None:
            self._lookahead = self._pull()
        return self._lookahead

    def next(self) -> str:
        """Consume and return the next character (``""`` at EOF)."""
        if self._lookahead is not None:
            char = self._lookahead
            self._lookahead = None
        else:
            char = self._pull()
        if char:
            self._last_position = SourcePosition(
                offset=self.offset, line=self.line, column=self.column
            )
            self.offset += 1
            if char == "\n":
                self.line += 1
                self.column = 1
            else:
                self.column += 1
        return char

    def position(self) -> SourcePosition:
        """Position of the next character to be consumed."""
        return SourcePosition(offset=self.offset, line=self.line, column=self.column)

    def last_position(self) -> SourcePosition:
        """Position of the most recently consumed character."""
        return self._last_position

    def skip_to_offset(self, target: int) -> None:
        """Consume characters until the logical offset reaches ``target``."""
        while self.offset < target:
            if not self.next():
                break


def cursor_from_source(
    source: Union[str, IO[str], Iterable[Union[str, bytes]], CharCursor],
) -> CharCursor:
    """
    Build a :class:`CharCursor` from a literal text string, a text stream
    or an iterable of text chunks. A :class:`CharCursor` is returned
    unchanged.
    """
    if isinstance(source, CharCursor):
        return source
    if isinstance(source, str):
        return CharCursor([source])
    if hasattr(source, "read"):

        def _chunks() -> Iterator[str]:
            while True:
                part = source.read(_DEFAULT_CHUNK_SIZE)
                if not part:
                    return
                yield part

        return CharCursor(_chunks())
    return CharCursor(source)


# ---------------------------------------------------------------------------
# Structured field errors
# ---------------------------------------------------------------------------


def _field_error(
    kind: str,
    *,
    record_index: Optional[int],
    value_index: Optional[int],
    position: SourcePosition,
    detail: str,
) -> ResfoFieldError:
    record_label = f"第 {record_index} 次记录" if record_index is not None else "记录"
    value_label = (
        f"第 {value_index} 个值" if value_index is not None else "表头/类型声明"
    )
    message = (
        f"[{kind}] {detail} ({record_label}, {value_label}, 源位置 {position}; "
        f"record={record_index}, value={value_index}, source={position})"
    )
    return ResfoFieldError(
        message,
        record_index=record_index,
        value_index=value_index,
        position=position,
        kind=kind,
    )


def skip_whitespace(cursor: CharCursor) -> None:
    while True:
        char = cursor.peek()
        if not char or not char.isspace():
            return
        cursor.next()


def read_quoted_field(
    cursor: CharCursor,
    *,
    record_index: int,
    value_index: Optional[int] = None,
    width: Optional[int] = None,
) -> str:
    """
    Read one convention quoted field and return its decoded value.

    Doubled quotes (``''``) become one real apostrophe. A quote that is
    followed by a non-quote, non-whitespace character is an unpaired
    apostrophe and raises a structured :class:`ResfoFieldError`. When
    ``width`` is given the decoded effective ASCII length must not exceed
    it.
    """
    skip_whitespace(cursor)
    open_position = cursor.position()
    opening = cursor.next()
    if opening != "'":
        raise _field_error(
            "missing_quote",
            record_index=record_index,
            value_index=value_index,
            position=open_position,
            detail=f"Expected a single-quote delimited field but got {opening!r}",
        )

    decoded: List[str] = []
    while True:
        char = cursor.next()
        if not char:
            raise _field_error(
                "unterminated_quote",
                record_index=record_index,
                value_index=value_index,
                position=cursor.position(),
                detail=(
                    f"Reached end of volume while reading quoted field "
                    f"{''.join(decoded)!r}; the quote is not closed. 引号未闭合。"
                ),
            )
        if char == "'":
            quote_position = cursor.last_position()
            following = cursor.peek()
            if following == "'":
                # Escaped real apostrophe.
                cursor.next()
                decoded.append("'")
                continue
            if not following or following.isspace():
                # Closing delimiter; the lookahead separator stays in the
                # cursor and is consumed by the next whitespace skip.
                break
            raise _field_error(
                "unpaired_quote",
                record_index=record_index,
                value_index=value_index,
                position=quote_position,
                detail=(
                    "A quote inside a character field must be paired as two "
                    "consecutive quotes \"''\" to encode one real apostrophe, "
                    "and the closing quote must be followed by whitespace or "
                    "end of file; found "
                    f"{following!r} immediately after the quote. 字段里的撇号没有配对。"
                ),
            )
        decoded.append(char)

    value = "".join(decoded)
    if width is not None:
        try:
            effective_length = len(value.encode("ascii"))
        except UnicodeEncodeError as exc:
            raise _field_error(
                "non_ascii",
                record_index=record_index,
                value_index=value_index,
                position=open_position,
                detail=(
                    "Character field contains bytes outside ASCII; the "
                    "handover convention only supports ASCII. 字段含非 ASCII 字节。"
                ),
            ) from exc
        if effective_length > width:
            raise _field_error(
                "width_exceeded",
                record_index=record_index,
                value_index=value_index,
                position=open_position,
                detail=(
                    f"Effective ASCII byte span is {effective_length} but the "
                    f"declared width is {width}; the value must not be truncated. "
                    f"有效 ASCII 字节幅 {effective_length} 超出声明长度 {width}，不悄悄切短。"
                ),
            )
    return value


def read_count(cursor: CharCursor, record_index: int) -> int:
    skip_whitespace(cursor)
    position = cursor.position()
    digits: List[str] = []
    while cursor.peek().isdigit():
        digits.append(cursor.next())
    if not digits:
        raise _field_error(
            "bad_length",
            record_index=record_index,
            value_index=None,
            position=position,
            detail="Expected the integer record item count after the keyword.",
        )
    return int("".join(digits))


def read_logical_value(
    cursor: CharCursor, *, record_index: int, value_index: int
) -> bool:
    skip_whitespace(cursor)
    position = cursor.position()
    char = cursor.next()
    if char == "T":
        return True
    if char == "F":
        return False
    raise _field_error(
        "bad_logical",
        record_index=record_index,
        value_index=value_index,
        position=position,
        detail=f"Expected Fortran logical T or F but got {char!r}.",
    )


def read_numeric_value(
    cursor: CharCursor, *, record_index: int, value_index: int
) -> str:
    skip_whitespace(cursor)
    position = cursor.position()
    word: List[str] = []
    allowed = set("0123456789DE.+-")
    while cursor.peek() in allowed:
        word.append(cursor.next())
    if not word:
        raise _field_error(
            "bad_number",
            record_index=record_index,
            value_index=value_index,
            position=position,
            detail="Expected a numeric value.",
        )
    terminator = cursor.peek()
    if terminator and not terminator.isspace():
        raise _field_error(
            "bad_number",
            record_index=record_index,
            value_index=value_index,
            position=cursor.position(),
            detail=f"Expected whitespace after number but got {terminator!r}.",
        )
    return "".join(word).replace("D", "E")


# ---------------------------------------------------------------------------
# Binary character products and effective length table
# ---------------------------------------------------------------------------


def character_member_bytes(value: str, width: int) -> bytes:
    """
    Encode one effective string as the declared-width binary character
    member: ASCII bytes followed by right-hand space padding to ``width``.

    The caller is responsible for the width check performed by the
    parser; this function also refuses over-width values rather than
    truncating.
    """
    raw = value.encode("ascii")
    if len(raw) > width:
        raise ResfoFieldError(
            f"Effective ASCII length {len(raw)} exceeds declared width {width}",
            kind="width_exceeded",
        )
    return raw.ljust(width, b" ")


def character_binary_array(values: Sequence[str], width: int) -> np.ndarray:
    """
    Build the binary character array sent to the receiving library:
    a numpy ``|S{width}`` array whose members are the ASCII values
    right-padded with spaces to the declared width.

    Business spaces inside ``value`` are part of the effective content
    and are preserved; only the补齐 padding bytes are added.
    """
    members = [character_member_bytes(value, width) for value in values]
    if not members:
        return np.empty(0, dtype=f"|S{width}")
    return np.asarray(members, dtype=f"|S{width}")


def recover_effective_value(member: bytes, effective_length: int) -> str:
    """
    Recover the effective string from a binary character member using
    the registered effective length.

    The length comes from the attached length table, never from
    ``rstrip``: a business trailing space (e.g. ``B `` with effective
    length 2) must survive together with its significant space while the
    right-hand padding bytes are ignored by the declared length.
    """
    return bytes(member[:effective_length]).decode("ascii")


@dataclass(frozen=True)
class LengthEntry:
    """One row of the effective-length register."""

    record_index: int
    field_index: int
    effective_length: int


class EffectiveLengthTable:
    """
    Register of effective ASCII lengths keyed by original record
    occurrence number and one-based field (cell) index.

    The table is the authoritative companion of the binary character
    members: it has exactly one row per character cell and can be
    serialized to a sidecar text/JSON file and re-opened for
    verification.
    """

    def __init__(self, entries: Optional[Iterable[LengthEntry]] = None) -> None:
        self._lengths: dict[tuple[int, int], int] = {}
        self._order: list[tuple[int, int]] = []
        for entry in entries or ():
            self.add(entry.record_index, entry.field_index, entry.effective_length)

    def add(self, record_index: int, field_index: int, effective_length: int) -> None:
        key = (int(record_index), int(field_index))
        length = int(effective_length)
        if length < 0:
            raise ValueError(f"Effective length must be non-negative, got {length}")
        if key in self._lengths:
            raise ValueError(
                f"Duplicate effective-length entry for record {record_index} "
                f"field {field_index}"
            )
        self._lengths[key] = length
        self._order.append(key)

    def get(self, record_index: int, field_index: int) -> int:
        return self._lengths[(int(record_index), int(field_index))]

    def length_for(self, record_index: int, field_index: int) -> Optional[int]:
        return self._lengths.get((int(record_index), int(field_index)))

    def for_record(self, record_index: int) -> List[int]:
        fields = sorted(
            field_no for record, field_no in self._order if record == record_index
        )
        return [self._lengths[(record_index, field_no)] for field_no in fields]

    def entries(self) -> List[LengthEntry]:
        return [
            LengthEntry(record, field, self._lengths[(record, field)])
            for record, field in self._order
        ]

    def __len__(self) -> int:
        return len(self._order)

    def __iter__(self) -> Iterator[LengthEntry]:
        return iter(self.entries())

    def to_text(self) -> str:
        lines = [
            "# resfo effective-length table (factory handover convention)",
            "# Each row registers the effective ASCII length of one character",
            "# cell by its original record occurrence number and one-based",
            "# field index. Columns: record_occurrence field_index length",
        ]
        for record, field_no in self._order:
            lines.append(f"{record} {field_no} {self._lengths[(record, field_no)]}")
        return "\n".join(lines) + "\n"

    @classmethod
    def from_text(cls, text: str) -> "EffectiveLengthTable":
        table = cls()
        for line_number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if len(parts) != 3:
                raise ResfoParsingError(
                    f"Malformed effective-length table at line {line_number}: "
                    f"expected 'record field length', got {line!r}"
                )
            try:
                record_index, field_index, length = (int(part) for part in parts)
            except ValueError as exc:
                raise ResfoParsingError(
                    f"Malformed effective-length table at line {line_number}: "
                    f"non-integer row {line!r}"
                ) from exc
            table.add(record_index, field_index, length)
        return table

    def to_json(self) -> str:
        payload = {
            "format": _TABLE_FORMAT,
            "entries": [
                {
                    "record": record,
                    "field": field,
                    "effective_length": self._lengths[(record, field)],
                }
                for record, field in self._order
            ],
        }
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "EffectiveLengthTable":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ResfoParsingError(
                f"Malformed effective-length JSON table: {exc}"
            ) from exc
        if not isinstance(payload, dict) or payload.get("format") != _TABLE_FORMAT:
            raise ResfoParsingError("Not a resfo effective-length table JSON document")
        table = cls()
        for row in payload.get("entries", []):
            table.add(row["record"], row["field"], row["effective_length"])
        return table

    def write(self, path: Union[str, PathLike[str]]) -> None:
        Path(path).write_text(self.to_text(), encoding="utf-8")

    @classmethod
    def read(cls, path: Union[str, PathLike[str]]) -> "EffectiveLengthTable":
        return cls.from_text(Path(path).read_text(encoding="utf-8"))

    def correspondence_mismatches(
        self, records: Sequence["HandoverRecord"]
    ) -> List[str]:
        """
        Compare the registered rows against parsed character records.

        Returns a list of human readable discrepancies; an empty list
        means the table and the binary character members correspond
        one-to-one in record occurrence / field order.
        """
        mismatches: List[str] = []
        seen: set[tuple[int, int]] = set()
        cell_count = 0
        for record in records:
            for cell in record.cells:
                cell_count += 1
                key = (record.record_index, cell.field_index)
                seen.add(key)
                registered = self._lengths.get(key)
                if registered is None:
                    mismatches.append(
                        f"Missing length-table row for record {record.record_index} "
                        f"field {cell.field_index}"
                    )
                elif registered != cell.effective_length:
                    mismatches.append(
                        f"Length mismatch for record {record.record_index} "
                        f"field {cell.field_index}: table says {registered}, "
                        f"parsed effective length is {cell.effective_length}"
                    )
                elif cell.binary[registered:] != b" " * (cell.width - registered):
                    mismatches.append(
                        f"Record {record.record_index} field {cell.field_index}: "
                        "binary member is not space padded after the registered "
                        "effective length"
                    )
        mismatches.extend(
            f"Length-table row for record {record} field {field_no} has no "
            "matching binary character member"
            for record, field_no in self._order
            if (record, field_no) not in seen
        )
        if len(self) != cell_count:
            mismatches.append(
                f"Table has {len(self)} rows but the volume contains {cell_count} "
                "binary character members"
            )
        return mismatches


def write_length_table(
    path: Union[str, PathLike[str]], table: EffectiveLengthTable
) -> None:
    """Write an :class:`EffectiveLengthTable` sidecar text file."""
    table.write(path)


def read_length_table(path: Union[str, PathLike[str]]) -> EffectiveLengthTable:
    """Read an :class:`EffectiveLengthTable` sidecar text file."""
    return EffectiveLengthTable.read(path)


# ---------------------------------------------------------------------------
# Manifest (交割单) with approved record starts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordAnchor:
    """Approved position of one record occurrence in the delivered volume."""

    record_index: int
    start_offset: int
    keyword: Optional[str] = None
    count: Optional[int] = None
    type: Optional[str] = None


class HandoverManifest:
    """
    The approved delivery sheet (交割单): the true record count and the
    approved start offset of every record occurrence.

    During recovery after a damaged record the parser may only re-align
    at the approved start of the following record; it must not scan for
    keyword-looking lines inside the damaged value.
    """

    def __init__(
        self,
        record_count: int,
        anchors: Optional[Iterable[RecordAnchor]] = None,
    ) -> None:
        self.record_count = int(record_count)
        self._anchors: dict[int, RecordAnchor] = {}
        self._order: list[int] = []
        for anchor in anchors or ():
            self.add_anchor(anchor)

    def add_anchor(self, anchor: RecordAnchor) -> None:
        index = int(anchor.record_index)
        if index in self._anchors:
            raise ValueError(f"Duplicate manifest anchor for record {index}")
        self._anchors[index] = anchor
        self._order.append(index)

    @classmethod
    def from_records(cls, records: Sequence["HandoverRecord"]) -> "HandoverManifest":
        return cls(
            len(records),
            [
                RecordAnchor(
                    record_index=record.record_index,
                    start_offset=record.start_offset,
                    keyword=record.keyword,
                    count=record.count,
                    type=record.type.decode("ascii", errors="replace"),
                )
                for record in records
            ],
        )

    @classmethod
    def from_starts(
        cls,
        starts: Sequence[int],
        *,
        keywords: Optional[Sequence[Optional[str]]] = None,
        counts: Optional[Sequence[Optional[int]]] = None,
        types: Optional[Sequence[Optional[Union[str, bytes]]]] = None,
    ) -> "HandoverManifest":
        anchors: List[RecordAnchor] = []
        for position, start in enumerate(starts):
            index = position + 1
            type_value = types[position] if types is not None else None
            if isinstance(type_value, bytes):
                type_value = type_value.decode("ascii", errors="replace")
            anchors.append(
                RecordAnchor(
                    record_index=index,
                    start_offset=int(start),
                    keyword=keywords[position] if keywords is not None else None,
                    count=counts[position] if counts is not None else None,
                    type=type_value,
                )
            )
        return cls(len(starts), anchors)

    def anchor(self, record_index: int) -> RecordAnchor:
        return self._anchors[int(record_index)]

    def start_offset(self, record_index: int) -> Optional[int]:
        anchor = self._anchors.get(int(record_index))
        return anchor.start_offset if anchor is not None else None

    def next_start_offset(self, record_index: int) -> Optional[int]:
        """Approved start of the record following ``record_index``."""
        return self.start_offset(int(record_index) + 1)

    def anchors(self) -> List[RecordAnchor]:
        return [self._anchors[index] for index in self._order]

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": _MANIFEST_FORMAT,
            "record_count": self.record_count,
            "anchors": [
                {
                    "record": anchor.record_index,
                    "start_offset": anchor.start_offset,
                    "keyword": anchor.keyword,
                    "count": anchor.count,
                    "type": anchor.type,
                }
                for anchor in self.anchors()
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "HandoverManifest":
        if not isinstance(payload, dict) or payload.get("format") != _MANIFEST_FORMAT:
            raise ResfoParsingError("Not a resfo handover manifest document")
        anchors = [
            RecordAnchor(
                record_index=int(row["record"]),
                start_offset=int(row["start_offset"]),
                keyword=row.get("keyword"),
                count=row.get("count"),
                type=row.get("type"),
            )
            for row in payload.get("anchors", [])
        ]
        return cls(int(payload.get("record_count", len(anchors))), anchors)

    @classmethod
    def from_json(cls, text: str) -> "HandoverManifest":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ResfoParsingError(f"Malformed handover manifest JSON: {exc}") from exc
        return cls.from_dict(payload)

    def write(self, path: Union[str, PathLike[str]]) -> None:
        Path(path).write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def read(cls, path: Union[str, PathLike[str]]) -> "HandoverManifest":
        return cls.from_json(Path(path).read_text(encoding="utf-8"))


def write_manifest(path: Union[str, PathLike[str]], manifest: HandoverManifest) -> None:
    """Write an approved :class:`HandoverManifest` sidecar JSON file."""
    manifest.write(path)


def read_manifest(path: Union[str, PathLike[str]]) -> HandoverManifest:
    """Read an approved :class:`HandoverManifest` sidecar JSON file."""
    return HandoverManifest.read(path)


# ---------------------------------------------------------------------------
# Parsed records and volume
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HandoverCell:
    """One decoded character cell with its binary product and length."""

    field_index: int
    value: str
    effective_length: int
    width: int
    binary: bytes


@dataclass
class HandoverRecord:
    """
    One parsed RES record (entry) in a handover volume.

    For character records ``cells`` holds the per-cell decoded value,
    effective length and declared-width binary member, and ``array`` is
    the corresponding numpy ``|S{width}`` array of space-padded members.
    For non-character records ``array`` mirrors :func:`resfo.read` and
    ``cells`` is empty.
    """

    record_index: int
    keyword: str
    type: bytes
    count: int
    start_offset: int
    end_offset: int
    array: Any
    cells: List[HandoverCell] = field(default_factory=list)

    @property
    def values(self) -> List[str]:
        return [cell.value for cell in self.cells]

    @property
    def effective_lengths(self) -> List[int]:
        return [cell.effective_length for cell in self.cells]

    @property
    def width(self) -> Optional[int]:
        return res_types.character_width(self.type)

    @property
    def binary_array(self) -> Optional[np.ndarray]:
        if self.cells:
            return self.array
        return None


@dataclass
class DamageEvent:
    """Record damage encountered and the manifest-aligned recovery taken."""

    record_index: int
    error: ResfoParsingError
    failed_at_offset: Optional[int]
    resumed_at_offset: Optional[int]
    resumed_record_index: Optional[int]


@dataclass
class HandoverVolume:
    """The complete parsed handover volume plus its length register."""

    records: List[HandoverRecord]
    length_table: EffectiveLengthTable
    manifest: HandoverManifest
    events: List[DamageEvent] = field(default_factory=list)

    @property
    def record_count(self) -> int:
        return len(self.records)

    def all_binary_members(self) -> List[bytes]:
        """All character binary members in record/field occurrence order."""
        return [cell.binary for record in self.records for cell in record.cells]

    def to_text(self) -> str:
        return write_handover_text(self.records)

    def write_text(self, stream: IO[str]) -> None:
        write_handover_text(self.records, stream)

    def verify(
        self,
        length_table: Optional[EffectiveLengthTable] = None,
        manifest: Optional[HandoverManifest] = None,
    ) -> "VerificationReport":
        return build_verification_report(
            self,
            length_table=length_table or self.length_table,
            manifest=manifest or self.manifest,
        )


@dataclass
class VerificationReport:
    """Result of reopening and certifying a delivery."""

    ok: bool
    record_count: int
    expected_record_count: Optional[int]
    table_rows: int
    binary_members: int
    mismatches: List[str]
    errors: List[str]
    events: List[DamageEvent] = field(default_factory=list)


def parse_record(cursor: CharCursor, record_index: int) -> HandoverRecord:
    """Parse one record starting at the cursor's current whitespace."""
    start_position = cursor.position()
    keyword = read_quoted_field(cursor, record_index=record_index, value_index=None)
    count = read_count(cursor, record_index)
    type_text = read_quoted_field(cursor, record_index=record_index, value_index=None)
    try:
        res_type = type_text.encode("ascii")
    except UnicodeEncodeError as exc:
        raise _field_error(
            "bad_type",
            record_index=record_index,
            value_index=None,
            position=start_position,
            detail=f"Type declaration {type_text!r} is not ASCII.",
        ) from exc

    cells: List[HandoverCell] = []
    if res_type == b"MESS":
        array: Any = res_types.MESS
    else:
        width = res_types.character_width(res_type)
        if width is not None:
            binaries: List[bytes] = []
            for field_index in range(1, count + 1):
                value = read_quoted_field(
                    cursor,
                    record_index=record_index,
                    value_index=field_index,
                    width=width,
                )
                effective_length = len(value.encode("ascii"))
                binary_member = character_member_bytes(value, width)
                binaries.append(binary_member)
                cells.append(
                    HandoverCell(
                        field_index=field_index,
                        value=value,
                        effective_length=effective_length,
                        width=width,
                        binary=binary_member,
                    )
                )
            array = (
                np.asarray(binaries, dtype=f"|S{width}")
                if binaries
                else np.empty(0, dtype=f"|S{width}")
            )
        elif res_type == b"LOGI":
            array = np.array(
                [
                    read_logical_value(
                        cursor, record_index=record_index, value_index=index
                    )
                    for index in range(1, count + 1)
                ],
                dtype=bool,
            )
        else:
            words = [
                read_numeric_value(cursor, record_index=record_index, value_index=index)
                for index in range(1, count + 1)
            ]
            array = np.array(words, dtype=res_types.to_np_type(res_type))

    end_position = cursor.position()
    return HandoverRecord(
        record_index=record_index,
        keyword=keyword,
        type=res_type,
        count=count,
        start_offset=start_position.offset,
        end_offset=end_position.offset,
        array=array,
        cells=cells,
    )


def _parse_cursor(
    cursor: CharCursor,
    *,
    manifest: Optional[HandoverManifest],
    recovery: bool,
) -> HandoverVolume:
    records: List[HandoverRecord] = []
    table = EffectiveLengthTable()
    events: List[DamageEvent] = []
    record_index = 0

    while True:
        skip_whitespace(cursor)
        if not cursor.peek():
            break
        record_index += 1
        try:
            record = parse_record(cursor, record_index)
        except ResfoParsingError as error:
            if getattr(error, "record_index", None) is None:
                error.record_index = record_index  # type: ignore[attr-defined]
            failed_offset = (
                error.position.offset  # type: ignore[attr-defined]
                if isinstance(error, ResfoFieldError) and error.position is not None
                else cursor.offset
            )
            if not recovery or manifest is None:
                raise
            target = manifest.next_start_offset(record_index)
            events.append(
                DamageEvent(
                    record_index=record_index,
                    error=error,
                    failed_at_offset=failed_offset,
                    resumed_at_offset=target,
                    resumed_record_index=record_index + 1
                    if target is not None
                    else None,
                )
            )
            if target is None:
                break
            # Recovery uses only the manifest-approved next-record start.
            # Keyword-looking lines inside the damaged value are ignored.
            cursor.skip_to_offset(target)
            continue

        records.append(record)
        for cell in record.cells:
            table.add(record.record_index, cell.field_index, cell.effective_length)

    approved_manifest = (
        manifest if manifest is not None else HandoverManifest.from_records(records)
    )
    return HandoverVolume(
        records=records,
        length_table=table,
        manifest=approved_manifest,
        events=events,
    )


def parse_handover(
    source: Union[str, IO[str], Iterable[str], CharCursor],
    *,
    manifest: Optional[HandoverManifest] = None,
    recovery: bool = False,
) -> HandoverVolume:
    """
    Parse a handover volume from a literal text string, an open text
    stream or an iterable of text chunks.

    The same legal stream fed with different chunkings yields identical
    record offsets, effective lengths and binary character products.

    :param source: Text, text stream or chunk iterable. A plain ``str``
        is treated as the volume text (use :func:`read_handover` for a
        filename).
    :param manifest: Approved delivery manifest enabling offset-based
        recovery.
    :param recovery: When ``True`` and a manifest is given, a damaged
        record is skipped and parsing resumes at the manifest-approved
        start of the following record. Otherwise errors propagate with
        record/value/source context.
    """
    cursor = cursor_from_source(source)
    return _parse_cursor(cursor, manifest=manifest, recovery=recovery)


def parse_handover_text(
    text: str,
    *,
    manifest: Optional[HandoverManifest] = None,
    recovery: bool = False,
) -> HandoverVolume:
    """Parse a complete handover volume given as one text string."""
    return parse_handover(text, manifest=manifest, recovery=recovery)


def parse_handover_chunks(
    chunks: Iterable[Union[str, bytes]],
    *,
    manifest: Optional[HandoverManifest] = None,
    recovery: bool = False,
) -> HandoverVolume:
    """
    Parse a handover volume delivered as an iterable of text chunks.

    Quote runs split across chunk boundaries are handled by the cursor;
    chunking does not affect offsets, lengths or binary products.
    """
    return parse_handover(chunks, manifest=manifest, recovery=recovery)


def read_handover(
    filelike: Union[str, PathLike[str], IO[str]],
    *,
    manifest: Optional[HandoverManifest] = None,
    recovery: bool = False,
) -> HandoverVolume:
    """
    Read a handover volume from a filename/path or an open text stream.

    Paths are opened in text mode. Streams are used as given.
    """
    if isinstance(filelike, (str, PathLike)):
        with open(filelike, "r", encoding="utf-8") as stream:
            return parse_handover(stream, manifest=manifest, recovery=recovery)
    return parse_handover(filelike, manifest=manifest, recovery=recovery)


def iter_handover_records(
    source: Union[str, IO[str], Iterable[str], CharCursor],
) -> Iterator[HandoverRecord]:
    """
    Iterate the records of a handover volume without building the
    aggregate table/volume object.
    """
    cursor = cursor_from_source(source)
    record_index = 0
    while True:
        skip_whitespace(cursor)
        if not cursor.peek():
            return
        record_index += 1
        yield parse_record(cursor, record_index)


class HandoverReader:
    """
    Class-style reader for a factory handover volume.

    Wraps :func:`parse_handover` and accepts the same sources: a literal
    text string, an open text stream or an iterable of text/bytes chunks.

    >>> volume = HandoverReader(
    ...     "'WELLNAME' 4 'C008' 'O''BRIEN' '' 'A''' 'B '"
    ... ).read()
    >>> volume.records[0].values
    ["O'BRIEN", '', "A'", 'B ']
    """

    def __init__(
        self,
        source: Union[str, IO[str], Iterable[Union[str, bytes]], CharCursor],
        *,
        manifest: Optional[HandoverManifest] = None,
        recovery: bool = False,
    ) -> None:
        self._source = source
        self._manifest = manifest
        self._recovery = recovery

    def read(self) -> HandoverVolume:
        """Parse the whole volume into a :class:`HandoverVolume`."""
        return parse_handover(
            self._source, manifest=self._manifest, recovery=self._recovery
        )

    def records(self) -> Iterator[HandoverRecord]:
        """Iterate the records of the volume (one pass over the source)."""
        return iter_handover_records(self._source)

    def __iter__(self) -> Iterator[HandoverRecord]:
        return self.records()


def recover_handover(
    source: Union[str, PathLike[str], IO[str], Iterable[str]],
    manifest: HandoverManifest,
) -> HandoverVolume:
    """
    Parse a delivery with manifest-driven damage recovery.

    Confirmed preceding records are kept; when record ``k`` is damaged
    parsing resumes exclusively at the manifest-approved start of record
    ``k+1``. A line resembling a new keyword inside the damaged value is
    never used as a recovery point. The returned volume carries
    :attr:`HandoverVolume.events` describing every damage and resume.

    A ``str``/path-like source is opened as a filename (as in
    :func:`read_handover`); literal text with recovery should use
    :func:`parse_handover_text` with ``recovery=True`` and a manifest.
    """
    if isinstance(source, (str, PathLike)):
        return read_handover(source, manifest=manifest, recovery=True)
    return parse_handover(source, manifest=manifest, recovery=True)


# ---------------------------------------------------------------------------
# Writing with the same convention
# ---------------------------------------------------------------------------


def format_handover_record(
    keyword: str,
    values: Sequence[str],
    res_type: Union[bytes, str] = b"C008",
) -> str:
    """
    Render one record line using the doubled-quote convention.

    Effective cell content is written verbatim (trailing business spaces
    included); no width padding is inserted into the text because the
    declared width lives in the type declaration and the binary product.
    """
    if "'" in keyword:
        raise ResfoWriteError('keywords in formatted files cannot contain "\'"')
    type_text = (
        res_type.decode("ascii") if isinstance(res_type, bytes) else str(res_type)
    )
    header = f"'{keyword.ljust(8)}' {len(values)} '{type_text.ljust(4)}'"
    cells = "".join(f" {quote_field(value)}" for value in values)
    return f" {header}{cells}"


def write_handover_text(
    records: Sequence[
        Union[HandoverRecord, tuple[str, Sequence[str], Union[bytes, str]]]
    ],
    stream: Optional[IO[str]] = None,
) -> Optional[str]:
    """
    Write handover records as re-readable convention text.

    Accepts :class:`HandoverRecord` objects or ``(keyword, values, type)``
    tuples. With ``stream`` given the text is written to it and ``None``
    is returned; otherwise the complete text is returned.
    """
    lines: List[str] = []
    for record in records:
        if isinstance(record, HandoverRecord):
            lines.append(
                format_handover_record(record.keyword, record.values, record.type)
            )
        else:
            keyword, values, res_type = record
            lines.append(format_handover_record(keyword, values, res_type))
    text = "\n".join(lines)
    if lines:
        text += "\n"
    if stream is not None:
        stream.write(text)
        return None
    return text


def write_handover(
    filelike: Union[str, PathLike[str], IO[str]],
    records: Sequence[
        Union[HandoverRecord, tuple[str, Sequence[str], Union[bytes, str]]]
    ],
) -> None:
    """Write handover convention text to a path or open text stream."""
    if isinstance(filelike, (str, PathLike)):
        with open(filelike, "w", encoding="utf-8") as stream:
            write_handover_text(records, stream)
    else:
        write_handover_text(records, filelike)


# ---------------------------------------------------------------------------
# Reopen verification and binary receiving-library bridge
# ---------------------------------------------------------------------------


def build_verification_report(
    volume: HandoverVolume,
    *,
    length_table: Optional[EffectiveLengthTable] = None,
    manifest: Optional[HandoverManifest] = None,
) -> VerificationReport:
    """Certify a parsed volume against a length table and manifest."""
    mismatches: List[str] = []
    if manifest is not None:
        if manifest.record_count != volume.record_count:
            mismatches.append(
                f"True record count {volume.record_count} does not match the "
                f"approved manifest record count {manifest.record_count}"
            )
        for record in volume.records:
            approved_offset = manifest.start_offset(record.record_index)
            if approved_offset is not None and approved_offset != record.start_offset:
                mismatches.append(
                    f"Record {record.record_index} starts at offset "
                    f"{record.start_offset} but the manifest approves "
                    f"{approved_offset}"
                )

    table = length_table if length_table is not None else volume.length_table
    mismatches.extend(table.correspondence_mismatches(volume.records))

    return VerificationReport(
        ok=not mismatches,
        record_count=volume.record_count,
        expected_record_count=manifest.record_count if manifest is not None else None,
        table_rows=len(table),
        binary_members=sum(len(record.cells) for record in volume.records),
        mismatches=mismatches,
        errors=[],
        events=volume.events,
    )


def verify_handover_text(
    text: str,
    *,
    length_table: Optional[EffectiveLengthTable] = None,
    manifest: Optional[HandoverManifest] = None,
) -> VerificationReport:
    """Reopen and certify a handover volume given as literal text."""
    try:
        volume = parse_handover_text(text)
    except ResfoParsingError as error:
        return VerificationReport(
            ok=False,
            record_count=0,
            expected_record_count=manifest.record_count
            if manifest is not None
            else None,
            table_rows=len(length_table) if length_table is not None else 0,
            binary_members=0,
            mismatches=[],
            errors=[str(error)],
        )
    return build_verification_report(
        volume, length_table=length_table, manifest=manifest
    )


def verify_handover_file(
    path: Union[str, PathLike[str]],
    *,
    length_table: Optional[EffectiveLengthTable] = None,
    manifest: Optional[HandoverManifest] = None,
) -> VerificationReport:
    """Reopen and certify a handover volume file."""
    try:
        volume = read_handover(path)
    except ResfoParsingError as error:
        return VerificationReport(
            ok=False,
            record_count=0,
            expected_record_count=manifest.record_count
            if manifest is not None
            else None,
            table_rows=len(length_table) if length_table is not None else 0,
            binary_members=0,
            mismatches=[],
            errors=[str(error)],
        )
    return build_verification_report(
        volume, length_table=length_table, manifest=manifest
    )


def verify_delivery(
    source: Union[str, IO[str], Iterable[str], CharCursor],
    *,
    length_table: Optional[EffectiveLengthTable] = None,
    manifest: Optional[HandoverManifest] = None,
) -> VerificationReport:
    """
    Reopen a delivery from literal text, a text stream or chunk iterable
    and certify it against the true record count, the approved manifest
    anchors and the attached effective-length table.

    For a filename/path use :func:`verify_handover_file` or
    :func:`reopen_and_verify`. The length table is matched one-to-one
    with the binary character members; old values are never guessed
    from tail padding bytes.
    """
    try:
        volume = parse_handover(source)
    except ResfoParsingError as error:
        return VerificationReport(
            ok=False,
            record_count=0,
            expected_record_count=manifest.record_count
            if manifest is not None
            else None,
            table_rows=len(length_table) if length_table is not None else 0,
            binary_members=0,
            mismatches=[],
            errors=[str(error)],
        )
    return build_verification_report(
        volume, length_table=length_table, manifest=manifest
    )


def reopen_and_verify(
    source: Union[str, PathLike[str], IO[str], Iterable[str]],
    *,
    table_path: Optional[Union[str, PathLike[str]]] = None,
    manifest_path: Optional[Union[str, PathLike[str]]] = None,
    length_table: Optional[EffectiveLengthTable] = None,
    manifest: Optional[HandoverManifest] = None,
) -> VerificationReport:
    """
    Reopen a delivery from a volume path (or literal text/stream/chunks)
    plus optional sidecar effective-length table and manifest files and
    run certification.
    """
    if table_path is not None and length_table is None:
        length_table = read_length_table(table_path)
    if manifest_path is not None and manifest is None:
        manifest = read_manifest(manifest_path)
    if isinstance(source, (str, PathLike)):
        if isinstance(source, str) and not Path(source).exists():
            return verify_handover_text(
                source, length_table=length_table, manifest=manifest
            )
        return verify_handover_file(
            source, length_table=length_table, manifest=manifest
        )
    return verify_delivery(source, length_table=length_table, manifest=manifest)


def handover_to_unformatted_bytes(
    volume: Union[HandoverVolume, Sequence[HandoverRecord]],
) -> bytes:
    """
    Hand the parsed character records to the receiving library as a
    binary unformatted RES volume: each character member keeps its
    declared width with right-hand space padding.

    This bridges the convention text to the existing binary writer
    (``resfo.write(..., Format.UNFORMATTED)``) without loss of the
    significant business spaces.
    """
    # Lazy imports keep the handover module importable during the
    # package's own __init__ sequence and avoid an import cycle.
    from resfo.format import Format  # noqa: PLC0415
    from resfo.write import write as resfo_write  # noqa: PLC0415

    records = volume.records if isinstance(volume, HandoverVolume) else list(volume)
    entries = [(record.keyword, record.binary_array) for record in records]
    buffer = io.BytesIO()
    resfo_write(buffer, entries, fileformat=Format.UNFORMATTED)
    return buffer.getvalue()
