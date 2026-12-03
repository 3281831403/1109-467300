"""Break-preserving segmented resampling for MDF4 reports.

The regular ``Mdf.resample_group`` is unchanged.  This package adds a
read-only *view* that keeps device-restart segment boundaries, per-channel
invalid bits, original sample order and signed sample versions.

Quick start
-----------
>>> from mdfreader.segmented import InMemorySegmentSource, SegmentSamples, SegmentedReport
>>> source = InMemorySegmentSource([...])  # or SegmentedReport(mdf, segment_channel='Segment')
>>> report = SegmentedReport(source, modes={'Pressure': 'linear', 'Switch': 'hold'})
>>> table = report.table([(1, 0.5), (2, 1.0)])
>>> row = table[0]
>>> row['Pressure'], row['Switch']
(None, 1)
>>> row.reasons['Pressure']
'previous_sample_invalid'

See :class:`SegmentedReport` for amendments, block partitioning and the
source-read statistics.
"""
from __future__ import annotations

from .amendments import (
    Amendment,
    AmendmentBatch,
    AmendmentError,
    AppliedAmendment,
    UnknownSegmentError,
    amendments_from_csv,
    apply_amendment,
    coerce_amendments,
)
from .evaluator import (
    EffectiveSamples,
    EvaluationCache,
    SampleStore,
    build_effective,
    evaluate_effective,
)
from .model import (
    HOLD,
    LINEAR,
    NEXT,
    PREVIOUS,
    REASON_BAD_VALUE,
    REASON_INVALID_AT_TARGET,
    REASON_INVALID_BREAK,
    REASON_INVALID_NEXT,
    REASON_INVALID_PREVIOUS,
    REASON_NO_NEXT,
    REASON_NO_PREVIOUS,
    REASON_NO_SEGMENT_SAMPLES,
    REASON_NON_NUMERIC,
    REASON_OUTSIDE_SEGMENT,
    CellResult,
    ReportRow,
    ReportTarget,
    SampleRef,
    SegmentSamples,
    SegmentedTable,
    combine_tables,
    coerce_targets,
    make_segment_samples,
    normalize_mode,
)
from .report import SegmentedReport, export_segmented, table_to_csv
from .source import (
    InMemorySegmentSource,
    MdfSegmentSource,
    SegmentSource,
    SourceReadRequest,
    SourceReadLog,
)

__all__ = [
    'Amendment',
    'AmendmentBatch',
    'AmendmentError',
    'AppliedAmendment',
    'CellResult',
    'EffectiveSamples',
    'EvaluationCache',
    'HOLD',
    'InMemorySegmentSource',
    'LINEAR',
    'MdfSegmentSource',
    'NEXT',
    'PREVIOUS',
    'REASON_BAD_VALUE',
    'REASON_INVALID_AT_TARGET',
    'REASON_INVALID_BREAK',
    'REASON_INVALID_NEXT',
    'REASON_INVALID_PREVIOUS',
    'REASON_NO_NEXT',
    'REASON_NO_PREVIOUS',
    'REASON_NO_SEGMENT_SAMPLES',
    'REASON_NON_NUMERIC',
    'REASON_OUTSIDE_SEGMENT',
    'ReportRow',
    'ReportTarget',
    'SampleRef',
    'SampleStore',
    'SegmentSamples',
    'SegmentSource',
    'SegmentedReport',
    'SegmentedTable',
    'SourceReadLog',
    'SourceReadRequest',
    'UnknownSegmentError',
    'amendments_from_csv',
    'apply_amendment',
    'build_effective',
    'coerce_amendments',
    'coerce_targets',
    'combine_tables',
    'evaluate_effective',
    'export_segmented',
    'make_segment_samples',
    'normalize_mode',
    'table_to_csv',
]
