#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# Copyright (C) 2015-2020 Richard Hughes <richard@hughsie.com>
#
# SPDX-License-Identifier: LGPL-2.1+
#
# pylint: disable=protected-access,too-few-public-methods,too-many-instance-attributes

"""Read real multi-volume (split) Microsoft Cabinet sets.

Unlike :meth:`cabarchive.CabArchive.parse`, this module never assumes that a
single blob contains a whole cabinet.  A caller supplies the local volumes
that were actually delivered; they may arrive out of order, may still be
missing, and the same directory may still hold lookalike volumes from an
earlier batch.  Volumes are matched using their CFHEADER chain -- ``setID``,
``iCabinet`` and the registered previous/next cabinet names -- not just the
local file name.

Each :class:`CabArchive` returned from here exposes:

* ``volume_info`` -- parsed headers of the supplied volumes
* ``missing_volumes`` / ``missing_indices`` -- what still has to arrive
* ``issues`` -- relationship diagnostics, naming the real files involved
* ``status`` -- :class:`CabSetStatus`
* every :class:`CabFile` has ``volume_refs`` describing the volumes and
  CFDATA blocks used to rebuild the original file, plus ``volumes``,
  ``volume_blocks`` and ``volume_offsets`` summaries.

``CabVolumeSet.find_matches(name)`` pairs each same-named file with the chain
it came from, which distinguishes identically named files delivered by two
different stations.

Only uncompressed and MSZIP cabinets are handled, matching the single-volume
support in :mod:`cabarchive.parser`.
"""

import os
import struct
import zlib

from dataclasses import dataclass, field
from enum import Enum
from typing import (
    TYPE_CHECKING,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

from cabarchive.file import CabBlockRef, CabFile
from cabarchive.utils import (
    FMT_CFHEADER,
    FMT_CFHEADER_RESERVE,
    FMT_CFFOLDER,
    FMT_CFFILE,
    FMT_CFDATA,
    _checksum_compute,
)
from cabarchive.errors import CorruptionError, NotSupportedError

if TYPE_CHECKING:
    from cabarchive.archive import CabArchive

COMPRESSION_MASK_TYPE = 0x000F
COMPRESSION_TYPE_NONE = 0x0000
COMPRESSION_TYPE_MSZIP = 0x0001

FLAG_PREV_CABINET = 0x0001
FLAG_NEXT_CABINET = 0x0002
FLAG_RESERVE_PRESENT = 0x0004

#: CFFILE.iFolder markers used by split cabinets.
FOLDER_CONTINUED_FROM_PREV = 0xFFFD
FOLDER_CONTINUED_TO_NEXT = 0xFFFE
FOLDER_CONTINUED_BOTH = 0xFFFF

CFDATA_HEADER_SIZE = struct.calcsize(FMT_CFDATA)

#: A local volume, either a path or an explicit ``(name, bytes)`` pair.
VolumeInput = Union[str, "os.PathLike[str]", Tuple[str, bytes]]


class CabSetStatus(str, Enum):
    """State of a group of volumes making up one original cabinet set."""

    COMPLETE = "complete"
    MISSING = "missing"
    MISMATCH = "mismatch"

    # friendly aliases
    READY = "complete"
    INCOMPLETE = "missing"
    WAITING = "missing"
    RELATION_MISMATCH = "mismatch"

    @property
    def ready(self) -> bool:
        """True when the original archive can be released."""
        return self.value == CabSetStatus.COMPLETE.value

    @property
    def is_missing(self) -> bool:
        return self.value == CabSetStatus.MISSING.value

    @property
    def is_mismatch(self) -> bool:
        return self.value == CabSetStatus.MISMATCH.value


class CabFileStatus(str, Enum):
    """State of one original file inside a split cabinet set."""

    READY = "ready"
    MISSING = "missing"
    MISMATCH = "mismatch"

    @property
    def ready(self) -> bool:
        return self.value == CabFileStatus.READY.value


class CabVolumeIssueCode(str, Enum):
    """Machine readable reason for a volume-set diagnostic."""

    MISSING_VOLUME = "missing-volume"
    RELATION_MISMATCH = "relation-mismatch"
    DUPLICATE_VOLUME = "duplicate-volume"
    UNSUPPORTED_COMPRESSION = "unsupported-compression"
    CORRUPT_VOLUME = "corrupt-volume"


@dataclass(frozen=True)
class CabMissingVolume:
    """A volume that the registered chain says should have been delivered."""

    name: Optional[str]
    index: Optional[int]
    reason: str = "not delivered"

    def __str__(self) -> str:
        if self.name:
            return self.name
        if self.index is not None:
            return f"cabinet {self.index}"
        return self.reason


@dataclass(frozen=True)
class CabVolumeIssue:
    """A diagnostic produced while matching or rebuilding a volume set."""

    code: CabVolumeIssueCode
    message: str
    volumes: Tuple[str, ...] = ()

    @property
    def reason(self) -> CabVolumeIssueCode:
        return self.code

    @property
    def names(self) -> Tuple[str, ...]:
        return self.volumes

    def __eq__(self, other: object) -> bool:
        if isinstance(other, CabVolumeIssueCode):
            return self.code.value == other.value
        if isinstance(other, str):
            return self.code.value == other
        if not isinstance(other, CabVolumeIssue):
            return NotImplemented
        return (
            self.code.value == other.code.value
            and self.message == other.message
            and self.volumes == other.volumes
        )

    def __hash__(self) -> int:
        return hash((self.code.value, self.message, self.volumes))

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class CabFileMatch:
    """One original file together with the chain it was rebuilt from."""

    file: CabFile
    archive: "CabArchive"

    @property
    def group(self) -> "CabArchive":
        return self.archive

    @property
    def status(self) -> CabFileStatus:
        return self.file.status  # type: ignore[return-value]

    @property
    def volume_refs(self) -> Tuple[CabBlockRef, ...]:
        return self.file.volume_refs

    def __getattr__(self, name: str) -> object:
        # delegate the common CabFile attributes
        return getattr(self.file, name)


@dataclass(frozen=True)
class CabVolumeInfo:
    """Header metadata of one supplied volume."""

    name: str
    path: Optional[str]
    set_id: int
    index: int
    size: int
    prev_name: Optional[str]
    next_name: Optional[str]
    folders: int
    files: int
    compression: Tuple[int, ...]


@dataclass
class _FolderDesc:
    coff_start: int
    count: int
    compression: int


@dataclass
class _FileEntry:
    name: str
    size: int
    offset: int
    folder: int
    date: int
    time: int
    attr: int


@dataclass
class _Volume:
    name: str
    path: Optional[str]
    buf: bytes
    set_id: int
    index: int
    flags: int
    size: int
    off_files: int
    version: Tuple[int, int]
    order: int
    folders: List[_FolderDesc] = field(default_factory=list)
    files: List[_FileEntry] = field(default_factory=list)
    prev_name: Optional[str] = None
    next_name: Optional[str] = None
    rsvd_header: bytes = b""
    rsvd_folder: int = 0
    rsvd_block: int = 0

    @property
    def info(self) -> CabVolumeInfo:
        return CabVolumeInfo(
            name=self.name,
            path=self.path,
            set_id=self.set_id,
            index=self.index,
            size=self.size,
            prev_name=self.prev_name,
            next_name=self.next_name,
            folders=len(self.folders),
            files=len(self.files),
            compression=tuple(folder.compression for folder in self.folders),
        )


@dataclass
class _BlockRange:
    folder: int
    index: int
    uncomp_start: int
    uncomp_end: int
    volumes: Tuple[str, ...]
    bytes_used: Dict[str, int] = field(default_factory=dict)


@dataclass
class _FolderData:
    compression: int
    buf: bytes = b""
    complete: bool = True
    head_missing: bool = False
    gap: bool = False
    blocks: List[_BlockRange] = field(default_factory=list)


@dataclass
class _Chain:
    volumes: List[_Volume] = field(default_factory=list)
    missing: List[CabMissingVolume] = field(default_factory=list)
    issues: List[CabVolumeIssue] = field(default_factory=list)

    @property
    def first_index(self) -> int:
        return min((volume.index for volume in self.volumes), default=0)

    def is_adjacent(self, position: int) -> bool:
        if position <= 0 or position >= len(self.volumes):
            return False
        return self.volumes[position - 1].index + 1 == self.volumes[position].index


def _basename(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    # registered cabinet names use Windows separators
    return os.path.basename(name.replace("\\", "/"))


def _name_key(name: Optional[str]) -> Optional[str]:
    name = _basename(name)
    if name is None:
        return None
    return name.casefold()


def _same_name(left: Optional[str], right: Optional[str]) -> bool:
    """Compare a registered link with a local volume name.

    A registered link that includes a directory component identifies a
    specific file; it must not silently collapse onto any same-named file in
    the intake directory.  Local names are plain basenames, so comparing the
    case-folded basename is only valid when the registered link is also bare.
    """

    if not left or not right:
        return False
    registered = left.replace("\\", "/")
    if "/" in registered and registered.rsplit("/", 1)[0] not in ("", "."):
        return (
            registered.casefold() == right.replace("\\", "/").casefold()
        )
    return _name_key(left) == _name_key(right)


def _volume_label(volume: "_Volume") -> str:
    """A human-readable identity that disambiguates same-named local files."""

    return volume.path or volume.name


def _read_cstring(buf: bytes, offset: int) -> Tuple[str, int]:
    end = buf.find(b"\x00", offset)
    if end < 0:
        raise CorruptionError("Unterminated cabinet name")
    raw = buf[offset:end]
    try:
        name = raw.decode()
    except UnicodeDecodeError as error:
        raise CorruptionError("Invalid cabinet name") from error
    return name, end + 1


def _parse_volume(name: str, buf: bytes, path: Optional[str], order: int) -> "_Volume":
    try:
        (
            signature,
            size,
            off_files,
            version_minor,
            version_major,
            nr_folders,
            nr_files,
            flags,
            set_id,
            index,
        ) = struct.unpack_from(FMT_CFHEADER, buf, 0)
    except struct.error as error:
        raise CorruptionError(f"{name}: cabinet header is truncated") from error

    if signature != b"MSCF":
        raise NotSupportedError(f"{name}: not a Microsoft cabinet")
    if version_major != 1 or version_minor != 3:
        raise NotSupportedError(
            f"{name}: cabinet version {version_major}.{version_minor} not supported"
        )
    if size > len(buf):
        raise CorruptionError(
            f"{name}: file is 0x{len(buf):x} bytes but header says 0x{size:x}"
        )
    if off_files > size:
        raise CorruptionError(f"{name}: CFFILE offset is outside the volume")

    offset = struct.calcsize(FMT_CFHEADER)
    volume = _Volume(
        name=name,
        path=path,
        buf=buf[:size],
        set_id=set_id,
        index=index,
        flags=flags,
        size=size,
        off_files=off_files,
        version=(version_major, version_minor),
        order=order,
    )

    rsvd_folder = 0
    if flags & FLAG_RESERVE_PRESENT:
        try:
            rsvd_header_sz, rsvd_folder, rsvd_block = struct.unpack_from(
                FMT_CFHEADER_RESERVE, buf, offset
            )
        except struct.error as error:
            raise CorruptionError(f"{name}: reserve header is truncated") from error
        offset += struct.calcsize(FMT_CFHEADER_RESERVE)
        volume.rsvd_header = buf[offset : offset + rsvd_header_sz]
        offset += rsvd_header_sz
        volume.rsvd_folder = rsvd_folder
        volume.rsvd_block = rsvd_block

    if flags & FLAG_PREV_CABINET:
        volume.prev_name, offset = _read_cstring(buf, offset)
        _disk, offset = _read_cstring(buf, offset)
    if flags & FLAG_NEXT_CABINET:
        volume.next_name, offset = _read_cstring(buf, offset)
        _disk, offset = _read_cstring(buf, offset)

    folder_offset = offset
    for _ in range(nr_folders):
        try:
            coff_start, count, compression = struct.unpack_from(
                FMT_CFFOLDER, buf, folder_offset
            )
        except struct.error as error:
            raise CorruptionError(f"{name}: CFFOLDER is truncated") from error
        compression &= COMPRESSION_MASK_TYPE
        if compression not in [COMPRESSION_TYPE_NONE, COMPRESSION_TYPE_MSZIP]:
            if compression == 0x0002:
                raise NotSupportedError(f"{name}: Quantum compression not supported")
            if compression == 0x0003:
                raise NotSupportedError(f"{name}: LZX compression not supported")
            raise NotSupportedError(
                f"{name}: compression type 0x{compression:x} not supported"
            )
        if coff_start > size:
            raise CorruptionError(f"{name}: CFFOLDER data offset is outside volume")
        volume.folders.append(
            _FolderDesc(coff_start=coff_start, count=count, compression=compression)
        )
        folder_offset += struct.calcsize(FMT_CFFOLDER) + rsvd_folder

    file_offset = off_files
    for _ in range(nr_files):
        try:
            fsize, foffset, folder, date, time, attr = struct.unpack_from(
                FMT_CFFILE, buf, file_offset
            )
        except struct.error as error:
            raise CorruptionError(f"{name}: CFFILE is truncated") from error
        file_offset += struct.calcsize(FMT_CFFILE)
        filename, file_offset = _read_cstring(buf, file_offset)
        volume.files.append(
            _FileEntry(
                name=filename,
                size=fsize,
                offset=foffset,
                folder=folder,
                date=date,
                time=time,
                attr=attr,
            )
        )

    return volume


def _folder_area(volume: "_Volume", folder_index: int) -> bytes:
    """Return the raw bytes of one folder in one volume.

    A folder normally ends where the next folder starts; the last folder ends
    at the end of the cabinet.  When the final CFDATA block is split, the
    cabinet ends in the middle of its payload and the next cabinet's
    continuation folder starts with the remainder, which the caller
    concatenates.
    """

    folder = volume.folders[folder_index]
    start = folder.coff_start
    if folder_index + 1 < len(volume.folders):
        end = volume.folders[folder_index + 1].coff_start
    else:
        end = volume.size
    if end < start:
        raise CorruptionError(f"{volume.name}: overlapping CFFOLDER data ranges")
    return volume.buf[start:end]


def _last_block_is_incomplete(volume: "_Volume") -> bool:
    """Whether the final CFDATA block needs bytes from the next cabinet."""

    if not volume.folders:
        return False
    try:
        area = _folder_area(volume, len(volume.folders) - 1)
    except CorruptionError:
        return True
    position = 0
    payload_start = CFDATA_HEADER_SIZE + volume.rsvd_block
    while position < len(area):
        if len(area) - position < payload_start:
            return any(area[position:])
        _checksum, comp_size, _uncomp_size = struct.unpack_from(
            FMT_CFDATA, area, position
        )
        if position + payload_start + comp_size > len(area):
            return True
        position += payload_start + comp_size
    return False


def _folder_is_empty(volume: "_Volume", folder_index: int) -> bool:
    try:
        area = _folder_area(volume, folder_index)
    except CorruptionError:
        return False
    return len(area) < CFDATA_HEADER_SIZE + volume.rsvd_block


def _has_continuation_marker(volume: "_Volume") -> bool:
    return any(
        entry.folder in (FOLDER_CONTINUED_FROM_PREV, FOLDER_CONTINUED_BOTH)
        for entry in volume.files
    )


def _volume_continues(previous: "_Volume", volume: "_Volume") -> bool:
    """Whether ``volume``'s first folder continues ``previous``'s last folder.

    Chain adjacency has already been established from the registered links,
    so local file names are irrelevant here: only the CFFILE continuation
    markers and the truncated final CFDATA block decide.
    """

    if previous.index + 1 != volume.index:
        return False
    if _has_continuation_marker(volume):
        return True
    # Some producers omit the CFFILE marker on a cabinet with no new file
    # records; fall back to the truncated final CFDATA block.
    return _last_block_is_incomplete(previous)


def _resolve_local_folder(volume: "_Volume", entry: "_FileEntry") -> Optional[int]:
    if entry.folder in (FOLDER_CONTINUED_FROM_PREV, FOLDER_CONTINUED_BOTH):
        return 0 if volume.folders else None
    if entry.folder == FOLDER_CONTINUED_TO_NEXT:
        return len(volume.folders) - 1 if volume.folders else None
    if entry.folder >= len(volume.folders):
        return None
    return entry.folder


def _decode_file(entry: "_FileEntry", flattern: bool) -> CabFile:
    cabfile = CabFile()
    cabfile._date_decode(entry.date)
    cabfile._time_decode(entry.time)
    cabfile._attr_decode(entry.attr)
    cabfile._filename = entry.name
    if flattern:
        cabfile._filename = os.path.basename(entry.name.replace("\\", "/"))
    return cabfile


def _find_successor(
    chain: _Chain, members: Sequence[_Volume], used: Set[int]
) -> Tuple[
    Optional[_Volume],
    Optional[CabMissingVolume],
    Optional[CabVolumeIssue],
]:
    """Find the next cabinet from the registered header chain.

    Matching uses the cabinet index and the reciprocal registered names.
    A local file that merely reuses the expected name but points back to a
    different cabinet is reported, never spliced into this chain.
    """

    current = chain.volumes[-1]
    if not current.next_name:
        return None, None, None

    expected_index = current.index + 1
    expected_name = current.next_name

    available = [
        volume
        for volume in members
        if id(volume) not in used and volume is not current
    ]
    candidates = [
        volume for volume in available if volume.index == expected_index
    ]

    def named_like(volume: _Volume) -> bool:
        return _same_name(volume.name, expected_name)

    def points_back(volume: _Volume) -> bool:
        return bool(volume.prev_name) and _same_name(volume.prev_name, current.name)

    strong = [volume for volume in candidates if named_like(volume) and points_back(volume)]
    if len(strong) > 1:
        return (
            None,
            None,
            CabVolumeIssue(
                code=CabVolumeIssueCode.DUPLICATE_VOLUME,
                message=(
                    f"{current.name} registers {expected_name} as its successor, "
                    "but several local volumes claim it"
                ),
                volumes=(_volume_label(current),)
                + tuple(_volume_label(volume) for volume in strong),
            ),
        )
    if strong:
        return strong[0], None, None

    # A lookalike from another site: correct number and name, wrong
    # registered predecessor.  Report both real files.
    lookalikes = [volume for volume in candidates if named_like(volume)]
    if lookalikes:
        return (
            None,
            None,
            CabVolumeIssue(
                code=CabVolumeIssueCode.RELATION_MISMATCH,
                message=(
                    f"{current.name} registers {expected_name} as its successor, "
                    "but the local copy points back to another cabinet"
                ),
                volumes=(_volume_label(current),)
                + tuple(_volume_label(volume) for volume in lookalikes),
            ),
        )

    # The next-but-one cabinet says it follows the absent volume: this is the
    # "volume 3 arrived before volume 2" case.
    jumps = [
        volume
        for volume in available
        if volume.index == expected_index + 1
        and _same_name(volume.prev_name, expected_name)
        and not named_like(volume)
    ]
    if jumps:
        jumps.sort(key=lambda volume: volume.order)
        return (
            jumps[0],
            CabMissingVolume(name=expected_name, index=expected_index),
            None,
        )

    return None, CabMissingVolume(name=expected_name, index=expected_index), None


def _build_chain(start: _Volume, members: Sequence[_Volume], used: Set[int]) -> _Chain:
    chain = _Chain(volumes=[start])
    used.add(id(start))

    if start.index != 0:
        if start.prev_name:
            chain.missing.append(
                CabMissingVolume(name=start.prev_name, index=start.index - 1)
            )
        for index in range(0, start.index):
            if index == start.index - 1 and start.prev_name:
                continue
            chain.missing.append(CabMissingVolume(name=None, index=index))

    while True:
        successor, missing, issue = _find_successor(chain, members, used)
        if issue is not None:
            chain.issues.append(issue)
            break
        if missing is not None:
            chain.missing.append(missing)
        if successor is None:
            break
        chain.volumes.append(successor)
        used.add(id(successor))
    return chain


def _build_chains(volumes: Sequence[_Volume]) -> List[_Chain]:
    """Split supplied volumes into independent registered chains."""

    by_set_id: Dict[int, List[_Volume]] = {}
    for volume in volumes:
        by_set_id.setdefault(volume.set_id, []).append(volume)

    chains: List[_Chain] = []
    for members in by_set_id.values():
        used: Set[int] = set()
        ordered = sorted(members, key=lambda item: (item.index, item.order))
        for start in ordered:
            if id(start) in used:
                continue
            chains.append(_build_chain(start, members, used))

    for chain in chains:
        seen: Dict[int, List[_Volume]] = {}
        for volume in chain.volumes:
            seen.setdefault(volume.index, []).append(volume)
        for index, duplicates in seen.items():
            if len(duplicates) > 1:
                chain.issues.append(
                    CabVolumeIssue(
                        code=CabVolumeIssueCode.DUPLICATE_VOLUME,
                        message=(
                            f"cabinet {index} is supplied more than once: "
                            + ", ".join(volume.name for volume in duplicates)
                        ),
                        volumes=tuple(_volume_label(volume) for volume in duplicates),
                    )
                )

    chains.sort(
        key=lambda chain: (
            chain.first_index,
            min((volume.order for volume in chain.volumes), default=0),
            min((volume.name for volume in chain.volumes), default=""),
        )
    )
    return chains


def _status_is(status: CabSetStatus, expected: CabSetStatus) -> bool:
    return getattr(status, "value", status) == expected.value


def _chain_status(chain: _Chain) -> CabSetStatus:
    if chain.issues:
        return CabSetStatus.MISMATCH
    if chain.missing:
        return CabSetStatus.MISSING
    return CabSetStatus.COMPLETE


def _folder_map(
    chain: _Chain,
) -> Tuple[Dict[Tuple[int, int], int], Set[int], Dict[int, int]]:
    """Map (chain position, local folder) to a logical folder index.

    A continuation cabinet's first folder is the same logical folder as the
    previous supplied cabinet's last folder.  This also holds when the
    intermediate cabinet is still missing: the continuation is recognised
    from its registered predecessor name, and the logical folder is marked as
    having a gap so its bytes are not spliced across the missing volume.
    """

    mapping: Dict[Tuple[int, int], int] = {}
    compressions: List[int] = []
    head_missing: Set[int] = set()
    gaps: Dict[int, int] = {}

    for position, volume in enumerate(chain.volumes):
        continues = False
        gap = False
        volume_head_missing = position == 0 and volume.index != 0
        if position > 0:
            previous = chain.volumes[position - 1]
            if chain.is_adjacent(position):
                continues = _volume_continues(previous, volume)
            elif volume.prev_name and not _folder_is_empty(volume, 0):
                # The registered predecessor is absent.  Its folder started
                # in that missing cabinet, so the data cannot be spliced onto
                # the volume before the gap.
                continues = True
                gap = True

        skip_first = continues and bool(volume.folders) and _folder_is_empty(volume, 0)
        if continues and compressions:
            logical = len(compressions) - 1
            if volume.folders and not skip_first:
                expected = compressions[logical]
                actual = volume.folders[0].compression
                if expected != actual:
                    chain.issues.append(
                        CabVolumeIssue(
                            code=CabVolumeIssueCode.RELATION_MISMATCH,
                            message=(
                                f"{volume.name} continues "
                                f"{chain.volumes[position - 1].name} with "
                                f"compression 0x{actual:x}, expected 0x{expected:x}"
                            ),
                            volumes=(
                                _volume_label(chain.volumes[position - 1]),
                                _volume_label(volume),
                            ),
                        )
                    )
            if not skip_first:
                mapping[(position, 0)] = logical
            if gap:
                gaps.setdefault(logical, position)
            start = 1 if not skip_first else 0
        else:
            logical = len(compressions)
            if volume.prev_name and position > 0:
                # Its first folder started in a cabinet that is not here.
                head_missing.add(logical)
            start = 0

        for local_index in range(start, len(volume.folders)):
            mapping[(position, local_index)] = len(compressions)
            compressions.append(volume.folders[local_index].compression)
            if volume_head_missing or (
                position > 0 and not chain.is_adjacent(position)
            ):
                # The start of this folder lives in a cabinet that never
                # arrived, so no file may be presented from its prefix.
                head_missing.add(len(compressions) - 1)

    return mapping, head_missing, gaps


def _segment(segments: Sequence[Tuple[str, bytes]]) -> Tuple[bytes, List[Tuple[int, int, str]]]:
    stream = b"".join(segment for _name, segment in segments)
    spans: List[Tuple[int, int, str]] = []
    offset = 0
    for name, segment in segments:
        spans.append((offset, offset + len(segment), name))
        offset += len(segment)
    return stream, spans


def _volumes_for_range(
    spans: Sequence[Tuple[int, int, str]], start: int, end: int
) -> Tuple[str, ...]:
    names: List[str] = []
    for span_start, span_end, name in spans:
        if start < span_end and end > span_start and name not in names:
            names.append(name)
    return tuple(names)


def _parse_folder_data(
    chain: _Chain,
    folder_index: int,
    compression: int,
    segments: Sequence[Tuple[str, bytes]],
    rsvd_block: int = 0,
) -> _FolderData:
    data = _FolderData(compression=compression)
    stream, spans = _segment(segments)
    position = 0
    zdict = b""
    block_index = 0
    while position < len(stream):
        if len(stream) - position < CFDATA_HEADER_SIZE:
            if any(stream[position:]):
                data.complete = False
            break
        try:
            checksum, comp_size, uncomp_size = struct.unpack_from(
                FMT_CFDATA, stream, position
            )
        except struct.error:
            data.complete = False
            break
        if (
            comp_size == 0
            and uncomp_size == 0
            and position + CFDATA_HEADER_SIZE >= len(stream)
        ):
            break
        if compression == COMPRESSION_TYPE_NONE and comp_size != uncomp_size:
            raise CorruptionError(
                f"mismatched data {comp_size} != {uncomp_size} in cabinet "
                f"{', '.join(volume.name for volume in chain.volumes)}"
            )
        payload_start = position + CFDATA_HEADER_SIZE + rsvd_block
        payload_end = payload_start + comp_size
        if payload_end > len(stream):
            # This block is only completed by a volume that has not arrived.
            data.complete = False
            break
        payload = stream[payload_start:payload_end]
        if checksum != 0:
            checksum_actual = _checksum_compute(payload)
            header = struct.pack("<HH", comp_size, uncomp_size)
            checksum_actual = _checksum_compute(header, checksum_actual)
            if checksum_actual != checksum:
                raise CorruptionError(
                    "invalid CFDATA checksum in cabinet "
                    + ", ".join(volume.name for volume in chain.volumes)
                )
        if compression == COMPRESSION_TYPE_MSZIP:
            if payload[:2] != b"CK":
                raise CorruptionError(
                    "compression header invalid "
                    + payload[:2].decode(errors="replace")
                )
            decompressor = zlib.decompressobj(-zlib.MAX_WBITS, zdict=zdict)
            try:
                block = decompressor.decompress(payload[2:])
                block += decompressor.flush()
            except zlib.error as error:
                raise CorruptionError("Failed to decompress") from error
            zdict = block
        else:
            block = payload
        if len(block) != uncomp_size:
            raise CorruptionError(
                f"decompressor result invalid, expected {uncomp_size:x}, "
                f"got {len(block):x}"
            )
        used: Dict[str, int] = {}
        for span_start, span_end, span_name in spans:
            overlap = min(payload_end, span_end) - max(position, span_start)
            if overlap > 0:
                used[span_name] = used.get(span_name, 0) + overlap
        data.blocks.append(
            _BlockRange(
                folder=folder_index,
                index=block_index,
                uncomp_start=len(data.buf),
                uncomp_end=len(data.buf) + len(block),
                volumes=_volumes_for_range(spans, position, payload_end),
                bytes_used=used,
            )
        )
        data.buf += block
        block_index += 1
        position = payload_end
    return data


def _refs_for_file(
    data: Optional[_FolderData], folder: Optional[int], start: int, end: int
) -> Tuple[CabBlockRef, ...]:
    if data is None or folder is None:
        return ()
    refs: List[CabBlockRef] = []
    for block in data.blocks:
        if start < block.uncomp_end and end > block.uncomp_start:
            for volume_name in block.volumes:
                ref = CabBlockRef(volume=volume_name, folder=folder, index=block.index)
                if ref not in refs:
                    refs.append(ref)
    return tuple(refs)


def _merge_file_records(
    chain: _Chain,
    folder_mapping: Dict[Tuple[int, int], int],
    folder_data: Dict[int, _FolderData],
    flattern: bool,
) -> Dict[str, CabFile]:
    # (display name, logical folder) -> merged record
    records: Dict[Tuple[str, Optional[int]], CabFile] = {}
    owners: Dict[Tuple[str, Optional[int]], str] = {}

    for position, volume in enumerate(chain.volumes):
        for entry in volume.files:
            local_folder = _resolve_local_folder(volume, entry)
            logical_folder = (
                folder_mapping.get((position, local_folder))
                if local_folder is not None
                else None
            )
            display_name = (
                os.path.basename(entry.name.replace("\\", "/"))
                if flattern
                else entry.name
            )
            key = (display_name, logical_folder)
            stored = records.get(key)
            if stored is None:
                cabfile = _decode_file(entry, flattern)
                cabfile._record_start = entry.offset  # type: ignore[attr-defined]
                cabfile._record_end = entry.offset + entry.size  # type: ignore[attr-defined]
                cabfile._ambiguous = False  # type: ignore[attr-defined]
                records[key] = cabfile
                owners[key] = volume.name
            else:
                # Continuation records repeat the original size and carry
                # either the same offset in every cabinet or a cumulative
                # offset.  Both describe the same original range, so take the
                # union rather than summing duplicates.
                other_start = entry.offset
                other_end = entry.offset + entry.size
                stored._record_start = min(  # type: ignore[attr-defined]
                    stored._record_start, other_start  # type: ignore[attr-defined]
                )
                stored._record_end = max(  # type: ignore[attr-defined]
                    stored._record_end, other_end  # type: ignore[attr-defined]
                )
                if owners[key] == volume.name:
                    # Two records in one cabinet are a genuine ambiguity.
                    stored._ambiguous = True  # type: ignore[attr-defined]

    result: Dict[str, CabFile] = {}
    for (display_name, logical_folder), cabfile in records.items():
        start = cabfile._record_start  # type: ignore[attr-defined]
        end = cabfile._record_end  # type: ignore[attr-defined]
        data = folder_data.get(logical_folder) if logical_folder is not None else None
        cabfile.volume_refs = _refs_for_file(data, logical_folder, start, end)
        cabfile.volumes = tuple(
            dict.fromkeys(ref.volume for ref in cabfile.volume_refs)
        )
        cabfile.volume_offsets = {
            volume_name: sum(
                block.bytes_used.get(volume_name, 0)
                for block in (data.blocks if data is not None else [])
            )
            for volume_name in cabfile.volumes
        }
        blocks_by_volume: Dict[str, List[int]] = {}
        for ref in cabfile.volume_refs:
            blocks_by_volume.setdefault(ref.volume, []).append(ref.index)
        cabfile.volume_blocks = {
            volume_name: tuple(dict.fromkeys(blocks))
            for volume_name, blocks in blocks_by_volume.items()
        }

        if cabfile._ambiguous:  # type: ignore[attr-defined]
            cabfile.status = CabFileStatus.MISMATCH
            cabfile.missing_volumes = ()
            cabfile.buf = b""
        elif logical_folder is None or data is None:
            cabfile.status = CabFileStatus.MISSING
            cabfile.missing_volumes = tuple(str(item) for item in chain.missing)
            cabfile.buf = b""
        elif data.head_missing:
            cabfile.status = CabFileStatus.MISSING
            cabfile.missing_volumes = tuple(str(item) for item in chain.missing)
            cabfile.buf = b""
        elif len(data.buf) >= end:
            cabfile.buf = data.buf[start:end]
            cabfile.status = CabFileStatus.READY
            cabfile.missing_volumes = ()
        else:
            # Never expose a partial file as if it were the original.
            cabfile.buf = b""
            cabfile.status = CabFileStatus.MISSING
            cabfile.missing_volumes = tuple(str(item) for item in chain.missing)

        if display_name in result:
            result[display_name].status = CabFileStatus.MISMATCH
            result[display_name].missing_volumes = ()
            cabfile.status = CabFileStatus.MISMATCH
        result[display_name] = cabfile
    return result


def _dedupe_issues(issues: Sequence[CabVolumeIssue]) -> List[CabVolumeIssue]:
    seen: Set[Tuple[str, frozenset]] = set()
    unique: List[CabVolumeIssue] = []
    for issue in issues:
        key = (issue.code.value, frozenset(issue.volumes))
        if key in seen:
            continue
        seen.add(key)
        unique.append(issue)
    return unique


def _build_archive(chain: _Chain, flattern: bool) -> "CabArchive":
    from cabarchive.archive import CabArchive

    archive: "CabArchive" = CabArchive()
    archive.volume_info = [volume.info for volume in chain.volumes]
    archive.issues = list(chain.issues)
    archive.missing_volumes = tuple(str(item) for item in chain.missing)
    archive.missing_indices = tuple(
        item.index for item in chain.missing if item.index is not None
    )
    archive.status = _chain_status(chain)
    archive.set_id = chain.volumes[0].set_id if chain.volumes else 0
    archive.volume_status = archive.status
    archive.volume_names = tuple(volume.name for volume in chain.volumes)
    archive.group_id = (chain.volumes[0].set_id << 16) | chain.volumes[0].index

    folder_mapping, head_missing, gaps = _folder_map(chain)
    archive.issues = _dedupe_issues(chain.issues)
    archive.status = _chain_status(chain)
    logical_compressions: Dict[int, int] = {}
    for (position, local_index), logical in folder_mapping.items():
        logical_compressions[logical] = chain.volumes[position].folders[
            local_index
        ].compression

    segments: Dict[int, List[Tuple[str, bytes]]] = {}
    for position, volume in enumerate(chain.volumes):
        for local_index in range(len(volume.folders)):
            logical = folder_mapping[(position, local_index)]
            try:
                area = _folder_area(volume, local_index)
            except CorruptionError as error:
                chain.issues.append(
                    CabVolumeIssue(
                        code=CabVolumeIssueCode.CORRUPT_VOLUME,
                        message=str(error),
                        volumes=(_volume_label(volume),),
                    )
                )
                area = b""
            if logical in gaps and position >= gaps[logical]:
                # Do not splice across a missing cabinet.
                continue
            segments.setdefault(logical, []).append((volume.name, area))

    # The last CFDATA block of an incomplete cabinet is cut short: its
    # header still declares the full compressed size, while the payload
    # continues in the next cabinet.  Concatenating the folder areas in
    # cabinet order is therefore sufficient; a consumer only has to avoid
    # declaring that block complete until the remainder exists.

    folder_data: Dict[int, _FolderData] = {}
    for logical in range(len(logical_compressions)):
        compression = logical_compressions.get(logical, COMPRESSION_TYPE_NONE)
        if logical in head_missing:
            # The start of this stream lives in a cabinet that never arrived;
            # there is no valid prefix to decode yet.
            folder_data[logical] = _FolderData(
                compression=compression, complete=False, head_missing=True
            )
            continue
        try:
            folder = _parse_folder_data(
                chain,
                logical,
                compression,
                segments.get(logical, []),
                rsvd_block=next(
                    (
                        volume.rsvd_block
                        for volume in chain.volumes
                        if volume.folders
                    ),
                    0,
                ),
            )
        except (CorruptionError, NotSupportedError) as error:
            chain.issues.append(
                CabVolumeIssue(
                    code=CabVolumeIssueCode.CORRUPT_VOLUME,
                    message=str(error),
                    volumes=tuple(_volume_label(volume) for volume in chain.volumes),
                )
            )
            folder = _FolderData(compression=compression, complete=False)
        folder_data[logical] = folder

    archive.issues = _dedupe_issues(chain.issues)
    archive.status = _chain_status(chain)
    archive._volume_chain = chain  # type: ignore[attr-defined]
    archive._volume_sources = {  # type: ignore[attr-defined]
        volume.name: volume.buf for volume in chain.volumes
    }

    for cabfile in _merge_file_records(
        chain, folder_mapping, folder_data, flattern
    ).values():
        archive[cabfile.filename or ""] = cabfile

    archive.missing = archive.missing_volumes
    archive.complete = _status_is(archive.status, CabSetStatus.COMPLETE)
    archive.is_ready = archive.complete
    archive.is_missing = _status_is(archive.status, CabSetStatus.MISSING)
    archive.is_mismatch = _status_is(archive.status, CabSetStatus.MISMATCH)
    archive.has_issues = bool(archive.issues)
    return archive


class CabVolumeSet:
    """The independent cabinet chains found in one intake call.

    Volumes that merely share a ``setID`` but whose registered links do not
    agree are kept in separate groups, so two files with the same name can
    each be returned to the chain they really belong to.
    """

    def __init__(self, groups: Iterable["CabArchive"]):
        self.groups: List["CabArchive"] = list(groups)
        self.issues: List[CabVolumeIssue] = [
            issue for group in self.groups for issue in group.issues
        ]
        self.missing_volumes: Tuple[str, ...] = tuple(
            dict.fromkeys(
                name for group in self.groups for name in group.missing_volumes
            )
        )
        self.missing_indices: Tuple[int, ...] = tuple(
            dict.fromkeys(
                index for group in self.groups for index in group.missing_indices
            )
        )
        # Delivered volumes are retained so repeated intake can deepen a
        # group without re-reading the same local files.
        self.delivered: Dict[str, bytes] = {}

    def __iter__(self):
        return iter(self.groups)

    def __len__(self) -> int:
        return len(self.groups)

    def __getitem__(self, index: int) -> "CabArchive":
        return self.groups[index]

    @property
    def archives(self) -> List["CabArchive"]:
        return self.groups

    @property
    def files(self) -> List[CabFile]:
        return [cabfile for group in self.groups for cabfile in group.values()]

    @property
    def status(self) -> CabSetStatus:
        if any(_status_is(group.status, CabSetStatus.MISMATCH) for group in self.groups):
            return CabSetStatus.MISMATCH
        if any(_status_is(group.status, CabSetStatus.MISSING) for group in self.groups):
            return CabSetStatus.MISSING
        return CabSetStatus.COMPLETE

    @property
    def complete(self) -> bool:
        return _status_is(self.status, CabSetStatus.COMPLETE)

    @property
    def ready(self) -> bool:
        return self.complete

    @property
    def incomplete(self) -> bool:
        return _status_is(self.status, CabSetStatus.MISSING)

    @property
    def mismatched(self) -> bool:
        return _status_is(self.status, CabSetStatus.MISMATCH)

    @property
    def missing(self) -> Tuple[str, ...]:
        """Alias for :attr:`missing_volumes`."""
        return self.missing_volumes

    @property
    def primary(self) -> Optional["CabArchive"]:
        """The chain most likely to be the requested original.

        Complete chains win over incomplete ones, then the chain with the
        most delivered volumes.  This keeps the real three-volume set primary
        even when a one-volume lookalike from another site was handed over
        first.
        """

        if not self.groups:
            return None
        return sorted(
            self.groups,
            key=lambda group: (
                0 if _status_is(group.status, CabSetStatus.COMPLETE) else 1,
                -len(group.volume_info),
                group.volume_info[0].index if group.volume_info else 0,
                min(
                    (info.path or info.name for info in group.volume_info),
                    default="",
                ),
            ),
        )[0]

    def extend(
        self, volumes: Iterable[VolumeInput], flattern: bool = False
    ) -> "CabVolumeSet":
        """Re-read the set with additional volumes.

        Already delivered volumes are kept, so a caller can hand over one
        volume at a time; a file independently confirmed earlier is rebuilt
        once, not re-entered per delivery.
        """

        combined: Dict[str, bytes] = dict(self.delivered)
        if isinstance(volumes, Mapping):
            combined.update(volumes)
        else:
            for volume in volumes:
                if isinstance(volume, tuple):
                    combined[volume[0]] = volume[1]
                else:
                    path = os.fspath(volume)
                    with open(path, "rb") as file_handle:
                        combined[os.path.basename(path)] = file_handle.read()
        return read_volumes(combined, flattern=flattern)

    def find_files(self, filename: str) -> List[CabFile]:
        """Return same-named files from every group, in group order."""

        found: List[CabFile] = []
        for group in self.groups:
            cabfile = group.get(filename)
            if cabfile is not None:
                found.append(cabfile)
        return found

    def find_matches(self, filename: str) -> List[CabFileMatch]:
        """Return same-named files paired with the chain they belong to."""

        matches: List[CabFileMatch] = []
        for group in self.groups:
            cabfile = group.get(filename)
            if cabfile is not None:
                matches.append(CabFileMatch(file=cabfile, archive=group))
        return matches

    def group_for(self, filename: str) -> List["CabArchive"]:
        """Return every group that contains ``filename``."""

        return [group for group in self.groups if filename in group]

    def archives_for(self, filename: str) -> List["CabArchive"]:
        """Alias for :meth:`group_for`."""
        return self.group_for(filename)

    def __repr__(self) -> str:
        return f"CabVolumeSet({self.groups!r})"


def _load_volume(volume: VolumeInput, order: int) -> _Volume:
    if isinstance(volume, tuple):
        if len(volume) != 2:
            raise TypeError("volume tuples must be (name: str, buf: bytes)")
        name, buf = volume
        if not isinstance(name, str) or not isinstance(buf, bytes):
            raise TypeError("volume tuples must be (name: str, buf: bytes)")
        return _parse_volume(name, buf, None, order)
    if isinstance(volume, (bytes, bytearray, memoryview)):
        # A raw blob has no local name, so it cannot be matched against the
        # names registered in the neighbouring headers.  Use a (name, bytes)
        # pair instead.
        raise TypeError(
            "raw volume blobs need a registered name; use (name, bytes)"
        )
    try:
        path = os.fspath(volume)
    except TypeError as error:
        raise TypeError(
            "volumes must be paths, (name, bytes) pairs, or raw blobs"
        ) from error
    with open(path, "rb") as file_handle:
        buf = file_handle.read()
    if isinstance(path, bytes):
        name = os.path.basename(os.fsdecode(path))
    else:
        name = os.path.basename(path)
    return _parse_volume(name, buf, os.fsdecode(path), order)


def read_volumes(
    volumes: Union[Iterable[VolumeInput], Mapping[str, bytes]], flattern: bool = False
) -> CabVolumeSet:
    """Read one or more local cabinet volumes.

    Args:
        volumes: Local paths, ``(registered_name, bytes)`` pairs, or a mapping
            of names to blobs.  Order does not matter and the group may be
            incomplete.
        flattern: Disregard the archive directory structure.

    Returns:
        A :class:`CabVolumeSet` with one :class:`CabArchive` per detected
        chain.  Missing volumes and relationship problems are reported on
        each archive instead of raising.

    Raises:
        CorruptionError: A supplied volume is malformed.
        NotSupportedError: A volume uses unsupported compression.
    """

    if isinstance(volumes, Mapping):
        items: Iterable[VolumeInput] = list(volumes.items())
    elif isinstance(volumes, (str, os.PathLike)):
        items = [volumes]  # type: ignore[list-item]
    else:
        items = volumes

    parsed: List[_Volume] = []
    for order, volume in enumerate(items):
        parsed.append(_load_volume(volume, order))
    if not parsed:
        raise CorruptionError("No cabinet volumes were supplied")

    chains = _build_chains(parsed)
    archives = [_build_archive(chain, flattern) for chain in chains]
    result = CabVolumeSet(archives)
    for archive in archives:
        result.delivered.update(archive._volume_sources)  # type: ignore[attr-defined]
    return result


def open_volumes(
    volumes: Union[Iterable[VolumeInput], Mapping[str, bytes]], flattern: bool = False
) -> "CabArchive":
    """Read a split cabinet set and return its primary archive.

    The primary archive is the chain starting at cabinet 0 when one exists.
    Chains belonging to other sites remain available through ``archive.groups``
    and ``archive.volume_set``.
    """

    volume_set = read_volumes(volumes, flattern=flattern)
    primary = volume_set.primary
    if primary is None:
        raise CorruptionError("No cabinet volumes were supplied")
    primary.groups = volume_set.groups
    primary.volume_set = volume_set
    return primary


__all__ = [
    "CabFileMatch",
    "CabFileStatus",
    "CabMissingVolume",
    "CabSetStatus",
    "CabVolumeInfo",
    "CabVolumeIssue",
    "CabVolumeIssueCode",
    "CabVolumeSet",
    "open_volumes",
    "read_volumes",
]
