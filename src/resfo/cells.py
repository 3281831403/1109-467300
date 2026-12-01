"""
Lazy, indexed cell access for unformatted res files.

The regular :func:`resfo.read` and
:meth:`resfo.array_entry.ResArray.read_array` paths materialize a whole
array.  That is not possible for arrays whose length is around
``2**31`` elements: a ``DOUB`` array of ``2**31`` elements already
occupies 16 GiB of data, and a sparse file or an on-demand byte source
must not be expanded just to read a handful of cells.

This module provides :func:`read_cell` and :class:`CellInspector`.
They locate the single Fortran group that contains a zero-based index
from the fixed group geometry (1000 elements per numerical group, 105
for strings), verify the head and tail markers of *that touched
group*, decode only the requested element, and return a
:class:`~resfo._unformatted.cell_access.CellResult` carrying the record
occurrence, the index, the value (or the group validation failure) and
the real byte positions that an independent reader can use to
cross-check the answer.

Groups that are never touched are never inspected and never allocated.

The source can be:

* a filename or :class:`pathlib.Path` (an equivalent local sparse file
  is fine -- seeks and small reads do not materialize holes);
* a binary file-like object with ``seek``/``read``;
* any object implementing ``read_at(offset, size) -> bytes`` (or
  ``pread(offset, size) -> bytes``), i.e. a byte source that supplies
  the real bytes only at the requested positions.
"""

from __future__ import annotations

import os
from os import PathLike
from typing import (
    IO,
    TYPE_CHECKING,
    Any,
    Iterable,
    Optional,
    Protocol,
    Sequence,
    Union,
    cast,
    runtime_checkable,
)

from typing_extensions import Self

from resfo._unformatted.cell_access import (
    CellQuery,
    CellResult,
    read_cell_from_entry,
)
from resfo._unformatted.read import UnformattedResArray
from resfo.format import Format, check_correct_mode, get_stream, guess_format

if TYPE_CHECKING:
    from types import TracebackType

__all__ = [
    "CellInspector",
    "CellQuery",
    "CellReader",
    "CellResult",
    "RandomAccessByteSource",
    "cell_at",
    "get_cell",
    "get_cells",
    "read_cell",
    "read_cells",
]


@runtime_checkable
class RandomAccessByteSource(Protocol):
    """
    A byte source that supplies real bytes only where requested.

    Implementations may back a sparse equivalent file, an in-memory
    map of written extents, or any other virtual layout.  ``read_at``
    must return ``size`` bytes starting at ``offset`` (unwritten holes
    may be returned as zero bytes; reads at/beyond the virtual end
    should return ``b""`` like a file).
    """

    def read_at(self, offset: int, size: int) -> bytes: ...


class _PreadProvider:
    """Adapter exposing the ``read_at`` protocol via a ``pread`` method."""

    def __init__(self, source: Any) -> None:
        self._source = source

    def read_at(self, offset: int, size: int) -> bytes:
        return self._source.pread(offset, size)

    def close(self) -> None:
        close = getattr(self._source, "close", None)
        if callable(close):
            close()


class _ReadAtStream:
    """
    Minimal binary stream adapter around a :class:`RandomAccessByteSource`.

    It implements just ``tell``/``seek``/``read``/``close`` used by the
    unformatted parser and the cell geometry reads.  It never buffers
    or expands the virtual array.
    """

    def __init__(self, source: RandomAccessByteSource) -> None:
        self._source = source
        self._position = 0
        self.bytes_served = 0

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            self._position = int(offset)
        elif whence == os.SEEK_CUR:
            self._position += int(offset)
        elif whence == os.SEEK_END:
            size = getattr(self._source, "size", None)
            if size is None:
                raise OSError("byte source does not report a size for SEEK_END")
            self._position = int(size) + int(offset)
        else:
            raise ValueError(f"unsupported seek whence {whence}")
        return self._position

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            raise OSError("random access byte source requires an explicit read size")
        if size == 0:
            return b""
        data = self._source.read_at(self._position, size)
        if not isinstance(data, bytes):
            data = bytes(data)
        self.bytes_served += len(data)
        self._position += len(data)
        return data

    def close(self) -> None:
        close = getattr(self._source, "close", None)
        if callable(close):
            close()


Source = Union[str, PathLike[str], IO[Any], RandomAccessByteSource, Any]


def _resolve_stream(
    source: Source, fileformat: Optional[Format]
) -> tuple[IO[Any], bool, Optional[_ReadAtStream]]:
    """
    Turn any supported source into a binary stream.

    :returns: ``(stream, owns_stream, adapter)`` where ``adapter`` is
        the on-demand adapter when one was created (used for byte
        accounting).
    """
    if isinstance(source, (str, PathLike)):
        fmt = fileformat if fileformat is not None else guess_format(source)
        if fmt != Format.UNFORMATTED:
            raise ValueError(
                "resfo cell random access supports unformatted (binary) "
                f"res files only, got format {fmt}"
            )
        stream, _did_open = get_stream(source, Format.UNFORMATTED)
        return stream, True, None

    if hasattr(source, "read") and hasattr(source, "seek"):
        stream = cast("IO[Any]", source)
        fmt = fileformat if fileformat is not None else guess_format(stream)
        if fmt != Format.UNFORMATTED:
            raise ValueError(
                "resfo cell random access supports unformatted (binary) "
                f"res files only, got format {fmt}"
            )
        check_correct_mode(stream, Format.UNFORMATTED)
        return stream, False, None

    provider: Any = None
    if hasattr(source, "read_at"):
        provider = source
    elif hasattr(source, "pread"):
        provider = _PreadProvider(source)
    if provider is not None:
        adapter = _ReadAtStream(provider)
        return cast("IO[Any]", adapter), True, adapter

    raise TypeError(
        "cell source must be a path, a binary seekable file-like object, "
        "or an object with read_at(offset, size) (or pread(offset, size)); "
        f"got {type(source)!r}"
    )


class CellInspector:
    """
    Open a res source once and answer indexed cell queries across its
    records.

    Records are parsed lazily from the headers (data is skipped by seeks,
    never read).  Keyword occurrences are numbered from zero in file
    order, so two records carrying the same keyword -- for example the
    X231 ``2**31`` record and a later ordinary record -- stay distinct
    via ``occurrence``.

    Use as a context manager::

        with resfo.CellInspector("well.sparse.unrst") as cells:
            result = cells.query("WELLDOUB", 0)
            if result.ok:
                print(result.value, result.element_offset)
            else:
                print(result.error)

    The same inspector accepts a path, binary file-like or an
    ``read_at`` byte source.
    """

    def __init__(self, source: Source, *, fileformat: Optional[Format] = None) -> None:
        self._stream, self._owns_stream, self._adapter = _resolve_stream(
            source, fileformat
        )
        self._records: list[tuple[str, int, UnformattedResArray]] = []
        self._by_keyword: dict[str, list[int]] = {}
        self._parse()

    def _parse(self) -> None:
        occurrence_counts: dict[str, int] = {}
        for entry in UnformattedResArray.parse(self._stream):
            keyword = entry.read_keyword()
            occurrence = occurrence_counts.get(keyword, 0)
            occurrence_counts[keyword] = occurrence + 1
            record_index = len(self._records)
            self._records.append((keyword, occurrence, entry))
            self._by_keyword.setdefault(keyword, []).append(record_index)

    @property
    def keywords(self) -> list[str]:
        """Keywords present in the file, in first-occurrence order."""
        seen: list[str] = []
        for keyword, _occurrence, _entry in self._records:
            if keyword not in seen:
                seen.append(keyword)
        return seen

    def records(self) -> list[tuple[str, int, UnformattedResArray]]:
        """
        Return all parsed records as ``(keyword, occurrence, entry)``.

        The entry objects expose the usual ``read_length``/``read_type``
        and ``read_cell`` methods.
        """
        return list(self._records)

    def _resolve(self, keyword: str, occurrence: int) -> UnformattedResArray:
        record_indices = self._by_keyword.get(keyword)
        if not record_indices:
            available = ", ".join(repr(k) for k in self.keywords) or "<empty file>"
            raise KeyError(
                f"keyword {keyword!r} not found in res source; "
                f"available keywords: {available}"
            )
        if occurrence < 0 or occurrence >= len(record_indices):
            raise IndexError(
                f"keyword {keyword!r} has {len(record_indices)} occurrence(s) "
                f"(0..{len(record_indices) - 1}), requested occurrence {occurrence}"
            )
        return self._records[record_indices[occurrence]][2]

    def query(self, keyword: str, index: int, occurrence: int = 0) -> CellResult:
        """
        Fetch one zero-based cell from the given keyword occurrence.

        :returns: A :class:`CellResult` with the value or the touched
            group's validation failure and byte-position evidence.
        """
        entry = self._resolve(keyword, occurrence)
        return read_cell_from_entry(entry, index, occurrence=occurrence)

    def query_many(
        self, queries: Iterable[Union[CellQuery, Sequence[Any]]]
    ) -> list[CellResult]:
        """
        Fetch many cells in one opened source.

        Each query is either a :class:`CellQuery` or a
        ``(keyword, index)`` / ``(keyword, index, occurrence)`` tuple.
        """
        results: list[CellResult] = []
        for query in queries:
            if isinstance(query, CellQuery):
                results.append(self.query(query.keyword, query.index, query.occurrence))
            else:
                if len(query) == 2:
                    keyword, index = query
                    occurrence = 0
                elif len(query) == 3:
                    keyword, index, occurrence = query
                else:
                    raise ValueError(
                        "queries must be CellQuery or (keyword, index[, occurrence])"
                    )
                results.append(self.query(keyword, index, occurrence))
        return results

    @property
    def bytes_served(self) -> int:
        """
        Total payload bytes served by an on-demand ``read_at`` source
        (zero for ordinary file/path sources).  Evidence that only
        requested bytes were read.
        """
        return self._adapter.bytes_served if self._adapter is not None else 0

    def close(self) -> None:
        if self._owns_stream:
            # For an on-demand byte source the stream is the
            # _ReadAtStream adapter whose close forwards to the provider.
            self._stream.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        self.close()


def read_cell(
    source: Source,
    keyword: str,
    index: int,
    *,
    occurrence: int = 0,
    fileformat: Optional[Format] = None,
) -> CellResult:
    """
    Read a single cell from a res source without expanding its array.

    This is the one-shot convenience entry; for multiple queries over
    the same source use :class:`CellInspector` so the file is opened and
    parsed once.

    :param source: Path, binary file-like or ``read_at`` byte provider.
    :param keyword: The exact 8-character keyword of the record.
    :param index: Zero-based element index.
    :param occurrence: Zero-based occurrence of the keyword when the
        file contains several records with the same keyword.
    :param fileformat: Optional :class:`resfo.Format` override; cell
        access supports the unformatted binary format only.
    :returns: A :class:`CellResult`.
    """
    with CellInspector(source, fileformat=fileformat) as inspector:
        return inspector.query(keyword, index, occurrence)


def read_cells(
    source: Source,
    queries: Iterable[Union[CellQuery, Sequence[Any]]],
    *,
    fileformat: Optional[Format] = None,
) -> list[CellResult]:
    """
    Read several cells from one res source in a single open/parse pass.

    See :func:`read_cell` and :meth:`CellInspector.query_many`.
    """
    with CellInspector(source, fileformat=fileformat) as inspector:
        return inspector.query_many(queries)


# Descriptive aliases for callers that prefer the "get" vocabulary.
get_cell = read_cell
cell_at = read_cell
get_cells = read_cells
CellReader = CellInspector
