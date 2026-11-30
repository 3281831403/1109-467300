#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# Copyright (C) 2015-2020 Richard Hughes <richard@hughsie.com>
#
# SPDX-License-Identifier: LGPL-2.1+

import datetime

from typing import TYPE_CHECKING, Dict, Optional, Tuple

if TYPE_CHECKING:
    from cabarchive.volumes import CabFileStatus


def _default_file_status() -> "CabFileStatus":
    # Imported lazily: cabarchive.volumes depends on CabFile.
    from cabarchive.volumes import CabFileStatus

    return CabFileStatus.READY


class CabBlockRef:
    """A reference to one CFDATA block in a cabinet volume set.

    ``volume`` is the local file name that supplied (part of) the block and
    ``index`` is the zero-based block index inside the logical folder.
    ``folder`` identifies the logical folder the block belongs to.
    """

    __slots__ = ("volume", "folder", "index")

    def __init__(self, volume: str, folder: int, index: int):
        self.volume = volume
        self.folder = folder
        self.index = index

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CabBlockRef):
            return NotImplemented
        return (
            self.volume == other.volume
            and self.folder == other.folder
            and self.index == other.index
        )

    def __hash__(self) -> int:
        return hash((self.volume, self.folder, self.index))

    @property
    def block(self) -> int:
        """Alias for :attr:`index`."""
        return self.index

    @property
    def block_index(self) -> int:
        """Alias for :attr:`index`."""
        return self.index

    def __repr__(self) -> str:
        return (
            f"CabBlockRef(volume={self.volume!r}, "
            f"folder={self.folder}, index={self.index})"
        )


def _is_ascii(text: str) -> bool:
    """Check if a string is ASCII only"""
    if not text:
        return False
    return all(ord(c) < 128 for c in text)


class CabFile:
    """An object representing a file in a Cab archive

    Any number of CabFile instances can be stored in a CabArchive.
    A new instance can be created with just the data bytes or with an additional
    ``mtime``. If the modification time is not set then the current date and time
    is used, which may be unhelpful if you require a reproducable builds.

    .. code-block:: python

        cff = CabFile(b"test123")

    """

    def __init__(
        self,
        buf: Optional[bytes] = None,
        filename: Optional[str] = None,
        mtime: Optional[datetime.datetime] = None,
    ):
        self._filename: Optional[str] = filename  #: filename to use in the archive
        self.buf = buf  #: bytes to use for the file contents
        self.date: Optional[datetime.date]  #: date the file was created
        self.time: Optional[datetime.time]  #: time the file was created
        if mtime:
            self.date = mtime.date()
            self.time = mtime.time()
        else:
            self.date = datetime.date.today()
            self.time = datetime.datetime.now().time()
        self.is_readonly = False  #: set if file is read-only
        self.is_hidden = False  #: set if file is hidden
        self.is_system = False  #: set if file is a system file
        self.is_arch = False  #: set if file modified since last backup
        self.is_exec = False  #: set if file is executable
        self.volume_refs: Tuple[CabBlockRef, ...] = ()  #: volumes and blocks used
        self.volumes: Tuple[str, ...] = ()  #: volume names used
        self.volume_offsets: Dict[str, int] = {}  #: bytes per volume
        self.volume_blocks: Dict[str, Tuple[int, ...]] = {}  #: blocks per volume
        self.status: "CabFileStatus" = _default_file_status()  #: volume-set status
        self.missing_volumes: Tuple[str, ...] = ()  #: what is still needed

    @property
    def block_refs(self) -> Tuple[CabBlockRef, ...]:
        """Alias for :attr:`volume_refs`."""
        return self.volume_refs

    @property
    def blocks(self) -> Tuple[CabBlockRef, ...]:
        """Alias for :attr:`volume_refs`."""
        return self.volume_refs

    @property
    def used_volumes(self) -> Tuple[str, ...]:
        """Alias for :attr:`volumes`."""
        return self.volumes

    @property
    def is_ready(self) -> bool:
        return getattr(self.status, "value", self.status) == "ready"

    @property
    def is_missing(self) -> bool:
        return getattr(self.status, "value", self.status) == "missing"

    @property
    def is_mismatch(self) -> bool:
        return getattr(self.status, "value", self.status) == "mismatch"

    def __len__(self) -> int:
        if not self.buf:
            return 0
        return len(self.buf)

    @property
    def filename(self) -> Optional[str]:
        return self._filename

    @filename.setter
    def filename(self, filename: str) -> None:
        if filename:
            self.is_name_utf8 = not _is_ascii(filename)
        self._filename = filename

    @property
    def _filename_win32(self) -> Optional[str]:
        if not self._filename:
            return None
        return self._filename.replace("/", "\\")

    def _attr_encode(self) -> int:
        """Get attributes on the file"""
        attr = 0x00
        if self.is_readonly:
            attr += 0x01
        if self.is_hidden:
            attr += 0x02
        if self.is_system:
            attr += 0x04
        if self.is_arch:
            attr += 0x20
        if self.is_exec:
            attr += 0x40
        if self.is_name_utf8:
            attr += 0x80
        return attr

    def _attr_decode(self, attr: int) -> None:
        """Set attributes on the file"""
        self.is_readonly = bool(attr & 0x01)
        self.is_hidden = bool(attr & 0x02)
        self.is_system = bool(attr & 0x04)
        self.is_arch = bool(attr & 0x20)
        self.is_exec = bool(attr & 0x40)
        self.is_name_utf8 = bool(attr & 0x80)

    def _date_decode(self, val: int) -> None:
        """Decode the MSCAB 32-bit date format"""
        try:
            self.date = datetime.date(
                1980 + ((val & 0xFE00) >> 9), (val & 0x01E0) >> 5, val & 0x001F
            )
        except ValueError as _:
            self.date = None

    def _time_decode(self, val: int) -> None:
        """Decode the MSCAB 32-bit time format"""
        try:
            self.time = datetime.time(
                (val & 0xF800) >> 11, (val & 0x07E0) >> 5, (val & 0x001F) * 2
            )
        except ValueError as _:
            self.time = None

    def _date_encode(self) -> int:
        """Encode the MSCAB 32-bit date format"""
        if not self.date or self.date.year < 1980:
            return 0
        return ((self.date.year - 1980) << 9) + (self.date.month << 5) + self.date.day

    def _time_encode(self) -> int:
        """Encode the MSCAB 32-bit time format"""
        if not self.time:
            return 0
        return (
            (self.time.hour << 11) + (self.time.minute << 5) + int(self.time.second / 2)
        )

    def __repr__(self) -> str:
        return f"CabFile({self.filename}:{len(self):x})"
