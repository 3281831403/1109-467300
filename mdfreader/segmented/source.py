"""Source abstractions and the MDF4 adapter for :mod:`mdfreader.segmented`.

A source hands out signed :class:`~mdfreader.segmented.model.SegmentSamples`
versions.  It records every actual sample read, which lets a report prove that
an unaffected segment was served from cache after an amendment.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from .model import SegmentSamples, _as_segment

# Channel names that are commonly used to mark acquisition / device restarts.
_SEGMENT_NAME_CANDIDATES = {
    'segment', 'segments', 'segmentnumber', 'segmentsnumber', 'segmentid',
    'segmentsid', 'devicesegment', 'restartsegment', 'devicerestart',
    'restart', 'acquisitionsegment', 'acqsegment', 'acquisitions',
    'measurementsegment', 'runsegment', 'batchsegment',
}
_SEGMENT_DESCRIPTION_WORDS = ('segment', 'restart', 'device restart',
                              'acquisition block', 'measurement block')
_VALID_NAME_CANDIDATES = {
    'valid', 'isvalid', 'validflag', 'samplevalid', 'signalvalid',
    'invalid', 'isinvalid', 'invalidflag', 'invalidbit',
}


def _normalise_name(name: Any) -> str:
    return ''.join(ch for ch in str(name).casefold() if ch.isalnum())


@dataclass(frozen=True)
class SourceReadRequest:
    """One actual request handed to a source (never a cache hit)."""

    channel: str
    segment: Any
    signature: str
    thread: str
    revision: int = 0
    count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            'channel': self.channel,
            'segment': self.segment,
            'signature': self.signature,
            'thread': self.thread,
            'revision': self.revision,
            'count': self.count,
        }


class SourceReadLog:
    """Thread-safe log of actual source reads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests: list[SourceReadRequest] = []

    def record(self, channel: str, segment: Any, signature: str,
               revision: int = 0, count: int = 0) -> SourceReadRequest:
        request = SourceReadRequest(
            channel=str(channel),
            segment=_as_segment(segment),
            signature=str(signature),
            thread=threading.current_thread().name,
            revision=int(revision),
            count=int(count),
        )
        with self._lock:
            self._requests.append(request)
        return request

    def snapshot(self) -> tuple[SourceReadRequest, ...]:
        with self._lock:
            return tuple(self._requests)

    def clear(self) -> None:
        with self._lock:
            self._requests.clear()

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._requests)

    def as_dicts(self) -> list[dict[str, Any]]:
        return [request.as_dict() for request in self.snapshot()]

    def stats(self, requests: Iterable[SourceReadRequest] | None = None) -> dict[str, Any]:
        values = list(self.snapshot() if requests is None else requests)
        by_channel: dict[str, int] = {}
        by_segment: dict[Any, int] = {}
        by_key: dict[tuple[str, Any], int] = {}
        for request in values:
            by_channel[request.channel] = by_channel.get(request.channel, 0) + 1
            by_segment[request.segment] = by_segment.get(request.segment, 0) + 1
            key = (request.channel, request.segment)
            by_key[key] = by_key.get(key, 0) + 1
        return {
            'total': len(values),
            'by_channel': by_channel,
            'by_segment': by_segment,
            'by_key': by_key,
            'requests': values,
        }


class SegmentSource:
    """Base class / protocol for segmented sample sources.

    Subclasses implement :meth:`read_samples`.  The base class only provides
    the read log; it intentionally has no locking semantics beyond the log so
    derived sources can decide how much of a read is materialised lazily.
    """

    def __init__(self) -> None:
        self.read_log = SourceReadLog()
        self._revision = 0

    @property
    def revision(self) -> int:
        """Monotonic source revision (used only for the read log)."""
        return self._revision

    def bump_revision(self) -> int:
        self._revision += 1
        return self._revision

    def channels(self) -> list[str]:  # pragma: no cover - interface
        raise NotImplementedError

    def segments(self) -> list[Any]:  # pragma: no cover - interface
        raise NotImplementedError

    def segment_span(self, segment: Any) -> tuple[float, float] | None:  # pragma: no cover
        raise NotImplementedError

    def signature(self, channel: str, segment: Any) -> str | None:  # pragma: no cover
        raise NotImplementedError

    def read_samples(self, channel: str, segment: Any) -> SegmentSamples:  # pragma: no cover
        raise NotImplementedError


class InMemorySegmentSource(SegmentSource):
    """A source backed by explicit signed :class:`SegmentSamples` versions.

    Parameters
    ----------
    samples : iterable of SegmentSamples or (channel, segment, SegmentSamples)
        Signed versions.  Values may also be a ``dict`` keyed by
        ``(channel, segment)``.
    """

    def __init__(self, samples: Any = None) -> None:
        super().__init__()
        self._samples: dict[tuple[str, Any], SegmentSamples] = {}
        self._lock = threading.RLock()
        if samples is not None:
            if isinstance(samples, SegmentSamples):
                self.put(samples.channel, samples.segment, samples)
            elif isinstance(samples, Mapping):
                for key, value in samples.items():
                    if isinstance(key, tuple) and len(key) == 2:
                        self.put(key[0], key[1], value)
                    elif isinstance(value, Mapping):
                        # Convenience: {channel: {segment: SegmentSamples}}
                        for segment, segment_samples in value.items():
                            self.put(key, segment, segment_samples)
                    else:
                        raise ValueError(
                            'mapping keys must be (channel, segment) tuples or '
                            'channel names with a segment->samples mapping')
            else:
                for item in samples:
                    if isinstance(item, (tuple, list)) and len(item) == 3:
                        self.put(item[0], item[1], item[2])
                    else:
                        self.put(item.channel, item.segment, item)

    def put(self, channel: str, segment: Any, samples: SegmentSamples) -> None:
        if samples.channel != channel or samples.segment != _as_segment(segment):
            samples = SegmentSamples(
                channel=channel,
                segment=segment,
                times=samples.times,
                values=samples.values,
                valid=samples.valid,
                order=samples.order,
                index=samples.index,
                signature=samples.signature,
                metadata=samples.metadata,
            )
        with self._lock:
            self._samples[(samples.channel, samples.segment)] = samples

    def register(self, samples: SegmentSamples) -> None:
        self.put(samples.channel, samples.segment, samples)

    def keys(self) -> list[tuple[str, Any]]:
        with self._lock:
            return sorted(self._samples, key=lambda item: (str(item[0]), str(item[1])))

    def channels(self) -> list[str]:
        with self._lock:
            return sorted({channel for channel, _ in self._samples})

    def segments(self) -> list[Any]:
        with self._lock:
            values = {segment for _, segment in self._samples}
        try:
            return sorted(values)
        except TypeError:
            return sorted(values, key=str)

    def segment_span(self, segment: Any) -> tuple[float, float] | None:
        segment = _as_segment(segment)
        low = None
        high = None
        with self._lock:
            for (_, key_segment), samples in self._samples.items():
                if key_segment != segment or samples.length == 0:
                    continue
                current_low = float(np.min(samples.times))
                current_high = float(np.max(samples.times))
                low = current_low if low is None else min(low, current_low)
                high = current_high if high is None else max(high, current_high)
        if low is None:
            return None
        return low, high

    def signature(self, channel: str, segment: Any) -> str | None:
        with self._lock:
            samples = self._samples.get((str(channel), _as_segment(segment)))
        return None if samples is None else samples.signature

    def put_version(self, samples: SegmentSamples) -> None:
        """Install a new signed version for one ``(channel, segment)``."""
        with self._lock:
            self._samples[(samples.channel, samples.segment)] = samples

    def get_cached(self, channel: str, segment: Any) -> SegmentSamples | None:
        with self._lock:
            return self._samples.get((str(channel), _as_segment(segment)))

    def read_samples(self, channel: str, segment: Any) -> SegmentSamples:
        key = (str(channel), _as_segment(segment))
        with self._lock:
            samples = self._samples.get(key)
        if samples is None:
            raise KeyError(f'no samples for channel {channel!r} in segment {segment!r}')
        # Read accounting is done once, by the report's SampleStore.
        return SegmentSamples(
            channel=samples.channel,
            segment=samples.segment,
            times=samples.times.copy(),
            values=samples.values.copy(),
            valid=samples.valid.copy(),
            order=samples.order.copy(),
            index=None if samples.index is None else samples.index.copy(),
            signature=samples.signature,
            metadata=samples.metadata,
        )

    def copy(self) -> InMemorySegmentSource:
        result = InMemorySegmentSource()
        with self._lock:
            for key, samples in self._samples.items():
                result.put(samples.channel, samples.segment, samples)
        return result


class MdfSegmentSource(SegmentSource):
    """Read-only adapter over an :class:`mdfreader.Mdf` object.

    Parameters
    ----------
    mdf : Mdf
        Input MDF object.  It is only read, never modified.
    channels : sequence of str, optional
        Report channels.  Defaults to all numeric channels except the master
        and segment channels.
    segment_channel : str, optional
        Channel carrying the device-restart segment number.  By default a
        channel whose name or description marks segments/restarts is auto
        detected; when absent the whole source is one segment labelled ``1``.
    segment_channels : mapping, optional
        Per-channel segment channel overrides.
    validity_channels : mapping, optional
        Per-channel validity channel overrides.  By default MDF invalid bits
        (``numpy.ma.MaskedArray``) are used.  A validity channel may be boolean
        (``True`` = valid) or carry an invalid flag.
    validity_inverted : mapping or bool, optional
        Treat the validity channel as an invalid flag instead of a valid flag.
        A channel whose name contains ``invalid`` is inverted by default.
    segment_labels : array-like or mapping, optional
        Explicit segment labels (one per master sample), or a mapping
        ``channel -> labels``.  These override segment-channel detection.
    """

    def __init__(
        self,
        mdf: Any,
        channels: Sequence[str] | None = None,
        segment_channel: str | None = None,
        segment_channels: Mapping[str, str] | None = None,
        validity_channels: Mapping[str, str] | None = None,
        validity_inverted: Mapping[str, bool] | bool | None = None,
        segment_labels: Any = None,
    ) -> None:
        super().__init__()
        self.mdf = mdf
        self._lock = threading.RLock()
        self._extracted: dict[str, SegmentSamples] = {}
        self._channel_data: dict[str, SegmentSamples] = {}
        self._segment_labels: dict[str, np.ndarray] = {}
        self._auto_segment_channel = self._find_segment_channel(mdf, segment_channel)
        self.segment_channel = segment_channel or self._auto_segment_channel
        self.segment_channels = dict(segment_channels or {})
        self.validity_channels = dict(validity_channels or {})
        if isinstance(validity_inverted, Mapping):
            self.validity_inverted = dict(validity_inverted)
        elif validity_inverted is None:
            self.validity_inverted = {}
        else:
            self.validity_inverted = {
                name: bool(validity_inverted) for name in self.validity_channels
            }
        self._segment_labels_override = segment_labels

        master_channels = set(getattr(mdf, 'masterChannelList', {}) or {})
        if channels is None:
            channels = [
                name for name in mdf
                if name not in master_channels
                and name != self.segment_channel
                and name not in set(self.segment_channels.values())
                and self._is_numeric_channel(mdf, name)
            ]
        self._channels = [str(name) for name in channels]

        if segment_labels is not None and not isinstance(segment_labels, Mapping):
            # Shared explicit labels: apply to every channel.
            labels = np.asarray(segment_labels).reshape(-1)
            for name in self._channels:
                self._segment_labels[name] = labels
        elif isinstance(segment_labels, Mapping):
            for name, labels in segment_labels.items():
                self._segment_labels[str(name)] = np.asarray(labels).reshape(-1)

    # -- discovery ---------------------------------------------------------
    @staticmethod
    def _is_numeric_channel(mdf: Any, name: str) -> bool:
        try:
            data = mdf.get_channel_data(name)
        except Exception:
            return False
        return getattr(data, 'dtype', None) is not None and \
            data.dtype.kind not in {'S', 'U', 'V'} and getattr(data, 'ndim', 0) == 1

    @staticmethod
    def _find_segment_channel(mdf: Any, requested: str | None) -> str | None:
        if requested is not None:
            if requested not in mdf:
                raise KeyError(f'segment channel {requested!r} not found in MDF')
            return requested
        for name in mdf:
            if _normalise_name(name) in _SEGMENT_NAME_CANDIDATES:
                return name
        for name in mdf:
            try:
                description = mdf.get_channel_desc(name)
            except Exception:
                description = ''
            if description and any(word in str(description).casefold()
                                   for word in _SEGMENT_DESCRIPTION_WORDS):
                return name
        return None

    @staticmethod
    def _detect_validity_channel(mdf: Any, channel: str) -> tuple[str | None, bool]:
        master = mdf.get_channel_master(channel)
        for name in mdf:
            if name == channel:
                continue
            try:
                if mdf.get_channel_master(name) != master:
                    continue
            except Exception:
                continue
            folded = _normalise_name(name)
            if folded in _VALID_NAME_CANDIDATES:
                return name, 'invalid' in folded
        return None, False

    # -- source protocol ---------------------------------------------------
    def channels(self) -> list[str]:
        return list(self._channels)

    def _read_labels(self, channel: str) -> np.ndarray | None:
        if channel in self._segment_labels:
            return self._segment_labels[channel]
        if self._segment_labels_override is not None:
            return None  # handled in constructor for shared labels
        segment_channel = self.segment_channels.get(channel, self.segment_channel)
        if segment_channel is None:
            return None
        try:
            labels = np.asarray(self.mdf.get_channel_data(segment_channel)).reshape(-1)
        except Exception:
            labels = None
        if labels is not None and len(labels) == 0:
            return None
        return labels

    def _channel_signature(self, channel: str) -> str:
        # A stable digest of the source arrays for one channel.  This is a
        # signed-version identifier; it does not read data again.
        digest = __import__('hashlib').sha256()
        digest.update(str(channel).encode('utf8'))
        try:
            data = self.mdf.get_channel_data(channel)
        except Exception:
            return ''
        digest.update(np.asarray(data).tobytes())
        master = self.mdf.get_channel_master(channel)
        try:
            times = np.asarray(self.mdf.get_channel_data(master))
            digest.update(times.tobytes())
        except Exception:
            pass
        return digest.hexdigest()

    def _extract_channel(self, channel: str) -> dict[Any, SegmentSamples]:
        with self._lock:
            if channel in self._channel_data:
                return self._channel_data[channel]  # type: ignore[return-value]
            data = self.mdf.get_channel_data(channel)
            master = self.mdf.get_channel_master(channel)
            times = np.asarray(self.mdf.get_channel_data(master), dtype=float).reshape(-1)
            raw = np.asarray(data)
            if raw.shape != times.shape:
                raw = raw.reshape(-1)
                if len(raw) != len(times):
                    raise ValueError(
                        f'{channel}: data length {len(raw)} differs from master '
                        f'length {len(times)}')
            if isinstance(data, np.ma.MaskedArray):
                values = np.asarray(data.data)
                valid = ~np.ma.getmaskarray(data)
            else:
                values = raw
                valid = np.ones(len(times), dtype=bool)

            validity_channel = self.validity_channels.get(channel)
            inverted = self.validity_inverted.get(channel)
            if validity_channel is None and channel not in self.validity_channels:
                validity_channel, detected_inverted = self._detect_validity_channel(
                    self.mdf, channel)
                if inverted is None:
                    inverted = detected_inverted
            if inverted is None:
                # An explicitly named channel called *Invalid* is an invalid
                # flag; everything else is treated as a valid flag.
                inverted = (validity_channel is not None
                            and 'invalid' in _normalise_name(validity_channel))
            if validity_channel is not None:
                flags = np.asarray(self.mdf.get_channel_data(validity_channel)).reshape(-1)
                if len(flags) != len(times):
                    raise ValueError(
                        f'{validity_channel}: validity length {len(flags)} differs '
                        f'from {channel} length {len(times)}')
                flags = flags != 0
                valid = ~flags if inverted else flags

            labels = self._read_labels(channel)
            if labels is None:
                labels = np.ones(len(times), dtype=np.int64)
            if len(labels) != len(times):
                raise ValueError(
                    f'{channel}: segment label length {len(labels)} differs from '
                    f'master length {len(times)}')

            groups: dict[Any, SegmentSamples] = {}
            # Preserve array order inside each segment; that order is the
            # original occurrence order used by amendments.
            for segment in _unique_segments(labels):
                mask = labels == segment
                positions = np.flatnonzero(mask)
                groups[_as_segment(segment)] = SegmentSamples(
                    channel=channel,
                    segment=_as_segment(segment),
                    times=times[positions],
                    values=values[positions],
                    valid=valid[positions],
                    order=np.arange(len(positions), dtype=np.int64),
                    index=positions.astype(np.int64),
                    signature='',
                )
            self._channel_data[channel] = groups  # type: ignore[assignment]
            return groups

    def segments(self) -> list[Any]:
        values = set()
        for channel in self._channels:
            values.update(self._extract_channel(channel))
        try:
            return sorted(values)
        except TypeError:
            return sorted(values, key=str)

    def segment_span(self, segment: Any) -> tuple[float, float] | None:
        segment = _as_segment(segment)
        low = None
        high = None
        for channel in self._channels:
            samples = self._extract_channel(channel).get(segment)
            if samples is None or samples.length == 0:
                continue
            current_low = float(np.min(samples.times))
            current_high = float(np.max(samples.times))
            low = current_low if low is None else min(low, current_low)
            high = current_high if high is None else max(high, current_high)
        return None if low is None else (low, high)

    def signature(self, channel: str, segment: Any) -> str | None:
        samples = self._extract_channel(str(channel)).get(_as_segment(segment))
        return None if samples is None else samples.signature

    def _read_segment_locked(self, channel: str, segment: Any) -> SegmentSamples:
        groups = self._extract_channel(channel)
        segment = _as_segment(segment)
        samples = groups.get(segment)
        if samples is None:
            raise KeyError(
                f'no samples for channel {channel!r} in segment {segment!r}')
        # Read accounting is done once, by the report's SampleStore.
        return SegmentSamples(
            channel=samples.channel,
            segment=samples.segment,
            times=samples.times.copy(),
            values=samples.values.copy(),
            valid=samples.valid.copy(),
            order=samples.order.copy(),
            index=samples.index.copy(),
            signature=samples.signature,
            metadata=samples.metadata,
        )

    def read_samples(self, channel: str, segment: Any) -> SegmentSamples:
        return self._read_segment_locked(str(channel), segment)


def _unique_segments(labels: np.ndarray) -> list[Any]:
    """Return segment identifiers in their first-appearance order."""
    seen: list[Any] = []
    seen_set: set[Any] = set()
    for value in labels:
        value = _as_segment(value)
        try:
            marker = value
            if marker in seen_set:
                continue
            seen_set.add(marker)
            seen.append(value)
        except TypeError:  # unhashable label
            seen.append(value)
    # Keep labels deterministic for numeric segments.
    if seen and all(isinstance(value, (int, float)) for value in seen):
        return sorted(seen)
    return seen


def source_from_samples(samples: Any) -> InMemorySegmentSource:
    """Convenience constructor for :class:`InMemorySegmentSource`."""
    return InMemorySegmentSource(samples)
