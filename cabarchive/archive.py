#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# Copyright (C) 2015-2020 Richard Hughes <richard@hughsie.com>
#
# SPDX-License-Identifier: LGPL-2.1+
#
# pylint: disable=protected-access

import fnmatch

from typing import Iterable, List, Mapping, Optional, Union

from cabarchive.file import CabFile
from cabarchive.parser import CabArchiveParser
from cabarchive.writer import CabArchiveWriter
from cabarchive.volumes import (
    CabFileStatus,
    CabMissingVolume,
    CabSetStatus,
    CabVolumeInfo,
    CabVolumeIssue,
    CabVolumeIssueCode,
    CabVolumeSet,
    VolumeInput,
    open_volumes,
    read_volumes,
)


class CabArchive(dict):
    """This instance allows parsing or writing a MS Cabinet archive.

    You can treat the CabArchive instance like a dictionary when reading
    and writing archives.

    For instance, loading an archive:

    .. code-block:: python

        with open("test.cab", "rb") as f:
            arc = CabArchive(f.read())
        cff = arc["test.txt"]
        print("filename", cff.filename)     # "test.txt"
        print("contents", cff.buf)          # b"test123"
        print("created", cff.date.year)     # 2015
        for fn in arc:
            print(fn)                       # "test.txt"

    ...or creating and saving an archive:

    .. code-block:: python

        arc = CabArchive()
        arc["test.txt"] = CabFile("test123".encode())
        with open("test.cab", "wb") as f:
            f.write(arc.save())
    """

    def __init__(self, buf: Optional[bytes] = None, flattern: bool = False):
        """Creates a CabArchive instance.

        Args:
            self: A CabArchive instance.
            buf: Binary blob loaded from disk.
            flattern: Disregard archive directory structure wen loading.

        Raises:
            CorruptionError: The cab file was invalid or corrupt.
            NotSupportedError: The format was not supported, e.g. unknown compression.
        """
        dict.__init__(self)

        self.set_id: int = 0  #: The "Set ID" used for multi-file archives
        self.volume_info: List[CabVolumeInfo] = []  #: Supplied volume headers
        self.missing_volumes: tuple = ()  #: Names/indexes not yet delivered
        self.missing_indices: tuple = ()  #: Cabinet indexes not yet delivered
        self.groups: List["CabArchive"] = []  #: All chains found at intake
        self.volume_set: Optional[CabVolumeSet] = None  #: Intake result
        self.issues: List[CabVolumeIssue] = []  #: Relationship diagnostics
        self.status: CabSetStatus = CabSetStatus.COMPLETE  #: Set state
        self.volume_status: CabSetStatus = CabSetStatus.COMPLETE
        self.volume_names: tuple = ()  #: Supplied volume names
        self.group_id: int = 0  #: Intake chain identifier
        self.missing: tuple = ()  #: Alias for missing_volumes
        self.complete: bool = True  #: True when the original can be released
        self.is_ready: bool = True
        self.is_missing: bool = False
        self.is_mismatch: bool = False
        self.has_issues: bool = False

        # load archive
        if buf:
            CabArchiveParser(self, flattern=flattern).parse(buf)

    def __setitem__(self, key: str, val: CabFile) -> None:
        assert isinstance(key, str)
        assert isinstance(val, CabFile)
        val.filename = key
        dict.__setitem__(self, key, val)

    def parse(self, buf: bytes) -> None:
        """Parse .cab binary data

        This is the traditional single-volume entry point.  Use
        :meth:`from_volumes` or :func:`cabarchive.read_volumes` for a real
        split cabinet set.

        Args:
            self: A CabArchive instance.
            bytes: Binary blob loaded from disk.

        Raises:
            CorruptionError: The cab file was invalid or corrupt.
            NotSupportedError: The format was not supported, e.g. unknown compression.

        """
        CabArchiveParser(self).parse(buf)

    @classmethod
    def from_volumes(
        cls,
        volumes: Union[Iterable[VolumeInput], "Mapping[str, bytes]"],
        flattern: bool = False,
        volume_names: Optional[Iterable[str]] = None,
    ) -> "CabArchive":
        """Load a real split cabinet set from local volumes.

        Args:
            cls: A CabArchive class.
            volumes: Local paths, ``(registered_name, bytes)`` pairs, or a
                mapping of names to blobs.  The order does not matter and the
                group may be incomplete.
            flattern: Disregard archive directory structure when loading.
            volume_names: Optional local file names when ``volumes`` yields
                raw blobs without names.

        Returns:
            The primary :class:`CabArchive`; other independent chains found in
            the same intake are available via ``archive.groups``.
        """
        if volume_names is not None:
            volumes = list(zip(volume_names, volumes))  # type: ignore[arg-type]
        return open_volumes(volumes, flattern=flattern)

    @classmethod
    def read_volumes(
        cls, volumes: Union[Iterable[VolumeInput], "Mapping[str, bytes]"], flattern: bool = False
    ) -> CabVolumeSet:
        """Load every independent cabinet chain found in ``volumes``."""
        return read_volumes(volumes, flattern=flattern)

    #: Backwards-friendly aliases for the split intake entry point.
    parse_volumes = from_volumes
    load_volumes = from_volumes

    def volumes_for(self, filename: str) -> tuple:
        """Volumes used to rebuild ``filename`` in this archive."""
        cabfile = self.get(filename)
        return cabfile.volumes if cabfile is not None else ()

    def blocks_for(self, filename: str) -> tuple:
        """CFDATA block references used to rebuild ``filename``."""
        cabfile = self.get(filename)
        return cabfile.volume_refs if cabfile is not None else ()

    def missing_for(self, filename: str) -> tuple:
        """Volumes still required before ``filename`` can be released."""
        cabfile = self.get(filename)
        return cabfile.missing_volumes if cabfile is not None else ()

    def find_file(self, glob: str) -> Optional[CabFile]:
        """Gets a file from the archive using a glob.

        Args:
            self: A CabArchive instance.
            glob: File glob, e.g. ``*.txt``
        Returns:
            The first CabFile that matches the filename glob, or None.
        """
        for fn in self:
            if fnmatch.fnmatch(fn, glob):
                return self[fn]
        return None

    def find_files(self, glob: str) -> List[CabFile]:
        """Gets files from the archive using a glob.

        Args:
            self: A CabArchive instance.
            glob: File glob, e.g. ``*.txt``
        Returns:
            All CabFile object that matches the filename glob, or None.
        """
        arr = []
        for fn in self:
            if fnmatch.fnmatch(fn, glob):
                arr.append(self[fn])
        return arr

    def save(self, compress: bool = False, sort: bool = True) -> bytes:
        """Returns cabinet file data, optionally compressed

        Args:
            self: A CabArchive instance.
            compress: If the binary data should be compressed.
            sort: If the file lists should be sorted in a predictable order
        Returns:
            The blob of memory that can be written to disk.
        """
        return CabArchiveWriter(self, compress=compress, sort=sort).write()

    @property
    def size(self) -> int:
        """Returns cabinet uncompressed data size"""
        return sum(len(cffile) for cffile in self.values())

    def __repr__(self) -> str:
        return f"CabArchive({[str(self[cabfile]) for cabfile in self]})"
