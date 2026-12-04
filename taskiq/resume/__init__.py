"""Lease-fenced resumable progress and receipts for Taskiq task ids.

This package is additive: it never changes Taskiq's ordinary task
execution or the existing result-query entry. It provides:

* :class:`FaultyLocalResultBackend` -- a concurrency-safe local result
  backend double with scriptable failure points;
* :class:`ResumeLedger` -- lease fencing, two-phase page sealing,
  monotonic visible phase and idempotent completion;
* :class:`ResumableTaskHandle` / :class:`ResumeQuery` -- the query entry
  placed beside :class:`~taskiq.task.AsyncTaskiqTask`;
* :class:`ScriptedPageSource` / :func:`run_page_attempt` -- the reference
  resumable page-job executor used by the reproduction.
"""

from taskiq.resume.backend import FaultyLocalResultBackend
from taskiq.resume.executor import (
    ExecutorHooks,
    PageAttemptResult,
    PageFetch,
    PageSource,
    ScriptedPageSource,
    run_page_attempt,
)
from taskiq.resume.faults import FaultController, Gate, SimulatedCrashError
from taskiq.resume.ledger import (
    ChecksumMismatchError,
    CompletionPublishResult,
    RestoreOutcome,
    ResumeError,
    ResumeLedger,
    SealCursorError,
    StaleLeaseError,
    digest_payload,
    page_key,
)
from taskiq.resume.models import (
    TERMINAL_PHASES,
    ArtifactRecord,
    AttemptArchive,
    AttemptView,
    CompletionRecord,
    Lease,
    LeaseRecord,
    PageRecord,
    PreparedPageView,
    ProgressReport,
    Receipt,
    RestoredWrite,
    ResumeSnapshot,
    ResumeTaskState,
    SealedPageView,
    TaskPhase,
)
from taskiq.resume.query import ResumableTaskHandle, ResumeQuery

__all__ = [
    "TERMINAL_PHASES",
    "ArtifactRecord",
    "AttemptArchive",
    "AttemptView",
    "ChecksumMismatchError",
    "CompletionPublishResult",
    "CompletionRecord",
    "ExecutorHooks",
    "FaultController",
    "FaultyLocalResultBackend",
    "Gate",
    "Lease",
    "LeaseRecord",
    "PageAttemptResult",
    "PageFetch",
    "PageRecord",
    "PageSource",
    "PreparedPageView",
    "ProgressReport",
    "Receipt",
    "RestoreOutcome",
    "RestoredWrite",
    "ResumableTaskHandle",
    "ResumeError",
    "ResumeLedger",
    "ResumeQuery",
    "ResumeSnapshot",
    "ResumeTaskState",
    "ScriptedPageSource",
    "SealCursorError",
    "SealedPageView",
    "SimulatedCrashError",
    "StaleLeaseError",
    "TaskPhase",
    "digest_payload",
    "page_key",
    "run_page_attempt",
]
