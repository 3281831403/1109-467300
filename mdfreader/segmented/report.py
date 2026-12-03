"""High-level segmented report.

``SegmentedReport`` combines a :class:`~mdfreader.segmented.source.SegmentSource`
with an evaluation mode and a target grid.  A report keeps a signed sample
version per ``(channel, segment)``; a retest order advances those versions and
bumps the report version.  Previously published tables keep pointing at the
version that produced them.

The report never writes to the input MDF object, and the normal
``resample_group`` API is left untouched.
"""
from __future__ import annotations

import csv
import threading
from typing import Any, Mapping, Sequence

import numpy as np

from .amendments import (
    Amendment,
    AmendmentBatch,
    AmendmentError,
    AppliedAmendment,
    UnknownSegmentError,
    apply_amendment,
    coerce_amendments,
)
from .evaluator import EvaluationCache, SampleStore, evaluate_effective
from .model import (
    HOLD,
    LINEAR,
    REASON_NO_SEGMENT_SAMPLES,
    CellResult,
    ReportRow,
    SegmentedTable,
    SegmentSamples,
    _as_segment,
    coerce_targets,
    normalize_mode,
)
from .source import MdfSegmentSource, SegmentSource


class SegmentedReport:
    """Break-preserving export view over a segmented sample source.

    Parameters
    ----------
    source : SegmentSource or Mdf
        A segmented source or an MDF object (wrapped in
        :class:`MdfSegmentSource`).  The MDF object is read-only.
    channels : sequence of str, optional
        Report channels.  Defaults to all non-master numeric channels.
    modes : str or mapping, optional
        Evaluation mode.  One mode for all channels, or a mapping
        ``channel -> mode``.  Defaults to ``linear``.
    sample_store : SampleStore, optional
        Shared cache; when omitted the report creates one over ``source``.
    """

    def __init__(
        self,
        source: SegmentSource | Any,
        channels: Sequence[str] | None = None,
        modes: str | Mapping[str, str] | None = None,
        sample_store: SampleStore | None = None,
        mode: str | None = None,
        channel_modes: Mapping[str, str] | None = None,
        linear_channels: Sequence[str] | None = None,
        hold_channels: Sequence[str] | None = None,
        **source_kwargs: Any,
    ) -> None:
        if isinstance(source, SegmentSource):
            self.source = source
        else:
            self.source = MdfSegmentSource(source, channels=channels, **source_kwargs)
        if channels is None:
            channels = self.source.channels()
        self.channels = tuple(str(name) for name in channels)
        for name in self.channels:
            if name not in self.source.channels():
                raise KeyError(f'channel {name!r} not available in source')
        default_mode = LINEAR
        channel_modes_map: dict[str, str] = {}
        if modes is None:
            pass
        elif isinstance(modes, str):
            default_mode = normalize_mode(modes)
        else:
            channel_modes_map = {str(key): normalize_mode(value)
                                 for key, value in modes.items()}
        if mode is not None:
            default_mode = normalize_mode(mode)
        if channel_modes:
            channel_modes_map.update({
                str(key): normalize_mode(value)
                for key, value in channel_modes.items()
            })
        if linear_channels:
            channel_modes_map.update({
                str(name): LINEAR for name in linear_channels
            })
        if hold_channels:
            channel_modes_map.update({
                str(name): HOLD for name in hold_channels
            })
        self._default_mode = default_mode
        self._channel_modes = {
            name: channel_modes_map.get(name, default_mode) for name in self.channels
        }
        self.store = sample_store or SampleStore(self.source)
        self._cache = EvaluationCache(self.store)
        self._lock = threading.RLock()
        self._version = 0
        self._batches: list[AmendmentBatch] = []
        self._published: list[dict[str, Any]] = []
        # Do not pre-read here: a report must only issue source reads that its
        # published tables actually need.

    # -- modes -------------------------------------------------------------
    def mode(self, channel: str | None = None) -> str:
        if channel is None:
            return self._default_mode
        return self._channel_modes.get(str(channel), self._default_mode)

    def set_mode(self, mode: str, channel: str | None = None) -> None:
        canonical = normalize_mode(mode)
        with self._lock:
            if channel is None:
                self._default_mode = canonical
                self._channel_modes = {name: canonical for name in self.channels}
            else:
                self._channel_modes[str(channel)] = canonical

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    @property
    def batches(self) -> tuple[AmendmentBatch, ...]:
        with self._lock:
            return tuple(self._batches)

    # -- evaluation --------------------------------------------------------
    def _evaluate(self, channel: str, segment: Any, time: float) -> CellResult:
        mode = self.mode(channel)
        try:
            effective = self._cache.get(channel, segment)
        except KeyError:
            return CellResult(
                channel=channel, segment=_as_segment(segment), time=float(time),
                mode=mode, reason=REASON_NO_SEGMENT_SAMPLES,
            )
        return evaluate_effective(effective, time, mode)

    def cell(self, channel: str, segment: Any, time: float) -> CellResult:
        """Evaluate one channel at one target."""
        channel = str(channel)
        if channel not in self.channels:
            raise KeyError(f'channel {channel!r} is not in this report')
        return self._evaluate(channel, _as_segment(segment), float(time))

    def lookup(self, segment: Any, time: float, channel: str | None = None) -> Any:
        """Convenience: return one value (or ``None``) at a target.

        With ``channel=None`` a dict of all report-channel values is returned.
        """
        if channel is not None:
            return self.cell(channel, segment, time).value
        return self.row(segment, time).values

    def row(self, segment: Any, time: float, channels: Sequence[str] | None = None) -> ReportRow:
        """Evaluate all report channels at one target."""
        segment = _as_segment(segment)
        names = self.channels if channels is None else tuple(str(name) for name in channels)
        return ReportRow(
            segment=segment,
            time=float(time),
            cells={name: self._evaluate(name, segment, float(time)) for name in names},
        )

    def table(
        self,
        targets: Any = None,
        segment: Any = None,
        start: float | None = None,
        stop: float | None = None,
        step: float | None = None,
        blocks: Sequence[int] | None = None,
    ) -> SegmentedTable:
        """Evaluate all channels on a target grid.

        Parameters
        ----------
        targets : many forms
            Targets accepted by :func:`coerce_targets`.
        blocks : sequence of int, optional
            Block labels assigned to the targets in order, or one label reused
            for every target.  Blocks only partition *evaluation*; a value at a
            block seam may still use a same-segment source sample from the
            other side.
        """
        requested = coerce_targets(targets, segment, start, stop, step)
        labels = self._block_labels(len(requested), blocks)
        rows = []
        for target, label in zip(requested, labels):
            row = self.row(target.segment, target.time)
            row.block = label
            rows.append(row)
        with self._lock:
            version = self._version
        return SegmentedTable(rows, self.channels, (tuple(labels),), version)

    def blocks(self, targets: Any, sizes: Sequence[int] | None = None,
               count: int | None = None,
               executor: Any = None) -> list[SegmentedTable]:
        """Evaluate a target grid as independent blocks.

        ``sizes`` are block lengths whose sum is the target count.  With
        ``count`` instead, the targets are split into that many near-equal
        blocks.  When ``executor`` is a
        :class:`concurrent.futures.Executor` the blocks are dispatched to it;
        all blocks still share the same report sample cache, so a value at a
        seam may read a same-segment sample on the other side and the combined
        rows must equal :meth:`table` for the same version.
        """
        requested = coerce_targets(targets)
        total = len(requested)
        if sizes is None:
            if count is None:
                count = 1
            base, extra = divmod(total, int(count))
            sizes = [base + (1 if i < extra else 0) for i in range(int(count))]
        sizes = [int(size) for size in sizes]
        if any(size < 0 for size in sizes) or sum(sizes) != total:
            raise ValueError(f'block sizes {sizes} do not sum to {total}')
        chunks: list[tuple[int, Any]] = []
        offset = 0
        for block_index, size in enumerate(sizes):
            chunks.append((block_index, requested[offset:offset + size]))
            offset += size

        def compute(chunk: tuple[int, Any]) -> SegmentedTable:
            block_index, chunk_targets = chunk
            rows = []
            for target in chunk_targets:
                row = self.row(target.segment, target.time)
                row.block = block_index
                rows.append(row)
            return SegmentedTable(rows, self.channels,
                                  (tuple([block_index] * len(chunk_targets),),
                                  self.version))

        if executor is not None:
            futures = [executor.submit(compute, chunk) for chunk in chunks]
            return [future.result() for future in futures]
        return [compute(chunk) for chunk in chunks]

    def cached_segments(self) -> dict[tuple[str, Any], str]:
        """Signed versions currently held in the shared sample cache."""
        return {
            (samples.channel, samples.segment): samples.signature
            for samples in self.store.snapshot()
        }

    def source_reads(self) -> dict[str, Any]:
        """Statistics of sample reads that actually reached the source."""
        return self.store.stats()

    def invalidate(self, channel: str, segment: Any) -> None:
        """Discard the cached signed version of one channel/segment.

        The next evaluation re-requests that segment from the source.  Other
        segments are untouched.
        """
        with self._lock:
            key = (str(channel), _as_segment(segment))
            self.store.invalidate(*key)
            self._cache.invalidate(*key)

    @staticmethod
    def _block_labels(count: int, blocks: Sequence[int] | None) -> list[int]:
        if blocks is None:
            return [0] * count
        if isinstance(blocks, (int, np.integer)):
            return [int(blocks)] * count
        try:
            labels = [int(label) for label in blocks]
        except TypeError as exc:
            raise ValueError('blocks must be an int or a sequence of ints') from exc
        if len(labels) == count:
            return labels
        if sum(labels) == count:
            # Two (or more) block sizes, e.g. (2, 2) for four targets.
            result: list[int] = []
            for block_index, size in enumerate(labels):
                result.extend([block_index] * int(size))
            return result
        raise ValueError(
            f'blocks has {len(labels)} labels for {count} targets; pass one '
            'label per target, block sizes summing to the target count, or a '
            'single block label')

    def export(self, targets: Any = None, **kwargs: Any) -> SegmentedTable:
        """Alias of :meth:`table`."""
        return self.table(targets, **kwargs)

    # -- amendments --------------------------------------------------------
    def amend(
        self,
        amendments: Any,
        note: str = '',
        invalidate: Sequence[str | tuple[str, Any]] | None = None,
        ordering: str = 'segment',
    ) -> AmendmentBatch:
        """Apply a retest order and return a new signed report version.

        ``ordering`` selects the meaning of ``Amendment.order``:

        ``segment`` (default)
            occurrence order inside ``(channel, segment)``.
        ``global``
            occurrence order inside the channel's whole source array; it is
            translated to the per-segment order before matching.

        Only ``(channel, segment)`` pairs whose signed version actually changes
        are invalidated in the evaluation cache.  Unaffected signed versions
        keep their cache and therefore do not request the source again.
        """
        items = coerce_amendments(amendments)
        if ordering not in {'segment', 'global'}:
            raise ValueError("ordering must be 'segment' or 'global'")
        with self._lock:
            version = self._version + 1
            results: list[AppliedAmendment] = []
            touched: set[tuple[str, Any]] = set()
            for amendment in items:
                key = (amendment.channel, amendment.segment)
                try:
                    samples = self.store.get(amendment.channel, amendment.segment)
                except KeyError as exc:
                    raise UnknownSegmentError(
                        f'no signed samples for {amendment.channel!r} in segment '
                        f'{amendment.segment!r}') from exc
                if ordering == 'global':
                    amendment = self._to_segment_order(samples, amendment)
                updated, result = apply_amendment(samples, amendment)
                results.append(result)
                if result.changed:
                    # Replace only the signed version of this channel/segment.
                    self.store.put_version(updated)
                    self._cache.invalidate(amendment.channel, amendment.segment)
                    touched.add(key)
                elif key not in touched:
                    # An amendment that changes nothing must not force a
                    # re-read; keep the existing signed version and cache.
                    pass
            if invalidate is not None:
                for entry in invalidate:
                    if isinstance(entry, tuple) and len(entry) >= 2:
                        key = (str(entry[0]), _as_segment(entry[1]))
                    else:
                        key = (str(entry), None)
                        if key[1] is None:
                            raise ValueError(
                                'invalidate entries must be (channel, segment) '
                                'pairs when no segment is implied')
                    self.store.invalidate(*key)
                    self._cache.invalidate(*key)
                    touched.add(key)
            self._version = version
            batch = AmendmentBatch(version=version, amendments=items,
                                   results=results, note=note,
                                   changed_keys=[
                                       (channel, segment)
                                       for channel, segment in touched
                                   ])
            self._batches.append(batch)
            return batch

    @staticmethod
    def _to_segment_order(samples: SegmentSamples,
                          amendment: Amendment) -> Amendment:
        """Translate a global source-array order to per-segment occurrence."""
        positions = np.flatnonzero(samples.index == amendment.order)
        if len(positions) != 1:
            raise AmendmentError(
                f'global order {amendment.order} is not a unique source '
                f'position for {amendment.channel!r} in segment '
                f'{amendment.segment!r}')
        segment_order = int(samples.order[int(positions[0])])
        return Amendment(
            channel=amendment.channel,
            segment=amendment.segment,
            order=segment_order,
            time=amendment.time,
            valid=amendment.valid,
            value=amendment.value,
            note=amendment.note,
            ticket=amendment.ticket,
        )

    def publish(self, table: SegmentedTable, label: str = '') -> None:
        """Record a published table version for later audit."""
        with self._lock:
            self._published.append({
                'label': label,
                'version': table.version,
                'rows': len(table),
                'channels': list(table.channels),
                'table': table,
            })

    @property
    def published(self) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(self._published)

    # -- diagnostics -------------------------------------------------------
    def get(self, channel: str, segment: Any) -> SegmentSamples:
        """Return a signed sample version, requesting the source on a miss."""
        return self.store.get(str(channel), _as_segment(segment))

    def segment_samples(self, channel: str, segment: Any) -> SegmentSamples:
        """Return the signed sample version used for cache misses."""
        return self.store.get(str(channel), _as_segment(segment))


def segmented_view(mdf: Any, *args: Any, **kwargs: Any) -> SegmentedReport:
    """Create a :class:`SegmentedReport` over an MDF object (read-only)."""
    return SegmentedReport(mdf, *args, **kwargs)


def export_segmented(
    report_or_mdf: Any,
    file_name: str | None = None,
    targets: Any = None,
    sampling: float | None = None,
    segment: Any = None,
    start: float | None = None,
    stop: float | None = None,
    step: float | None = None,
    blocks: Sequence[int] | None = None,
    **kwargs: Any,
) -> str | None:
    """Export a segmented table to CSV and return the path.

    The CSV has one row per target and these columns:

    ``segment``, ``time``, ``block``, then for each channel ``<channel>``,
    ``<channel>_source``, ``<channel>_reason``.  ``source`` lists the signed
    original samples used (``s=segment,o=order,t=time``) or ``-``; ``reason`` is
    empty for available values.

    ``sampling`` may be given with ``segment``/``start``/``stop`` to build the
    target grid.  ``segment=...`` with ``start``/``stop`` and no ``sampling``
    is also accepted.
    """
    if not isinstance(report_or_mdf, SegmentedReport):
        report = SegmentedReport(report_or_mdf, **kwargs)
    else:
        report = report_or_mdf
    if targets is None:
        if segment is None or start is None or stop is None:
            raise ValueError('targets or segment/start/stop are required')
        effective_step = sampling if sampling is not None else step
        targets = None
    else:
        effective_step = None
    table = report.table(targets, segment=segment, start=start, stop=stop,
                         step=effective_step, blocks=blocks)
    if file_name is None:
        file_name = 'segmented_report.csv'
    return table_to_csv(table, file_name)


def table_to_csv(table: SegmentedTable, file_name: str | None = None) -> str | None:
    """Write an already evaluated table to CSV."""
    if file_name is None:
        file_name = 'segmented_report.csv'
    with open(file_name, 'wt', encoding='utf8', newline='') as handle:
        writer = csv.writer(handle)
        header = ['segment', 'time', 'block']
        for channel in table.channels:
            header.extend([channel, f'{channel}_source', f'{channel}_reason'])
        writer.writerow(header)
        for row in table:
            plain = [row.segment, row.time, row.block]
            for channel in table.channels:
                cell = row.cells[channel]
                plain.append('' if not cell.available else cell.value)
                plain.append(';'.join(ref.to_token() for ref in cell.sources)
                             if cell.sources else '-')
                plain.append('' if cell.available else (cell.reason or ''))
            writer.writerow(plain)
    return file_name
