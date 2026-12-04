"""Offline shift-report weighting under retained sampling statistics.

This package turns the retained root-level archiving statistics (per-root
marginal probabilities, pairwise joint rates, higher-order caps/floors) into
tight ranges for the weighted work-hours total of an offline shift report.

Every entry of a shift report is divided by the inclusion probability of the
root-condition that admits it (all / any / exactly-k roots archived).  All
entries that share a root pool are evaluated against ONE common sampling
distribution over the subsets of that pool; the solver returns the two
endpoint distributions (minimum and maximum weighted total) so the whole
report can be recomputed from either one.

The trace-context layer (``trace_link``) ingests Elastic APM
``traceparent`` / ``tracestate`` / ``links`` records and decides which rows
truly inherit the same root sampling occurrence versus which are only kept
as link relationships.

Stdlib only; exact ``fractions.Fraction`` arithmetic is used for the
constraint polytope and for rational endpoints.
"""

from .model import (
    Condition,
    Constraint,
    Entry,
    PoolSpec,
    ReportSpec,
    as_fraction,
    condition_mask,
    load_spec,
)
from .bounds import (
    EndpointDistribution,
    PoolResult,
    ReportResult,
    Conflict,
    solve_pool,
    solve_report,
)
from .trace_link import (
    LinkRef,
    OfflineTraceRecord,
    RootResolution,
    parse_traceparent,
    parse_tracestate_es,
    resolve_root_records,
    load_records_jsonl,
)

__all__ = [
    "Condition",
    "Constraint",
    "Entry",
    "PoolSpec",
    "ReportSpec",
    "as_fraction",
    "condition_mask",
    "load_spec",
    "EndpointDistribution",
    "PoolResult",
    "ReportResult",
    "Conflict",
    "solve_pool",
    "solve_report",
    "LinkRef",
    "OfflineTraceRecord",
    "RootResolution",
    "parse_traceparent",
    "parse_tracestate_es",
    "resolve_root_records",
    "load_records_jsonl",
]

__version__ = "1.0.0"
