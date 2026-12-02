r"""UUID objects (universally unique identifiers) according to RFC 9562.

This module provides the functions uuid6(), uuid7(), and uuid8() for
generating version 6, 7, and 8 UUIDs as specified in RFC 9562.
"""

import importlib.metadata
import secrets
import time
import uuid
from typing import Iterator, List, Optional, Tuple, Union

__version__ = importlib.metadata.version(__package__)


class UUID(uuid.UUID):
    r"""Instances of the UUID class represent UUIDs as specified in RFC 9562."""

    __slots__ = ()

    def __init__(
        self,
        hex: Optional[str] = None,
        bytes: Optional[bytes] = None,
        bytes_le: Optional[bytes] = None,
        fields: Optional[Tuple[int, int, int, int, int, int]] = None,
        int: Optional[int] = None,
        version: Optional[int] = None,
        *,
        is_safe: uuid.SafeUUID = uuid.SafeUUID.unknown,
    ) -> None:
        r"""Create a UUID."""

        if int is None or [hex, bytes, bytes_le, fields].count(None) != 4:
            return super().__init__(
                hex=hex,
                bytes=bytes,
                bytes_le=bytes_le,
                fields=fields,
                int=int,
                version=version,
                is_safe=is_safe,
            )
        if not 0 <= int < 1 << 128:
            raise ValueError("int is out of range (need a 128-bit value)")
        if version is not None:
            if not 6 <= version <= 8:
                raise ValueError("illegal version number")
            # Set the variant to RFC 4122.
            int &= ~(0xC000 << 48)
            int |= 0x8000 << 48
            # Set the version number.
            int &= ~(0xF000 << 64)
            int |= version << 76
        super().__init__(int=int, is_safe=is_safe)

    @property
    def subsec(self) -> int:
        return ((self.int >> 64) & 0x0FFF) << 8 | ((self.int >> 54) & 0xFF)

    @property
    def time(self) -> int:
        if self.version == 6:
            return (
                (self.time_low << 28)
                | (self.time_mid << 12)
                | (self.time_hi_version & 0x0FFF)
            )
        if self.version == 7:
            return self.int >> 80
        if self.version == 8:
            return (self.int >> 80) * 10**6 + _subsec_decode(self.subsec)
        return super().time


def _subsec_decode(value: int) -> int:
    return -(-value * 10**6 // 2**20)


def _subsec_encode(value: int) -> int:
    return value * 2**20 // 10**6


_TICK_MAX = 1 << 60
_LOW_MAX = (1 << 32) - 1
_Q_MAX = (1 << 28) - 1
_SUFFIX_MIN = 0x8000000000000000
_SUFFIX_MAX = 0xBFFFFFFFFFFFFFFF


def _v1_prefix(tick: int) -> int:
    low = tick & _LOW_MAX
    mid = (tick >> 32) & 0xFFFF
    high = tick >> 48
    return (low << 32) | (mid << 16) | 0x1000 | high


def _v6_prefix(tick: int) -> int:
    return ((tick >> 12) << 16) | 0x6000 | (tick & 0x0FFF)


def _v1_tick(low: int, suffix: int) -> int:
    return ((suffix & 0x0FFF) << 48) | ((suffix >> 12) << 32) | low


def _q_runs(q_low: int, q_high: int) -> List[Tuple[int, int]]:
    r"""Contiguous runs of the v1 suffix order for q in [q_low, q_high]."""
    rows = []
    if q_low > q_high:
        return rows
    for mid in range(1 << 16):
        high_low = max(0, -(-(q_low - mid) // (1 << 16)))
        high_high = min(0x0FFF, (q_high - mid) // (1 << 16))
        if high_low <= high_high:
            rows.append((mid << 12 | high_low, mid << 12 | high_high))
    runs: List[Tuple[int, int]] = []
    for start, end in rows:
        if runs and runs[-1][1] + 1 == start:
            runs[-1] = (runs[-1][0], end)
        else:
            runs.append((start, end))
    return runs


class _V1Piece:
    __slots__ = ("low_low", "low_high", "runs", "cross", "size", "length")

    def __init__(
        self,
        low_low: int,
        low_high: int,
        q_low: int,
        q_high: int,
    ) -> None:
        self.low_low = low_low
        self.low_high = low_high
        self.runs = _q_runs(q_low, q_high)
        self.length = low_high - low_low + 1
        self.size = len(self.runs)
        self.cross = bool(
            self.runs
            and self.runs[-1][1] == _Q_MAX
            and self.runs[0][0] == 0
        )

    @property
    def count(self) -> int:
        if not self.runs:
            return 0
        if self.cross:
            return (self.size - 1) * self.length + 1
        return self.size * self.length

    def suffix_bounds(self, index: int, last: bool = False) -> Tuple[int, int]:
        r"""Return the low/suffix coordinates at a run's ends."""
        if last:
            index = self.count - 1
        runs = self.runs
        size = self.size
        if self.cross and size == 1:
            return self.low_low, runs[0][0], self.low_high, runs[0][1]
        if self.cross:
            if index < size - 1:
                return self.low_low, runs[index][0], self.low_low, runs[index][1]
            index -= size - 1
            interior = self.length - 2
            interior_count = interior * (size - 1)
            if index < interior_count:
                block, offset = divmod(index, size - 1)
                low = self.low_low + 1 + block
                if offset == 0:
                    return (
                        low - 1,
                        runs[size - 1][0],
                        low,
                        runs[0][1],
                    )
                return low, runs[offset][0], low, runs[offset][1]
            low = self.low_high
            offset = index - interior_count
            if offset == 0:
                return low - 1, runs[size - 1][0], low, runs[0][1]
            return low, runs[offset][0], low, runs[offset][1]
        block, offset = divmod(index, size)
        low = self.low_low + block
        return low, runs[offset][0], low, runs[offset][1]

    def run(self, index: int) -> Tuple[int, int, int, int]:
        start_low, start_suffix, end_low, end_suffix = self.suffix_bounds(
            index
        )
        return start_low, start_suffix, end_low, end_suffix


def _v1_pieces(start: int, stop: int) -> List[_V1Piece]:
    if start >= stop:
        return []
    aq, al = divmod(start, 1 << 32)
    bq, bl = divmod(stop - 1, 1 << 32)
    ranges: List[Tuple[int, int, int, int]]
    if al < bl:
        ranges = [
            (0, al - 1, aq + 1, bq),
            (al, bl, aq, bq),
            (bl + 1, _LOW_MAX, aq, bq - 1),
        ]
    elif al > bl:
        ranges = [
            (0, bl, aq + 1, bq),
            (bl + 1, al - 1, aq + 1, bq - 1),
            (al, _LOW_MAX, aq, bq - 1),
        ]
    else:
        ranges = [
            (0, al - 1, aq + 1, bq),
            (al, al, aq, bq),
            (al + 1, _LOW_MAX, aq, bq - 1),
        ]
    pieces = [
        _V1Piece(low_low, low_high, max(0, q_low), min(_Q_MAX, q_high))
        for low_low, low_high, q_low, q_high in ranges
        if low_low <= low_high and q_low <= q_high
    ]
    pieces = [piece for piece in pieces if piece.runs]
    return pieces


class ScanSegment:
    r"""A closed raw-key interval for one archive partition.

    The endpoints are legal keys of the partition's UUID version with
    the standard variant, so both decode through the ordinary ``UUID``
    constructor.  ``start_bytes`` and ``end_bytes`` are the inclusive
    bounds the index service accepts.
    """

    __slots__ = (
        "start_bytes",
        "end_bytes",
        "start_uuid",
        "end_uuid",
        "version",
        "start_tick",
        "end_tick",
    )

    def __init__(self, start_bytes: bytes, end_bytes: bytes, version: int) -> None:
        if len(start_bytes) != 16 or len(end_bytes) != 16:
            raise ValueError("UUID bounds must contain exactly 16 bytes")
        self.start_bytes = start_bytes
        self.end_bytes = end_bytes
        self.start_uuid = UUID(bytes=start_bytes)
        self.end_uuid = UUID(bytes=end_bytes)
        self.version = version
        self.start_tick = self.start_uuid.time
        self.end_tick = self.end_uuid.time

    def __len__(self) -> int:
        return 2

    def __getitem__(self, index: int) -> bytes:
        if index in (0, -2):
            return self.start_bytes
        if index in (1, -1):
            return self.end_bytes
        raise IndexError("segment bound index out of range")

    def __iter__(self) -> Iterator[bytes]:
        yield self.start_bytes
        yield self.end_bytes

    def __eq__(self, other: object) -> bool:
        if isinstance(other, ScanSegment):
            return (
                self.start_bytes == other.start_bytes
                and self.end_bytes == other.end_bytes
            )
        if isinstance(other, tuple):
            return other == (self.start_bytes, self.end_bytes)
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.start_bytes, self.end_bytes))

    @property
    def start(self) -> bytes:
        return self.start_bytes

    @property
    def end(self) -> bytes:
        return self.end_bytes

    @property
    def start_key(self) -> bytes:
        return self.start_bytes

    @property
    def end_key(self) -> bytes:
        return self.end_bytes

    @property
    def start_time(self) -> int:
        return self.start_tick

    @property
    def end_time(self) -> int:
        return self.end_tick

    @property
    def uuid_start(self) -> UUID:
        return self.start_uuid

    @property
    def uuid_end(self) -> UUID:
        return self.end_uuid

    @property
    def bounds(self) -> Tuple[bytes, bytes]:
        return self.start_bytes, self.end_bytes

    def __repr__(self) -> str:
        return "ScanSegment(%s..%s)" % (self.start_uuid, self.end_uuid)


class ScanPlan:
    r"""Lazy list of scan segments in one partition's raw-key order.

    ``len(plan)`` is the minimum number of closed raw-key ranges needed
    to cover exactly the legal keys in the requested half-open tick
    window.  Segments can be addressed by ordinal with ``plan[index]``
    without enumerating the preceding ones.
    """

    __slots__ = ("version", "start", "stop", "_pieces", "_count", "_merges")

    def __init__(self, version: int, start: int, stop: int) -> None:
        self.version = version
        self.start = start
        self.stop = stop
        self._merges: List[int] = []
        if version == 6:
            self._pieces = []
            self._count = 1 if start < stop else 0
            return
        if version != 1:
            raise ValueError("version must be 1 or 6")
        self._pieces = _v1_pieces(start, stop)
        total = 0
        previous = None
        for index, piece in enumerate(self._pieces):
            if (
                previous is not None
                and previous.low_high + 1 == piece.low_low
                and previous.runs[-1][1] == _Q_MAX
                and piece.runs[0][0] == 0
            ):
                total -= 1
                self._merges.append(index)
            total += piece.count
            previous = piece
        self._count = total

    @property
    def count(self) -> int:
        return self._count

    @property
    def total(self) -> int:
        return self._count

    @property
    def segment_count(self) -> int:
        return self._count

    @property
    def total_segments(self) -> int:
        return self._count

    @property
    def segments(self) -> List[ScanSegment]:
        return list(self)

    @property
    def scan_segments(self) -> List[ScanSegment]:
        return list(self)

    def __len__(self) -> int:
        return self._count

    def __bool__(self) -> bool:
        return self._count > 0

    def _v1_coordinates(self, index: int) -> Tuple[int, int, int, int]:
        offset = 0
        for piece_index, piece in enumerate(self._pieces):
            merged = piece_index in self._merges
            count = piece.count
            if merged:
                if index == offset - 1:
                    previous = self._pieces[piece_index - 1]
                    start_low, start_suffix, _, _ = previous.run(
                        previous.count - 1
                    )
                    _, _, end_low, end_suffix = piece.run(0)
                    return start_low, start_suffix, end_low, end_suffix
                if index >= offset:
                    return piece.run(index - offset + 1)
                offset += count - 1
            else:
                if offset <= index < offset + count:
                    return piece.run(index - offset)
                offset += count
        raise IndexError("scan segment index out of range")

    def segment(self, index: int) -> ScanSegment:
        if index < 0:
            index += self._count
        if not 0 <= index < self._count:
            raise IndexError("scan segment index out of range")
        if self.version == 6:
            start_tick, end_tick = self.start, self.stop - 1
            start_bytes = (
                (_v6_prefix(start_tick) << 64) | _SUFFIX_MIN
            ).to_bytes(16, "big")
            end_bytes = (
                (_v6_prefix(end_tick) << 64) | _SUFFIX_MAX
            ).to_bytes(16, "big")
            return ScanSegment(start_bytes, end_bytes, 6)
        start_low, start_suffix, end_low, end_suffix = self._v1_coordinates(
            index
        )
        start_tick = _v1_tick(start_low, start_suffix)
        end_tick = _v1_tick(end_low, end_suffix)
        start_bytes = (
            (_v1_prefix(start_tick) << 64) | _SUFFIX_MIN
        ).to_bytes(16, "big")
        end_bytes = (
            (_v1_prefix(end_tick) << 64) | _SUFFIX_MAX
        ).to_bytes(16, "big")
        return ScanSegment(start_bytes, end_bytes, 1)

    def segment_at(self, index: int) -> ScanSegment:
        return self.segment(index)

    def get_segment(self, index: int) -> ScanSegment:
        return self.segment(index)

    def page(self, page: int, size: int = 10) -> List[ScanSegment]:
        if page < 0 or size < 1:
            raise ValueError("page must be non-negative and size positive")
        start = page * size
        stop = min(self._count, start + size)
        return [self.segment(i) for i in range(start, stop)]

    def __getitem__(self, index: Union[int, slice]) -> Union[ScanSegment, List[ScanSegment]]:
        if isinstance(index, slice):
            start, stop, step = index.indices(self._count)
            if stop <= start:
                return []
            if step == 1:
                return [self.segment(i) for i in range(start, stop)]
            return [self.segment(i) for i in range(start, stop, step)]
        if not isinstance(index, int):
            raise TypeError("scan segment index must be an integer or slice")
        return self.segment(index)

    def __iter__(self) -> Iterator[ScanSegment]:
        for index in range(self._count):
            yield self.segment(index)

    def last(self, count: int = 1) -> Union[ScanSegment, List[ScanSegment]]:
        if count < 1:
            raise ValueError("count must be positive")
        if count == 1:
            return self.segment(self._count - 1)
        return self[-count:]

    @property
    def last_segment(self) -> ScanSegment:
        return self.segment(self._count - 1)

    def last_page(self, size: int = 10) -> List[ScanSegment]:
        return self[-size:]

    def __repr__(self) -> str:
        return "ScanPlan(version=%d, start=%d, stop=%d, count=%d)" % (
            self.version,
            self.start,
            self.stop,
            self._count,
        )


def _version_number(value: object) -> Optional[int]:
    if isinstance(value, str):
        value = value.lower().replace("uuid", "").replace("v", "")
        if value.isdigit():
            value = int(value)
    if value in (1, 6):
        return int(value)
    return None


def _to_tick(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, uuid.UUID):
        parsed = UUID(bytes=value.bytes)
        if parsed.version in (1, 6):
            return parsed.time
        raise ValueError("time interval bounds must be UUIDv1 or UUIDv6")
    raise TypeError("time interval bounds must be integer ticks or UUIDs")


def scan_plan(*args, **kwargs) -> ScanPlan:
    r"""Build a scan plan for legal UUID keys in a half-open tick window.

    The window is ``[start, stop)`` in the 100-nanosecond units read by
    ``UUID.time``.  ``version``/``partition`` selects 1 for the old
    raw-byte-ordered partition or 6 for the new one.  ``start`` and
    ``stop`` may also be UUIDv1/UUIDv6 keys whose ``time`` values are
    used.

    ``version, start, stop`` and ``start, stop, version`` are both
    accepted, as are the keyword forms ``start``, ``stop``,
    ``version``, and ``partition``.
    """
    version = kwargs.pop("version", None)
    if version is None:
        version = kwargs.pop("partition", None)
    if version is None:
        version = kwargs.pop("uuid_version", None)
    start = kwargs.pop("start", None)
    stop = kwargs.pop("stop", None)
    if kwargs:
        raise TypeError("unexpected keyword argument %r" % next(iter(kwargs)))
    if len(args) == 3:
        if start is not None or stop is not None or version is not None:
            raise TypeError("scan_plan() received both positional and keyword bounds")
        first, second, third = args
        first_version = _version_number(first)
        third_version = _version_number(third)
        if first_version is not None:
            version, start, stop = first, second, third
        elif third_version is not None:
            start, stop, version = first, second, third
        else:
            raise TypeError("scan_plan() expects version, start, stop")
    elif len(args) == 2:
        if start is not None or stop is not None:
            raise TypeError("scan_plan() received both positional and keyword bounds")
        start, stop = args
        if version is None:
            version = 6
    elif args:
        raise TypeError("scan_plan() expects at most three positional arguments")
    else:
        if start is None or stop is None:
            raise TypeError("scan_plan() requires start and stop")
        if version is None:
            version = 6
    version = _version_number(version)
    if version is None:
        raise ValueError("partition/version must be 1 or 6")
    start = _to_tick(start)
    stop = _to_tick(stop)
    if start < 0 or stop > _TICK_MAX:
        raise ValueError("tick window must lie within [0, 2**60]")
    return ScanPlan(version, start, stop)


def uuid1_scan_plan(start: object, stop: object) -> ScanPlan:
    r"""Scan plan for the UUIDv1 raw-byte-ordered partition."""
    return scan_plan(1, start, stop)


def uuid6_scan_plan(start: object, stop: object) -> ScanPlan:
    r"""Scan plan for the UUIDv6 raw-byte-ordered partition."""
    return scan_plan(6, start, stop)


def uuid1_to_uuid6(uuid1: uuid.UUID) -> UUID:
    r"""Generate a UUID version 6 object from a UUID version 1 object."""
    if uuid1.version != 1:
        raise ValueError("given UUID's version number must be 1")
    h = uuid1.hex
    h = h[13:16] + h[8:12] + h[0:5] + "6" + h[5:8] + h[16:]
    return UUID(hex=h, is_safe=uuid1.is_safe)


_last_v6_timestamp = None
_last_v7_timestamp = None
_last_v8_timestamp = None


def uuid6(node: Optional[int] = None, clock_seq: Optional[int] = None) -> UUID:
    r"""UUID version 6 is a field-compatible version of UUIDv1, reordered for
    improved DB locality. It is expected that UUIDv6 will primarily be
    used in contexts where there are existing v1 UUIDs. Systems that do
    not involve legacy UUIDv1 SHOULD consider using UUIDv7 instead.

    If 'node' is not given, a random 48-bit number is chosen.

    If 'clock_seq' is given, it is used as the sequence number;
    otherwise a random 14-bit sequence number is chosen."""

    global _last_v6_timestamp

    nanoseconds = time.time_ns()
    # 0x01b21dd213814000 is the number of 100-ns intervals between the
    # UUID epoch 1582-10-15 00:00:00 and the Unix epoch 1970-01-01 00:00:00.
    timestamp = nanoseconds // 100 + 0x01B21DD213814000
    if _last_v6_timestamp is not None and timestamp <= _last_v6_timestamp:
        timestamp = _last_v6_timestamp + 1
    _last_v6_timestamp = timestamp
    if clock_seq is None:
        clock_seq = secrets.randbits(14)  # instead of stable storage
    if node is None:
        node = secrets.randbits(48)
    time_high_and_time_mid = (timestamp >> 12) & 0xFFFFFFFFFFFF
    time_low_and_version = timestamp & 0x0FFF
    uuid_int = time_high_and_time_mid << 80
    uuid_int |= time_low_and_version << 64
    uuid_int |= (clock_seq & 0x3FFF) << 48
    uuid_int |= node & 0xFFFFFFFFFFFF
    return UUID(int=uuid_int, version=6)


def uuid7() -> UUID:
    r"""UUID version 7 features a time-ordered value field derived from the
    widely implemented and well known Unix Epoch timestamp source, the
    number of milliseconds since midnight 1 Jan 1970 UTC, leap seconds
    excluded. As well as improved entropy characteristics over versions
    1 or 6.

    Implementations SHOULD utilize UUID version 7 over UUID version 1 and
    6 if possible."""

    global _last_v7_timestamp

    nanoseconds = time.time_ns()
    timestamp_ms = nanoseconds // 10**6
    if _last_v7_timestamp is not None and timestamp_ms <= _last_v7_timestamp:
        timestamp_ms = _last_v7_timestamp + 1
    _last_v7_timestamp = timestamp_ms
    uuid_int = (timestamp_ms & 0xFFFFFFFFFFFF) << 80
    uuid_int |= secrets.randbits(76)
    return UUID(int=uuid_int, version=7)


def uuid8() -> UUID:
    r"""UUID version 8 features a time-ordered value field derived from the
    widely implemented and well known Unix Epoch timestamp source, the
    number of nanoseconds since midnight 1 Jan 1970 UTC, leap seconds
    excluded."""

    global _last_v8_timestamp

    nanoseconds = time.time_ns()
    if _last_v8_timestamp is not None and nanoseconds <= _last_v8_timestamp:
        nanoseconds = _last_v8_timestamp + 1
    _last_v8_timestamp = nanoseconds
    timestamp_ms, timestamp_ns = divmod(nanoseconds, 10**6)
    subsec = _subsec_encode(timestamp_ns)
    subsec_a = subsec >> 8
    subsec_b = subsec & 0xFF
    uuid_int = (timestamp_ms & 0xFFFFFFFFFFFF) << 80
    uuid_int |= subsec_a << 64
    uuid_int |= subsec_b << 54
    uuid_int |= secrets.randbits(54)
    return UUID(int=uuid_int, version=8)
