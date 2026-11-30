"""Reliable fixed-offset segmented writes with revision sealing.

Several machines fill disjoint (or overlapping) ranges of one logical file.
Every submission carries the *real* logical offset of the original bytes and
the base volume revision ("卷底版本") it was copied from.  The module provides:

* ``SegmentStore.submit`` -- point-to-point writes into a copy-on-write pool;
  a half-written future never makes a byte readable.
* ``SegmentStore.revoke`` -- upstream corrections before a revision is sealed.
* byte-level dispute detection: overlapping submissions whose bytes disagree
  produce a disputed range that cannot cover the file until the dispute exits.
* ``SegmentStore.seal`` -- a signed revision (``PublishedVersion``) is emitted
  only after every real pwrite and fsync has finished, and only when the whole
  ``[0, length)`` range is covered by undisputed material coming from a single
  base revision.  Identical bytes arriving from another base revision do not
  count.
* ``SegmentStore.borrow`` -- immutable revision snapshots for readers; old
  borrowers keep reading their starting revision while new ones see the
  current bytes, without ever copying the whole original file.

Sealed byte regions live in append-only copy-on-write extents and are never
overwritten, so a fast reader pinned to one revision observes stable bytes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .aio import AIOFile


# Segment lifecycle states.
WRITING = "writing"
ACTIVE = "active"
REVOKED = "revoked"
PUBLISHED = "published"


class SegmentError(Exception):
    """Base class for segment store errors."""


class CoverageError(SegmentError):
    """Raised when a revision cannot be sealed from the current material."""

    def __init__(
        self,
        message: str,
        *,
        missing: Sequence[Tuple[int, int]] = (),
        disputed: Sequence[Tuple[int, int]] = (),
        base_versions: Sequence[str] = (),
    ):
        super().__init__(message)
        self.missing = tuple(missing)
        self.disputed = tuple(disputed)
        self.base_versions = tuple(base_versions)


class UnreadableRangeError(SegmentError):
    """Raised when a read touches a hole or an unresolved dispute."""


class PublishedError(SegmentError):
    """Raised when mutating material already frozen in a published revision."""


@dataclass(frozen=True)
class Evidence:
    """Provenance of one physical extent backing a logical range."""

    segment_id: int
    source: str
    base_version: str
    logical_start: int
    logical_end: int
    physical_start: int
    length: int
    digest: str
    write_seq: int

    def covers(self, offset: int) -> bool:
        return self.logical_start <= offset < self.logical_end

    def to_dict(self) -> Dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "source": self.source,
            "base_version": self.base_version,
            "logical_start": self.logical_start,
            "logical_end": self.logical_end,
            "physical_start": self.physical_start,
            "length": self.length,
            "digest": self.digest,
            "write_seq": self.write_seq,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "Evidence":
        return cls(**payload)


@dataclass(frozen=True)
class PublishedVersion:
    """A sealed, immutable revision of the logical file."""

    version: int
    length: int
    base_version: str
    root: str
    entries: Tuple[Evidence, ...]

    def evidence(self, offset: int) -> Evidence:
        for entry in self.entries:
            if entry.covers(offset):
                return entry
        raise UnreadableRangeError(
            "Offset %d is not covered by revision %d" % (offset, self.version),
        )

    def readable_ranges(self) -> Tuple[Tuple[int, int], ...]:
        return _merge_ranges(
            [
                (entry.logical_start, entry.logical_end)
                for entry in self.entries
            ],
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "length": self.length,
            "base_version": self.base_version,
            "root": self.root,
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "PublishedVersion":
        return cls(
            version=payload["version"],
            length=payload["length"],
            base_version=payload["base_version"],
            root=payload["root"],
            entries=tuple(
                Evidence.from_dict(item) for item in payload["entries"]
            ),
        )


@dataclass
class _Segment:
    segment_id: int
    source: str
    base_version: str
    data: bytes
    logical_start: int
    physical_start: int
    write_seq: int
    state: str = WRITING
    pins: int = 0
    future: "Optional[asyncio.Future[int]]" = None

    @property
    def length(self) -> int:
        return len(self.data)

    @property
    def logical_end(self) -> int:
        return self.logical_start + len(self.data)

    @property
    def physical_end(self) -> int:
        return self.physical_start + len(self.data)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def _merge_ranges(
    ranges: Sequence[Tuple[int, int]],
) -> Tuple[Tuple[int, int], ...]:
    if not ranges:
        return ()
    ordered = sorted(ranges)
    merged: List[List[int]] = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((start, end) for start, end in merged)


def _subtract_ranges(
    covered: Sequence[Tuple[int, int]],
    holes: Sequence[Tuple[int, int]],
    length: int,
) -> Tuple[Tuple[int, int], ...]:
    """Return the parts of ``covered`` not touched by ``holes``."""
    result: List[Tuple[int, int]] = []
    for start, end in _merge_ranges(covered):
        pieces: List[Tuple[int, int]] = [
            (max(0, start), min(length, end)),
        ]
        for hole_start, hole_end in _merge_ranges(holes):
            next_pieces: List[Tuple[int, int]] = []
            for piece_start, piece_end in pieces:
                if hole_end <= piece_start or hole_start >= piece_end:
                    next_pieces.append((piece_start, piece_end))
                    continue
                if hole_start > piece_start:
                    next_pieces.append((piece_start, hole_start))
                if hole_end < piece_end:
                    next_pieces.append((hole_end, piece_end))
            pieces = next_pieces
        result.extend(pieces)
    return _merge_ranges(result)


class SegmentHandle:
    """Public handle returned by :meth:`SegmentStore.submit`."""

    __slots__ = ("_store", "segment_id")

    def __init__(self, store: "SegmentStore", segment_id: int):
        self._store = store
        self.segment_id = segment_id

    def __repr__(self) -> str:
        return "<SegmentHandle #%d %s>" % (
            self.segment_id,
            self._store._segments[self.segment_id].state,
        )

    @property
    def source(self) -> str:
        return self._store._segments[self.segment_id].source

    @property
    def base_version(self) -> str:
        return self._store._segments[self.segment_id].base_version

    @property
    def offset(self) -> int:
        return self._store._segments[self.segment_id].logical_start

    @property
    def length(self) -> int:
        return self._store._segments[self.segment_id].length

    @property
    def state(self) -> str:
        return self._store._segments[self.segment_id].state

    def done(self) -> bool:
        future = self._store._segments[self.segment_id].future
        return future is not None and future.done()

    def __await__(self):
        future = self._store._segments[self.segment_id].future
        if future is None:
            return iter(())
        return future.__await__()

    async def revoke(self) -> None:
        await self._store.revoke(self)


class Borrower:
    """An immutable reading snapshot of one revision (or of the working set)."""

    def __init__(
        self,
        store: "SegmentStore",
        version: Optional[int],
        entries: Tuple[Evidence, ...],
        pinned_segments: Tuple[_Segment, ...],
    ):
        self._store = store
        self.version = version
        self._entries = entries
        self._pinned = pinned_segments
        self._closed = False
        for segment in pinned_segments:
            segment.pins += 1

    def __repr__(self) -> str:
        label = "revision %s" % self.version if self.version else "working set"
        return "<Borrower %s>" % label

    @property
    def closed(self) -> bool:
        return self._closed

    def readable_ranges(self) -> Tuple[Tuple[int, int], ...]:
        return _merge_ranges(
            [
                (entry.logical_start, entry.logical_end)
                for entry in self._entries
            ],
        )

    def evidence(self, offset: int) -> Evidence:
        for entry in self._entries:
            if entry.covers(offset):
                return entry
        raise UnreadableRangeError(
            "Offset %d is not readable in this snapshot" % offset,
        )

    async def read(self, size: int = -1, offset: int = 0) -> bytes:
        if self._closed:
            raise UnreadableRangeError("Borrower is closed")
        return await self._read(size, offset)

    async def _read(self, size: int, offset: int) -> bytes:
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if size < -1:
            raise ValueError("Unsupported value %d for size" % size)

        limit = self._store.length if size == -1 else offset + size
        if offset >= limit:
            return b""

        entries = [
            entry
            for entry in self._entries
            if entry.logical_end > offset and entry.logical_start < limit
        ]
        if not entries or entries[0].logical_start > offset:
            raise UnreadableRangeError(
                "Offset %d has no readable byte" % offset,
            )

        chunks: List[bytes] = []
        cursor = offset
        for entry in entries:
            if entry.logical_start > cursor:
                if size == -1:
                    break
                raise UnreadableRangeError(
                    "Hole between %d and %d" % (cursor, entry.logical_start),
                )
            part_end = min(limit, entry.logical_end)
            physical = entry.physical_start + (
                max(cursor, entry.logical_start) - entry.logical_start
            )
            read_size = part_end - max(cursor, entry.logical_start)
            chunk = await self._store._aio_file.read_bytes(
                read_size, physical,
            )
            if len(chunk) != read_size:
                raise UnreadableRangeError(
                    "Short read at logical offset %d" % cursor,
                )
            chunks.append(chunk)
            cursor = part_end
            if cursor >= limit:
                break

        if size != -1 and cursor < limit:
            raise UnreadableRangeError(
                "Range [%d, %d) is not fully readable" % (cursor, limit),
            )
        return b"".join(chunks)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._store._release_borrower(self._pinned)

    async def __aenter__(self) -> "Borrower":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()


class SegmentStore:
    """Collects fixed-offset segments and seals signed revisions."""

    SIDECAR_SUFFIX = ".segments.json"
    SIDECAR_FORMAT = 1

    def __init__(self, aio_file: AIOFile, length: int):
        if not aio_file.mode.binary or not aio_file.mode.writable:
            raise ValueError(
                "SegmentStore requires a writable binary AIOFile",
            )
        if length <= 0:
            raise ValueError("length must be positive")

        self._aio_file = aio_file
        self._pool_base = length
        self._requested_length = length
        self._lock = asyncio.Lock()

        self._segments: Dict[int, _Segment] = {}
        self._next_id = 1
        self._next_seq = 1
        # Free pool extents stored as (stream-relative start, size).
        self._pool_cursor = 0
        self._free_ranges: List[Tuple[int, int]] = []
        self._disputed: Tuple[Tuple[int, int], ...] = ()
        self._versions: List[PublishedVersion] = []

    # ------------------------------------------------------------------
    # lifecycle / durability
    # ------------------------------------------------------------------
    async def open(self) -> "SegmentStore":
        await self._aio_file.open()
        if os.path.exists(self._sidecar_path()):
            await self._load()
        else:
            await self._grow_pool()
        return self

    async def close(self) -> None:
        async with self._lock:
            await self._persist_locked()

    @property
    def length(self) -> int:
        return self._requested_length

    @property
    def versions(self) -> Tuple[PublishedVersion, ...]:
        return tuple(self._versions)

    def _sidecar_path(self) -> str:
        return self._aio_file.name + self.SIDECAR_SUFFIX

    async def _grow_pool(self) -> None:
        required = self._pool_base + self._pool_cursor
        current = (
            await self._aio_file._run_in_thread(
                os.fstat, self._aio_file.fileno(),
            )
        ).st_size
        if current < required:
            await self._aio_file.truncate(required)

    # ------------------------------------------------------------------
    # allocation
    # ------------------------------------------------------------------
    def _allocate(self, size: int) -> int:
        for index, (start, free_size) in enumerate(self._free_ranges):
            if free_size >= size:
                if free_size == size:
                    self._free_ranges.pop(index)
                else:
                    self._free_ranges[index] = (
                        start + size, free_size - size,
                    )
                return self._pool_base + start
        stream_start = self._pool_cursor
        self._pool_cursor += size
        return self._pool_base + stream_start

    def _free(self, segment: _Segment) -> None:
        self._free_extent(segment.physical_start, segment.length)

    def _free_extent(self, physical_start: int, length: int) -> None:
        start = physical_start - self._pool_base
        ranges = sorted(self._free_ranges + [(start, length)])
        merged: List[Tuple[int, int]] = []
        for cur_start, cur_size in ranges:
            cur_end = cur_start + cur_size
            if merged and cur_start <= merged[-1][0] + merged[-1][1]:
                prev_start, prev_size = merged[-1]
                prev_end = prev_start + prev_size
                merged[-1] = (prev_start, max(prev_end, cur_end) - prev_start)
            else:
                merged.append((cur_start, cur_size))
        self._free_ranges = merged

    # ------------------------------------------------------------------
    # submission / revocation
    # ------------------------------------------------------------------
    async def submit(
        self,
        data: bytes,
        offset: int,
        *,
        source: str,
        base_version: str,
    ) -> SegmentHandle:
        if not isinstance(data, bytes):
            raise ValueError("data must be bytes")
        if not data:
            raise ValueError("empty segments are not allowed")
        if offset < 0 or offset + len(data) > self._requested_length:
            raise ValueError(
                "segment [%d, %d) is outside [0, %d)"
                % (offset, offset + len(data), self._requested_length),
            )
        if not source or not base_version:
            raise ValueError("source and base_version are required")

        async with self._lock:
            physical = self._allocate(len(data))
            await self._grow_pool()
            segment = _Segment(
                segment_id=self._next_id,
                source=source,
                base_version=base_version,
                data=data,
                logical_start=offset,
                physical_start=physical,
                write_seq=self._next_seq,
            )
            self._next_id += 1
            self._next_seq += 1
            self._segments[segment.segment_id] = segment
            segment.future = asyncio.get_event_loop().create_task(
                self._drive_write(segment),
            )
            self._recompute_disputes_locked()
            return SegmentHandle(self, segment.segment_id)

    async def _drive_write(self, segment: _Segment) -> int:
        try:
            written = await self._aio_file.write_bytes(
                segment.data, segment.physical_start,
            )
        except Exception:
            async with self._lock:
                if segment.state != WRITING:
                    # A concurrent revocation supersedes this failure.
                    return 0
                segment.state = REVOKED
                self._recompute_disputes_locked()
                self._release_if_unpinned(segment)
                await self._persist_locked()
            raise

        async with self._lock:
            if segment.state == REVOKED:
                self._release_if_unpinned(segment)
                await self._persist_locked()
            elif segment.state == WRITING:
                segment.state = ACTIVE
                await self._persist_locked()
        return written

    async def revoke(self, handle: SegmentHandle) -> None:
        async with self._lock:
            segment = self._segments.get(handle.segment_id)
            if segment is None or segment.state == REVOKED:
                return
            if segment.state == PUBLISHED:
                raise PublishedError(
                    "Segment #%d is frozen in a published revision"
                    % segment.segment_id,
                )
            segment.state = REVOKED
            self._recompute_disputes_locked()
            if segment.future is not None and segment.future.done():
                self._release_if_unpinned(segment)
            await self._persist_locked()

    # ------------------------------------------------------------------
    # dispute tracking (published material is frozen and never disputes)
    # ------------------------------------------------------------------
    def _recompute_disputes_locked(self) -> None:
        # Byte-accurate: only positions where covering segments actually hold
        # different bytes are disputed; identical overlaps stay readable.
        segments = [
            segment
            for segment in self._segments.values()
            if segment.state not in (REVOKED, PUBLISHED)
        ]
        boundaries = sorted(
            {
                point
                for segment in segments
                for point in (segment.logical_start, segment.logical_end)
                if 0 <= point <= self._requested_length
            },
        )
        disputes: List[Tuple[int, int]] = []
        for start, end in zip(boundaries, boundaries[1:]):
            values = set()
            for segment in segments:
                if (
                    segment.logical_start <= start
                    and segment.logical_end >= end
                ):
                    rel = start - segment.logical_start
                    view = memoryview(segment.data)
                    values.add(
                        hashlib.sha256(
                            view[rel:rel + (end - start)],
                        ).digest(),
                    )
            if len(values) > 1:
                disputes.append((start, end))
        self._disputed = _merge_ranges(disputes)

    # ------------------------------------------------------------------
    # coverage / manifests
    # ------------------------------------------------------------------
    def _candidate_segments(self) -> List[_Segment]:
        return [
            segment
            for segment in self._segments.values()
            if segment.state in (ACTIVE, PUBLISHED)
        ]

    def _missing_ranges(
        self, segments: Sequence[_Segment],
    ) -> Tuple[Tuple[int, int], ...]:
        covered = _merge_ranges(
            [
                (segment.logical_start, segment.logical_end)
                for segment in segments
            ],
        )
        readable = _subtract_ranges(
            covered, self._disputed, self._requested_length,
        )
        missing: List[Tuple[int, int]] = []
        cursor = 0
        for start, end in readable:
            if start > cursor:
                missing.append((cursor, start))
            cursor = end
        if cursor < self._requested_length:
            missing.append((cursor, self._requested_length))
        return tuple(missing)

    def _build_manifest_locked(
        self, requested_base: Optional[str],
    ) -> Tuple[Tuple[Evidence, ...], str]:
        candidates = self._candidate_segments()
        available_bases = tuple(
            sorted({segment.base_version for segment in candidates})
        )

        if requested_base is not None:
            base_version: Optional[str] = requested_base
            if requested_base not in available_bases:
                reported_bases = (requested_base,) + available_bases
            else:
                reported_bases = available_bases
        else:
            # When the base is ambiguous the first one is used only to
            # produce precise gap information in the resulting error.
            base_version = available_bases[0] if available_bases else None
            reported_bases = available_bases

        selected = (
            [
                segment
                for segment in candidates
                if segment.base_version == base_version
            ]
            if base_version is not None
            else []
        )
        missing = self._missing_ranges(selected)
        if not selected and base_version is not None:
            missing = ((0, self._requested_length),)
        disputed = tuple(
            dispute
            for dispute in self._disputed
            if dispute[0] < self._requested_length and dispute[1] > 0
        )
        ambiguous = requested_base is None and len(available_bases) > 1

        if ambiguous or missing or disputed or base_version is None:
            raise CoverageError(
                "Cannot seal revision: coverage is insufficient",
                missing=missing,
                disputed=disputed,
                base_versions=reported_bases,
            )

        chosen = self._select_per_range(selected)
        entries = tuple(
            Evidence(
                segment_id=segment.segment_id,
                source=segment.source,
                base_version=segment.base_version,
                logical_start=segment.logical_start,
                logical_end=segment.logical_end,
                physical_start=segment.physical_start,
                length=segment.length,
                digest=segment.digest,
                write_seq=segment.write_seq,
            )
            for segment in chosen
        )
        root = hashlib.sha256(
            json.dumps(
                [entry.to_dict() for entry in entries], sort_keys=True,
            ).encode("utf-8"),
        ).hexdigest()
        return entries, root

    def _select_per_range(
        self, segments: Sequence[_Segment],
    ) -> List[_Segment]:
        """Pick one extent per logical range, preferring fresh material."""
        ordered = sorted(
            segments,
            key=lambda segment: (
                segment.state == PUBLISHED, segment.write_seq,
            ),
        )
        chosen: List[_Segment] = []
        occupied: Tuple[Tuple[int, int], ...] = ()
        for segment in ordered:
            remaining = _subtract_ranges(
                [(segment.logical_start, segment.logical_end)],
                occupied, self._requested_length,
            )
            if not remaining:
                continue
            for start, end in remaining:
                offset = start - segment.logical_start
                chosen.append(
                    _Segment(
                        segment_id=segment.segment_id,
                        source=segment.source,
                        base_version=segment.base_version,
                        data=segment.data[
                            offset:offset + (end - start)
                        ],
                        logical_start=start,
                        physical_start=segment.physical_start + offset,
                        write_seq=segment.write_seq,
                        state=segment.state,
                    ),
                )
            occupied = _merge_ranges(
                list(occupied)
                + [(segment.logical_start, segment.logical_end)],
            )
        return sorted(chosen, key=lambda segment: segment.logical_start)

    # ------------------------------------------------------------------
    # sealing
    # ------------------------------------------------------------------
    async def seal(
        self, *, base_version: Optional[str] = None,
    ) -> PublishedVersion:
        # A half-written future must never count as collected.  Shield so a
        # cancelled seal() never cancels the write tasks owned by segments.
        pending = [
            segment.future
            for segment in self._segments.values()
            if segment.state == WRITING and segment.future is not None
        ]
        if pending:
            await asyncio.shield(asyncio.gather(*pending))

        async with self._lock:
            self._recompute_disputes_locked()
            entries, root = self._build_manifest_locked(base_version)
            sealed_base = entries[0].base_version

            sealed_ids = {entry.segment_id for entry in entries}
            for segment_id in sealed_ids:
                segment = self._segments[segment_id]
                if segment.state == ACTIVE:
                    segment.state = PUBLISHED
                segment.pins += 1

            # Every real pwrite is done; fsync before the manifest exists.
            await self._aio_file.fsync()
            revision = PublishedVersion(
                version=len(self._versions) + 1,
                length=self._requested_length,
                base_version=sealed_base,
                root=root,
                entries=entries,
            )
            self._versions.append(revision)
            await self._persist_locked()
            return revision

    # ------------------------------------------------------------------
    # current-view reads / evidence
    # ------------------------------------------------------------------
    def _current_entries_locked(self) -> Tuple[Evidence, ...]:
        entries: List[Evidence] = []
        occupied: List[Tuple[int, int]] = []
        if self._versions:
            for entry in self._versions[-1].entries:
                entries.append(entry)
                occupied.append(
                    (entry.logical_start, entry.logical_end),
                )

        for segment in self._candidate_segments():
            if segment.state != ACTIVE:
                continue
            visible = _subtract_ranges(
                [(segment.logical_start, segment.logical_end)],
                tuple(self._disputed) + tuple(occupied),
                self._requested_length,
            )
            for start, end in visible:
                offset = start - segment.logical_start
                piece = segment.data[offset:offset + (end - start)]
                entries.append(
                    Evidence(
                        segment_id=segment.segment_id,
                        source=segment.source,
                        base_version=segment.base_version,
                        logical_start=start,
                        logical_end=end,
                        physical_start=segment.physical_start + offset,
                        length=end - start,
                        digest=hashlib.sha256(piece).hexdigest(),
                        write_seq=segment.write_seq,
                    ),
                )
        return tuple(sorted(entries, key=lambda entry: entry.logical_start))

    def readable_ranges(self) -> Tuple[Tuple[int, int], ...]:
        return _merge_ranges(
            [
                (entry.logical_start, entry.logical_end)
                for entry in self._current_entries_locked()
            ],
        )

    def evidence(self, offset: int) -> Evidence:
        for entry in self._current_entries_locked():
            if entry.covers(offset):
                return entry
        raise UnreadableRangeError(
            "Offset %d currently has no undisputed readable byte" % offset,
        )

    async def read_bytes(self, size: int = -1, offset: int = 0) -> bytes:
        # A throwaway snapshot: it pins nothing and needs no close().
        borrower = Borrower(
            self, None, self._current_entries_locked(), (),
        )
        borrower._closed = True
        return await borrower._read(size, offset)

    def borrow(self) -> Borrower:
        if self._versions:
            revision = self._versions[-1]
            pinned = tuple(
                {
                    entry.segment_id: self._segments[entry.segment_id]
                    for entry in revision.entries
                }.values(),
            )
            return Borrower(
                self, revision.version, revision.entries, pinned,
            )
        entries = self._current_entries_locked()
        pinned = tuple(
            {
                entry.segment_id: self._segments[entry.segment_id]
                for entry in entries
            }.values(),
        )
        return Borrower(self, None, entries, pinned)

    async def _release_borrower(
        self, pinned: Sequence[_Segment],
    ) -> None:
        async with self._lock:
            for segment in pinned:
                segment.pins -= 1
                if segment.state == REVOKED:
                    self._release_if_unpinned(segment)

    def _release_if_unpinned(self, segment: _Segment) -> None:
        if segment.state == REVOKED and segment.pins == 0:
            self._free(segment)

    # ------------------------------------------------------------------
    # sidecar persistence
    # ------------------------------------------------------------------
    def _payload_locked(self) -> Dict[str, Any]:
        return {
            "format": self.SIDECAR_FORMAT,
            "length": self._requested_length,
            "pool_base": self._pool_base,
            "pool_cursor": self._pool_cursor,
            "free_ranges": self._free_ranges,
            "segments": [
                {
                    "segment_id": segment.segment_id,
                    "source": segment.source,
                    "base_version": segment.base_version,
                    "logical_start": segment.logical_start,
                    "physical_start": segment.physical_start,
                    "write_seq": segment.write_seq,
                    "state": segment.state,
                    "digest": segment.digest,
                    "length": segment.length,
                }
                for segment in self._segments.values()
            ],
            "versions": [
                revision.to_dict() for revision in self._versions
            ],
            "next_id": self._next_id,
            "next_seq": self._next_seq,
        }

    async def _persist_locked(self) -> None:
        path = self._sidecar_path()
        content = json.dumps(self._payload_locked(), sort_keys=True)
        await self._aio_file.loop.run_in_executor(
            None, self._write_sidecar, path, content,
        )

    @staticmethod
    def _write_sidecar(path: str, content: str) -> None:
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fp:
            fp.write(content)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, path)
        directory = os.path.dirname(os.path.abspath(path))
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    async def _load(self) -> None:
        path = self._sidecar_path()
        loop = self._aio_file.loop

        def _read() -> Dict[str, Any]:
            with open(path, "r", encoding="utf-8") as fp:
                return json.loads(fp.read())

        payload = await loop.run_in_executor(None, _read)
        if payload["format"] != self.SIDECAR_FORMAT:
            raise SegmentError("Unsupported sidecar format")
        if payload["length"] != self._requested_length:
            raise ValueError(
                "length %d does not match persisted length %d"
                % (self._requested_length, payload["length"]),
            )

        self._pool_base = payload["pool_base"]
        self._pool_cursor = payload["pool_cursor"]
        self._free_ranges = [tuple(item) for item in payload["free_ranges"]]
        self._next_id = payload["next_id"]
        self._next_seq = payload["next_seq"]
        await self._grow_pool()

        for item in payload["segments"]:
            if item["state"] == REVOKED:
                # Its extent is already part of the persisted free list and
                # nothing can reference a revoked segment.
                continue
            state = item["state"]
            if state == WRITING:
                # The process died mid-pwrite: those bytes are untrusted, so
                # reclaim the still-allocated extent.
                state = REVOKED
            segment = _Segment(
                segment_id=item["segment_id"],
                source=item["source"],
                base_version=item["base_version"],
                data=b"",
                logical_start=item["logical_start"],
                physical_start=item["physical_start"],
                write_seq=item["write_seq"],
                state=state,
            )
            self._segments[segment.segment_id] = segment
            if state == REVOKED:
                self._free_extent(
                    item["physical_start"], item["length"],
                )
                continue
            segment.data = await self._aio_file.read_bytes(
                item["length"], item["physical_start"],
            )
            if segment.digest != item["digest"]:
                raise SegmentError(
                    "Pool extent for segment #%d is corrupt"
                    % segment.segment_id,
                )

        self._versions = [
            PublishedVersion.from_dict(item) for item in payload["versions"]
        ]
        for revision in self._versions:
            for entry in dict.fromkeys(revision.entries):
                self._segments[entry.segment_id].pins += 1
        self._recompute_disputes_locked()


__all__ = (
    "ACTIVE",
    "Borrower",
    "CoverageError",
    "Evidence",
    "PUBLISHED",
    "PublishedError",
    "PublishedVersion",
    "REVOKED",
    "SegmentHandle",
    "SegmentStore",
    "UnreadableRangeError",
    "WRITING",
)
