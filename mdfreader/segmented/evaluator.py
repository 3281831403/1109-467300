"""Break-preserving evaluation and versioned sample caching.

The evaluator never looks outside the target segment.  Within a segment it
first collapses samples that share one device time to the *last occurrence*
(even when that occurrence is invalid), then applies the linear or hold rule.
"""
from __future__ import annotations

import hashlib
import math
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np

from .model import (
    HOLD,
    LINEAR,
    REASON_BAD_VALUE,
    REASON_INVALID_AT_TARGET,
    REASON_INVALID_NEXT,
    REASON_INVALID_PREVIOUS,
    REASON_NO_NEXT,
    REASON_NO_PREVIOUS,
    REASON_NON_NUMERIC,
    CellResult,
    SampleRef,
    SegmentSamples,
    _as_segment,
)
from .source import SegmentSource, SourceReadLog

_TIME_TOLERANCE = 1e-12


def _close_time(left: float, right: float) -> bool:
    scale = max(1.0, abs(left), abs(right))
    return abs(left - right) <= _TIME_TOLERANCE * scale


def _is_finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


@dataclass
class EffectiveSamples:
    """Samples of one channel/segment after same-time occurrence collapse."""

    channel: str
    segment: Any
    samples: SegmentSamples
    position: np.ndarray
    times: np.ndarray
    values: np.ndarray
    valid: np.ndarray
    refs: tuple[SampleRef, ...]
    signature: str

    def __len__(self) -> int:
        return len(self.times)

    def exact_index(self, time: float) -> int | None:
        if len(self.times) == 0:
            return None
        pos = int(np.searchsorted(self.times, time, side='left'))
        for candidate in (pos, pos - 1):
            if 0 <= candidate < len(self.times) and \
                    _close_time(float(self.times[candidate]), time):
                return candidate
        return None

    def previous_index(self, time: float) -> int | None:
        """Last effective sample with ``sample_time <= time``."""
        pos = int(np.searchsorted(self.times, time, side='right'))
        return None if pos == 0 else pos - 1

    def next_index(self, time: float) -> int | None:
        """First effective sample with ``sample_time >= time``."""
        pos = int(np.searchsorted(self.times, time, side='left'))
        return None if pos >= len(self.times) else pos

    def strict_neighbours(self, time: float) -> tuple[int | None, int | None]:
        """Nearest samples strictly before / after ``time``."""
        before = int(np.searchsorted(self.times, time, side='left')) - 1
        after = int(np.searchsorted(self.times, time, side='right'))
        return (None if before < 0 else before,
                None if after >= len(self.times) else after)


def build_effective(samples: SegmentSamples) -> EffectiveSamples:
    """Collapse same-time samples to their last original occurrence."""
    n = samples.length
    if n == 0:
        return EffectiveSamples(
            channel=samples.channel,
            segment=samples.segment,
            samples=samples,
            position=np.empty(0, dtype=np.int64),
            times=np.empty(0, dtype=float),
            values=np.empty(0, dtype=samples.values.dtype),
            valid=np.empty(0, dtype=bool),
            refs=(),
            signature=samples.signature,
        )
    # Ascending time; within one time, ascending original occurrence order.
    sorted_positions = np.lexsort((samples.order, samples.times))
    reversed_positions = sorted_positions[::-1]
    reversed_times = samples.times[reversed_positions]
    keep = np.empty(len(reversed_times), dtype=bool)
    keep[0] = True
    if len(reversed_times) > 1:
        keep[1:] = reversed_times[1:] != reversed_times[:-1]
    position = reversed_positions[keep][::-1]
    refs = tuple(samples.ref(int(index)) for index in position)
    values = samples.values[position]
    valid = samples.valid[position]
    digest = hashlib.sha256(samples.signature.encode('utf8'))
    digest.update(position.tobytes())
    digest.update(np.asarray(valid).tobytes())
    return EffectiveSamples(
        channel=samples.channel,
        segment=samples.segment,
        samples=samples,
        position=position,
        times=samples.times[position],
        values=values,
        valid=valid,
        refs=refs,
        signature=digest.hexdigest(),
    )


def evaluate_linear(effective: EffectiveSamples, time: float, mode: str = LINEAR) -> CellResult:
    """Evaluate one target with linear interpolation inside a segment."""
    base = CellResult(channel=effective.channel, segment=effective.segment,
                      time=float(time), mode=mode,
                      segment_version=effective.samples.signature)
    if len(effective) == 0:
        base.reason = REASON_NO_PREVIOUS
        return base

    exact = effective.exact_index(time)
    if exact is not None:
        ref = effective.refs[exact]
        base.sources = (ref,)
        if not bool(effective.valid[exact]):
            base.reason = REASON_INVALID_AT_TARGET
            base.blockers = (ref,)
            return base
        value = effective.values[exact]
        if value is None:
            base.reason = REASON_BAD_VALUE
            return base
        base.value = _native_value(value)
        base.available = True
        return base

    previous, following = effective.strict_neighbours(time)
    if previous is None:
        base.reason = REASON_NO_PREVIOUS
        return base
    if following is None:
        base.reason = REASON_NO_NEXT
        return base
    prev_ref = effective.refs[previous]
    next_ref = effective.refs[following]
    if not bool(effective.valid[previous]) and not bool(effective.valid[following]):
        base.reason = REASON_INVALID_PREVIOUS
        base.blockers = (prev_ref, next_ref)
        return base
    if not bool(effective.valid[previous]):
        base.reason = REASON_INVALID_PREVIOUS
        base.blockers = (prev_ref,)
        return base
    if not bool(effective.valid[following]):
        base.reason = REASON_INVALID_NEXT
        base.blockers = (next_ref,)
        return base

    prev_value = effective.values[previous]
    next_value = effective.values[following]
    if not _is_finite_number(prev_value) or not _is_finite_number(next_value):
        # An exact non-numeric value was already handled above; interpolation
        # of strings / booleans is impossible.
        base.reason = REASON_NON_NUMERIC if not (
            _is_finite_number(prev_value) and _is_finite_number(next_value)
        ) else REASON_BAD_VALUE
        base.blockers = (prev_ref, next_ref)
        return base

    prev_time = float(effective.times[previous])
    next_time = float(effective.times[following])
    span = next_time - prev_time
    if span == 0:
        base.reason = REASON_NO_NEXT
        base.blockers = (prev_ref, next_ref)
        return base
    ratio = (float(time) - prev_time) / span
    value = float(prev_value) + ratio * (float(next_value) - float(prev_value))
    base.value = value
    base.available = True
    base.sources = (prev_ref, next_ref)
    return base


def evaluate_hold(effective: EffectiveSamples, time: float, mode: str = HOLD) -> CellResult:
    """Evaluate one target by holding the last valid state of the segment."""
    base = CellResult(channel=effective.channel, segment=effective.segment,
                      time=float(time), mode=mode,
                      segment_version=effective.samples.signature)
    if len(effective) == 0:
        base.reason = REASON_NO_PREVIOUS
        return base

    exact = effective.exact_index(time)
    if exact is not None:
        ref = effective.refs[exact]
        base.sources = (ref,)
        if not bool(effective.valid[exact]):
            # An invalid point at the target ends the carried state; an
            # earlier same-time occurrence must not be resurrected.
            base.reason = REASON_INVALID_AT_TARGET
            base.blockers = (ref,)
            return base
        base.value = _native_value(effective.values[exact])
        base.available = True
        return base

    previous = effective.previous_index(time)
    if previous is None:
        base.reason = REASON_NO_PREVIOUS
        return base
    ref = effective.refs[previous]
    if not bool(effective.valid[previous]):
        base.reason = REASON_INVALID_PREVIOUS
        base.blockers = (ref,)
        return base
    base.value = _native_value(effective.values[previous])
    base.available = True
    base.sources = (ref,)
    return base


def evaluate_effective(effective: EffectiveSamples, time: float,
                       mode: str) -> CellResult:
    if mode == LINEAR:
        return evaluate_linear(effective, time, LINEAR)
    if mode == HOLD:
        return evaluate_hold(effective, time, HOLD)
    raise ValueError(f'unknown evaluation mode {mode!r}')


def _native_value(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    return value


class EvaluationCache:
    """Thread-safe cache of effective samples, keyed by channel and segment."""

    def __init__(self, store: SampleStore) -> None:
        self.store = store
        self._effective: dict[tuple[str, Any], EffectiveSamples] = {}
        self._base_signature: dict[tuple[str, Any], str | None] = {}
        self._lock = threading.RLock()
        self._key_locks: dict[tuple[str, Any], threading.Lock] = {}

    def _key_lock(self, key: tuple[str, Any]) -> threading.Lock:
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def get(self, channel: str, segment: Any) -> EffectiveSamples:
        channel = str(channel)
        segment = _as_segment(segment)
        key = (channel, segment)
        with self._lock:
            cached = self._effective.get(key)
        if cached is not None:
            return cached
        with self._key_lock(key):
            with self._lock:
                cached = self._effective.get(key)
            if cached is not None:
                return cached
            samples = self.store.get(channel, segment)
            effective = build_effective(samples)
            with self._lock:
                self._effective[key] = effective
                self._base_signature[key] = samples.signature
            return effective

    def peek(self, channel: str, segment: Any) -> EffectiveSamples | None:
        """Return cached effective samples without requesting the source."""
        with self._lock:
            return self._effective.get((str(channel), _as_segment(segment)))

    def invalidate(self, channel: str, segment: Any) -> None:
        key = (str(channel), _as_segment(segment))
        with self._lock:
            self._effective.pop(key, None)
            self._base_signature.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._effective.clear()
            self._base_signature.clear()

    def signatures(self) -> dict[tuple[str, Any], str | None]:
        with self._lock:
            return dict(self._base_signature)


class SampleStore:
    """Shared, signed sample cache on top of a source.

    Only actual source reads reach :attr:`read_log`; cache hits are silent.
    Every stored entry is a signed :class:`SegmentSamples` version.
    """

    def __init__(self, source: SegmentSource, read_log: SourceReadLog | None = None) -> None:
        self.base = source
        self.read_log = read_log if read_log is not None else source.read_log
        self._samples: dict[tuple[str, Any], SegmentSamples] = {}
        self._lock = threading.RLock()
        self._key_locks: dict[tuple[str, Any], threading.Lock] = {}
        self._version_counter = 0

    def next_version(self) -> int:
        with self._lock:
            self._version_counter += 1
            return self._version_counter

    @property
    def version_counter(self) -> int:
        with self._lock:
            return self._version_counter

    def _key_lock(self, key: tuple[str, Any]) -> threading.Lock:
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def get(self, channel: str, segment: Any) -> SegmentSamples:
        channel = str(channel)
        segment = _as_segment(segment)
        key = (channel, segment)
        with self._lock:
            cached = self._samples.get(key)
        if cached is not None:
            return cached
        with self._key_lock(key):
            with self._lock:
                cached = self._samples.get(key)
            if cached is not None:
                return cached
            samples = self.base.read_samples(channel, segment)
            if not samples.signature:
                raise ValueError(
                    f'unsigned sample version for {channel!r} segment {segment!r}')
            self.read_log.record(samples.channel, samples.segment,
                                 samples.signature, revision=self._version_counter,
                                 count=samples.length)
            with self._lock:
                self._samples[key] = samples
            return samples

    def keys(self) -> list[tuple[str, Any]]:
        with self._lock:
            return list(self._samples)

    def cached_signature(self, channel: str, segment: Any) -> str | None:
        with self._lock:
            samples = self._samples.get((str(channel), _as_segment(segment)))
        return None if samples is None else samples.signature

    def put_version(self, samples: SegmentSamples) -> None:
        """Install a new signed version for one ``(channel, segment)``.

        This replaces the version in the cache without touching the source.
        """
        if not samples.signature:
            raise ValueError('sample versions must carry a signature')
        with self._lock:
            key = (samples.channel, samples.segment)
            self._samples[key] = samples
            self._version_counter += 1

    def invalidate(self, channel: str, segment: Any) -> None:
        with self._lock:
            self._samples.pop((str(channel), _as_segment(segment)), None)

    def snapshot(self) -> tuple[SegmentSamples, ...]:
        with self._lock:
            return tuple(self._samples.values())

    def stats(self) -> dict[str, Any]:
        return self.read_log.stats()
