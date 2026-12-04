"""Sparse gather for irregular, multi-revision volumes.

The legacy :class:`segyio.gather.Gather` addresses a *regular cube* through
fixed inline/crossline labels and a fixed offset axis. The supplementary
survey workflow is different: one trace-header index spans several uneven
revision volumes, every trace is located by the **actual** ``INLINE_3D`` and
``CROSSLINE_3D`` header words, and the offset is matched as an exact original
integer.

This module provides the sparse entry point::

    manifest = RevisionManifest(
        [original_volume, supplement_volume],
        replacements={(inline, crossline, offset): "supplement"},
    )
    gather = SparseGather(manifest, sample_reader)
    results = gather.batch([
        (inline, crossline, offset, slice(start, stop)),
        ...
    ])

Each :class:`SparseResult` preserves the request order and reports the
physical trace(s) actually selected (volume identity + zero-based trace index),
whether the coordinate was missing entirely, and which requested samples are
measured true zeros (as opposed to an absent measurement).

Sample windows are read through a :class:`WindowCache` keyed by the physical
trace identity ``(volume name, trace index)``. Overlapping windows share already
read intervals and an identical physical range is fetched from a volume at
most once. Logical header coordinates are never cache keys, so two revisions
that put the same ``(inline, crossline, offset)`` header position on different
physical traces can never reuse each other's samples.
"""

from __future__ import annotations

import numbers
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Optional, Protocol, Sequence

import numpy as np

from .tracefield import TraceField


#: Trace header byte words used to locate a trace by its real position.
INLINE_WORD = int(TraceField.INLINE_3D)      # 189
CROSSLINE_WORD = int(TraceField.CROSSLINE_3D)  # 193
OFFSET_WORD = int(TraceField.offset)        # 37


Coord = tuple[int, int, int]
WindowLike = Any  # None | slice | (start, stop) | int


__all__ = [
    "INLINE_WORD",
    "CROSSLINE_WORD",
    "OFFSET_WORD",
    "Coord",
    "PhysicalTrace",
    "RevisionVolume",
    "RevisionManifest",
    "Resolution",
    "SparseRequest",
    "TraceReading",
    "SparseResult",
    "SampleReader",
    "SegySampleReader",
    "WindowCache",
    "SparseGather",
    "SegySparseSource",
    "sparse_gather",
    "normalize_window",
    "coord_key",
]


def coord_key(inline: Any, crossline: Any, offset: Any) -> Coord:
    """Canonical, hashable ``(inline, crossline, offset)`` label key."""
    return (int(inline), int(crossline), int(offset))


def normalize_window(window: WindowLike, sample_count: Optional[int]) -> tuple[int, int]:
    """Normalize a sample interval to a concrete half-open ``[start, stop)``.

    Windows are contiguous sample-index intervals (0-based into the trace
    sample axis). ``None`` means the whole trace when ``sample_count`` is
    known. Negative bounds are resolved against ``sample_count``.
    """
    if window is None:
        if sample_count is None:
            raise ValueError(
                "a concrete sample interval is required when the volume sample "
                "count is unknown"
            )
        return 0, int(sample_count)

    if isinstance(window, slice):
        start, stop, step = window.start, window.stop, window.step
        if step is not None and int(step) != 1:
            raise ValueError("sparse gather windows must be contiguous intervals (step=1)")
    elif isinstance(window, (tuple, list)) and len(window) == 2:
        start, stop = window[0], window[1]
    elif isinstance(window, numbers.Integral):
        start, stop = int(window), int(window) + 1
    else:
        raise TypeError("unsupported sample window: {!r}".format(window))

    if start is None:
        start = 0
    if stop is None:
        if sample_count is None:
            raise ValueError(
                "an open-ended sample window requires the volume sample count"
            )
        stop = int(sample_count)

    start, stop = int(start), int(stop)

    if sample_count is not None:
        count = int(sample_count)
        if start < 0:
            start += count
        if stop < 0:
            stop += count
        if start < 0 or stop > count or start >= stop:
            raise IndexError(
                "sample window [{}, {}) is out of range for {} samples".format(
                    start, stop, count
                )
            )

    if start < 0 or stop <= start:
        raise IndexError("invalid sample window [{}, {})".format(start, stop))

    return start, stop


@dataclass(frozen=True)
class PhysicalTrace:
    """Identity of one physical trace inside one revision volume.

    The cache and read accounting key off :attr:`source` and :attr:`index`,
    i.e. the actual bytes on disk, never off the logical header coordinate.
    """

    source: str
    index: int
    inline: int
    crossline: int
    offset: int
    kind: str = "trace"

    @property
    def coord(self) -> Coord:
        """The exact matched header coordinate."""
        return (self.inline, self.crossline, self.offset)

    @property
    def cache_key(self) -> tuple[str, int]:
        return (self.source, self.index)


class RevisionVolume:
    """One irregular revision volume and its trace-header coordinate index.

    Parameters
    ----------
    name : str
        Stable identity of the volume/revision, used as the source key in
        reader calls and the sample cache.
    traces : iterable of PhysicalTrace
        The header-index entries. Each entry's ``index`` is the zero-based
        physical trace position inside this volume.
    kind : str
        Free-form role label, e.g. ``"original"`` or ``"supplement"``.
    revoked : bool
        Whether this revision has been withdrawn by a later checklist version.
        Revoked volumes are skipped by default resolution but remain readable
        when explicitly pinned.
    sample_count : int, optional
        Number of samples per trace in the volume, used to resolve full and
        open-ended windows.
    """

    def __init__(
        self,
        name: str,
        traces: Iterable[PhysicalTrace],
        *,
        kind: str = "revision",
        revoked: bool = False,
        sample_count: Optional[int] = None,
    ):
        self.name = str(name)
        self.kind = kind
        self.revoked = bool(revoked)
        self.sample_count = None if sample_count is None else int(sample_count)

        normalized: list[PhysicalTrace] = []
        index: dict[Coord, list[PhysicalTrace]] = {}
        for trace in traces:
            if not isinstance(trace, PhysicalTrace):
                raise TypeError("RevisionVolume traces must be PhysicalTrace instances")
            if trace.source != self.name:
                trace = replace(trace, source=self.name)
            normalized.append(trace)
            index.setdefault(trace.coord, []).append(trace)

        self.traces: tuple[PhysicalTrace, ...] = tuple(normalized)
        self._index = {coord: tuple(entries) for coord, entries in index.items()}

    def lookup(self, coord: Coord) -> tuple[PhysicalTrace, ...]:
        """Return all physical traces in this volume carrying ``coord``."""
        return self._index.get(coord_key(*coord), ())

    def __len__(self) -> int:
        return len(self.traces)

    def __repr__(self) -> str:
        return "RevisionVolume(name={!r}, traces={}, revoked={})".format(
            self.name, len(self.traces), self.revoked
        )

    @classmethod
    def from_headers(
        cls,
        name: str,
        headers: Iterable[Mapping[Any, Any]],
        *,
        kind: str = "revision",
        revoked: bool = False,
        sample_count: Optional[int] = None,
        inline_word: int = INLINE_WORD,
        crossline_word: int = CROSSLINE_WORD,
        offset_word: int = OFFSET_WORD,
    ) -> "RevisionVolume":
        """Build the index by scanning trace-header mappings.

        ``headers`` is any iterable of header mappings (for an open segyio
        file, ``f.header[i]`` or ``f.header[:]``). Values are read from the
        actual INLINE_3D / CROSSLINE_3D / Offset words and converted to exact
        integers.
        """
        traces = []
        for index, header in enumerate(headers):
            traces.append(
                PhysicalTrace(
                    source=name,
                    index=index,
                    inline=int(header[inline_word]),
                    crossline=int(header[crossline_word]),
                    offset=int(header[offset_word]),
                    kind=kind,
                )
            )
        return cls(
            name,
            traces,
            kind=kind,
            revoked=revoked,
            sample_count=sample_count,
        )


class SampleReader(Protocol):
    """Minimal sample-reading boundary implemented by segyio adapters and
    by the countable test double."""

    def read(
        self, source: str, trace_index: int, start: int, stop: int
    ) -> np.ndarray:
        """Read the contiguous half-open sample interval ``[start, stop)``
        of physical trace ``trace_index`` in volume ``source``."""
        ...


class SegySampleReader:
    """Sample reader backed by open segyio file handles.

    Volume names passed to :meth:`read` must match the keys registered here.
    Each call reads a trace interval through ``f.trace[index, start:stop]``
    and returns an independent numpy array.
    """

    def __init__(self, files: Optional[Mapping[str, Any]] = None):
        self._files: dict[str, Any] = dict(files or {})

    def add(self, source: str, segyfile: Any) -> None:
        self._files[str(source)] = segyfile

    def read(
        self, source: str, trace_index: int, start: int, stop: int
    ) -> np.ndarray:
        try:
            segyfile = self._files[str(source)]
        except KeyError:
            raise KeyError("no segyio handle registered for volume {!r}".format(source))

        data = segyfile.trace[int(trace_index), slice(int(start), int(stop))]
        return np.array(data, copy=True)

    def close(self) -> None:
        for segyfile in self._files.values():
            close = getattr(segyfile, "close", None)
            if callable(close):
                close()


class WindowCache:
    """Coalescing cache of read sample intervals per physical trace.

    For every ``(source, trace_index)`` the cache keeps merged, disjoint
    covered segments with their samples. A window request copies the covered
    pieces out of the segments and issues reader calls only for the uncovered
    gaps (adjacent gaps are merged). Consequently:

    * a repeated identical window costs no further reader call;
    * overlapping windows reuse the shared sample ranges;
    * every physical sample span is fetched from a given volume at most once;
    * returned arrays are fresh copies, so caller mutation cannot poison the
      cache or other results.

    The cache is safe to share between several :class:`SparseGather` instances
    built from different revision manifests: its keys are physical identities,
    so the same header coordinate pointing at different physical traces in two
    revisions never collides.
    """

    def __init__(self, reader: SampleReader):
        self.reader = reader
        self._segments: dict[tuple[str, int], list[list[Any]]] = {}

    def read(self, trace: PhysicalTrace, start: int, stop: int) -> np.ndarray:
        if stop <= start:
            return np.empty(0, dtype=np.float64)

        key = trace.cache_key
        segments = self._segments.setdefault(key, [])
        output: Optional[np.ndarray] = None

        def allocate(dtype: np.dtype) -> np.ndarray:
            nonlocal output
            if output is None:
                output = np.empty(stop - start, dtype=dtype)
            return output

        pending: list[tuple[int, int]] = []
        cursor = start

        for seg_start, seg_stop, segment_data in segments:
            if seg_stop <= cursor:
                continue
            if seg_start > stop:
                break

            if seg_start > cursor:
                pending.append((cursor, min(seg_start, stop)))

            overlap_start = max(seg_start, start)
            overlap_stop = min(seg_stop, stop)
            if overlap_stop > overlap_start:
                destination = allocate(segment_data.dtype)
                destination[overlap_start - start : overlap_stop - start] = (
                    segment_data[overlap_start - seg_start : overlap_stop - seg_start]
                )

            cursor = max(cursor, seg_stop)
            if cursor >= stop:
                break

        if cursor < stop:
            pending.append((cursor, stop))

        for gap_start, gap_stop in pending:
            data = np.asarray(
                self.reader.read(trace.source, trace.index, gap_start, gap_stop)
            )
            if data.ndim != 1 or data.shape[0] != gap_stop - gap_start:
                raise RuntimeError(
                    "sample reader for {} trace {} returned {} samples for "
                    "interval [{}, {})".format(
                        trace.source,
                        trace.index,
                        data.shape,
                        gap_start,
                        gap_stop,
                    )
                )

            destination = allocate(data.dtype)
            destination[gap_start - start : gap_stop - start] = data
            self._insert_segment(segments, gap_start, gap_stop, data)

        if output is None:  # pragma: no cover - guarded by stop > start
            output = np.empty(stop - start, dtype=np.float64)
        return output

    @staticmethod
    def _insert_segment(
        segments: list[list[Any]], start: int, stop: int, data: np.ndarray
    ) -> None:
        segments.append([start, stop, np.array(data, copy=True)])
        segments.sort(key=lambda segment: segment[0])

        merged: list[list[Any]] = []
        for seg_start, seg_stop, segment_data in segments:
            if merged and seg_start <= merged[-1][1]:
                prev_start, prev_stop, prev_data = merged[-1]
                if seg_stop <= prev_stop:
                    continue
                tail_offset = max(0, prev_stop - seg_start)
                merged[-1][1] = seg_stop
                merged[-1][2] = np.concatenate(
                    [prev_data, segment_data[tail_offset:]]
                )
            else:
                merged.append([seg_start, seg_stop, segment_data])

        segments[:] = merged

    def cached_spans(self, trace: PhysicalTrace) -> tuple[tuple[int, int], ...]:
        """Covered intervals currently cached for a physical trace."""
        segments = self._segments.get(trace.cache_key, [])
        return tuple((start, stop) for start, stop, _ in segments)


@dataclass(frozen=True)
class SparseRequest:
    """One sparse window request.

    Parameters
    ----------
    inline, crossline, offset : int
        Exact header labels. Position comes from the actual INLINE_3D and
        CROSSLINE_3D words; offset is matched as the original integer.
    window : slice, (start, stop) tuple, int, or None
        Contiguous sample interval (0-based half-open). ``None`` reads the
        whole trace.
    revision : str, optional
        Pin a specific registered volume name. The special value ``"latest"``
        selects the last non-revoked volume in the manifest checklist order.
        When omitted, the manifest's approved selection applies (a signed
        replacement wins, otherwise checklist-order latest).
    all_matches : bool
        When True, explicitly read *every* physical trace matching the
        coordinate across all non-revoked revisions (all same-coordinate
        supplementary tests), instead of the single approved selection.
    tag : Any
        Caller label echoed on :class:`SparseResult`; it does not affect
        resolution or ordering.
    """

    inline: int
    crossline: int
    offset: int
    window: WindowLike = None
    revision: Optional[str] = None
    all_matches: bool = False
    tag: Any = None

    @staticmethod
    def coerce(spec: Any) -> "SparseRequest":
        """Coerce a request spec into a :class:`SparseRequest`.

        Accepted forms:

        * a :class:`SparseRequest`;
        * a mapping with ``inline``/``crossline``/``offset`` (also
          ``iline``/``xline``/``off`` or the raw TraceField word keys),
          optional ``window``/``start``/``stop``/``revision``/``all_matches``;
        * a tuple ``(inline, crossline, offset)``;
        * ``(inline, crossline, offset, window)``;
        * ``(inline, crossline, offset, start, stop)``.
        """
        if isinstance(spec, SparseRequest):
            return spec

        if isinstance(spec, Mapping):
            def pick(*names: str, word: Optional[int] = None) -> Any:
                for name in names:
                    if name in spec:
                        return spec[name]
                if word is not None and word in spec:
                    return spec[word]
                return None

            inline = pick("inline", "iline", "inline3d", "INLINE_3D", word=INLINE_WORD)
            crossline = pick(
                "crossline", "xline", "crossline3d", "CROSSLINE_3D",
                word=CROSSLINE_WORD,
            )
            offset = pick("offset", "off", "Offset", word=OFFSET_WORD)
            if inline is None or crossline is None or offset is None:
                raise ValueError(
                    "mapping request must provide inline, crossline and offset: {!r}".format(spec)
                )

            window = pick("window", "samples", "interval", "range")
            start = pick("start")
            stop = pick("stop")
            if window is None and start is not None:
                window = slice(start, stop)

            all_matches = pick(
                "all_matches", "all", "include_all", "all_supplements", "read_all"
            )
            tag = pick("tag", "id", "request_id", "name")
            return SparseRequest(
                inline=int(inline),
                crossline=int(crossline),
                offset=int(offset),
                window=window,
                revision=pick("revision", "version", "volume"),
                all_matches=bool(all_matches),
                tag=tag,
            )

        if isinstance(spec, (tuple, list)):
            if len(spec) < 3:
                raise TypeError(
                    "request tuple must be (inline, crossline, offset[, window])"
                )
            inline, crossline, offset = spec[0], spec[1], spec[2]
            if len(spec) == 3:
                window = None
            elif len(spec) == 4:
                window = spec[3]
            elif len(spec) == 5:
                window = (spec[3], spec[4])
            else:
                raise TypeError("too many fields in request tuple: {!r}".format(spec))
            return SparseRequest(
                inline=int(inline),
                crossline=int(crossline),
                offset=int(offset),
                window=window,
            )

        raise TypeError("cannot coerce {!r} into a SparseRequest".format(type(spec)))


@dataclass
class Resolution:
    """Outcome of manifest resolution for one request."""

    entries: list[tuple[PhysicalTrace, str]] = field(default_factory=list)
    missing_reason: Optional[str] = None


class RevisionManifest:
    """Ordered revision checklist (the authoritative revision list).

    The order of ``revisions`` is the authority for "latest": the last
    non-revoked volume containing a coordinate wins when no signed
    ``replacements`` entry applies. File modification times and version string
    ordering are never used.

    ``replacements`` maps a coordinate to the name of the revision whose
    physical trace is the *signed-off replacement* for that coordinate. The
    replacement relation is therefore a property of the manifest version that
    carries the signature; an older manifest simply omits the entry.
    """

    def __init__(
        self,
        revisions: Sequence[RevisionVolume],
        replacements: Optional[Mapping[Coord, str]] = None,
        *,
        name: str = "revision-manifest",
    ):
        self.name = str(name)
        self.revisions: list[RevisionVolume] = list(revisions)
        self.replacements: dict[Coord, str] = {
            coord_key(*coord): str(revision_name)
            for coord, revision_name in (replacements or {}).items()
        }

        self._by_name: dict[str, RevisionVolume] = {}
        for revision in self.revisions:
            if revision.name in self._by_name:
                raise ValueError(
                    "revision names must be unique within a manifest: {!r}".format(
                        revision.name
                    )
                )
            self._by_name[revision.name] = revision

        for coord, revision_name in self.replacements.items():
            if revision_name not in self._by_name:
                raise KeyError(
                    "replacement for coordinate {} points to unknown revision {!r}".format(
                        coord, revision_name
                    )
                )

    @property
    def latest(self) -> RevisionVolume:
        """The latest active revision according to checklist order."""
        active = [revision for revision in self.revisions if not revision.revoked]
        return (active or self.revisions)[-1]

    def volume(self, name: str) -> RevisionVolume:
        return self._by_name[str(name)]

    def matches(self, coord: Coord) -> tuple[PhysicalTrace, ...]:
        """All matching physical traces across all revisions in list order."""
        coord = coord_key(*coord)
        matches: list[PhysicalTrace] = []
        for revision in self.revisions:
            matches.extend(revision.lookup(coord))
        return tuple(matches)

    def resolve(self, request: SparseRequest) -> Resolution:
        """Resolve a request to ``(physical trace, selection reason)`` entries."""
        coord = coord_key(request.inline, request.crossline, request.offset)

        if request.all_matches:
            entries = [
                (trace, "all-coordinates")
                for trace in self.matches(coord)
                if not self._by_name[trace.source].revoked
            ]
            if not entries:
                return Resolution([], "no-trace-at-coordinate")
            return Resolution(entries)

        if request.revision is not None:
            revision_name = request.revision
            if revision_name == "latest":
                revision_name = self.latest.name
            if revision_name not in self._by_name:
                return Resolution([], "unknown-revision:{!r}".format(revision_name))
            revision = self._by_name[revision_name]
            if revision.revoked:
                return Resolution([], "revision-revoked:{!r}".format(revision_name))
            matches = revision.lookup(coord)
            if not matches:
                return Resolution(
                    [], "no-coordinate-in-revision:{!r}".format(revision_name)
                )
            return Resolution([(trace, "pinned-revision") for trace in matches])

        endorsed = self.replacements.get(coord)
        if endorsed is not None:
            revision = self._by_name[endorsed]
            if not revision.revoked:
                matches = revision.lookup(coord)
                if matches:
                    return Resolution(
                        [(trace, "endorsed-replacement") for trace in matches]
                    )
            # The signed target was withdrawn or lost the coordinate; fall
            # back to the checklist order rather than fabricating a trace.

        for revision in reversed(self.revisions):
            if revision.revoked:
                continue
            matches = revision.lookup(coord)
            if matches:
                return Resolution(
                    [(trace, "manifest-latest") for trace in matches]
                )

        return Resolution([], "coordinate-not-in-manifest")

    def __repr__(self) -> str:
        return "RevisionManifest(name={!r}, revisions={})".format(
            self.name, [revision.name for revision in self.revisions]
        )


@dataclass
class TraceReading:
    """One selected physical trace's sample window and zero accounting."""

    trace: PhysicalTrace
    reason: str
    samples: np.ndarray
    zero_mask: np.ndarray
    start: int
    stop: int

    @property
    def zero_count(self) -> int:
        """Number of requested samples whose measured value is exactly zero."""
        return int(self.zero_mask.sum())

    @property
    def zero_indices(self) -> np.ndarray:
        """Offsets (within the requested window) of true-zero samples."""
        return np.flatnonzero(self.zero_mask)


@dataclass
class SparseResult:
    """Result for one batch request, in batch order."""

    index: int
    request: SparseRequest
    readings: list[TraceReading] = field(default_factory=list)
    missing_reason: Optional[str] = None

    @property
    def missing(self) -> bool:
        """True when no physical trace was selected for the coordinate."""
        return len(self.readings) == 0

    @property
    def reason(self) -> Optional[str]:
        """Selection reason for the primary reading, or the missing reason."""
        if self.readings:
            return self.readings[0].reason
        return self.missing_reason

    @property
    def selected(self) -> tuple[PhysicalTrace, ...]:
        """The physical trace(s) actually selected, in selection order."""
        return tuple(reading.trace for reading in self.readings)

    @property
    def samples(self) -> Optional[np.ndarray]:
        """Primary reading's samples (first selected trace), or ``None``."""
        return self.readings[0].samples if self.readings else None

    @property
    def zero_mask(self) -> Optional[np.ndarray]:
        """Primary reading's true-zero mask, or ``None`` when missing."""
        return self.readings[0].zero_mask if self.readings else None

    @property
    def zero_count(self) -> int:
        """Total measured exactly-zero samples across all selected traces."""
        return sum(reading.zero_count for reading in self.readings)


class SparseGather:
    """Batch sparse-gather reader over a :class:`RevisionManifest`.

    Parameters
    ----------
    manifest : RevisionManifest
        The ordered revision checklist (a particular version of the revision
        list, including its signed replacement relations).
    reader : SampleReader, optional
        Reads sample intervals from physical volumes. Ignored when ``cache``
        is supplied.
    cache : WindowCache, optional
        Shared read-window cache. Pass the same cache to several gathers to
        reuse windows across manifest versions; keys are physical identities.
    """

    def __init__(
        self,
        manifest: RevisionManifest,
        reader: Optional[SampleReader] = None,
        cache: Optional[WindowCache] = None,
    ):
        self.manifest = manifest
        if cache is None:
            if reader is None:
                raise TypeError(
                    "SparseGather requires a SampleReader or a shared WindowCache"
                )
            cache = WindowCache(reader)
        self.cache = cache
        self.reader = cache.reader

    def batch(self, requests: Iterable[Any]) -> list[SparseResult]:
        """Resolve and read a batch of window requests.

        Results are returned in the exact order of ``requests``; processing is
        sequential so cache reuse is deterministic.
        """
        results: list[SparseResult] = []
        for index, spec in enumerate(requests):
            request = SparseRequest.coerce(spec)
            results.append(self._read_one(index, request))
        return results

    # readable aliases
    fetch = batch
    read_batch = batch

    def __call__(self, requests: Iterable[Any]) -> list[SparseResult]:
        return self.batch(requests)

    def _read_one(self, index: int, request: SparseRequest) -> SparseResult:
        resolution = self.manifest.resolve(request)
        if not resolution.entries:
            return SparseResult(
                index=index, request=request, readings=[],
                missing_reason=resolution.missing_reason,
            )

        readings: list[TraceReading] = []
        for trace, reason in resolution.entries:
            volume = self.manifest.volume(trace.source)
            start, stop = normalize_window(request.window, volume.sample_count)
            samples = self.cache.read(trace, start, stop)
            zero_mask = np.asarray(samples == 0, dtype=bool)
            readings.append(
                TraceReading(
                    trace=trace,
                    reason=reason,
                    samples=samples,
                    zero_mask=zero_mask,
                    start=start,
                    stop=stop,
                )
            )

        return SparseResult(index=index, request=request, readings=readings)


def sparse_gather(
    manifest: RevisionManifest,
    requests: Iterable[Any],
    reader: Optional[SampleReader] = None,
    cache: Optional[WindowCache] = None,
) -> list[SparseResult]:
    """Convenience functional entry: run one sparse batch over a manifest."""
    return SparseGather(manifest, reader=reader, cache=cache).batch(requests)


class SegySparseSource:
    """Wire several real SEG-Y revision files into a sparse-gather source.

    This is the segyio-backed counterpart of the stub-driven workflow: each
    file is opened with ``ignore_geometry=True`` (revision volumes are uneven
    and need not form a regular cube), its trace headers are scanned for the
    actual INLINE_3D/CROSSLINE_3D/Offset words, and sample intervals are read
    through :class:`SegySampleReader` with a shared :class:`WindowCache`.

    Parameters
    ----------
    revisions : iterable of mapping
        Each entry has ``name`` and ``path`` and optional ``kind``,
        ``revoked`` and ``open_kwargs``.
    replacements : mapping, optional
        Signed coordinate -> revision name replacements for this manifest
        version.
    name : str
        Manifest name.
    open_kwargs : mapping, optional
        Default keyword arguments passed to :func:`segyio.open` for every
        file (per-revision ``open_kwargs`` override).

    Example
    -------
    >>> with SegySparseSource([
    ...     {"name": "orig", "path": "orig.sgy"},
    ...     {"name": "supp", "path": "supp.sgy", "kind": "supplement"},
    ... ], replacements={(1002, 2002, 10): "supp"}) as source:
    ...     results = source.gather().batch([(1002, 2002, 10, slice(0, 25))])
    """

    def __init__(
        self,
        revisions: Iterable[Mapping[str, Any]],
        replacements: Optional[Mapping[Coord, str]] = None,
        *,
        name: str = "segy-revision-manifest",
        open_kwargs: Optional[Mapping[str, Any]] = None,
    ):
        # Imported lazily so the framework-agnostic core stays usable without
        # the compiled extension.
        from .open import open as segy_open

        default_open_kwargs = dict(open_kwargs or {})
        default_open_kwargs.setdefault("ignore_geometry", True)

        files: dict[str, Any] = {}
        volumes: list[RevisionVolume] = []

        for revision_spec in revisions:
            spec = dict(revision_spec)
            revision_name = str(spec.pop("name"))
            path = spec.pop("path")
            kind = str(spec.pop("kind", "revision"))
            revoked = bool(spec.pop("revoked", False))
            revision_open_kwargs = dict(default_open_kwargs)
            revision_open_kwargs.update(spec.pop("open_kwargs", None) or {})
            revision_open_kwargs.update(spec)

            segyfile = segy_open(path, **revision_open_kwargs)
            files[revision_name] = segyfile

            headers = [segyfile.header[i] for i in range(len(segyfile.header))]
            volumes.append(
                RevisionVolume.from_headers(
                    revision_name,
                    headers,
                    kind=kind,
                    revoked=revoked,
                    sample_count=len(segyfile.samples),
                )
            )

        self.reader = SegySampleReader(files)
        self.cache = WindowCache(self.reader)
        self.manifest = RevisionManifest(
            volumes, replacements=replacements, name=name
        )
        self._files = files

    def gather(self, cache: Optional[WindowCache] = None) -> SparseGather:
        """Return a :class:`SparseGather` using this source's shared cache."""
        return SparseGather(self.manifest, cache=cache or self.cache)

    def close(self) -> None:
        self.reader.close()

    def __enter__(self) -> "SegySparseSource":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()
