"""Compatibility alias module for :mod:`sqlite_transform.recode`.

The batch primary-key recoding workflow lives in :mod:`sqlite_transform.recode`;
this module re-exports its public API under the "rekey" name for callers that
think of the feature as re-keying inventory primary keys.
"""

from .recode import (  # noqa: F401
    ApplyFailure,
    ApplyResult,
    Blocker,
    CandidateAssessment,
    InfeasibleError,
    OrderError,
    Plan,
    PlanStaleError,
    PrecheckReport,
    RecodeError,
    RecodeOrder,
    RecodeRow,
    Snapshot,
    Step,
    apply_order,
    apply_report,
    load_report_file,
    parse_order_spec,
    precheck,
    render_apply,
    render_precheck,
)
