"""Data model for :mod:`mdfreader.segmented`.

The model deliberately keeps every original sample.  Segment identity, the
original occurrence order and the per-channel validity bit stay attached to a
sample all the way to the exported row, so a report can state which source
samples produced a value.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np

# Evaluation modes.
LINEAR = 'linear'
HOLD = 'hold'
PREVIOUS = 'previous'  # alias of HOLD, matching scipy interpolation naming
NEXT = 'next'

_MODES = {LINEAR: LINEAR, HOLD: HOLD, PREVIOUS: HOLD, NEXT: HOLD}
_MODE_ALIASES = {'linear': LINEAR, 'hold': HOLD, 'previous': HOLD, 'next': HOLD}

# Reasons used when a target cell cannot be evaluated.
REASON_OUTSIDE_SEGMENT = 'outside_segment'
REASON_NO_SEGMENT_SAMPLES = 'no_segment_samples'
REASON_NO_PREVIOUS = 'no_previous_sample'
REASON_NO_NEXT = 'no_next_sample'
REASON_INVALID_AT_TARGET = 'invalid_at_target'
REASON_INVALID_PREVIOUS = 'invalid_previous_sample'
REASON_INVALID_NEXT = 'invalid_next_sample'
REASON_INVALID_BREAK = 'invalid_break'
REASON_NON_NUMERIC = 'non_numeric_interpolation'
REASON_BAD_VALUE = 'non_finite_value'


def normalize_mode(mode: str | None, default: str = LINEAR) -> str:
    """Return the canonical evaluation mode (``linear`` or ``hold``)."""
    if mode is None:
        return default
    try:
        return _MODE_ALIASES[str(mode).lower()]
    except KeyError as exc:
        raise ValueError(f'unknown segmented evaluation mode {mode!r}') from exc


def _as_segment(segment: Any) -> Any:
    """Normalise a segment identifier.

    Numeric identifiers become ``int`` when exact; other hashable identifiers
    are kept verbatim so a source may use string segment names.
    """
    if isinstance(segment, np.generic):
        segment = segment.item()
    if isinstance(segment, (bool, np.bool_)):
        return int(segment)
    if isinstance(segment, (int, np.integer)):
        return int(segment)
    if isinstance(segment, (float, np.floating)) and float(segment).is_integer():
        return int(segment)
    return segment


def _as_order(order: Any) -> int:
    if isinstance(order, np.generic):
        order = order.item()
    return int(order)


@dataclass(frozen=True)
class SampleRef:
    """Reference to one original, unmodified source sample.

    ``order`` is the occurrence order inside ``(channel, segment)`` as read
    from the source; it is the identity used by amendments.  ``index`` is the
    position in the channel's original source array when available.
    """

    channel: str
    segment: Any
    order: int
    time: float
    index: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'segment', _as_segment(self.segment))
        object.__setattr__(self, 'order', _as_order(self.order))
        object.__setattr__(self, 'time', float(self.time))

    def as_tuple(self) -> tuple[Any, int, float]:
        """Return ``(segment, order, time)``, the stable sample identity."""
        return self.segment, self.order, self.time

    def to_token(self) -> str:
        """Compact human-readable identity used in CSV source columns."""
        index = '' if self.index is None else f',i={self.index}'
        return f's={self.segment},o={self.order},t={self.time:g}{index}'

    def as_dict(self) -> dict[str, Any]:
        return {
            'channel': self.channel,
            'segment': self.segment,
            'order': self.order,
            'time': self.time,
            'index': self.index,
        }


@dataclass
class SegmentSamples:
    """One signed version of a channel's samples inside one segment.

    Parameters
    ----------
    channel : str
        Channel name.
    segment : Any
        Global segment identifier.
    times : numpy.ndarray
        Device time for each original occurrence.
    values : numpy.ndarray
        Unmodified values.
    valid : numpy.ndarray of bool
        Per-channel validity; ``False`` is an invalid bit or masked sample.
    order : numpy.ndarray of int
        Original occurrence order inside this channel and segment.
    index : numpy.ndarray of int, optional
        Position in the channel's full source array.
    signature : str, optional
        Signed-version digest.  Computed deterministically when omitted.
    """

    channel: str
    segment: Any
    times: np.ndarray
    values: np.ndarray
    valid: np.ndarray
    order: np.ndarray
    index: np.ndarray | None = None
    signature: str = ''
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.channel = str(self.channel)
        self.segment = _as_segment(self.segment)
        self.times = np.asarray(self.times, dtype=float).reshape(-1)
        raw_values = self.values
        mask = None
        if isinstance(raw_values, np.ma.MaskedArray):
            mask = np.ma.getmaskarray(raw_values).reshape(-1)
            raw_values = raw_values.data
        self.values = np.asarray(raw_values).reshape(-1)
        n = len(self.times)
        if len(self.values) != n:
            raise ValueError(
                f'{self.channel}: times and values have different lengths '
                f'({n} vs {len(self.values)})')
        self.valid = np.asarray(self.valid, dtype=bool).reshape(-1)
        if len(self.valid) != n:
            raise ValueError(
                f'{self.channel}: times and validity have different lengths '
                f'({n} vs {len(self.valid)})')
        if mask is not None:
            if len(mask) != n:
                raise ValueError(
                    f'{self.channel}: times and mask have different lengths '
                    f'({n} vs {len(mask)})')
            self.valid = self.valid & ~mask
        if self.order is None:
            self.order = np.arange(n, dtype=np.int64)
        else:
            self.order = np.asarray(self.order, dtype=np.int64).reshape(-1)
        if len(self.order) != n:
            raise ValueError(
                f'{self.channel}: times and occurrence order have different '
                f'lengths ({n} vs {len(self.order)})')
        if self.index is None:
            self.index = np.arange(n, dtype=np.int64)
        else:
            self.index = np.asarray(self.index, dtype=np.int64).reshape(-1)
            if len(self.index) != n:
                raise ValueError(
                    f'{self.channel}: times and source indexes have different '
                    f'lengths ({n} vs {len(self.index)})')
        if not self.signature:
            self.signature = self._compute_signature()

    def _compute_signature(self) -> str:
        digest = hashlib.sha256()
        digest.update(str(self.channel).encode('utf8'))
        digest.update(repr(self.segment).encode('utf8'))
        digest.update(self.times.tobytes())
        digest.update(np.asarray(self.values).tobytes())
        digest.update(self.valid.tobytes())
        digest.update(self.order.tobytes())
        digest.update(self.index.tobytes())
        return digest.hexdigest()

    def ref(self, position: int) -> SampleRef:
        """Build the reference for the original occurrence at ``position``."""
        return SampleRef(
            channel=self.channel,
            segment=self.segment,
            order=int(self.order[position]),
            time=float(self.times[position]),
            index=int(self.index[position]),
        )

    @property
    def length(self) -> int:
        return len(self.times)

    def copy_with(self, *, valid: np.ndarray | None = None,
                  values: np.ndarray | None = None,
                  signature: str = '') -> SegmentSamples:
        """Return a new signed version with changed validity and/or values."""
        return SegmentSamples(
            channel=self.channel,
            segment=self.segment,
            times=self.times,
            values=self.values if values is None else values,
            valid=self.valid if valid is None else valid,
            order=self.order,
            index=self.index,
            signature=signature,
            metadata=self.metadata,
        )


@dataclass(frozen=True)
class ReportTarget:
    """A requested cell on the target grid."""

    segment: Any
    time: float
    block: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'segment', _as_segment(self.segment))
        object.__setattr__(self, 'time', float(self.time))
        if self.block is not None:
            object.__setattr__(self, 'block', int(self.block))

    def as_tuple(self) -> tuple[Any, float]:
        return self.segment, self.time

    def __iter__(self):
        yield self.segment
        yield self.time


def make_segment_samples(channel: str, segment: Any, times: Any, values: Any,
                         valid: Any = None, order: Any = None,
                         index: Any = None) -> SegmentSamples:
    """Convenience builder for a signed sample version.

    ``valid`` defaults to all-true.  If ``values`` is a
    ``numpy.ma.MaskedArray`` its mask is merged into the validity flags.
    """
    times = np.asarray(times, dtype=float).reshape(-1)
    if valid is None:
        valid = np.ones(len(times), dtype=bool)
    return SegmentSamples(
        channel=channel,
        segment=segment,
        times=times,
        values=np.asarray(values),
        valid=np.asarray(valid, dtype=bool),
        order=np.arange(len(times), dtype=np.int64) if order is None
        else np.asarray(order, dtype=np.int64),
        index=np.arange(len(times), dtype=np.int64) if index is None
        else np.asarray(index, dtype=np.int64),
        signature='',
    )


def coerce_targets(targets: Any,
                   segment: Any = None,
                   start: float | None = None,
                   stop: float | None = None,
                   step: float | None = None) -> list[ReportTarget]:
    """Normalise many convenient target specifications into a list.

    Accepted forms
    --------------
    * ``ReportTarget``
    * ``(segment, time)`` pairs
    * one ``segment`` plus a sequence of times
    * ``segment`` plus ``start`` / ``stop`` / ``step`` (stop inclusive)
    """
    if targets is None:
        if segment is None or start is None or stop is None:
            raise ValueError('targets or segment/start/stop are required')
        if step is None:
            values = [start, stop]
        else:
            if step <= 0:
                raise ValueError('step must be positive')
            count = int(math.floor((stop - start) / step + 1e-12)) + 1
            values = [start + i * step for i in range(count)]
            if values and stop > values[-1] + 1e-12:
                values.append(stop)
        return [ReportTarget(segment, value) for value in values]

    if isinstance(targets, ReportTarget):
        return [targets]
    if isinstance(targets, np.ndarray) and targets.ndim == 2:
        targets = targets.tolist()
    if isinstance(targets, (tuple, list, np.ndarray)) and len(targets) == 2 \
            and not isinstance(targets[0], (tuple, list, ReportTarget)) \
            and np.isscalar(targets[0]) and np.isscalar(targets[1]) \
            and segment is None:
        # A single (segment, time) pair.
        return [ReportTarget(targets[0], targets[1])]
    try:
        items = list(targets)
    except TypeError:
        return [ReportTarget(segment, targets)]

    result: list[ReportTarget] = []
    for item in items:
        if isinstance(item, ReportTarget):
            result.append(item)
        elif isinstance(item, (tuple, list, np.ndarray)) and len(item) >= 2:
            result.append(ReportTarget(item[0], item[1],
                                       item[2] if len(item) > 2 else None))
        elif segment is not None:
            result.append(ReportTarget(segment, item))
        else:
            raise ValueError(
                'each target must be a (segment, time) pair when no segment '
                f'is given, got {item!r}')
    return result


@dataclass
class CellResult:
    """Evaluation of one channel at one target cell."""

    channel: str
    segment: Any
    time: float
    value: Any = None
    available: bool = False
    reason: str | None = None
    mode: str = LINEAR
    sources: tuple[SampleRef, ...] = ()
    blockers: tuple[SampleRef, ...] = ()
    segment_version: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            'segment': self.segment,
            'time': self.time,
            'channel': self.channel,
            'value': self.value if self.available else None,
            'available': self.available,
            'reason': None if self.available else self.reason,
            'mode': self.mode,
            'sources': [ref.as_dict() for ref in self.sources],
            'blockers': [ref.as_dict() for ref in self.blockers],
            'segment_version': self.segment_version,
        }


@dataclass
class ReportRow:
    """One row of a segmented table: target segment/time plus channel cells."""

    segment: Any
    time: float
    block: int | None = None
    cells: dict[str, CellResult] = field(default_factory=dict)

    def __getitem__(self, key: str) -> Any:
        if key in {'segment', 'time', 'block'}:
            return getattr(self, key)
        if key in self.cells:
            cell = self.cells[key]
            return cell.value if cell.available else None
        raise KeyError(key)

    @property
    def values(self) -> dict[str, Any]:
        return {
            channel: (cell.value if cell.available else None)
            for channel, cell in self.cells.items()
        }

    @property
    def reasons(self) -> dict[str, str | None]:
        return {
            channel: (None if cell.available else cell.reason)
            for channel, cell in self.cells.items()
        }

    @property
    def sources(self) -> dict[str, tuple[SampleRef, ...]]:
        return {channel: cell.sources for channel, cell in self.cells.items()}

    @property
    def available(self) -> dict[str, bool]:
        return {channel: cell.available for channel, cell in self.cells.items()}

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            'segment': self.segment,
            'time': self.time,
            'block': self.block,
            'values': self.values,
            'available': self.available,
            'reasons': self.reasons,
            'sources': {
                channel: [ref.as_dict() for ref in refs]
                for channel, refs in self.sources.items()
            },
        }
        return result


@dataclass
class SegmentedTable:
    """Result of :meth:`SegmentedReport.table`.

    Rows are ordered exactly like the requested targets.  ``blocks`` records
    the requested partition so a caller can prove that a blocked evaluation is
    identical to one single export.
    """

    rows: list[ReportRow]
    channels: tuple[str, ...] = ()
    blocks: tuple[tuple[int, ...], ...] = ()
    version: int = 0

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self):
        return iter(self.rows)

    def __getitem__(self, item: int) -> ReportRow:
        return self.rows[item]

    @property
    def columns(self) -> tuple[str, ...]:
        return self.channels

    def values(self, channel: str) -> list[Any]:
        return [row[channel] for row in self.rows]

    def cells(self, channel: str) -> list[CellResult]:
        return [row.cells[channel] for row in self.rows]

    def reasons(self, channel: str) -> list[str | None]:
        return [None if row.cells[channel].available else row.cells[channel].reason
                for row in self.rows]

    def sources(self, channel: str) -> list[tuple[SampleRef, ...]]:
        return [row.cells[channel].sources for row in self.rows]

    def flat_rows(self) -> list[dict[str, Any]]:
        """One flat dict per row: metadata plus ``<channel>`` / ``_source`` /
        ``_reason`` keys."""
        result = []
        for row in self.rows:
            item: dict[str, Any] = {
                'segment': row.segment,
                'time': row.time,
                'block': row.block,
            }
            for channel, cell in row.cells.items():
                item[channel] = cell.value if cell.available else None
                item[f'{channel}_source'] = ';'.join(
                    ref.to_token() for ref in cell.sources) or '-'
                item[f'{channel}_reason'] = None if cell.available else cell.reason
            result.append(item)
        return result

    def as_dicts(self) -> list[dict[str, Any]]:
        return [row.as_dict() for row in self.rows]

    def to_dict(self) -> dict[str, Any]:
        return {
            'version': self.version,
            'channels': list(self.channels),
            'rows': self.as_dicts(),
            'blocks': [list(block) for block in self.blocks],
        }

    def equals_data(self, other: SegmentedTable) -> bool:
        """Compare values, reasons and source identities (not block labels)."""
        if len(self) != len(other) or self.channels != other.channels:
            return False
        for left, right in zip(self.rows, other.rows):
            if left.segment != right.segment or left.time != right.time:
                return False
            for channel in self.channels:
                a = left.cells[channel]
                b = right.cells[channel]
                if a.available != b.available:
                    return False
                if a.available:
                    if not _values_equal(a.value, b.value):
                        return False
                elif a.reason != b.reason:
                    return False
                if tuple(r.as_tuple() for r in a.sources) != \
                        tuple(r.as_tuple() for r in b.sources):
                    return False
        return True


def _values_equal(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is right
    if isinstance(left, (float, np.floating)) and \
            isinstance(right, (float, np.floating)):
        if math.isnan(left) and math.isnan(right):
            return True
        return math.isclose(float(left), float(right), rel_tol=1e-12,
                            abs_tol=1e-12)
    try:
        return bool(left == right)
    except Exception:
        return False


def combine_tables(tables: Sequence[SegmentedTable],
                   order: Sequence[int] | None = None) -> SegmentedTable:
    """Combine block tables, preserving the single-export row order."""
    if not tables:
        return SegmentedTable([], (), (), 0)
    channels = tables[0].channels
    rows: list[ReportRow] = []
    blocks: list[tuple[int, ...]] = []
    offset = 0
    for table in tables:
        if table.channels != channels:
            raise ValueError('cannot combine tables with different channels')
        rows.extend(table.rows)
        if table.blocks:
            blocks.append(tuple(i + offset for i in table.blocks[0]))
        else:
            blocks.append(tuple(range(offset, offset + len(table))))
        offset += len(table)
    if order is not None:
        rows = [rows[i] for i in order]
        blocks = [tuple(order[i] for i in block) for block in blocks]
    return SegmentedTable(rows, channels, tuple(blocks), tables[0].version)
