"""Task-scoped, evidence-backed bookmark acceptance for cross-database flows.

This package implements the "archive desk" bookmark bookkeeping described by
the GSB1109-PERSONAL-59407 scenario:

* A *flow plan* declares which task waits on which other task.  Dependencies are
  never inferred from unrelated activity sharing one Python bookmark manager.
* Every accepted dependency is resolved against **durable commit evidence**
  (successful commit log entries and receipts).  Started-but-uncommitted or
  rolled-back write attempts never produce a bookmark or a receipt.
* Each small acceptance (one signed task attempt) gets a *minimal read list*
  grouped by source database, so cross-database sources and the task's own
  committed output can be checked separately.
* Bookmarks are only collapsed into one value when the database itself issues a
  proof that the two bookmarks mutually contain each other.  Opaque bookmark
  strings are never sorted to pick a representative.
* The replay path is idempotent: a stable commit attempt number plus the
  original task number identify a commit across restarts and resends, and the
  same consumed entry is counted only once.

The task-aware managers in :mod:`neo4j.archive_bookmarks.manager` and
:mod:`neo4j.archive_bookmarks.async_manager` implement the driver's existing
``BookmarkManager`` / ``AsyncBookmarkManager`` interfaces.  With no task scope
active they delegate to the stock driver manager, so existing sessions keep
reading the global bookmark set exactly as before.
"""

from __future__ import annotations

from .async_manager import AsyncTaskScopedBookmarkManager
from .compaction import (
    CompactionRecord,
    ContainmentProof,
    ProofRegistry,
    compact_bookmarks,
)
from .doubles import DriverDouble, FakeDatabase, TransactionRolledBack
from .flow import (
    AcceptancePlanner,
    BookmarkSelection,
    FlowPlan,
    FlowTask,
    SelectionEntry,
    TaskDependency,
)
from .ledger import (
    AttemptRecord,
    CommitLedger,
    CommitReceipt,
    CommitRecord,
    CommitStatus,
    IngestResult,
    ReplayReport,
    stable_attempt_id,
)
from .manager import TaskScope, TaskScopedBookmarkManager
from .model import (
    DATABASE_JIA,
    DATABASE_LABELS,
    DATABASE_YI,
    DbBookmark,
    SelectionRole,
)

__all__ = [
    "AcceptancePlanner",
    "AsyncTaskScopedBookmarkManager",
    "AttemptRecord",
    "BookmarkSelection",
    "CommitLedger",
    "CommitReceipt",
    "CommitRecord",
    "CommitStatus",
    "CompactionRecord",
    "ContainmentProof",
    "DATABASE_JIA",
    "DATABASE_YI",
    "DATABASE_LABELS",
    "DbBookmark",
    "DriverDouble",
    "FakeDatabase",
    "FlowPlan",
    "FlowTask",
    "IngestResult",
    "ProofRegistry",
    "ReplayReport",
    "SelectionEntry",
    "SelectionRole",
    "TaskDependency",
    "TaskScope",
    "TaskScopedBookmarkManager",
    "TransactionRolledBack",
    "compact_bookmarks",
    "stable_attempt_id",
]
