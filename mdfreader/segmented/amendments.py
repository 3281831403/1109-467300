"""Amendments (retest orders) applied to signed sample versions."""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass, field
from typing import Any, Mapping

import numpy as np

from .model import SampleRef, SegmentSamples, _as_segment, _values_equal

_TIME_TOLERANCE = 1e-12


class AmendmentError(ValueError):
    """An amendment does not match the signed sample version."""


class UnknownSegmentError(AmendmentError, KeyError):
    """The signed source has no samples for the amendment's segment."""


def _close_time(left: float, right: float) -> bool:
    scale = max(1.0, abs(left), abs(right))
    return abs(left - right) <= _TIME_TOLERANCE * scale


def _parse_valid(value: Any) -> bool | None:
    if value is None or value == '':
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
        return bool(value)
    text = str(value).strip().casefold()
    if text in {'1', 'true', 'valid', 'yes', 'y', 'ok', 'good'}:
        return True
    if text in {'0', 'false', 'invalid', 'no', 'n', 'bad', 'masked'}:
        return False
    raise AmendmentError(f'cannot interpret validity {value!r}')


def _parse_value(value: Any) -> Any:
    if value is None or value == '':
        return None
    if isinstance(value, (int, float, np.number, np.generic)) and \
            not isinstance(value, bool):
        return value
    text = str(value).strip()
    try:
        return float(text) if any(ch in text for ch in '.eE') else int(text)
    except ValueError:
        return value


@dataclass(frozen=True)
class Amendment:
    """One correction from a retest order.

    Parameters
    ----------
    channel : str
        Report channel to amend.
    segment : Any
        Device-restart segment number from the real segment list.
    order : int
        Original occurrence order inside ``(channel, segment)``.  This is the
        identity of the original sample; it is not an index into the filtered
        effective series.
    time : float, optional
        Expected device time.  When supplied it is checked against the signed
        source version so an order from another segment cannot be applied.
    valid : bool, optional
        New per-channel validity flag.  ``None`` leaves it unchanged.
    value : any, optional
        New value.  ``None`` leaves it unchanged.
    note : str, optional
        Free text copied to the report.
    ticket : str, optional
        Retest-order identifier.
    """

    channel: str
    segment: Any
    order: int
    time: float | None = None
    valid: bool | None = None
    value: Any = None
    note: str = ''
    ticket: str = ''

    def __post_init__(self) -> None:
        object.__setattr__(self, 'channel', str(self.channel))
        object.__setattr__(self, 'segment', _as_segment(self.segment))
        object.__setattr__(self, 'order', int(self.order))
        if self.time is not None:
            object.__setattr__(self, 'time', float(self.time))
        if self.valid is not None:
            object.__setattr__(self, 'valid', bool(self.valid))
        if self.valid is None and self.value is None:
            raise AmendmentError(
                f'amendment for {self.channel!r} segment {self.segment!r} '
                f'order {self.order} changes neither validity nor value')

    @property
    def key(self) -> tuple[str, Any, int]:
        return self.channel, self.segment, self.order

    def fingerprint(self) -> str:
        digest = hashlib.sha256()
        for item in (self.channel, repr(self.segment), self.order, self.time,
                     self.valid, repr(self.value), self.note, self.ticket):
            digest.update(repr(item).encode('utf8'))
            digest.update(b'\0')
        return digest.hexdigest()

    def as_dict(self) -> dict[str, Any]:
        return {
            'channel': self.channel,
            'segment': self.segment,
            'order': self.order,
            'time': self.time,
            'valid': self.valid,
            'value': self.value,
            'note': self.note,
            'ticket': self.ticket,
        }

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> Amendment:
        """Build from a CSV row / dict, accepting common column aliases."""
        def get(*names: str) -> Any:
            for name in names:
                if name in mapping:
                    return mapping[name]
                folded = name.casefold()
                for key in mapping:
                    if str(key).casefold() == folded:
                        return mapping[key]
            return None

        channel = get('channel', 'signal', 'name')
        segment = get('segment', 'segment_number', 'segmentno', 'seg')
        order = get('order', 'occurrence', 'sample_order', 'occurrence_order')
        if channel is None or segment is None or order is None:
            raise AmendmentError(
                'amendment needs channel, segment and original occurrence order')
        if isinstance(segment, str):
            text = segment.strip()
            try:
                segment = int(text)
            except ValueError:
                try:
                    segment = float(text)
                except ValueError:
                    pass
        return cls(
            channel=str(channel),
            segment=segment,
            order=int(order),
            time=get('time', 't', 'device_time'),
            valid=_parse_valid(get('valid', 'validity', 'is_valid')),
            value=_parse_value(get('value', 'replacement_value', 'new_value')),
            note=str(get('note', 'comment', 'reason') or ''),
            ticket=str(get('ticket', 'order_id', 'retest_order') or ''),
        )


def amendments_from_csv(source: Any) -> list[Amendment]:
    """Read retest orders from a CSV path, file object or iterable of rows."""
    if isinstance(source, (str, bytes)):
        with open(source, 'rt', encoding='utf8', newline='') as handle:
            return [Amendment.from_mapping(row) for row in csv.DictReader(handle)]
    if hasattr(source, 'read'):
        return [Amendment.from_mapping(row) for row in csv.DictReader(source)]
    return [Amendment.from_mapping(row) if isinstance(row, Mapping) else row
            for row in source]


def coerce_amendment(value: Any) -> Amendment:
    if isinstance(value, Amendment):
        return value
    if isinstance(value, Mapping):
        return Amendment.from_mapping(value)
    if isinstance(value, (tuple, list)):
        # (channel, segment, order, valid, value) or (ref, valid, value)
        if isinstance(value[0], SampleRef):
            ref = value[0]
            valid = value[1] if len(value) > 1 else None
            new_value = value[2] if len(value) > 2 else None
            return Amendment(ref.channel, ref.segment, ref.order, ref.time,
                             valid, new_value)
        if len(value) >= 3:
            return Amendment(
                value[0], value[1], value[2],
                value[3] if len(value) > 3 else None,
                value[4] if len(value) > 4 else None,
                value[5] if len(value) > 5 else None,
            )
    raise AmendmentError(f'cannot interpret amendment {value!r}')


def coerce_amendments(values: Any) -> list[Amendment]:
    if values is None:
        return []
    if isinstance(values, (Amendment, Mapping)):
        return [coerce_amendment(values)]
    try:
        items = list(values)
    except TypeError:
        return [coerce_amendment(values)]
    return [coerce_amendment(item) for item in items]


@dataclass
class AppliedAmendment:
    """Result of applying one amendment to one signed sample version."""

    amendment: Amendment
    old_signature: str
    new_signature: str
    changed: bool
    old_valid: bool | None = None
    new_valid: bool | None = None
    old_value: Any = None
    new_value: Any = None
    sample_index: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            'amendment': self.amendment.as_dict(),
            'old_signature': self.old_signature,
            'new_signature': self.new_signature,
            'changed': self.changed,
            'old_valid': self.old_valid,
            'new_valid': self.new_valid,
            'old_value': self.old_value,
            'new_value': self.new_value,
            'sample_index': self.sample_index,
        }


def apply_amendment(samples: SegmentSamples,
                    amendment: Amendment) -> tuple[SegmentSamples, AppliedAmendment]:
    """Apply an amendment to a signed version, returning a new version.

    The source object and the input :class:`SegmentSamples` are not modified.
    """
    if samples.channel != amendment.channel:
        raise AmendmentError(
            f'amendment channel {amendment.channel!r} does not match signed '
            f'channel {samples.channel!r}')
    if samples.segment != amendment.segment:
        raise AmendmentError(
            f'amendment segment {amendment.segment!r} does not match signed '
            f'sample segment {samples.segment!r}')
    positions = np.flatnonzero(samples.order == amendment.order)
    if len(positions) == 0:
        raise AmendmentError(
            f'no original occurrence order {amendment.order} for '
            f'{amendment.channel!r} in segment {amendment.segment!r}')
    if len(positions) > 1:
        raise AmendmentError(
            f'occurrence order {amendment.order} is not unique for '
            f'{amendment.channel!r} in segment {amendment.segment!r}')
    index = int(positions[0])
    if amendment.time is not None and \
            not _close_time(float(samples.times[index]), amendment.time):
        raise AmendmentError(
            f'occurrence {amendment.order} of {amendment.channel!r} in segment '
            f'{amendment.segment!r} is at t={samples.times[index]:g}, not '
            f't={amendment.time:g}')

    new_valid = bool(samples.valid[index])
    new_value = samples.values[index]
    if amendment.valid is not None:
        new_valid = amendment.valid
    if amendment.value is not None:
        new_value = amendment.value
    changed = bool(samples.valid[index] != new_valid) or \
        not _values_equal(samples.values[index], new_value)

    if not changed:
        result = AppliedAmendment(
            amendment=amendment,
            old_signature=samples.signature,
            new_signature=samples.signature,
            changed=False,
            old_valid=bool(samples.valid[index]),
            new_valid=new_valid,
            old_value=_native(samples.values[index]),
            new_value=_native(new_value),
            sample_index=index,
        )
        return samples, result

    valid = samples.valid.copy()
    values = samples.values.copy()
    valid[index] = new_valid
    values[index] = new_value
    signature = _derive_signature(samples.signature, amendment)
    new_samples = SegmentSamples(
        channel=samples.channel,
        segment=samples.segment,
        times=samples.times,
        values=values,
        valid=valid,
        order=samples.order,
        index=samples.index,
        signature=signature,
        metadata=samples.metadata,
    )
    result = AppliedAmendment(
        amendment=amendment,
        old_signature=samples.signature,
        new_signature=signature,
        changed=True,
        old_valid=bool(samples.valid[index]),
        new_valid=new_valid,
        old_value=_native(samples.values[index]),
        new_value=_native(new_value),
        sample_index=index,
    )
    return new_samples, result


def _native(value: Any) -> Any:
    return value.item() if isinstance(value, np.generic) else value


def _derive_signature(previous: str, amendment: Amendment) -> str:
    digest = hashlib.sha256(previous.encode('utf8'))
    digest.update(amendment.fingerprint().encode('utf8'))
    return digest.hexdigest()


@dataclass
class AmendmentBatch:
    """The amendments of one retest order and their applied results."""

    version: int
    amendments: list[Amendment]
    results: list[AppliedAmendment] = field(default_factory=list)
    note: str = ''
    changed_keys: list[tuple[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            'version': self.version,
            'note': self.note,
            'amendments': [item.as_dict() for item in self.amendments],
            'results': [item.as_dict() for item in self.results],
            'changed_keys': list(self.changed_keys),
        }
