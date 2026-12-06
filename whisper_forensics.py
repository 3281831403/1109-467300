"""Forensic provenance analysis for Whisper archives.

A lower-precision slot can be filled two ways:

* a **direct raw** write, when a receiving event's ``now`` is old enough that
  ``whisper.file_update`` routes the point straight into the coarse archive;
* a **propagated aggregate**, when enough finer points are known and the
  archive's ``xFilesFactor`` threshold is met.

Both can leave the same value in the same slot.  This module reconstructs
every legal explanation from the archive metadata, the preserved snapshots
and the original receipts, and reports which ones survive.  It never assumes
a single ``now``: each receipt carries a finite legal range, and the range is
split into per-archive intervals from the retention boundaries in closed
form.

Vocabulary (matching the ticket):

``series``
    aggregation method, xFilesFactor and the ordered ``(step, points)`` list.

``snapshot``
    an immutable preserved copy, the ``now`` in force, and which layer it
    exposes.

``receipt``
    a receiving event with a legal ``now`` range and the original timestamps
    it delivered.

``sealed repeat``
    a long equal run recorded once as a value range plus a seal count.
    Bounds are computed by an interval sweep, never by expanding one record
    per second.
"""

from __future__ import annotations

import json
import math
import os
import struct
import tempfile
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import whisper


# ---------------------------------------------------------------------------
# Series description
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArchiveSpec:
    index: int
    step: int
    points: int

    @property
    def retention(self) -> int:
        return self.step * self.points

    @property
    def period(self) -> int:
        return self.step * self.points

    @property
    def size(self) -> int:
        return self.points * whisper.pointSize


@dataclass(frozen=True)
class SeriesSpec:
    aggregation: str
    x_files_factor: float
    archives: Tuple[ArchiveSpec, ...]

    @classmethod
    def from_dict(cls, data: dict) -> "SeriesSpec":
        archives = tuple(
            ArchiveSpec(index=i, step=int(a["step"]), points=int(a["points"]))
            for i, a in enumerate(data["archives"])
        )
        return cls(
            aggregation=data.get("aggregation", "average"),
            x_files_factor=float(data.get("x_files_factor", 0.5)),
            archives=archives,
        )

    def archive(self, index: int) -> ArchiveSpec:
        return self.archives[index]

    def archive_by_step(self, step: int) -> ArchiveSpec:
        for archive in self.archives:
            if archive.step == step:
                return archive
        raise KeyError(step)

    def index_by_step(self, step: int) -> int:
        return self.archive_by_step(step).index

    @property
    def max_retention(self) -> int:
        return max(a.retention for a in self.archives)

    def to_create_list(self) -> List[Tuple[int, int]]:
        return [(a.step, a.points) for a in self.archives]


# ---------------------------------------------------------------------------
# Reading a snapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StoredPoint:
    archive_index: int
    slot: int
    timestamp: int
    value: float


def point_offset(archive_offset: int, slot: int) -> int:
    return archive_offset + slot * whisper.pointSize


@dataclass
class ArchiveFile:
    path: str
    aggregation: str
    x_files_factor: float
    max_retention: int
    archives: Tuple[ArchiveSpec, ...]
    offsets: Tuple[int, ...]
    bases: Tuple[int, ...]
    points: Tuple[StoredPoint, ...]

    @classmethod
    def read(cls, path: str) -> "ArchiveFile":
        with open(path, "rb") as handle:
            raw = handle.read()
        if len(raw) < whisper.metadataSize:
            raise ValueError("file %s is shorter than a Whisper header" % path)
        agg_type, max_ret, xff, count = struct.unpack(
            whisper.metadataFormat, raw[: whisper.metadataSize]
        )
        aggregation = whisper.aggregationTypeToMethod.get(agg_type, "average")
        archives: List[ArchiveSpec] = []
        offsets: List[int] = []
        cursor = whisper.metadataSize
        for index in range(count):
            chunk = raw[cursor: cursor + whisper.archiveInfoSize]
            if len(chunk) != whisper.archiveInfoSize:
                raise ValueError("truncated archive table in %s" % path)
            offset, step, points = struct.unpack(whisper.archiveInfoFormat, chunk)
            archives.append(ArchiveSpec(index=index, step=step, points=points))
            offsets.append(offset)
            cursor += whisper.archiveInfoSize

        found: List[StoredPoint] = []
        bases: List[int] = []
        for index, archive in enumerate(archives):
            start = point_offset(offsets[index], 0)
            base_ts = struct.unpack(
                whisper.pointFormat, raw[start: start + whisper.pointSize]
            )[0]
            bases.append(base_ts)
            for slot in range(archive.points):
                start = point_offset(offsets[index], slot)
                timestamp, value = struct.unpack(
                    whisper.pointFormat, raw[start: start + whisper.pointSize]
                )
                found.append(StoredPoint(index, slot, timestamp, value))
        return cls(
            path=path,
            aggregation=aggregation,
            x_files_factor=xff,
            max_retention=max_ret,
            archives=tuple(archives),
            offsets=tuple(offsets),
            bases=tuple(bases),
            points=tuple(found),
        )

    def archive(self, index: int) -> ArchiveSpec:
        return self.archives[index]

    def archive_by_step(self, step: int) -> ArchiveSpec:
        for archive in self.archives:
            if archive.step == step:
                return archive
        raise KeyError(step)

    def base(self, index: int) -> int:
        return self.bases[index]

    def points_for(self, index: int) -> List[StoredPoint]:
        return [p for p in self.points if p.archive_index == index]

    def live_points(self, index: int) -> List[StoredPoint]:
        return [p for p in self.points_for(index) if p.timestamp != 0]

    def slot_point(self, index: int, slot: int) -> Optional[StoredPoint]:
        for point in self.points:
            if point.archive_index == index and point.slot == slot:
                return point
        return None

    def timestamp_at(self, index: int, interval: int) -> Optional[int]:
        archive = self.archives[index]
        slot = slot_for(archive, interval, self.bases[index])
        point = self.slot_point(index, slot)
        return None if point is None else point.timestamp

    def value_at(self, index: int, interval: int) -> Optional[float]:
        archive = self.archives[index]
        slot = slot_for(archive, interval, self.bases[index])
        point = self.slot_point(index, slot)
        if point is None or point.timestamp != interval:
            return None
        return point.value

    def value_at_step(self, step: int, interval: int) -> Optional[float]:
        return self.value_at(self.archive_by_step(step).index, interval)

    def timestamp_at_step(self, step: int, interval: int) -> Optional[int]:
        return self.timestamp_at(self.archive_by_step(step).index, interval)

    def map_by_interval(self, index: int) -> Dict[int, float]:
        return {p.timestamp: p.value for p in self.live_points(index)}


def align(timestamp: int, step: int) -> int:
    return timestamp - (timestamp % step)


def slot_for(archive: ArchiveSpec, interval: int, base: int) -> int:
    """Physical slot for ``interval``; invariant for bases one period apart."""
    distance = interval - base
    return (distance // archive.step) % archive.points


def canonical_interval(archive: ArchiveSpec, timestamp: int) -> int:
    return align(timestamp, archive.step)


# ---------------------------------------------------------------------------
# Routing: which archive a direct write reaches, as a function of ``now``
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RoutingOption:
    archive_index: int
    now_low: int
    now_high: int

    @property
    def valid(self) -> bool:
        return self.now_low <= self.now_high


def archive_index_for_age(series: SeriesSpec, age: int) -> Optional[int]:
    if age < 0:
        return None
    for archive in series.archives:
        if archive.retention >= age:
            return archive.index
    return None


def routing_options(
    series: SeriesSpec, timestamp: int, now_low: int, now_high: int
) -> List[RoutingOption]:
    """Split ``[now_low, now_high]`` into one interval per reachable archive.

    A direct write of ``timestamp`` reaches archive ``i`` exactly when
    ``now - timestamp`` lies in ``(retention[i-1], retention[i]]``.  The
    split uses the retention boundaries, so a range covering a whole day
    costs the same as a one-second range.
    """
    options: List[RoutingOption] = []
    if now_low > now_high:
        return options
    previous_retention = -1
    for archive in series.archives:
        low = timestamp + previous_retention + 1
        high = timestamp + archive.retention
        lo = max(now_low, low)
        hi = min(now_high, high)
        if lo <= hi:
            options.append(RoutingOption(archive.index, lo, hi))
        previous_retention = archive.retention
    return options


def routing_for_now(series: SeriesSpec, timestamp: int, now: int) -> Optional[int]:
    return archive_index_for_age(series, now - timestamp)


# ---------------------------------------------------------------------------
# Value ranges and closed-form aggregation bounds
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ValueRange:
    low: float
    high: float

    @classmethod
    def exact(cls, value: float) -> "ValueRange":
        return cls(float(value), float(value))

    def contains(self, value: float, tolerance: float = 1e-6) -> bool:
        return self.low - tolerance <= value <= self.high + tolerance

    def contains_range(self, other: "ValueRange", tolerance: float = 1e-6) -> bool:
        return (
            self.low - tolerance <= other.low and
            other.high <= self.high + tolerance
        )

    @property
    def is_exact(self) -> bool:
        return self.low == self.high

    def union(self, other: "ValueRange") -> "ValueRange":
        return ValueRange(min(self.low, other.low), max(self.high, other.high))

    def as_list(self) -> List[float]:
        return [self.low, self.high]


def aggregate_bounds(
    method: str, known: Sequence[ValueRange], total_slots: Optional[int] = None
) -> Optional[ValueRange]:
    """Interval arithmetic for one Whisper aggregation method."""
    if not known:
        return None
    if method == "average":
        return ValueRange(
            sum(v.low for v in known) / float(len(known)),
            sum(v.high for v in known) / float(len(known)),
        )
    if method == "sum":
        return ValueRange(sum(v.low for v in known), sum(v.high for v in known))
    if method == "max":
        return ValueRange(max(v.low for v in known), max(v.high for v in known))
    if method == "min":
        return ValueRange(min(v.low for v in known), min(v.high for v in known))
    if method == "last":
        last = known[-1]
        return ValueRange(last.low, last.high)
    if method == "avg_zero":
        if not total_slots:
            raise ValueError("avg_zero needs the total slot count")
        divisor = float(total_slots)
        return ValueRange(
            sum(v.low for v in known) / divisor,
            sum(v.high for v in known) / divisor,
        )
    if method in ("absmax", "absmin"):
        magnitudes = [_abs_bound(v) for v in known]
        if method == "absmax":
            return ValueRange(max(m.low for m in magnitudes),
                              max(m.high for m in magnitudes))
        return ValueRange(min(m.low for m in magnitudes),
                          min(m.high for m in magnitudes))
    raise ValueError("unsupported aggregation method: %r" % (method,))


def _abs_bound(value: ValueRange) -> ValueRange:
    if value.low >= 0:
        return ValueRange(value.low, value.high)
    if value.high <= 0:
        return ValueRange(abs(value.high), abs(value.low))
    return ValueRange(0.0, max(abs(value.low), abs(value.high)))


def minimum_known_for_xff(x_files_factor: float, total_slots: int) -> int:
    """Smallest integer known count whose fraction meets the threshold."""
    if total_slots <= 0:
        return 0
    if x_files_factor <= 0:
        return 1
    candidate = int(math.ceil(x_files_factor * total_slots))
    while candidate > 0 and (candidate - 1) / float(total_slots) >= x_files_factor:
        candidate -= 1
    while candidate / float(total_slots) < x_files_factor:
        candidate += 1
    return candidate


# ---------------------------------------------------------------------------
# Evidence: single samples, sealed repeats, backup de-duplication
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SampleEvidence:
    timestamp: int
    value: ValueRange
    source: str


@dataclass(frozen=True)
class RepeatEvidence:
    """A long equal run recorded once as a range plus a seal count.

    ``count`` distinct aligned intervals start at ``start`` and advance by
    ``step``.  Nothing is expanded per interval; see :func:`repeat_segments`
    for the closed-form sweep.
    """

    start: int
    step: int
    count: int
    value: ValueRange
    source: str

    @property
    def end(self) -> int:
        return self.start + (self.count - 1) * self.step


def deduplicate_samples(
    samples: Iterable[SampleEvidence],
) -> Tuple[List[SampleEvidence], List[dict]]:
    """Collapse repeated backups of one sample to a single original value.

    Two records at the same aligned interval are the same original sample.
    Records whose ranges intersect merge to their intersection, so an exact
    backup narrows a recorded integer range instead of conflicting with it.
    Only disjoint ranges are a genuine conflict.
    """
    by_interval: Dict[int, List[SampleEvidence]] = {}
    for sample in samples:
        by_interval.setdefault(sample.timestamp, []).append(sample)
    unique: List[SampleEvidence] = []
    conflicts: List[dict] = []
    for interval, records in sorted(by_interval.items()):
        low = max(r.value.low for r in records)
        high = min(r.value.high for r in records)
        if low > high:
            conflicts.append(
                {
                    "interval": interval,
                    "records": [
                        {"source": r.source, "value": r.value.as_list()}
                        for r in records
                    ],
                }
            )
            continue
        source = next(
            (r.source for r in records if r.value.low == low and r.value.high == high),
            records[0].source,
        )
        unique.append(
            SampleEvidence(timestamp=interval, value=ValueRange(low, high),
                           source=source)
        )
    return unique, conflicts


def repeat_segments(repeats: Sequence[RepeatEvidence]) -> List[dict]:
    """Merge sealed repeats by an endpoint sweep, never by stepping.

    Work is ``O(n log n)`` in the number of repeat records, independent of
    how many seconds they span.
    """
    if not repeats:
        return []
    step = repeats[0].step
    if any(r.step != step for r in repeats):
        raise ValueError("sealed repeats must share a step")
    events: List[Tuple[int, int, int]] = []
    for index, repeat in enumerate(repeats):
        events.append((repeat.start, 1, index))
        events.append((repeat.end + step, -1, index))
    events.sort(key=lambda item: (item[0], -item[1]))
    active: set = set()
    segments: List[dict] = []
    cursor: Optional[int] = None
    for position, delta, index in events:
        if position > cursor if cursor is not None else False:
            count = (position - cursor) // step
            if active and count:
                ranges = [repeats[i].value for i in active]
                union = ranges[0]
                for extra in ranges[1:]:
                    union = union.union(extra)
                segments.append(
                    {"start": cursor, "step": step, "count": count,
                     "value": union, "sources": sorted(active)}
                )
        if delta == 1:
            active.add(index)
        else:
            active.discard(index)
        cursor = position
    return segments


def repeat_known_count(repeats: Sequence[RepeatEvidence]) -> int:
    return sum(segment["count"] for segment in repeat_segments(repeats))


def repeat_sum_bounds(repeats: Sequence[RepeatEvidence]) -> ValueRange:
    segments = repeat_segments(repeats)
    if not segments:
        return ValueRange.exact(0.0)
    return ValueRange(
        sum(s["value"].low * s["count"] for s in segments),
        sum(s["value"].high * s["count"] for s in segments),
    )


def repeat_value_bounds(repeats: Sequence[RepeatEvidence]) -> Optional[ValueRange]:
    segments = repeat_segments(repeats)
    if not segments:
        return None
    union = segments[0]["value"]
    for segment in segments[1:]:
        union = union.union(segment["value"])
    return union


# ---------------------------------------------------------------------------
# Round-robin aliasing
# ---------------------------------------------------------------------------


def residues_in_range(low: int, high: int, period: int) -> List[Tuple[int, int]]:
    """Residue classes modulo ``period`` touched by ``[low, high]``."""
    if low > high or period <= 0:
        return []
    start = low % period
    span = high - low + 1
    if span >= period:
        return [(0, period - 1)]
    end = start + span - 1
    if end < period:
        return [(start, end)]
    return [(start, period - 1), (0, end - period)]


def _first_interval_with_residue(
    low: int, high: int, period: int, residue: int
) -> Optional[int]:
    start = low + ((residue - low) % period)
    return start if start <= high else None


def slot_collisions(
    archive: ArchiveSpec, windows: Sequence[Tuple[int, int]], base: int = 0
) -> List[dict]:
    """Physical slots shared by two different windows.

    Two intervals collide exactly when they agree modulo the archive
    period.  A collision means a later write overwrote an earlier point, so
    only the stored timestamp can say which window a slot belongs to.
    """
    period = archive.period
    collisions: List[dict] = []
    residues = [(i, residues_in_range(low, high, period))
                for i, (low, high) in enumerate(windows)]
    for left_index in range(len(windows)):
        for right_index in range(left_index + 1, len(windows)):
            for left_low, left_high in residues[left_index][1]:
                for right_low, right_high in residues[right_index][1]:
                    overlap_low = max(left_low, right_low)
                    overlap_high = min(left_high, right_high)
                    if overlap_low > overlap_high:
                        continue
                    slot = ((overlap_low - base) // archive.step) % archive.points
                    collisions.append(
                        {
                            "slot": slot,
                            "slots": (overlap_high - overlap_low + 1) // archive.step,
                            "residue_low": overlap_low,
                            "residue_high": overlap_high,
                            "windows": [left_index, right_index],
                            "example_intervals": [
                                _first_interval_with_residue(
                                    windows[left_index][0],
                                    windows[left_index][1],
                                    period, overlap_low,
                                ),
                                _first_interval_with_residue(
                                    windows[right_index][0],
                                    windows[right_index][1],
                                    period, overlap_low,
                                ),
                            ],
                        }
                    )
    return collisions


# ---------------------------------------------------------------------------
# Propagation gate
# ---------------------------------------------------------------------------


def bucket_fine_intervals(
    fine: ArchiveSpec, coarse: ArchiveSpec, coarse_interval: int
) -> List[int]:
    if coarse.step % fine.step:
        raise ValueError("fine step does not divide coarse step")
    return [coarse_interval + i * fine.step
            for i in range(coarse.step // fine.step)]


def propagation_gate(
    series: SeriesSpec,
    aggregation: str,
    x_files_factor: float,
    coarse_index: int,
    coarse_interval: int,
    fine_values: Dict[int, ValueRange],
    recorded_known: Optional[int] = None,
) -> dict:
    """Evaluate whether a propagation could have produced this bucket.

    ``recorded_known`` is the historical valid count from the ticket.  If it
    is below the threshold the gate is *contradicted*: no propagation can be
    claimed, regardless of what the surviving bytes look like.
    """
    fine = series.archive(coarse_index - 1)
    coarse = series.archive(coarse_index)
    total_slots = coarse.step // fine.step
    required = minimum_known_for_xff(x_files_factor, total_slots)
    intervals = bucket_fine_intervals(fine, coarse, coarse_interval)
    known_values: List[ValueRange] = []
    known_intervals: List[int] = []
    for interval in intervals:
        if interval in fine_values:
            known_values.append(fine_values[interval])
            known_intervals.append(interval)
    visible_known = len(known_values)
    if recorded_known is not None and recorded_known > visible_known:
        # The ticket may record known points that no preserved fine snapshot
        # exposes; the count still gates the claim.
        effective_known = recorded_known
    else:
        effective_known = visible_known
    return {
        "coarse_index": coarse_index,
        "coarse_interval": coarse_interval,
        "total_slots": total_slots,
        "required_known": required,
        "visible_known": visible_known,
        "effective_known": effective_known,
        "visible_percent": visible_known / float(total_slots),
        "passes": effective_known >= required,
        "known_intervals": known_intervals,
        "recorded_known": recorded_known,
        "contradiction": (
            recorded_known is not None and recorded_known < required
        ),
        "predicted_range": (
            aggregate_bounds(aggregation, known_values, total_slots)
            if known_values else None
        ),
    }


# ---------------------------------------------------------------------------
# Point classification
# ---------------------------------------------------------------------------


KIND_EMPTY = "empty"
KIND_DIRECT = "direct_raw"
KIND_PROPAGATED = "propagated_aggregate"
KIND_RAW_SAMPLE = "raw_sample_present"
KIND_STALE = "stale_preserved"
KIND_UNEXPLAINED = "unexplained"


@dataclass
class Explanation:
    kind: str
    archive_index: int
    interval: int
    value_range: Optional[ValueRange]
    detail: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "archive_index": self.archive_index,
            "interval": self.interval,
            "value_range": (
                self.value_range.as_list() if self.value_range is not None else None
            ),
            "detail": self.detail,
        }


def receipt_value(delivered: dict) -> ValueRange:
    if "value_range" in delivered:
        low, high = delivered["value_range"]
        return ValueRange(float(low), float(high))
    return ValueRange.exact(float(delivered["value"]))


def receipt_now_range(receipt: dict) -> Tuple[int, int]:
    if "now_range" in receipt:
        low, high = receipt["now_range"]
        return int(low), int(high)
    now = int(receipt["now"])
    return now, now


def classify_point(
    series: SeriesSpec,
    series_index: int,
    interval: int,
    value: float,
    aggregation: str,
    x_files_factor: float,
    receipts: Sequence[dict],
    fine_values: Dict[int, ValueRange],
    confirmed_raw: Sequence[SampleEvidence],
    recorded_known: Optional[int] = None,
    prior_value: Optional[ValueRange] = None,
) -> List[Explanation]:
    """Every source type that can account for one stored slot."""
    archive = series.archive(series_index)
    observed = ValueRange.exact(value)
    explanations: List[Explanation] = []
    if interval == 0 and value == 0.0:
        return [Explanation(KIND_EMPTY, series_index, 0, observed)]

    # 1. Direct raw write: a receipt delivered this interval with a legal now
    #    that routes it to this archive.
    for receipt in receipts:
        for delivered in receipt.get("points", []):
            timestamp = int(delivered["timestamp"])
            if canonical_interval(archive, timestamp) != interval:
                continue
            delivered_range = receipt_value(delivered)
            if not delivered_range.contains(value):
                continue
            options = routing_options(series, timestamp, *receipt_now_range(receipt))
            if any(o.archive_index == series_index for o in options):
                explanations.append(
                    Explanation(
                        KIND_DIRECT, series_index, interval, delivered_range,
                        {
                            "receipt": receipt.get("id"),
                            "timestamp": timestamp,
                            "now_options": [
                                [o.now_low, o.now_high] for o in options
                                if o.archive_index == series_index
                            ],
                        },
                    )
                )
                break

    # 2. Confirmed raw samples: the original sample is known to exist.  This
    #    proves the sample, not the write path, so it is kept distinct from a
    #    direct write.
    for sample in confirmed_raw:
        if canonical_interval(archive, sample.timestamp) == interval \
                and sample.value.contains(value):
            explanations.append(
                Explanation(KIND_RAW_SAMPLE, series_index, interval, sample.value,
                            {"confirmed": sample.source})
            )

    # 3. Propagation from the finer archive, gated by xFilesFactor.
    if series_index > 0:
        gate = propagation_gate(
            series, aggregation, x_files_factor, series_index, interval,
            fine_values, recorded_known=recorded_known,
        )
        if gate["contradiction"]:
            explanations.append(
                Explanation(
                    KIND_UNEXPLAINED, series_index, interval, observed,
                    {
                        "rejected": "propagated_aggregate",
                        "reason": "recorded valid count %d is below the "
                                  "required %d" % (
                                      gate["recorded_known"],
                                      gate["required_known"]),
                        "known_count": gate["recorded_known"],
                        "required_known": gate["required_known"],
                    },
                )
            )
        elif gate["passes"] and gate["predicted_range"] is not None \
                and gate["predicted_range"].contains_range(observed):
            explanations.append(
                Explanation(
                    KIND_PROPAGATED, series_index, interval,
                    gate["predicted_range"],
                    {
                        "known_count": gate["effective_known"],
                        "total_slots": gate["total_slots"],
                        "required_known": gate["required_known"],
                        "supporting_intervals": gate["known_intervals"][:8],
                        "predicted_range": gate["predicted_range"].as_list(),
                        "recorded_known": gate["recorded_known"],
                    },
                )
            )

    if not explanations:
        if prior_value is not None and prior_value.contains_range(observed):
            explanations.append(
                Explanation(
                    KIND_STALE, series_index, interval, prior_value,
                    {"note": "value was already present in an earlier snapshot",
                     "prior_range": prior_value.as_list()},
                )
            )
        else:
            explanations.append(
                Explanation(KIND_STALE, series_index, interval, observed,
                            {"note": "no receipt or gate explains a rewrite"})
            )
    return explanations


# ---------------------------------------------------------------------------
# Replay through the original Whisper implementation
# ---------------------------------------------------------------------------


@dataclass
class ReplayStep:
    now: int
    operations: List[dict]


def _apply(handle, operation: dict) -> None:
    op = operation.get("op", "update")
    now = operation.get("now")
    if op == "update":
        whisper.file_update(handle, float(operation["value"]),
                            int(operation["timestamp"]), now=now)
        return
    if op == "update_many":
        points = [(int(p["timestamp"]), float(p["value"]))
                  for p in operation["points"]]
        whisper.file_update_many(handle, points, now=now)
        return
    raise ValueError("unknown replay operation %r" % (op,))


def replay(
    series: SeriesSpec,
    steps: Sequence[ReplayStep],
    workdir: Optional[str] = None,
    capture_stages: Optional[Iterable[int]] = None,
) -> Tuple[ArchiveFile, Dict[int, ArchiveFile]]:
    """Build a scratch archive by replaying steps through whisper.

    When ``capture_stages`` is given, the archive is copied after each of
    those stages (0 means the freshly created file), so a snapshot taken
    between two receipts is checked against the state that existed then.
    The file is opened unbuffered so the captures see every write.
    """
    directory = workdir or tempfile.mkdtemp(prefix="whisper-forensics-")
    identifier = _next_replay_id()
    path = os.path.join(directory, "replay-%d.wsp" % identifier)
    if os.path.exists(path):
        os.unlink(path)
    whisper.create(path, series.to_create_list(),
                   xFilesFactor=series.x_files_factor,
                   aggregationMethod=series.aggregation)
    wanted = set(capture_stages or [])
    captured: Dict[int, ArchiveFile] = {}
    if 0 in wanted:
        captured[0] = ArchiveFile.read(path)
    with open(path, "r+b", buffering=0) as handle:
        for position, step in enumerate(steps):
            for operation in step.operations:
                operation = dict(operation)
                if operation.get("now") is None:
                    operation["now"] = step.now
                _apply(handle, operation)
            stage = position + 1
            if stage in wanted:
                captured[stage] = ArchiveFile.read(path)
    final = ArchiveFile.read(path)
    return final, captured


def stage_writes(
    series: SeriesSpec,
    steps: Sequence[ReplayStep],
    captured: Dict[int, ArchiveFile],
) -> List[dict]:
    """Slots whose timestamp or value changed in each replay stage.

    This is the literal "written cells" record: a slot is reported only when
    the bytes that describe it changed between consecutive stage copies.
    """
    writes: List[dict] = []
    for stage in sorted(captured):
        if stage == 0:
            continue
        before = captured.get(stage - 1, captured[min(captured)])
        after = captured[stage]
        operations = steps[stage - 1].operations
        receipts = sorted({op.get("receipt") for op in operations
                           if op.get("receipt")})
        for archive in series.archives:
            for slot in range(archive.points):
                left = before.slot_point(before.archive_by_step(archive.step).index, slot)
                right = after.slot_point(after.archive_by_step(archive.step).index, slot)
                left_key = (0, 0.0) if left is None else (left.timestamp, left.value)
                right_key = (0, 0.0) if right is None else (right.timestamp, right.value)
                if left_key == right_key:
                    continue
                writes.append(
                    {
                        "stage": stage,
                        "receipts": receipts,
                        "archive_index": archive.index,
                        "step": archive.step,
                        "slot": slot,
                        "before": {
                            "timestamp": left_key[0], "value": left_key[1],
                        },
                        "after": {
                            "timestamp": right_key[0], "value": right_key[1],
                        },
                    }
                )
    return writes


_REPLAY_COUNTER = [0]


def _next_replay_id() -> int:
    _REPLAY_COUNTER[0] += 1
    return _REPLAY_COUNTER[0]


def route_cells(series: SeriesSpec, steps: Sequence[ReplayStep]) -> List[dict]:
    """Cells a replay writes, derived without touching disk.

    Each delivery is recorded at the archive its legal ``now`` selects and at
    every coarser archive it can propagate into; the ``kind`` says whether
    the value entered as a raw sample or as an aggregate.
    """
    cells: List[dict] = []
    for step in steps:
        for operation in step.operations:
            now = operation.get("now")
            if now is None:
                now = step.now
            deliveries = (
                [(operation["timestamp"], operation.get("value"))]
                if operation.get("op", "update") == "update"
                else [(p["timestamp"], p["value"])
                      for p in operation["points"]]
            )
            for timestamp, value in deliveries:
                archive_index = routing_for_now(series, int(timestamp), now)
                if archive_index is None:
                    continue
                for target in series.archives[archive_index:]:
                    cells.append(
                        {
                            "receipt": operation.get("receipt"),
                            "archive_index": target.index,
                            "step": target.step,
                            "interval": canonical_interval(target, int(timestamp)),
                            "value": value,
                            "now": now,
                            "kind": (
                                KIND_DIRECT if target.index == archive_index
                                else KIND_PROPAGATED
                            ),
                        }
                    )
    return cells


def compare_value(
    predicted: ArchiveFile,
    observed: ArchiveFile,
    step: int,
    interval: int,
    compare_timestamp: bool = False,
) -> Optional[dict]:
    """Compare one bucket by archive step, not by file-local index."""
    left = predicted.value_at_step(step, interval)
    right = observed.value_at_step(step, interval)
    left_ts = predicted.timestamp_at_step(step, interval)
    right_ts = observed.timestamp_at_step(step, interval)
    same = True
    if left is None and right is None:
        same = True
    elif left is None or right is None:
        same = False
    elif abs(left - right) > 1e-6:
        same = False
    if compare_timestamp and left_ts != right_ts:
        same = False
    if same:
        return None
    return {
        "step": step,
        "interval": interval,
        "predicted": left,
        "observed": right,
        "predicted_timestamp": left_ts,
        "observed_timestamp": right_ts,
    }


# ---------------------------------------------------------------------------
# Histories
# ---------------------------------------------------------------------------


def receipt_routings(series: SeriesSpec, receipts: Sequence[dict]) -> List[dict]:
    """Per-receipt legal (archive, now) options, no per-second enumeration."""
    table: List[dict] = []
    for receipt in receipts:
        entries = []
        for delivered in receipt.get("points", []):
            timestamp = int(delivered["timestamp"])
            options = routing_options(
                series, timestamp, *receipt_now_range(receipt)
            )
            replay_value = delivered.get("replay_value")
            if replay_value is None:
                replay_value = receipt_value(delivered).low
            entries.append(
                {
                    "timestamp": timestamp,
                    "value": receipt_value(delivered),
                    "replay_value": float(replay_value),
                    "options": options,
                }
            )
        table.append({"receipt_id": receipt.get("id"),
                      "stage": receipt.get("stage", 0), "entries": entries})
    return table


def history_variants(
    series: SeriesSpec, receipts: Sequence[dict]
) -> List[List[dict]]:
    """Enumerate one routing choice per delivered point.

    Each option is represented by its lower ``now`` endpoint, a legal
    representative of the whole sub-range, so a wide range costs no more
    than a narrow one.
    """
    groups: List[List[dict]] = []
    for routing in receipt_routings(series, receipts):
        for entry in routing["entries"]:
            groups.append(
                [
                    {
                        "receipt_id": routing["receipt_id"],
                        "stage": routing["stage"],
                        "timestamp": entry["timestamp"],
                        "value": entry["value"],
                        "replay_value": entry["replay_value"],
                        "archive_index": option.archive_index,
                        "now": option.now_low,
                        "now_low": option.now_low,
                        "now_high": option.now_high,
                    }
                    for option in entry["options"]
                ]
            )
    if any(not group for group in groups):
        return []
    variants: List[List[dict]] = [[]]
    for group in groups:
        variants = [prefix + [choice] for prefix in variants for choice in group]
    return variants


def variant_steps(variant: Sequence[dict]) -> List[ReplayStep]:
    by_stage: Dict[int, List[dict]] = {}
    for choice in variant:
        by_stage.setdefault(choice["stage"], []).append(choice)
    steps: List[ReplayStep] = []
    for stage in sorted(by_stage):
        operations = [
            {
                "op": "update",
                "receipt": choice["receipt_id"],
                "timestamp": choice["timestamp"],
                "value": choice["replay_value"],
                "now": choice["now"],
            }
            for choice in by_stage[stage]
        ]
        steps.append(ReplayStep(now=by_stage[stage][0]["now"],
                                operations=operations))
    return steps


def check_variant(
    series: SeriesSpec,
    variant: Sequence[dict],
    snapshots: Sequence[dict],
    checks: Sequence[dict],
    recorded_valid_counts: Dict[Tuple[int, int], int],
    workdir: Optional[str] = None,
) -> dict:
    """Replay one variant and test it against snapshots and recorded counts."""
    steps = variant_steps(variant)
    stages = sorted({int(snapshot["stage"]) for snapshot in snapshots
                     if snapshot.get("stage") is not None})
    try:
        predicted, captured = replay(
            series, steps, workdir=workdir, capture_stages=stages
        )
    except (whisper.WhisperException, ValueError, struct.error) as exc:
        return {"consistent": False, "reason": "replay failed: %s" % exc,
                "differences": [], "contradictions": [], "steps": steps,
                "predicted": None}

    differences: List[dict] = []
    for check in checks:
        if check.get("records_only"):
            # A coarse snapshot is evidence of what was stored, not a proof
            # that a replay wrote it: the same coarse bytes can come from a
            # direct write or from a propagation.  Only fine-layer snapshots
            # are used as consistency checkpoints.
            continue
        snapshot = next((s for s in snapshots if s["id"] == check["snapshot"]), None)
        if snapshot is None:
            differences.append({"missing_snapshot": check["snapshot"]})
            continue
        stage = snapshot.get("stage")
        if stage is not None and int(stage) not in captured:
            differences.append(
                {"missing_stage": int(stage), "snapshot": check["snapshot"]}
            )
            continue
        state = captured[int(stage)] if stage is not None else predicted
        found = compare_value(
            state, snapshot["file"], int(check["step"]),
            int(check["interval"]),
            compare_timestamp=check.get("compare_timestamp", False),
        )
        if found is not None:
            found["history_stage"] = stage
            differences.append(found)

    contradictions: List[dict] = []
    for (archive_index, interval), recorded in recorded_valid_counts.items():
        fine_values: Dict[int, ValueRange] = {}
        for sub in bucket_fine_intervals(
            series.archive(archive_index - 1),
            series.archive(archive_index),
            interval,
        ):
            value = predicted.value_at(archive_index - 1, sub)
            if value is not None:
                fine_values[sub] = ValueRange.exact(value)
        gate = propagation_gate(
            series, predicted.aggregation, predicted.x_files_factor,
            archive_index, interval, fine_values, recorded_known=recorded,
        )
        if gate["contradiction"]:
            contradictions.append(
                {
                    "archive_index": archive_index,
                    "interval": interval,
                    "recorded_known": recorded,
                    "required_known": gate["required_known"],
                }
            )

    return {
        "consistent": not differences and not contradictions,
        "differences": differences,
        "contradictions": contradictions,
        "steps": steps,
        "predicted": predicted,
        "captured": captured,
    }


# ---------------------------------------------------------------------------
# Case analysis
# ---------------------------------------------------------------------------


def load_case(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_snapshots(case: dict) -> List[dict]:
    loaded: List[dict] = []
    for entry in case["snapshots"]:
        loaded.append(
            {
                "id": entry["id"],
                "layer": entry.get("layer", "full"),
                "stage": entry.get("stage"),
                "now": int(entry["now"]) if entry.get("now") is not None else None,
                "role": entry.get("role", ""),
                "path": entry["path"],
                "file": ArchiveFile.read(entry["path"]),
            }
        )
    return loaded


def confirmed_evidence(case: dict) -> List[SampleEvidence]:
    evidence: List[SampleEvidence] = []
    for entry in case.get("confirmed_raw", []):
        evidence.append(
            SampleEvidence(
                timestamp=int(entry["timestamp"]),
                value=receipt_value(entry),
                source=entry.get("source", "confirmed"),
            )
        )
    return evidence


def sealed_evidence(case: dict) -> List[RepeatEvidence]:
    repeats: List[RepeatEvidence] = []
    for entry in case.get("sealed_repeats", []):
        repeats.append(
            RepeatEvidence(
                start=int(entry["start"]),
                step=int(entry["step"]),
                count=int(entry["count"]),
                value=receipt_value(entry),
                source=entry.get("source", "sealed"),
            )
        )
    return repeats


def recorded_counts(case: dict) -> Dict[Tuple[int, int], int]:
    return {
        (int(entry["archive_index"]), int(entry["interval"])): int(entry["known"])
        for entry in case.get("recorded_valid_counts", [])
    }


def _fine_value_pool(
    case: dict, series: SeriesSpec, snapshots: Sequence[dict]
) -> Dict[int, ValueRange]:
    """Fine intervals known from preserved fine snapshots or receipts.

    A receipt only contributes when at least one legal ``now`` routes it to
    the fine archive.  Values from duplicate backups collapse to one.
    """
    fine_index = 0
    fine_archive = series.archive(fine_index)
    pool: Dict[int, ValueRange] = {}
    for snapshot in snapshots:
        if snapshot["layer"] != "fine":
            continue
        file = snapshot["file"]
        for point in file.live_points(file.archive_by_step(fine_archive.step).index):
            interval = canonical_interval(fine_archive, point.timestamp)
            value = ValueRange.exact(point.value)
            if interval in pool:
                pool[interval] = pool[interval].union(value)
            else:
                pool[interval] = value
    for receipt in case.get("receipts", []):
        for delivered in receipt.get("points", []):
            timestamp = int(delivered["timestamp"])
            options = routing_options(series, timestamp, *receipt_now_range(receipt))
            if not any(o.archive_index == fine_index for o in options):
                continue
            interval = canonical_interval(fine_archive, timestamp)
            value = receipt_value(delivered)
            if interval in pool:
                pool[interval] = pool[interval].union(value)
            else:
                pool[interval] = value
    return pool


def confirmed_peak(case: dict, series: SeriesSpec) -> Optional[dict]:
    """Largest raw sample that receipts or confirmed evidence actually pin."""
    candidates: List[SampleEvidence] = confirmed_evidence(case)
    for receipt in case.get("receipts", []):
        for delivered in receipt.get("points", []):
            candidates.append(
                SampleEvidence(
                    timestamp=int(delivered["timestamp"]),
                    value=receipt_value(delivered),
                    source=receipt.get("id", "receipt"),
                )
            )
    unique, conflicts = deduplicate_samples(candidates)
    if not unique:
        return None
    peak = max(unique, key=lambda s: s.value.high)
    tied = [s for s in unique if s.value.high == peak.value.high]
    return {
        "timestamp": peak.timestamp,
        "value_range": peak.value.as_list(),
        "exact": peak.value.is_exact and len(tied) == 1,
        "rival_highs": len(tied),
        "source": peak.source,
        "duplicates_collapsed": len(candidates) - len(unique),
        "conflicts": conflicts,
    }


def evaluate_claim(
    claim: dict,
    series: SeriesSpec,
    snapshots: Sequence[dict],
    recorded: Dict[Tuple[int, int], int],
    fine_values: Optional[Dict[int, ValueRange]] = None,
) -> dict:
    """Test a claimed explanation against the archive's own constraints.

    A propagated claim is refuted when the recorded valid count is below the
    archive's threshold, or when the earlier snapshot already stores a
    different value in that bucket; a value that moved between snapshots
    cannot be credited to a propagation that the count forbids.
    """
    archive_index = int(claim["archive_index"])
    interval = int(claim["interval"])
    kind = claim.get("explanation", KIND_PROPAGATED)
    recorded_known = claim.get("recorded_known")
    if recorded_known is None:
        recorded_known = recorded.get((archive_index, interval))
    gate = None
    before = None
    if archive_index > 0:
        if fine_values is None:
            fine_values = {}
            for snapshot in snapshots:
                file = snapshot["file"]
                fine_step = series.archive(archive_index - 1).step
                for sub in bucket_fine_intervals(
                    series.archive(archive_index - 1),
                    series.archive(archive_index),
                    interval,
                ):
                    value = file.value_at_step(fine_step, sub)
                    if value is not None:
                        fine_values[sub] = ValueRange.exact(value)
        gate = propagation_gate(
            series, series.aggregation, series.x_files_factor,
            archive_index, interval, fine_values,
            recorded_known=recorded_known,
        )
        for snapshot in snapshots:
            if snapshot.get("role", "").startswith("coarse") \
                    and "before" in snapshot.get("role", ""):
                before = snapshot["file"].value_at_step(
                    series.archive(archive_index).step, interval
                )
                break

    reasons: List[str] = []
    if gate is not None and gate["contradiction"]:
        reasons.append(
            "recorded valid count %d is below the required %d"
            % (gate["recorded_known"], gate["required_known"])
        )
    elif gate is not None and not gate["passes"]:
        reasons.append(
            "known count %d is below the required %d"
            % (gate["effective_known"], gate["required_known"])
        )
    if kind == KIND_PROPAGATED and before is not None \
            and claim.get("observed") is not None \
            and abs(float(claim["observed"]) - float(before)) > 1e-6:
        reasons.append(
            "the earlier snapshot already stored %.6g in this bucket"
            % float(before)
        )
    if kind == "final_value_confirms_raw":
        matches = 0
        for snapshot in snapshots:
            if snapshot.get("role", "").startswith("coarse") \
                    and "after" in snapshot.get("role", ""):
                matches += 1 if snapshot["file"].value_at_step(
                    series.archive(archive_index).step, interval
                ) == claim.get("observed") else 0
        if matches:
            reasons.append(
                "the final coarse value is identical under a direct write "
                "and a propagation, so the value alone does not confirm a "
                "raw capture"
            )

    gate_summary = None
    if gate is not None:
        gate_summary = {
            "required_known": gate["required_known"],
            "visible_known": gate["visible_known"],
            "effective_known": gate["effective_known"],
            "recorded_known": gate["recorded_known"],
            "passes": gate["passes"],
            "contradiction": gate["contradiction"],
            "predicted_range": (
                gate["predicted_range"].as_list()
                if gate["predicted_range"] is not None else None
            ),
        }
    if reasons:
        return {"claim": claim, "status": "refuted", "reason": "; ".join(reasons),
                "gate": gate_summary, "before": before}
    return {"claim": claim, "status": "not_refuted", "gate": gate_summary,
            "before": before}


def _provenance_rows(
    case: dict, series: SeriesSpec, snapshots: Sequence[dict]
) -> List[dict]:
    fine_pool = _fine_value_pool(case, series, snapshots)
    confirmed, _ = deduplicate_samples(confirmed_evidence(case))
    counts = recorded_counts(case)
    rows: List[dict] = []
    for snapshot in snapshots:
        file = snapshot["file"]
        layer = snapshot["layer"]
        for archive in file.archives:
            if layer == "fine" and archive.step != series.archive(0).step:
                continue
            if layer == "coarse" and archive.step != series.archive(1).step:
                continue
            series_index = series.index_by_step(archive.step)
            for point in file.live_points(archive.index):
                interval = canonical_interval(series.archive(series_index),
                                              point.timestamp)
                recorded = counts.get((series_index, interval))
                explanations = classify_point(
                    series, series_index, interval, point.value,
                    file.aggregation, file.x_files_factor,
                    case.get("receipts", []), fine_pool, confirmed,
                    recorded_known=recorded,
                )
                rows.append(
                    {
                        "snapshot": snapshot["id"],
                        "layer": layer,
                        "series_index": series_index,
                        "step": series.archive(series_index).step,
                        "slot": point.slot,
                        "timestamp": point.timestamp,
                        "value": point.value,
                        "explanations": [e.as_dict() for e in explanations],
                        "small_range": _small_range_note(
                            point.timestamp, point.value,
                            case.get("receipts", []), confirmed
                        ),
                    }
                )
    return rows


def _small_range_note(
    interval: int,
    value: float,
    receipts: Sequence[dict],
    confirmed: Sequence[SampleEvidence],
) -> Optional[dict]:
    """Narrow a recorded integer range using the observed stored value.

    The verdict is explicit so a reader can tell a narrowed exact value from
    a value that still only supports a range.
    """
    candidates = list(confirmed)
    for receipt in receipts:
        for delivered in receipt.get("points", []):
            if "value_range" in delivered:
                candidates.append(
                    SampleEvidence(
                        timestamp=int(delivered["timestamp"]),
                        value=receipt_value(delivered),
                        source=receipt.get("id", "receipt"),
                    )
                )
    for sample in candidates:
        if sample.timestamp != interval or sample.value.is_exact:
            continue
        if not sample.value.contains(value):
            return {
                "recorded_range": sample.value.as_list(),
                "observed": value,
                "verdict": "outside_recorded_range",
                "source": sample.source,
            }
        narrowed = ValueRange(max(sample.value.low, value),
                              min(sample.value.high, value))
        return {
            "recorded_range": sample.value.as_list(),
            "observed": value,
            "verdict": "inside_recorded_range",
            "narrows_to": narrowed.as_list(),
            "still_a_range": not narrowed.is_exact,
            "source": sample.source,
        }
    return None


def _distinguishing_query(
    series: SeriesSpec,
    consistent: Sequence[dict],
    checks: Sequence[dict],
) -> Optional[dict]:
    if len(consistent) < 2:
        return None
    first, second = consistent[0], consistent[1]
    probes: List[Tuple[int, int, int]] = []
    for index, history in enumerate((first, second)):
        for cell in history["cells"]:
            probes.append((cell["step"], cell["interval"], index))
    for check in checks:
        probes.append((int(check["step"]), int(check["interval"]), 0))
        probes.append((int(check["step"]), int(check["interval"]), 1))
    for step, interval, _ in sorted(probes):
        left = compare_value(first["predicted"], second["predicted"], step,
                             interval, compare_timestamp=True)
        if left is None:
            continue
        return {
            "kind": "fetch_one_bucket",
            "step": step,
            "interval": interval,
            "history_predictions": [
                {
                    "history": index,
                    "value": history["predicted"].value_at_step(step, interval),
                    "timestamp": history["predicted"].timestamp_at_step(step, interval),
                }
                for index, history in enumerate((first, second))
            ],
            "discriminator": (
                "stored timestamp" if left["predicted"] == left["observed"]
                else "stored value"
            ),
            "reason": (
                "the surviving histories route the same receipt to different "
                "archives, so this one bucket differs even though the final "
                "coarse value is identical"
            ),
        }
    return None


def _written_cells(
    series: SeriesSpec, consistent: Sequence[dict]
) -> List[dict]:
    """Cells each surviving history actually wrote, merged across histories.

    The per-history entries come from :func:`stage_writes`, so a cell is
    reported only when its timestamp or value changed between stages.
    """
    grouped: Dict[Tuple[int, int], List[dict]] = {}
    for history in consistent:
        variant = history["variant"]
        writes = stage_writes(series, history["steps"], history["captured"])
        for write in writes:
            key = (write["step"], write["slot"])
            entry = dict(write)
            entry["history"] = variant
            grouped.setdefault(key, []).append(entry)
    cells: List[dict] = []
    for key, entries in sorted(grouped.items()):
        step, slot = key
        cells.append(
            {
                "step": step,
                "slot": slot,
                "written_by_histories": sorted({e["history"] for e in entries}),
                "entries": [
                    {
                        "history": e["history"],
                        "stage": e["stage"],
                        "receipts": e["receipts"],
                        "before": e["before"],
                        "after": e["after"],
                    }
                    for e in sorted(entries, key=lambda item: item["history"])
                ],
            }
        )
    return cells


def _wrap_alias(case: dict, series: SeriesSpec, snapshots: Sequence[dict]) -> List[dict]:
    reports: List[dict] = []
    for entry in case.get("observation_windows", []):
        archive_index = int(entry["archive_index"])
        archive = series.archive(archive_index)
        windows = [(int(w["from"]), int(w["until"])) for w in entry["windows"]]
        base = snapshots[0]["file"].base(
            snapshots[0]["file"].archive_by_step(archive.step).index
        ) if snapshots else 0
        reports.append(
            {
                "archive_index": archive_index,
                "step": archive.step,
                "points": archive.points,
                "retention": archive.retention,
                "windows": windows,
                "collisions": slot_collisions(archive, windows, base=base),
            }
        )
    return reports


def _gate_table(
    case: dict, series: SeriesSpec, snapshots: Sequence[dict]
) -> List[dict]:
    """Valid counts per coarse bucket at the first look and after the backfill."""
    pool = _fine_value_pool(case, series, snapshots)
    counts = recorded_counts(case)
    table: List[dict] = []
    for archive_index, interval in sorted(counts):
        coarse = series.archive(archive_index)
        fine = series.archive(archive_index - 1)
        total = coarse.step // fine.step
        required = minimum_known_for_xff(
            snapshots[0]["file"].x_files_factor, total
        )
        first_look = 0
        for snapshot in snapshots:
            if snapshot["layer"] != "fine":
                continue
            for sub in bucket_fine_intervals(fine, coarse, interval):
                if snapshot["file"].value_at_step(fine.step, sub) is not None:
                    first_look += 1
            break
        after = 0
        for sub in bucket_fine_intervals(fine, coarse, interval):
            if sub in pool:
                after += 1
        table.append(
            {
                "archive_index": archive_index,
                "interval": interval,
                "total_slots": total,
                "required_known": required,
                "first_look_known": first_look,
                "after_known": after,
                "recorded": sorted(
                    entry["known"] for entry in case.get("recorded_valid_counts", [])
                    if int(entry["archive_index"]) == archive_index and
                    int(entry["interval"]) == interval
                ),
            }
        )
    return table


def _small_ranges(case: dict, series: SeriesSpec) -> List[dict]:
    """Every stored point whose recording is only an integer range."""
    confirmed = confirmed_evidence(case)
    rows: List[dict] = []
    for snapshot in load_snapshots(case):
        file = snapshot["file"]
        for archive in file.archives:
            for point in file.live_points(archive.index):
                note = _small_range_note(
                    canonical_interval(series.archive(archive.index),
                                       point.timestamp),
                    point.value, case.get("receipts", []), confirmed,
                )
                if note is not None:
                    note["interval"] = point.timestamp
                    note["snapshot"] = snapshot["id"]
                    rows.append(note)
    unique = []
    seen = set()
    for row in rows:
        key = (row["interval"], row["verdict"], row["observed"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def analyze_case(case: dict, workdir: Optional[str] = None) -> dict:
    series = SeriesSpec.from_dict(case["series"])
    snapshots = load_snapshots(case)
    counts = recorded_counts(case)

    histories: List[dict] = []
    for index, variant in enumerate(history_variants(series, case.get("receipts", []))):
        result = check_variant(series, variant, snapshots,
                               case.get("checks", []), counts, workdir=workdir)
        histories.append(
            {
                "variant": index,
                "consistent": result["consistent"],
                "reason": result.get("reason"),
                "differences": result.get("differences", []),
                "contradictions": result.get("contradictions", []),
                "choices": [
                    {
                        "receipt_id": c["receipt_id"],
                        "timestamp": c["timestamp"],
                        "archive_index": c["archive_index"],
                        "now": c["now"],
                        "now_low": c["now_low"],
                        "now_high": c["now_high"],
                        "value_range": c["value"].as_list(),
                    }
                    for c in variant
                ],
                "cells": route_cells(series, result["steps"]),
                "predicted": result.get("predicted"),
                "captured": result.get("captured", {}),
                "steps": result["steps"],
            }
        )

    consistent = [h for h in histories if h["consistent"]]
    repeats = sealed_evidence(case)
    confirmed, conflicts = deduplicate_samples(confirmed_evidence(case))

    report = {
        "series": {
            "aggregation": series.aggregation,
            "x_files_factor": series.x_files_factor,
            "archives": [
                {"index": a.index, "step": a.step, "points": a.points,
                 "retention": a.retention}
                for a in series.archives
            ],
            "required_known": {
                "coarse_%d" % a.index: minimum_known_for_xff(
                    series.x_files_factor, a.step // series.archive(a.index - 1).step)
                for a in series.archives[1:]
            },
        },
        "snapshots": [
            {
                "id": s["id"], "layer": s["layer"], "stage": s["stage"],
                "now": s["now"], "role": s["role"],
                "archives": [
                    {"step": a.step, "points": a.points,
                     "base": s["file"].base(a.index),
                     "live_points": len(s["file"].live_points(a.index))}
                    for a in s["file"].archives
                ],
            }
            for s in snapshots
        ],
        "point_provenance": _provenance_rows(case, series, snapshots),
        "gate_table": _gate_table(case, series, snapshots),
        "small_ranges": _small_ranges(case, series),
        "source_type_counts": {},
        "histories": [
            {
                "variant": h["variant"], "consistent": h["consistent"],
                "reason": h["reason"], "differences": h["differences"],
                "contradictions": h["contradictions"], "choices": h["choices"],
            }
            for h in histories
        ],
        "consistent_history_count": len(consistent),
        "confirmed_peak": confirmed_peak(case, series),
        "confirmed_conflicts": conflicts,
        "written_cells": _written_cells(series, consistent),
        "claims": [
            evaluate_claim(claim, series, snapshots, counts,
                           fine_values=_fine_value_pool(case, series, snapshots))
            for claim in case.get("claims", [])
        ],
        "wrap_alias": _wrap_alias(case, series, snapshots),
        "sealed_repeats": [
            {
                "source": repeat.source,
                "start": repeat.start,
                "step": repeat.step,
                "count": repeat.count,
                "end": repeat.end,
                "value_range": repeat.value.as_list(),
            }
            for repeat in repeats
        ],
        "sealed_repeat_summary": {
            "distinct_intervals": repeat_known_count(repeats),
            "value_bounds": (
                repeat_value_bounds(repeats).as_list()
                if repeat_value_bounds(repeats) else None
            ),
            "sum_bounds": repeat_sum_bounds(repeats).as_list(),
            "segments": [
                {
                    "start": segment["start"],
                    "step": segment["step"],
                    "count": segment["count"],
                    "value_range": segment["value"].as_list(),
                    "sources": segment["sources"],
                }
                for segment in repeat_segments(repeats)
            ],
        },
        "warnings": [],
    }

    for row in report["point_provenance"]:
        for explanation in row["explanations"]:
            kind = explanation["kind"]
            report["source_type_counts"][kind] = \
                report["source_type_counts"].get(kind, 0) + 1

    report["distinguishing_query"] = _distinguishing_query(
        series, consistent, case.get("checks", [])
    )
    if report["confirmed_peak"] is None:
        report["warnings"].append(
            "no confirmed raw sample is pinned; a spike cannot be asserted")
    if len(consistent) > 1:
        report["warnings"].append(
            "several write histories fit the preserved receipts; the "
            "follow-up query separates them")
    if conflicts:
        report["warnings"].append(
            "duplicate backups disagree on an original sample value")
    return report


def report_json(case: dict, workdir: Optional[str] = None) -> str:
    return json.dumps(analyze_case(case, workdir=workdir), indent=2,
                      sort_keys=True, ensure_ascii=False)
