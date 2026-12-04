"""
Evidence-backed browsing of nested (inner) ZIP volumes.

A quarterly outer volume (外卷) carries whole shard ZIP artifacts as
its entries (for example ``raw.zip`` and ``packed.zip``).  Cold-storage
handover does not open the whole outer file: it approves only a few
original byte ranges ("windows").  This module turns those grants into
an independent :class:`zipp.Path` browser for every inner volume (内卷)
that the evidence supports, while keeping every offset's coordinate
space explicit:

* outer physical offsets (外卷物理位置) index bytes of the outer file;
* inner logical offsets (内卷逻辑偏移) index the inner image -- either
  a stored entry mapped linearly onto outer bytes, or the bytes produced
  by decompressing a Deflate outer entry.

The two outer entry encodings are handled differently and must not be
conflated:

* ``stored`` outer entry: inner offset ``p`` maps to outer physical
  ``data_start + p``.  Approved windows can therefore back a sparse,
  read-on-demand :class:`zipfile.ZipFile` over a coordinate-mapping
  reader; unapproved members (such as an unnamed large member) are
  listed from the central directory but never read.
* ordinary ``Deflate`` outer entry: inner offsets have no linear
  relationship to outer physical offsets.  With only the outer central
  directory and late compressed-body segments the inner volume stays
  :data:`SEALED`; once the whole compressed body is granted it is
  decompressed normally into an independent inner image and browsed
  with ordinary :class:`zipp.Path` semantics.

Every read through a :class:`GrantedBytes` source is checked against the
:class:`RangeGrant` and recorded in an audit trail, so catalog entries,
statuses and provenance can be re-checked independently for each outer
entry and each original inner member number (the ``infolist()`` index).

Ordinary single-layer ``zipp.Path`` usage is unaffected by this module.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import os
import struct
import zipfile
import zlib
from collections.abc import Iterable, Sequence
from typing import Any, BinaryIO, Optional

from . import Path as _Path

__all__ = [
    # coordinate spaces
    'OUTER_PHYSICAL',
    'INNER_LOGICAL',
    # range kinds
    'KIND_OUTER_CENTRAL_DIRECTORY',
    'KIND_OUTER_LOCAL_HEADER',
    'KIND_INNER_TAIL_DIRECTORY',
    'KIND_INNER_MEMBER_WINDOW',
    'KIND_OUTER_BODY',
    'KIND_OUTER_BODY_TAIL',
    # member / inner volume statuses
    'AVAILABLE',
    'DIRECTORY_ONLY',
    'HEADER_ONLY',
    'SEALED',
    'EVIDENCE_INCOMPLETE',
    'MODE_WINDOWED_STORED',
    'MODE_DEFLATED_IMAGE',
    'MODE_SEALED_DEFLATED',
    'MODE_UNAVAILABLE',
    # exceptions
    'NestedZipError',
    'RangeNotGranted',
    'InnerNotAvailable',
    # core objects
    'ByteRange',
    'RangeGrant',
    'ReadEvent',
    'GrantedBytes',
    'LocalHeader',
    'CentralRecord',
    'OuterEntry',
    'InnerMember',
    'MemberEvidence',
    'MemberContent',
    'InnerVolume',
    'EntryCatalog',
    'VolumeCatalog',
    'NestedVolume',
    'survey_nested',
    'open_inner_path',
    'parse_local_header_bytes',
    'iter_central_directory',
]


# ZIP on-disk structures (fixed by the ZIP format; the same values live
# as private constants in the stdlib ``zipfile`` module).  Local literals
# keep the window parsers independent of private stdlib attributes.
_LFH_SIGNATURE = b'PK\x03\x04'
_CDH_SIGNATURE = b'PK\x01\x02'
_EOCD_SIGNATURE = b'PK\x05\x06'
_LFH_SIZE = 30
_CDH_SIZE = 46
_EOCD_SIZE = 22
_LFH_STRUCT = '<4s2B4HL2L2H'
_CDH_STRUCT = '<4s4B4HL2L5H2L'
_EOCD_STRUCT = '<4s4H2LH'
# Local header tuple indices for _LFH_STRUCT.
_LFH_FLAGS = 3
_LFH_METHOD = 4
_LFH_CRC = 7
_LFH_COMPRESSED_SIZE = 8
_LFH_UNCOMPRESSED_SIZE = 9
_LFH_NAME_LENGTH = 10
_LFH_EXTRA_LENGTH = 11
# Central directory tuple indices for _CDH_STRUCT.
_CDH_FLAGS = 5
_CDH_METHOD = 6
_CDH_CRC = 9
_CDH_COMPRESSED_SIZE = 10
_CDH_UNCOMPRESSED_SIZE = 11
_CDH_NAME_LENGTH = 12
_CDH_EXTRA_LENGTH = 13
_CDH_COMMENT_LENGTH = 14
_CDH_LOCAL_HEADER_OFFSET = 18
# EOCD tuple indices for _EOCD_STRUCT ('<4s4H2LH').
_EOCD_CD_SIZE = 5
_EOCD_CD_OFFSET = 6
_EOCD_COMMENT_SIZE = 7


# Coordinate spaces -------------------------------------------------------

OUTER_PHYSICAL = 'outer-physical'
"""Offsets are positions in the outer volume file (original bytes)."""

INNER_LOGICAL = 'inner-logical'
"""Offsets are positions in the independently browsed inner image."""


# Approved-range kinds -----------------------------------------------------

KIND_OUTER_CENTRAL_DIRECTORY = 'outer-central-directory'
"""Window holding the outer volume's central directory (外卷表)."""

KIND_OUTER_LOCAL_HEADER = 'outer-local-header'
"""Window holding one outer entry's local file header."""

KIND_INNER_TAIL_DIRECTORY = 'inner-tail-directory'
"""Outer window covering an inner ZIP's EOCD plus central directory."""

KIND_INNER_MEMBER_WINDOW = 'inner-member-window'
"""Outer window backing one inner member's real local header and bytes."""

KIND_OUTER_BODY = 'outer-entry-body'
"""Window covering an entire outer entry data span."""

KIND_OUTER_BODY_TAIL = 'outer-entry-body-tail'
"""A segment of an outer entry's compressed body (typically late)."""


# Statuses -----------------------------------------------------------------

AVAILABLE = 'available'
"""Directory and body evidence are present; the member can be re-read."""

DIRECTORY_ONLY = 'directory-only'
"""The member is known from the inner directory but no body is granted."""

HEADER_ONLY = 'header-only'
"""The inner local header is covered but the full member body is not."""

SEALED = 'sealed'
"""A Deflate outer entry cannot be turned into an inner volume yet."""

EVIDENCE_INCOMPLETE = 'evidence-incomplete'
"""A stored inner volume lacks the tail/directory windows needed to open."""

MODE_WINDOWED_STORED = 'windowed-stored'
"""Inner browser is a sparse mapped reader over granted outer windows."""

MODE_DEFLATED_IMAGE = 'deflated-image'
"""Outer Deflate body was fully granted and decompressed to an inner image."""

MODE_SEALED_DEFLATED = 'sealed-deflated'
"""Outer Deflate entry with only partial body grants; inner not browsable."""

MODE_UNAVAILABLE = 'unavailable'
"""The inner volume could not be evidenced from the current grant."""


# Exceptions ---------------------------------------------------------------


class NestedZipError(Exception):
    """Base class for nested-volume evidence and structure errors."""


class RangeNotGranted(PermissionError, NestedZipError):
    """A read requested outer bytes outside the approved :class:`RangeGrant`."""

    def __init__(
        self,
        offset: int,
        size: int,
        grant: Optional[RangeGrant] = None,
        *,
        layer: str = 'outer',
    ) -> None:
        self.offset = offset
        self.size = size
        self.layer = layer
        nearby: list[str] = []
        if grant is not None:
            nearby = [
                f'[{rng.start}, {rng.stop}){(" " + rng.label) if rng.label else ""}'
                for rng in grant.ranges
                if rng.stop > offset - 4096 and rng.start < offset + size + 4096
            ]
        detail = f'read at outer offset {offset} + {size} bytes ({layer}) is not covered by an approved range'
        if nearby:
            detail += '; nearby windows: ' + ', '.join(nearby)
        super().__init__(detail)


class InnerNotAvailable(NestedZipError):
    """The requested inner volume or member cannot be browsed with the grant."""


# Range model --------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ByteRange:
    """
    A half-open byte interval ``[start, stop)``.

    ``space`` records the coordinate system; grants handed over by cold
    storage are always :data:`OUTER_PHYSICAL`.  ``kind`` and ``label``
    carry the handover's evidence semantics (e.g. which structure the
    window proves).
    """

    start: int
    stop: int
    label: str = ''
    kind: str = 'approved-range'
    space: str = OUTER_PHYSICAL

    def __post_init__(self) -> None:
        if not isinstance(self.start, int) or not isinstance(self.stop, int):
            raise TypeError('ByteRange offsets must be integers')
        if self.stop < self.start:
            raise ValueError(
                f'ByteRange has negative length: [{self.start}, {self.stop})'
            )

    @property
    def length(self) -> int:
        return self.stop - self.start

    def contains(self, offset: int, size: int = 0) -> bool:
        """Return whether ``[offset, offset + size)`` lies inside this range."""
        return self.start <= offset and offset + max(size, 0) <= self.stop

    def overlaps(self, other: ByteRange) -> bool:
        return self.start < other.stop and other.start < self.stop

    def as_dict(self) -> dict[str, Any]:
        return {
            'start': self.start,
            'stop': self.stop,
            'length': self.length,
            'label': self.label,
            'kind': self.kind,
            'space': self.space,
        }


class RangeGrant:
    """
    The approved byte ranges of one outer volume access.

    Ranges may overlap or be disjoint; coverage is computed over their
    union.  The grant is the single authority for what the nested
    browser is allowed to read.
    """

    def __init__(self, ranges: Optional[Iterable[ByteRange]] = None) -> None:
        self._ranges: list[ByteRange] = list(ranges) if ranges is not None else []

    def add(self, rng: ByteRange) -> RangeGrant:
        self._ranges.append(rng)
        return self

    def extend(self, ranges: Iterable[ByteRange]) -> RangeGrant:
        self._ranges.extend(ranges)
        return self

    @property
    def ranges(self) -> tuple[ByteRange, ...]:
        return tuple(self._ranges)

    def of_kind(self, kind: str) -> tuple[ByteRange, ...]:
        return tuple(rng for rng in self._ranges if rng.kind == kind)

    def union(self, other: RangeGrant) -> RangeGrant:
        return RangeGrant(self._ranges + list(other.ranges))

    @classmethod
    def union_grants(cls, *grants: RangeGrant) -> RangeGrant:
        result = cls()
        for grant in grants:
            result.extend(grant.ranges)
        return result

    def _merged_intervals(self) -> list[list[int]]:
        intervals = sorted((rng.start, rng.stop) for rng in self._ranges)
        merged: list[list[int]] = []
        for start, stop in intervals:
            if not merged or start > merged[-1][1]:
                merged.append([start, stop])
            elif stop > merged[-1][1]:
                merged[-1][1] = stop
        return merged

    def covers(self, offset: int, size: int) -> bool:
        """Return whether the whole span is covered by the union of ranges."""
        if size is None or size <= 0:
            return True
        end = offset + size
        cursor = offset
        for start, stop in self._merged_intervals():
            if stop <= cursor:
                continue
            if start > cursor:
                return False
            cursor = stop
            if cursor >= end:
                return True
        return cursor >= end

    def windows_for(self, offset: int, size: int) -> tuple[ByteRange, ...]:
        """Return every granted window intersecting the requested span."""
        end = offset + max(size, 0)
        return tuple(
            rng for rng in self._ranges if rng.start < end and rng.stop > offset
        )

    def check(self, offset: int, size: int, *, layer: str = 'outer') -> None:
        if not self.covers(offset, size):
            raise RangeNotGranted(offset, size, self, layer=layer)


@dataclasses.dataclass
class ReadEvent:
    """One guarded read attempt, retained as audit evidence."""

    offset: int
    size: int
    layer: str
    allowed: bool
    windows: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            'offset': self.offset,
            'size': self.size,
            'layer': self.layer,
            'allowed': self.allowed,
            'windows': list(self.windows),
        }


# Guarded outer byte source ------------------------------------------------


class GrantedBytes:
    """
    A read-only view of an outer volume image where every read is
    enforced against a :class:`RangeGrant`.

    ``source`` may be a filesystem path, ``bytes``/``bytearray`` or a
    binary file-like object.  All reads (including structure probes) go
    through :meth:`read_at` and are appended to :attr:`audit`, which
    lets a verification show exactly which outer bytes a browse touched
    and prove that an unapproved member was never read.
    """

    def __init__(
        self,
        source: str | bytes | bytearray | os.PathLike[str] | BinaryIO,
        grant: RangeGrant,
        *,
        name: Optional[str] = None,
        audit: Optional[list[ReadEvent]] = None,
    ) -> None:
        self.grant = grant
        self.name = name
        self.audit: list[ReadEvent] = audit if audit is not None else []
        self._owned = False
        self._bytes: Optional[bytes] = None
        self._fh: Optional[BinaryIO] = None
        self._size: Optional[int] = None

        if isinstance(source, (str, os.PathLike)):
            path = os.fspath(source)
            self.name = name or os.path.basename(path)
            self._fh = open(path, 'rb')
            self._owned = True
            try:
                self._size = os.fstat(self._fh.fileno()).st_size
            except (OSError, AttributeError):
                self._size = None
        elif isinstance(source, (bytes, bytearray, memoryview)):
            self._bytes = bytes(source)
            self._size = len(self._bytes)
            self.name = name or '<bytes>'
        else:
            self._fh = source
            self.name = name or getattr(source, 'name', None) or '<file>'
            try:
                self._size = source.seek(0, io.SEEK_END)
                source.seek(0, io.SEEK_SET)
            except (OSError, ValueError, AttributeError):
                self._size = None

    def __enter__(self) -> GrantedBytes:  # noqa: PYI034 - concrete type, no typing_extensions dep
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owned and self._fh is not None:
            self._fh.close()
            self._fh = None

    def size(self) -> Optional[int]:
        return self._size

    def read_at(self, offset: int, size: int, *, layer: str = 'outer') -> bytes:
        """
        Read exactly ``size`` bytes at outer physical ``offset``.

        Raises :class:`RangeNotGranted` (and records a denied audit
        event) when the span is not fully approved.
        """
        if offset < 0:
            raise ValueError(f'negative offset: {offset}')
        size = int(size)
        labels = tuple(
            rng.label or f'[{rng.start},{rng.stop})'
            for rng in self.grant.windows_for(offset, size)
        )
        allowed = self.grant.covers(offset, size)
        self.audit.append(ReadEvent(offset, size, layer, allowed, labels))
        if not allowed:
            raise RangeNotGranted(offset, size, self.grant, layer=layer)
        if size == 0:
            return b''

        if self._bytes is not None:
            return self._bytes[offset : offset + size]

        if self._fh is None:
            raise NestedZipError('outer source is closed')
        self._fh.seek(offset, io.SEEK_SET)
        chunks: list[bytes] = []
        remaining = size
        while remaining > 0:
            chunk = self._fh.read(remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b''.join(chunks)


# ZIP structure parsing from granted windows -------------------------------


@dataclasses.dataclass
class LocalHeader:
    """Parsed ZIP local file header (30 fixed bytes plus name/extra)."""

    offset: int
    name: str
    name_bytes: bytes
    extra: bytes
    flags: int
    compress_type: int
    crc: int
    compress_size: int
    file_size: int
    name_length: int
    extra_length: int
    header_length: int
    data_offset: int

    def as_dict(self) -> dict[str, Any]:
        return {
            'offset': self.offset,
            'name': self.name,
            'flags': self.flags,
            'compress_type': self.compress_type,
            'crc': self.crc,
            'compress_size': self.compress_size,
            'file_size': self.file_size,
            'name_length': self.name_length,
            'extra_length': self.extra_length,
            'header_length': self.header_length,
            'data_offset': self.data_offset,
        }


def _decode_zip_name(
    name_bytes: bytes, flags: int, encoding: Optional[str] = None
) -> str:
    if flags & 0x800:
        return name_bytes.decode('utf-8')
    return name_bytes.decode(encoding or 'cp437')


def parse_local_header_bytes(data: bytes, offset: int = 0) -> LocalHeader:
    """Parse a local file header from ``data`` starting at ``offset``."""
    if len(data) - offset < _LFH_SIZE:
        raise NestedZipError('truncated outer local file header')
    fixed = data[offset : offset + _LFH_SIZE]
    if fixed[:4] != _LFH_SIGNATURE:
        raise NestedZipError(
            f'bad local file header signature at offset {offset}: {fixed[:4]!r}'
        )
    fields = struct.unpack(_LFH_STRUCT, fixed)
    name_length = fields[_LFH_NAME_LENGTH]
    extra_length = fields[_LFH_EXTRA_LENGTH]
    name_start = offset + _LFH_SIZE
    name_end = name_start + name_length
    extra_end = name_end + extra_length
    if extra_end > len(data):
        raise NestedZipError('truncated outer local file header name/extra')
    name_bytes = data[name_start:name_end]
    extra = data[name_end:extra_end]
    flags = fields[_LFH_FLAGS]
    return LocalHeader(
        offset=offset,
        name=_decode_zip_name(name_bytes, flags),
        name_bytes=name_bytes,
        extra=extra,
        flags=flags,
        compress_type=fields[_LFH_METHOD],
        crc=fields[_LFH_CRC],
        compress_size=fields[_LFH_COMPRESSED_SIZE],
        file_size=fields[_LFH_UNCOMPRESSED_SIZE],
        name_length=name_length,
        extra_length=extra_length,
        header_length=_LFH_SIZE + name_length + extra_length,
        data_offset=offset + _LFH_SIZE + name_length + extra_length,
    )


def read_local_header(source: GrantedBytes, offset: int, *, layer: str) -> LocalHeader:
    """Read and parse a local header through the guarded source."""
    fixed = source.read_at(offset, _LFH_SIZE, layer=layer)
    if fixed[:4] != _LFH_SIGNATURE:
        raise NestedZipError(
            f'bad local file header signature at outer offset {offset}'
        )
    fields = struct.unpack(_LFH_STRUCT, fixed)
    name_length = fields[_LFH_NAME_LENGTH]
    extra_length = fields[_LFH_EXTRA_LENGTH]
    name_bytes = (
        source.read_at(offset + _LFH_SIZE, name_length, layer=layer + ':name')
        if name_length
        else b''
    )
    extra = (
        source.read_at(
            offset + _LFH_SIZE + name_length, extra_length, layer=layer + ':extra'
        )
        if extra_length
        else b''
    )
    flags = fields[_LFH_FLAGS]
    return LocalHeader(
        offset=offset,
        name=_decode_zip_name(name_bytes, flags),
        name_bytes=name_bytes,
        extra=extra,
        flags=flags,
        compress_type=fields[_LFH_METHOD],
        crc=fields[_LFH_CRC],
        compress_size=fields[_LFH_COMPRESSED_SIZE],
        file_size=fields[_LFH_UNCOMPRESSED_SIZE],
        name_length=name_length,
        extra_length=extra_length,
        header_length=_LFH_SIZE + name_length + extra_length,
        data_offset=offset + _LFH_SIZE + name_length + extra_length,
    )


@dataclasses.dataclass
class CentralRecord:
    """One central directory record parsed from a granted table window."""

    index: int
    cd_offset: int
    name: str
    name_bytes: bytes
    flags: int
    compress_type: int
    crc: int
    compress_size: int
    file_size: int
    header_offset: int
    name_length: int
    extra_length: int
    comment_length: int
    record_length: int
    extra: bytes = b''

    def as_dict(self) -> dict[str, Any]:
        return {
            'index': self.index,
            'cd_offset': self.cd_offset,
            'name': self.name,
            'flags': self.flags,
            'compress_type': self.compress_type,
            'crc': self.crc,
            'compress_size': self.compress_size,
            'file_size': self.file_size,
            'local_header_offset': self.header_offset,
            'record_length': self.record_length,
        }


def iter_central_directory(blob: bytes, base_offset: int = 0) -> list[CentralRecord]:
    """
    Iterate central directory records in ``blob``.

    ``base_offset`` is the outer physical offset of ``blob[0]`` so that
    each record's absolute ``cd_offset`` and the records'
    ``header_offset`` fields (already absolute in the ZIP format) are
    reported in outer physical coordinates.
    """
    records: list[CentralRecord] = []
    pos = 0
    index = 0
    while pos + _CDH_SIZE <= len(blob):
        fixed = blob[pos : pos + _CDH_SIZE]
        if fixed[:4] != _CDH_SIGNATURE:
            break
        fields = struct.unpack(_CDH_STRUCT, fixed)
        name_length = fields[_CDH_NAME_LENGTH]
        extra_length = fields[_CDH_EXTRA_LENGTH]
        comment_length = fields[_CDH_COMMENT_LENGTH]
        name_start = pos + _CDH_SIZE
        name_end = name_start + name_length
        extra_end = name_end + extra_length
        record_end = extra_end + comment_length
        if record_end > len(blob):
            break
        name_bytes = blob[name_start:name_end]
        flags = fields[_CDH_FLAGS]
        records.append(
            CentralRecord(
                index=index,
                cd_offset=base_offset + pos,
                name=_decode_zip_name(name_bytes, flags),
                name_bytes=name_bytes,
                flags=flags,
                compress_type=fields[_CDH_METHOD],
                crc=fields[_CDH_CRC],
                compress_size=fields[_CDH_COMPRESSED_SIZE],
                file_size=fields[_CDH_UNCOMPRESSED_SIZE],
                header_offset=fields[_CDH_LOCAL_HEADER_OFFSET],
                name_length=name_length,
                extra_length=extra_length,
                comment_length=comment_length,
                record_length=record_end - pos,
                extra=blob[name_end:extra_end],
            )
        )
        pos = record_end
        index += 1
    return records


# Catalog model ------------------------------------------------------------


@dataclasses.dataclass
class OuterEntry:
    """One actual entry of the outer volume (a handed-over shard ZIP)."""

    index: int
    name: str
    compress_type: int
    crc: int
    compress_size: int
    file_size: int
    flags: int
    local_header_offset: int
    local_header_length: int
    data_offset: int
    cd_offset: Optional[int] = None
    cd_record_length: Optional[int] = None
    header_range: Optional[ByteRange] = None
    cd_range: Optional[ByteRange] = None
    body_range: Optional[ByteRange] = None

    @property
    def compression_name(self) -> str:
        return {
            zipfile.ZIP_STORED: 'stored',
            zipfile.ZIP_DEFLATED: 'deflate',
        }.get(self.compress_type, f'method-{self.compress_type}')

    def body_span(self) -> tuple[int, int]:
        return self.data_offset, self.data_offset + self.compress_size

    def as_dict(self) -> dict[str, Any]:
        return {
            'index': self.index,
            'name': self.name,
            'compression': self.compression_name,
            'compress_type': self.compress_type,
            'crc': self.crc,
            'compressed_size': self.compress_size,
            'uncompressed_size': self.file_size,
            'flags': self.flags,
            'local_header_offset': self.local_header_offset,
            'local_header_length': self.local_header_length,
            'data_offset': self.data_offset,
            'cd_offset': self.cd_offset,
            'header_window': self.header_range.as_dict() if self.header_range else None,
            'cd_window': self.cd_range.as_dict() if self.cd_range else None,
            'body_window': self.body_range.as_dict() if self.body_range else None,
            'coordinate_space': OUTER_PHYSICAL,
        }


@dataclasses.dataclass
class InnerMember:
    """One original member of an inner ZIP, numbered by ``infolist()`` order."""

    index: int
    name: str
    compress_type: int
    compress_size: int
    file_size: int
    flag_bits: int
    header_offset: int
    name_length: int
    extra_length: int
    local_header_length: int
    data_offset: int
    status: str
    backing_ranges: list[ByteRange] = dataclasses.field(default_factory=list)
    note: str = ''
    observed_reads: list[ReadEvent] = dataclasses.field(default_factory=list)

    @property
    def compression_name(self) -> str:
        return {
            zipfile.ZIP_STORED: 'stored',
            zipfile.ZIP_DEFLATED: 'deflate',
        }.get(self.compress_type, f'method-{self.compress_type}')

    @property
    def identity(self) -> str:
        return f'inner-member#{self.index}:{self.name}'

    def as_dict(self) -> dict[str, Any]:
        return {
            'member_index': self.index,
            'name': self.name,
            'compression': self.compression_name,
            'compress_type': self.compress_type,
            'compressed_size': self.compress_size,
            'uncompressed_size': self.file_size,
            'status': self.status,
            'logical_header_offset': self.header_offset,
            'logical_local_header_length': self.local_header_length,
            'logical_data_offset': self.data_offset,
            'coordinate_space': INNER_LOGICAL,
            'backing_outer_ranges': [rng.as_dict() for rng in self.backing_ranges],
            'note': self.note,
        }


@dataclasses.dataclass
class MemberEvidence:
    """Provenance for one re-checkable inner member."""

    identity: str
    outer_entry: str
    outer_index: int
    member_index: int
    name: str
    status: str
    layers: list[str]
    logical_offsets: dict[str, int]
    physical_ranges: list[dict[str, Any]]
    observed_reads: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    content_length: Optional[int] = None
    sha256: Optional[str] = None
    coordinate_note: str = (
        'logical_offsets index the independent inner image; '
        'physical_ranges index the outer volume bytes actually approved/read'
    )

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class MemberContent:
    """A member's bytes together with its evidence record."""

    data: bytes
    evidence: MemberEvidence


class _MappedInnerReader(io.IOBase):
    """
    File-like view of a stored outer entry's inner image.

    Inner coordinate ``p`` is mapped to outer physical
    ``entry.data_offset + p``; every read is enforced by the guarded
    outer source.  The reader never decompresses anything: the outer
    entry is stored, so the mapping is linear and provable.
    """

    def __init__(self, outer: GrantedBytes, entry: OuterEntry) -> None:
        super().__init__()
        self._outer = outer
        self._entry = entry
        self._base = entry.data_offset
        self._inner_size = entry.file_size
        self._pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            position = offset
        elif whence == io.SEEK_CUR:
            position = self._pos + offset
        elif whence == io.SEEK_END:
            position = self._inner_size + offset
        else:
            raise ValueError(f'unsupported seek whence: {whence}')
        if position < 0:
            raise ValueError('seek before start of inner image')
        self._pos = position
        return position

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self._inner_size - self._pos
        if size == 0:
            return b''
        physical = self._base + self._pos
        data = self._outer.read_at(
            physical, size, layer=f'inner-stored-map:{self._entry.name}'
        )
        self._pos += len(data)
        return data


# Inner volume -------------------------------------------------------------


class InnerVolume:
    """
    An independently browsable inner ZIP belonging to one outer entry.

    ``path`` is a real :class:`zipp.Path` whenever the evidence supports
    opening the inner volume; it is ``None`` for a :data:`SEALED`
    Deflate entry whose body grant is incomplete.
    """

    def __init__(
        self,
        volume: NestedVolume,
        entry: OuterEntry,
        mode: str,
        *,
        path: Optional[_Path] = None,
        members: Optional[list[InnerMember]] = None,
        inner_bytes: Optional[bytes] = None,
        sealed_reason: str = '',
        granted_segments: Optional[list[ByteRange]] = None,
        error: str = '',
        build_reads: Optional[list[ReadEvent]] = None,
    ) -> None:
        self.volume = volume
        self.entry = entry
        self.mode = mode
        self.path = path
        self.members: list[InnerMember] = members or []
        self.inner_bytes = inner_bytes
        self.sealed_reason = sealed_reason
        self.granted_segments: list[ByteRange] = granted_segments or []
        self.error = error
        self.build_reads: list[ReadEvent] = build_reads or []

    @property
    def identity(self) -> str:
        return f'{self.volume.outer_name}!{self.entry.name}'

    def member(self, key: int | str) -> InnerMember:
        if isinstance(key, int):
            try:
                return self.members[key]
            except IndexError:
                raise KeyError(
                    f'inner member number {key} not present in {self.identity}'
                )
        for member in self.members:
            if member.name == key:
                return member
        raise KeyError(f'inner member {key!r} not present in {self.identity}')

    def _require_path(self) -> _Path:
        if self.path is None:
            raise InnerNotAvailable(
                f'inner volume {self.identity} is {self.mode}: {self.sealed_reason or self.error}'
            )
        return self.path

    def read(self, key: int | str) -> bytes:
        """Read one inner member's bytes through the evidence-backed Path."""
        path = self._require_path()
        member = self.member(key)
        before = len(self.volume.source.audit)
        data = (path / member.name).read_bytes()
        member.observed_reads = list(self.volume.source.audit[before:])
        return data

    def read_member(self, key: int | str) -> MemberContent:
        data = self.read(key)
        member = self.member(key)
        evidence = self.evidence(member, data)
        return MemberContent(data=data, evidence=evidence)

    def evidence(
        self,
        key: int | str | InnerMember,
        data: Optional[bytes] = None,
        *,
        observed_reads: Optional[Sequence[ReadEvent]] = None,
    ) -> MemberEvidence:
        member = key if isinstance(key, InnerMember) else self.member(key)
        if data is None and self.path is not None and member.status == AVAILABLE:
            data = (self.path / member.name).read_bytes()
        if observed_reads is not None:
            reads: list[ReadEvent] = list(observed_reads)
        else:
            reads = list(member.observed_reads)
        if not reads and self.path is not None:
            before = len(self.volume.source.audit)
            if data is None:
                data = (self.path / member.name).read_bytes()
            reads = list(self.volume.source.audit[before:])
        layers = [f'outer-entry:{self.entry.compression_name}']
        if self.mode == MODE_WINDOWED_STORED:
            layers.append('outer-stored:linear-inner-to-physical-map')
        elif self.mode == MODE_DEFLATED_IMAGE:
            layers.append('outer-deflate:raw-inflate-to-inner-image')
        if member.compress_type == zipfile.ZIP_DEFLATED:
            layers.append('inner-member:deflate')
        elif member.compress_type == zipfile.ZIP_STORED:
            layers.append('inner-member:stored')
        return MemberEvidence(
            identity=f'{self.identity}#{member.index}:{member.name}',
            outer_entry=self.entry.name,
            outer_index=self.entry.index,
            member_index=member.index,
            name=member.name,
            status=member.status,
            layers=layers,
            logical_offsets={
                'header_offset': member.header_offset,
                'local_header_length': member.local_header_length,
                'data_offset': member.data_offset,
                'compressed_size': member.compress_size,
                'uncompressed_size': member.file_size,
            },
            physical_ranges=[rng.as_dict() for rng in member.backing_ranges],
            observed_reads=[event.as_dict() for event in reads],
            content_length=len(data) if data is not None else None,
            sha256=hashlib.sha256(data).hexdigest() if data is not None else None,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            'outer_entry': self.entry.name,
            'outer_index': self.entry.index,
            'outer_compression': self.entry.compression_name,
            'inner_mode': self.mode,
            'coordinate_space': INNER_LOGICAL,
            'path_available': self.path is not None,
            'sealed_reason': self.sealed_reason,
            'error': self.error,
            'granted_segments': [rng.as_dict() for rng in self.granted_segments],
            'members': [member.as_dict() for member in self.members],
        }


# Catalog ------------------------------------------------------------------


@dataclasses.dataclass
class EntryCatalog:
    entry: OuterEntry
    inner: InnerVolume

    def as_dict(self) -> dict[str, Any]:
        return {'entry': self.entry.as_dict(), 'inner': self.inner.as_dict()}


class VolumeCatalog:
    """Directory/status/source report keyed by actual outer entries."""

    def __init__(self, outer_name: str, entries: Sequence[EntryCatalog]) -> None:
        self.outer_name = outer_name
        self.entries: list[EntryCatalog] = list(entries)

    def as_dict(self) -> dict[str, Any]:
        return {
            'outer_volume': self.outer_name,
            'coordinate_spaces': [OUTER_PHYSICAL, INNER_LOGICAL],
            'outer_entries': [catalog.as_dict() for catalog in self.entries],
        }

    def get_entry(self, key: int | str) -> EntryCatalog:
        if isinstance(key, int):
            for catalog in self.entries:
                if catalog.entry.index == key:
                    return catalog
            raise KeyError(f'outer entry number {key} not found')
        for catalog in self.entries:
            if catalog.entry.name == key:
                return catalog
        raise KeyError(f'outer entry {key!r} not found')

    def get_member(
        self, outer: int | str, member: int | str
    ) -> tuple[EntryCatalog, InnerMember]:
        catalog = self.get_entry(outer)
        return catalog, catalog.inner.member(member)

    def reports(self) -> list[MemberEvidence]:
        """Evidence for every currently readable member, in catalog order."""
        return [
            catalog.inner.evidence(member)
            for catalog in self.entries
            if catalog.inner.path is not None
            for member in catalog.inner.members
            if member.status == AVAILABLE
        ]


# Main volume --------------------------------------------------------------


class NestedVolume:
    """
    Open an outer volume image under a :class:`RangeGrant` and browse
    the inner ZIPs carried by its entries.

    The outer source is only ever accessed through the grant-checked
    :class:`GrantedBytes` reader.  Typical usage::

        grant = RangeGrant([ByteRange(...), ...])
        volume = NestedVolume('quarterly.zip', grant)
        raw = volume.inner('raw.zip')
        list(raw.path.iterdir())          # independent inner directory
        raw.read('report.csv')            # evidenced body bytes
        catalog = volume.catalog()        # directory/status/source report
    """

    def __init__(
        self,
        source: str | bytes | bytearray | os.PathLike[str] | BinaryIO | GrantedBytes,
        grant: Optional[RangeGrant] = None,
        *,
        outer_name: Optional[str] = None,
        audit: Optional[list[ReadEvent]] = None,
    ) -> None:
        if isinstance(source, GrantedBytes):
            self.source = source
            self.grant = source.grant
        else:
            self.grant = grant if grant is not None else RangeGrant()
            self.source = GrantedBytes(source, self.grant, name=outer_name, audit=audit)
        self.outer_name = outer_name or self.source.name or 'outer.zip'
        self._entries: Optional[list[OuterEntry]] = None

    def __enter__(self) -> NestedVolume:  # noqa: PYI034 - concrete type, no typing_extensions dep
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.source.close()

    # -- outer structure --------------------------------------------------

    def _is_cd_range(self, rng: ByteRange) -> bool:
        if rng.kind == KIND_OUTER_CENTRAL_DIRECTORY:
            return True
        if rng.kind in (
            KIND_OUTER_LOCAL_HEADER,
            KIND_INNER_TAIL_DIRECTORY,
            KIND_INNER_MEMBER_WINDOW,
            KIND_OUTER_BODY,
            KIND_OUTER_BODY_TAIL,
        ):
            return False
        try:
            probe = self.source.read_at(rng.start, 4, layer='structure-probe')
        except RangeNotGranted:
            return False
        return probe == _CDH_SIGNATURE

    def _is_lfh_range(self, rng: ByteRange) -> bool:
        if rng.kind == KIND_OUTER_LOCAL_HEADER:
            return True
        if rng.kind in (
            KIND_OUTER_CENTRAL_DIRECTORY,
            KIND_INNER_TAIL_DIRECTORY,
            KIND_INNER_MEMBER_WINDOW,
            KIND_OUTER_BODY,
            KIND_OUTER_BODY_TAIL,
        ):
            return False
        try:
            probe = self.source.read_at(rng.start, 4, layer='structure-probe')
        except RangeNotGranted:
            return False
        return probe == _LFH_SIGNATURE

    @staticmethod
    def _merge_entry(
        entries: dict[int, OuterEntry], order: list[int], entry: OuterEntry
    ) -> None:
        key = entry.local_header_offset
        if key not in entries:
            entries[key] = entry
            order.append(key)
            return
        existing = entries[key]
        if existing.index == 0 and entry.index != 0:
            existing.index = entry.index
        if not existing.name and entry.name:
            existing.name = entry.name
        if not existing.compress_size and entry.compress_size:
            existing.compress_size = entry.compress_size
            existing.file_size = entry.file_size
            existing.compress_type = entry.compress_type
        if entry.header_range is not None:
            existing.header_range = entry.header_range
            existing.local_header_length = (
                entry.local_header_length or existing.local_header_length
            )
            existing.data_offset = entry.data_offset or existing.data_offset
        if entry.cd_range is not None:
            existing.cd_range = entry.cd_range
            existing.cd_offset = entry.cd_offset
            existing.cd_record_length = entry.cd_record_length

    def _match_body_range(
        self, rng: ByteRange, entries: dict[int, OuterEntry]
    ) -> Optional[OuterEntry]:
        for entry in entries.values():
            if entry.name and entry.name in (rng.label or ''):
                return entry
        midpoint = (rng.start + rng.stop) // 2
        for entry in entries.values():
            name_len = len(entry.name.encode('utf-8')) if entry.name else 0
            provisional_data = entry.local_header_offset + _LFH_SIZE + name_len
            body_end = provisional_data + entry.compress_size
            if provisional_data <= midpoint <= body_end:
                return entry
        return None

    def outer_entries(self) -> list[OuterEntry]:
        """
        Enumerate the actual outer entries using only granted windows.

        The outer central directory is authoritative for entry numbers;
        a local-header window alone (the raw handover) yields the single
        approved entry.  Body windows refine ``data_offset`` for Deflate
        entries whose local header is not separately approved.
        """
        if self._entries is not None:
            return self._entries

        entries: dict[int, OuterEntry] = {}
        order: list[int] = []
        self._collect_cd_entries(entries, order)
        self._collect_lfh_entries(entries, order)
        self._refine_body_ranges(entries)
        self._attach_header_windows(entries)

        self._entries = [
            entries[key] for key in sorted(order, key=lambda k: entries[k].index)
        ]
        # Ensure stable physical ordering for entries without CD numbers.
        self._entries.sort(key=lambda e: (e.local_header_offset, e.index))
        for number, entry in enumerate(self._entries):
            entry.index = number
        return self._entries

    def _collect_cd_entries(
        self, entries: dict[int, OuterEntry], order: list[int]
    ) -> None:
        for rng in self.grant.ranges:
            if not self._is_cd_range(rng):
                continue
            blob = self.source.read_at(
                rng.start, rng.length, layer='outer-central-directory'
            )
            for record in iter_central_directory(blob, base_offset=rng.start):
                entry = OuterEntry(
                    index=record.index,
                    name=record.name,
                    compress_type=record.compress_type,
                    crc=record.crc,
                    compress_size=record.compress_size,
                    file_size=record.file_size,
                    flags=record.flags,
                    local_header_offset=record.header_offset,
                    local_header_length=_LFH_SIZE
                    + record.name_length
                    + record.extra_length,
                    data_offset=record.header_offset
                    + _LFH_SIZE
                    + len(record.name_bytes),
                    cd_offset=record.cd_offset,
                    cd_record_length=record.record_length,
                    cd_range=rng,
                )
                self._merge_entry(entries, order, entry)

    def _collect_lfh_entries(
        self, entries: dict[int, OuterEntry], order: list[int]
    ) -> None:
        for rng in self.grant.ranges:
            if not self._is_lfh_range(rng):
                continue
            header = read_local_header(
                self.source, rng.start, layer='outer-local-header'
            )
            entry = OuterEntry(
                index=len(order),
                name=header.name,
                compress_type=header.compress_type,
                crc=header.crc,
                compress_size=header.compress_size,
                file_size=header.file_size,
                flags=header.flags,
                local_header_offset=header.offset,
                local_header_length=header.header_length,
                data_offset=header.data_offset,
                header_range=rng,
            )
            self._merge_entry(entries, order, entry)

    def _refine_body_ranges(self, entries: dict[int, OuterEntry]) -> None:
        for rng in self.grant.ranges:
            if rng.kind not in (KIND_OUTER_BODY, KIND_OUTER_BODY_TAIL):
                continue
            target = self._match_body_range(rng, entries)
            if target is None or rng.kind != KIND_OUTER_BODY:
                continue
            target.body_range = rng
            target.data_offset = rng.start
            target.local_header_length = rng.start - target.local_header_offset
            if rng.length != target.compress_size and target.compress_size:
                # The handover window is authoritative for the span.
                target.compress_size = rng.length

    def _attach_header_windows(self, entries: dict[int, OuterEntry]) -> None:
        for entry in entries.values():
            if entry.header_range is not None:
                continue
            header_span_end = entry.local_header_offset + (
                entry.local_header_length or _LFH_SIZE + len(entry.name)
            )
            span = header_span_end - entry.local_header_offset
            for rng in self.grant.ranges:
                if rng.kind == KIND_OUTER_LOCAL_HEADER and rng.contains(
                    entry.local_header_offset, span
                ):
                    entry.header_range = rng
                    break

    def get_entry(self, key: int | str) -> OuterEntry:
        entries = self.outer_entries()
        if isinstance(key, int):
            for entry in entries:
                if entry.index == key:
                    return entry
            raise KeyError(f'outer entry number {key} not found')
        for entry in entries:
            if entry.name == key:
                return entry
        raise KeyError(f'outer entry {key!r} not found')

    # -- inner volumes ----------------------------------------------------

    def _ranges_for_entry(
        self, entry: OuterEntry
    ) -> tuple[list[ByteRange], list[ByteRange]]:
        """Return (full-body/evidence ranges, body-segment ranges) for entry."""
        body_ranges: list[ByteRange] = []
        segments: list[ByteRange] = []
        for rng in self.grant.ranges:
            named = entry.name and entry.name in (rng.label or '')
            if rng.kind == KIND_OUTER_BODY and (named or rng == entry.body_range):
                body_ranges.append(rng)
            elif rng.kind == KIND_OUTER_BODY_TAIL and named:
                segments.append(rng)
            elif rng.kind in (KIND_OUTER_BODY, KIND_OUTER_BODY_TAIL):
                matched = self._match_body_range(
                    rng, {entry.local_header_offset: entry}
                )
                if matched is entry:
                    (body_ranges if rng.kind == KIND_OUTER_BODY else segments).append(
                        rng
                    )
        return body_ranges, segments

    def _member_status_windowed(
        self, entry: OuterEntry, zinfo: zipfile.ZipInfo, grant: RangeGrant
    ) -> tuple[str, list[ByteRange], str]:
        name_bytes = zinfo.filename.encode(
            'utf-8' if zinfo.flag_bits & 0x800 else 'cp437', errors='replace'
        )
        name_length = len(name_bytes)
        extra_length = len(zinfo.extra or b'')
        header_length = _LFH_SIZE + name_length + extra_length
        physical_header = entry.data_offset + zinfo.header_offset
        required = header_length + zinfo.compress_size
        if grant.covers(physical_header, required):
            return (
                AVAILABLE,
                list(grant.windows_for(physical_header, required)),
                (
                    'approved window covers the real inner local header and compressed body'
                ),
            )
        header_required = _LFH_SIZE + name_length
        if grant.covers(physical_header, header_required):
            return (
                HEADER_ONLY,
                list(grant.windows_for(physical_header, header_required)),
                (
                    'inner local header approved but the compressed body span is not fully granted'
                ),
            )
        return (
            DIRECTORY_ONLY,
            [],
            'listed in the granted inner central directory; body not approved',
        )

    def _build_windowed_stored(self, entry: OuterEntry) -> InnerVolume:
        # The EOCD record (last 22 inner bytes) is the minimum evidence
        # needed for zipfile to locate the central directory; check its
        # mapped outer span before constructing the archive.
        if entry.file_size < _EOCD_SIZE:
            raise NestedZipError(
                f'stored outer entry {entry.name!r} reports inner size {entry.file_size} '
                f'smaller than an EOCD record'
            )
        eocd_physical = entry.data_offset + entry.file_size - _EOCD_SIZE
        if not self.grant.covers(eocd_physical, _EOCD_SIZE):
            raise RangeNotGranted(
                eocd_physical,
                _EOCD_SIZE,
                self.grant,
                layer=f'inner-eocd:{entry.name}',
            )
        reader = _MappedInnerReader(self.source, entry)
        try:
            zf = zipfile.ZipFile(reader)
        except RangeNotGranted:
            raise
        except (zipfile.BadZipFile, OSError, struct.error) as exc:
            raise NestedZipError(
                f'cannot open inner volume of stored outer entry {entry.name!r} from windows: {exc}'
            ) from exc
        zf.filename = f'{self.outer_name}!{entry.name}'
        path = _Path(zf)
        members: list[InnerMember] = []
        for index, zinfo in enumerate(zf.infolist()):
            status, backing, note = self._member_status_windowed(
                entry, zinfo, self.grant
            )
            name_bytes = zinfo.filename.encode(
                'utf-8' if zinfo.flag_bits & 0x800 else 'cp437', errors='replace'
            )
            extra_length = len(zinfo.extra or b'')
            header_length = _LFH_SIZE + len(name_bytes) + extra_length
            members.append(
                InnerMember(
                    index=index,
                    name=zinfo.filename,
                    compress_type=zinfo.compress_type,
                    compress_size=zinfo.compress_size,
                    file_size=zinfo.file_size,
                    flag_bits=zinfo.flag_bits,
                    header_offset=zinfo.header_offset,
                    name_length=len(name_bytes),
                    extra_length=extra_length,
                    local_header_length=header_length,
                    data_offset=zinfo.header_offset + header_length,
                    status=status,
                    backing_ranges=backing,
                    note=note,
                )
            )
        return InnerVolume(
            volume=self,
            entry=entry,
            mode=MODE_WINDOWED_STORED,
            path=path,
            members=members,
        )

    def _build_deflated(self, entry: OuterEntry) -> InnerVolume:
        body_start, body_end = entry.body_span()
        full_covered = self.grant.covers(body_start, entry.compress_size)
        _body_ranges, segments = self._ranges_for_entry(entry)

        if not full_covered:
            return InnerVolume(
                volume=self,
                entry=entry,
                mode=MODE_SEALED_DEFLATED,
                path=None,
                members=[],
                granted_segments=segments,
                sealed_reason=(
                    f'outer entry {entry.name!r} is Deflate-compressed: only '
                    f'{len(segments)} late compressed-body segment(s) and the outer '
                    'central directory are approved.  Inner offsets are logical '
                    'post-decompression positions and cannot be derived from the '
                    'stored-entry linear offset formula; grant the full compressed '
                    f'body [{body_start}, {body_end}) to reconstruct the inner ZIP.'
                ),
            )

        before = len(self.source.audit)
        body = self.source.read_at(
            body_start, entry.compress_size, layer=f'outer-deflate-body:{entry.name}'
        )
        build_reads = list(self.source.audit[before:])
        try:
            decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
            inner_bytes = decompressor.decompress(body)
            inner_bytes += decompressor.flush()
        except zlib.error as exc:
            raise NestedZipError(
                f'Deflate outer entry {entry.name!r} body is not a complete raw Deflate stream: {exc}'
            ) from exc
        if not decompressor.eof:
            raise NestedZipError(
                f'Deflate outer entry {entry.name!r} decompressed without reaching stream end'
            )
        if entry.file_size and len(inner_bytes) != entry.file_size:
            raise NestedZipError(
                f'Deflate outer entry {entry.name!r} decompressed to {len(inner_bytes)} bytes '
                f'but outer directory records uncompressed size {entry.file_size}'
            )

        zf = zipfile.ZipFile(io.BytesIO(inner_bytes))
        zf.filename = f'{self.outer_name}!{entry.name}'
        path = _Path(zf)
        # The reconstructed image comes from the fully granted body
        # window(s); earlier partial tail segments are recorded on the
        # sealed stage and are not the backing source of these members.
        body_interval = ByteRange(body_start, body_end, kind=KIND_OUTER_BODY)
        backing = [
            rng
            for rng in self.grant.ranges
            if rng.kind == KIND_OUTER_BODY and rng.overlaps(body_interval)
        ] or list(self.grant.windows_for(body_start, entry.compress_size))
        members: list[InnerMember] = []
        for index, zinfo in enumerate(zf.infolist()):
            name_bytes = zinfo.filename.encode(
                'utf-8' if zinfo.flag_bits & 0x800 else 'cp437', errors='replace'
            )
            extra_length = len(zinfo.extra or b'')
            header_length = _LFH_SIZE + len(name_bytes) + extra_length
            members.append(
                InnerMember(
                    index=index,
                    name=zinfo.filename,
                    compress_type=zinfo.compress_type,
                    compress_size=zinfo.compress_size,
                    file_size=zinfo.file_size,
                    flag_bits=zinfo.flag_bits,
                    header_offset=zinfo.header_offset,
                    name_length=len(name_bytes),
                    extra_length=extra_length,
                    local_header_length=header_length,
                    data_offset=zinfo.header_offset + header_length,
                    status=AVAILABLE,
                    backing_ranges=backing,
                    note='inner image reconstructed from the fully approved outer Deflate body; '
                    'offsets are inner logical offsets',
                )
            )
        return InnerVolume(
            volume=self,
            entry=entry,
            mode=MODE_DEFLATED_IMAGE,
            path=path,
            members=members,
            inner_bytes=inner_bytes,
            build_reads=build_reads,
        )

    def inner(self, outer: int | str | OuterEntry) -> InnerVolume:
        """
        Build the independently browsable inner volume for one outer entry.

        Stored entries use the windowed mapped reader; Deflate entries
        return a :data:`SEALED` volume until the full body is granted,
        after which they are decompressed into a normal inner Path.
        """
        entry = outer if isinstance(outer, OuterEntry) else self.get_entry(outer)
        if entry.compress_type == zipfile.ZIP_STORED:
            return self._build_windowed_stored(entry)
        if entry.compress_type == zipfile.ZIP_DEFLATED:
            return self._build_deflated(entry)
        raise NestedZipError(
            f'outer entry {entry.name!r} uses unsupported compression method {entry.compress_type}'
        )

    def catalog(self) -> VolumeCatalog:
        """Build the full directory/status/source report for all outer entries."""
        catalogs: list[EntryCatalog] = []
        for entry in self.outer_entries():
            try:
                inner = self.inner(entry)
            except RangeNotGranted as exc:
                inner = InnerVolume(
                    volume=self,
                    entry=entry,
                    mode=EVIDENCE_INCOMPLETE,
                    path=None,
                    error=str(exc),
                )
            except NestedZipError as exc:
                inner = InnerVolume(
                    volume=self,
                    entry=entry,
                    mode=MODE_UNAVAILABLE,
                    path=None,
                    error=str(exc),
                )
            catalogs.append(EntryCatalog(entry=entry, inner=inner))
        return VolumeCatalog(self.outer_name, catalogs)


# Convenience helpers ------------------------------------------------------


def survey_nested(
    source: str | bytes | bytearray | os.PathLike[str] | BinaryIO | GrantedBytes,
    ranges: RangeGrant | Sequence[ByteRange],
    *,
    outer_name: Optional[str] = None,
) -> VolumeCatalog:
    """Build a :class:`VolumeCatalog` from an outer source and approved ranges."""
    grant = ranges if isinstance(ranges, RangeGrant) else RangeGrant(ranges)
    return NestedVolume(source, grant, outer_name=outer_name).catalog()


def open_inner_path(
    source: str | bytes | bytearray | os.PathLike[str] | BinaryIO | GrantedBytes,
    ranges: RangeGrant | Sequence[ByteRange],
    outer: int | str,
    *,
    outer_name: Optional[str] = None,
) -> _Path:
    """
    Return a ready-to-use :class:`zipp.Path` for one inner volume.

    Raises :class:`InnerNotAvailable` when the grant does not yet
    evidence that inner volume (for example a partially approved
    Deflate outer entry).
    """
    grant = ranges if isinstance(ranges, RangeGrant) else RangeGrant(ranges)
    volume = NestedVolume(source, grant, outer_name=outer_name)
    inner = volume.inner(outer)
    if inner.path is None:
        raise InnerNotAvailable(inner.sealed_reason or inner.error)
    return inner.path
