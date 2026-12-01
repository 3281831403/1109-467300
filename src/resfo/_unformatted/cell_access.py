"""
Core lazy cell lookup for unformatted res files.

The regular ``read_array`` path materializes a whole array, which is
impossible for arrays around ``2**31`` elements (a ``DOUB`` array of
``2**31`` elements is 16 GiB).  This module locates the single Fortran
group containing a zero-based index from the fixed group geometry,
verifies that group's head/tail markers and decodes only the requested
element.  The public facade is :mod:`resfo.cells`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

from resfo._unformatted.common import group_len, item_size
from resfo.errors import ResfoParsingError
from resfo.types import to_np_type

#: Marker/validation status carried by :class:`CellResult.ok`.
CELL_OK = "ok"
CELL_GROUP_INVALID = "group_marker_mismatch"


@dataclass(frozen=True)
class CellResult:
    """
    The answer to a single indexed cell query.

    On success ``ok`` is true and ``value`` is the decoded element as a
    native Python scalar (``float`` for ``DOUB``, ``int`` for
    ``INTE``/``LOGI``, ``bytes`` for character types).  When the touched
    group's head/tail markers do not agree with the group geometry,
    ``ok`` is false, ``value`` is ``None`` and ``error`` describes the
    validation failure; the marker and offset fields still contain the
    evidence read from the real bytes.
    """

    keyword: str
    """The keyword of the record the cell belongs to."""
    occurrence: int
    """Zero-based occurrence of this keyword among the file's records."""
    index: int
    """Zero-based element index inside the record."""
    ok: bool = True
    """Whether the touched group verified and the value was decoded."""
    value: Any = None
    """The decoded cell value when :attr:`ok` is true."""
    error: Optional[str] = None
    """Description of the group validation failure when not ok."""

    record_start: Optional[int] = None
    """Absolute stream offset where the record's first marker starts."""
    length: Optional[int] = None
    """Total element count of the record (X231 combined length)."""
    type: Optional[bytes] = None
    """The record's element type, e.g. ``b"DOUB"``."""

    group: Optional[int] = None
    """Zero-based index of the Fortran group containing the cell."""
    group_element_count: Optional[int] = None
    """Number of elements actually stored in that group."""

    element_offset: Optional[int] = None
    """Absolute offset of the requested element's first data byte."""
    raw_bytes: Optional[bytes] = None
    """The raw encoded bytes of the requested element."""

    group_head_offset: Optional[int] = None
    """Absolute offset of the group's head marker."""
    group_data_offset: Optional[int] = None
    """Absolute offset of the group's first data byte."""
    group_tail_offset: Optional[int] = None
    """Absolute offset of the group's tail marker."""
    expected_marker: Optional[int] = None
    """Marker value expected from the group's data byte count."""
    head_marker: Optional[int] = None
    """Marker value actually read at :attr:`group_head_offset`."""
    tail_marker: Optional[int] = None
    """Marker value actually read at :attr:`group_tail_offset`."""
    bytes_served: int = 0
    """Payload bytes read for this query (markers plus the element)."""

    @property
    def byte_offset(self) -> Optional[int]:
        """Alias for :attr:`element_offset`, the real byte position."""
        return self.element_offset

    @property
    def position(self) -> Optional[int]:
        """Alias for :attr:`element_offset`."""
        return self.element_offset

    @property
    def verified(self) -> bool:
        """True when the group markers checked and the value is present."""
        return self.ok

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly representation (raw bytes rendered as hex)."""
        return {
            "keyword": self.keyword,
            "occurrence": self.occurrence,
            "index": self.index,
            "ok": self.ok,
            "value": self.value,
            "error": self.error,
            "record_start": self.record_start,
            "length": self.length,
            "type": self.type.decode("ascii") if self.type is not None else None,
            "group": self.group,
            "group_element_count": self.group_element_count,
            "element_offset": self.element_offset,
            "raw_bytes_hex": self.raw_bytes.hex()
            if self.raw_bytes is not None
            else None,
            "group_head_offset": self.group_head_offset,
            "group_data_offset": self.group_data_offset,
            "group_tail_offset": self.group_tail_offset,
            "expected_marker": self.expected_marker,
            "head_marker": self.head_marker,
            "tail_marker": self.tail_marker,
            "bytes_served": self.bytes_served,
        }


@dataclass(frozen=True)
class CellQuery:
    """A requested cell: keyword, zero-based index and occurrence."""

    keyword: str
    index: int
    occurrence: int = 0


def read_exact_at(stream: Any, offset: int, size: int) -> bytes:
    """Seek to ``offset`` and read exactly ``size`` bytes."""
    stream.seek(offset)
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    data = b"".join(chunks)
    if len(data) != size:
        raise ResfoParsingError(
            f"Could not read {size} bytes at byte position {offset}: "
            f"reached end-of-file after {len(data)} bytes"
        )
    return data


def decode_cell_value(type_keyword: bytes, raw: bytes) -> Any:
    """Decode one encoded element according to its res type."""
    np_type = to_np_type(type_keyword)
    if np_type is None:
        raise ResfoParsingError(f"Unknown item type {type_keyword!r}")
    decoded = np.frombuffer(raw, dtype=np_type)
    if type_keyword == b"LOGI":
        return bool(decoded.astype(np.bool_)[0])
    return decoded[0].item()


def read_cell_from_entry(entry: Any, index: int, *, occurrence: int = 0) -> CellResult:
    """
    Read one cell from a parsed unformatted array entry.

    :param entry: A
        :class:`~resfo._unformatted.read.UnformattedResArray`.
    :param index: Zero-based element index inside the record.
    :param occurrence: Zero-based occurrence of the keyword in the file
        (the entry itself does not know it).
    :returns: A :class:`CellResult` with the value or the touched
        group's validation failure and byte-position evidence.
    :raises IndexError: If ``index`` is outside the record length.
    """
    keyword = entry.read_keyword()
    type_keyword = entry.read_type()
    length = entry.read_length()

    if isinstance(index, bool) or not isinstance(index, int):
        raise TypeError(f"cell index must be an integer, got {type(index)!r}")
    if index < 0 or index >= length:
        raise IndexError(
            f"cell index {index} is out of range for keyword {keyword!r} "
            f"with {length} elements (valid indices 0..{length - 1})"
        )

    if entry._data_start is None:
        entry._read()
    data_start = entry._data_start
    assert data_start is not None

    g_len = group_len(type_keyword)
    item_bytes = item_size(type_keyword)
    if item_bytes is None:
        raise ResfoParsingError(f"Unknown item type {type_keyword!r}")

    group = index // g_len
    within_group = index - group * g_len
    group_element_count = min(g_len, length - group * g_len)
    group_data_bytes = group_element_count * item_bytes

    # Every group preceding `group` is a full g_len-element group, so
    # its position follows a fixed stride of 8 marker bytes plus the
    # full group's data bytes.
    group_stride = g_len * item_bytes + 8
    group_head_offset = data_start + group * group_stride
    group_data_offset = group_head_offset + 4
    group_tail_offset = group_data_offset + group_data_bytes
    element_offset = group_data_offset + within_group * item_bytes

    stream = entry.stream
    saved_position = stream.tell()
    bytes_served = 0
    try:
        head_raw = read_exact_at(stream, group_head_offset, 4)
        tail_raw = read_exact_at(stream, group_tail_offset, 4)
        bytes_served += len(head_raw) + len(tail_raw)
        head_marker = int.from_bytes(head_raw, byteorder="big", signed=True)
        tail_marker = int.from_bytes(tail_raw, byteorder="big", signed=True)

        evidence: dict[str, Any] = {
            "keyword": keyword,
            "occurrence": occurrence,
            "index": index,
            "record_start": entry.start,
            "length": length,
            "type": type_keyword,
            "group": group,
            "group_element_count": group_element_count,
            "element_offset": element_offset,
            "group_head_offset": group_head_offset,
            "group_data_offset": group_data_offset,
            "group_tail_offset": group_tail_offset,
            "expected_marker": group_data_bytes,
            "head_marker": head_marker,
            "tail_marker": tail_marker,
            "bytes_served": bytes_served,
        }

        if head_marker != group_data_bytes or tail_marker != group_data_bytes:
            problems = []
            if head_marker != group_data_bytes:
                problems.append(
                    f"head marker at offset {group_head_offset} is "
                    f"{head_marker}, expected {group_data_bytes}"
                )
            if tail_marker != group_data_bytes:
                problems.append(
                    f"tail marker at offset {group_tail_offset} is "
                    f"{tail_marker}, expected {group_data_bytes}"
                )
            return CellResult(
                **evidence,
                ok=False,
                value=None,
                error=(
                    f"group {group} of keyword {keyword!r} (occurrence "
                    f"{occurrence}) failed marker validation: " + "; ".join(problems)
                ),
            )

        raw = read_exact_at(stream, element_offset, item_bytes)
        bytes_served += len(raw)
        evidence["bytes_served"] = bytes_served
        value = decode_cell_value(type_keyword, raw)
        return CellResult(**evidence, ok=True, value=value, raw_bytes=raw)
    finally:
        stream.seek(saved_position)
