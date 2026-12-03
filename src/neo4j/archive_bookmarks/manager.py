"""Sync task-scoped bookmark manager.

``TaskScopedBookmarkManager`` is a drop-in :class:`neo4j.api.BookmarkManager`:
it implements ``get_bookmarks`` / ``update_bookmarks`` with the same semantics
as the stock driver manager when no task scope is active.  Inside a
:meth:`task_attempt_scope` or :meth:`acceptance_scope` context,
``get_bookmarks`` returns only the planner's minimal selection for that task /
acceptance — this is the "task-filtered bookmark" mode.  The underlying
global manager still receives every ``update_bookmarks`` call, so the shared
manager keeps its ordinary cross-session bookkeeping and consumer callbacks;
dependency decisions, however, are made solely from the flow plan and the
commit ledger.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .._sync.bookmark_manager import Neo4jBookmarkManager
from ..api import BookmarkManager, Bookmarks
from .compaction import ProofRegistry
from .flow import AcceptancePlanner
from .ledger import CommitLedger, stable_attempt_id
from .model import BookmarkSelection


def _normalize_initial_bookmarks(initial_bookmarks) -> Bookmarks | None:
    if initial_bookmarks is None or isinstance(initial_bookmarks, Bookmarks):
        return initial_bookmarks
    return Bookmarks.from_raw_values(initial_bookmarks)


@dataclass
class TaskScope:
    """The active task-filtering context for one driver interaction."""

    kind: str
    selection: BookmarkSelection
    task_id: str | None = None
    attempt_no: int | None = None
    attempt_id: str | None = None
    database: str | None = None
    wire_bookmarks: list[str] = field(default_factory=list)
    updates: list[tuple[tuple[str, ...], tuple[str, ...]]] = field(
        default_factory=list
    )

    def note_wire(
        self, bookmarks: set[str] | tuple[str, ...] | list[str]
    ) -> None:
        for raw in bookmarks:
            if raw not in self.wire_bookmarks:
                self.wire_bookmarks.append(raw)

    def note_update(
        self,
        previous: tuple[str, ...],
        new: tuple[str, ...],
    ) -> None:
        self.updates.append((tuple(previous), tuple(new)))


class TaskScopedBookmarkManager(BookmarkManager):
    """Bookmark manager with opt-in per-task minimal read lists."""

    def __init__(
        self,
        *,
        ledger: CommitLedger | None = None,
        planner: AcceptancePlanner | None = None,
        proofs: ProofRegistry | None = None,
        initial_bookmarks=None,
        bookmarks_supplier=None,
        bookmarks_consumer=None,
    ) -> None:
        self._global = Neo4jBookmarkManager(
            initial_bookmarks=_normalize_initial_bookmarks(initial_bookmarks),
            bookmarks_supplier=bookmarks_supplier,
            bookmarks_consumer=bookmarks_consumer,
        )
        self._ledger = ledger or CommitLedger()
        if planner is not None:
            self._planner = planner
            if proofs is not None:
                self._planner._proofs = proofs
        else:
            self._planner = AcceptancePlanner(self._ledger, proofs=proofs)
        self._scope_var: ContextVar[TaskScope | None] = ContextVar(
            "neo4j_archive_task_scope", default=None
        )

    # ------------------------------------------------- legacy manager interface

    @property
    def ledger(self) -> CommitLedger:
        return self._ledger

    @property
    def planner(self) -> AcceptancePlanner:
        return self._planner

    @property
    def global_manager(self) -> Neo4jBookmarkManager:
        """The stock manager backing the unscoped (legacy) read path."""

        return self._global

    def get_bookmarks(self) -> set[str]:
        scope = self._scope_var.get()
        if scope is None:
            # Exactly the stock behaviour: global set + supplier extras.
            return self._global.get_bookmarks()
        raw = set(scope.selection.raw_values())
        scope.note_wire(raw)
        return raw

    def update_bookmarks(
        self,
        previous_bookmarks: list[str] | set[str] | tuple[str, ...],
        new_bookmarks: list[str] | set[str] | tuple[str, ...],
    ) -> None:
        scope = self._scope_var.get()
        # Always run the stock chaining/consumer logic on the shared manager.
        self._global.update_bookmarks(previous_bookmarks, new_bookmarks)
        if scope is not None:
            scope.note_update(
                tuple(previous_bookmarks),
                tuple(new_bookmarks),
            )

    def current_scope(self) -> TaskScope | None:
        return self._scope_var.get()

    # ----------------------------------------------------------- task scoping

    def get_bookmarks_for_task_attempt(
        self,
        task_id: str,
        attempt_no: int,
        database: str,
        *,
        dependencies=(),
        proofs: ProofRegistry | tuple | None = None,
    ) -> tuple[str, ...]:
        """Resolve and return the minimal list for an attempt without a CM."""

        from .flow import FlowTask, TaskDependency

        deps = tuple(
            dep
            if isinstance(dep, TaskDependency)
            else TaskDependency(task_id=dep)
            for dep in dependencies
        )
        task = FlowTask(task_id=task_id, database=database, dependencies=deps)
        selection = self._planner.plan_task_attempt(
            task, attempt_no, proofs=proofs
        )
        return selection.raw_values()

    def get_bookmarks_for_acceptance(self, attempt_id: str) -> tuple[str, ...]:
        return self._planner.acceptance_for_commit(attempt_id).raw_values()

    @contextmanager
    def task_attempt_scope(
        self,
        task_id: str,
        attempt_no: int,
        database: str,
        *,
        dependencies=(),
        proofs: ProofRegistry | tuple | None = None,
    ) -> Iterator[TaskScope]:
        """Scope driver bookmark reads to one declared task attempt."""

        from .flow import FlowTask, TaskDependency

        deps = tuple(
            dep
            if isinstance(dep, TaskDependency)
            else TaskDependency(task_id=dep)
            for dep in dependencies
        )
        task = FlowTask(task_id=task_id, database=database, dependencies=deps)
        selection = self._planner.plan_task_attempt(
            task, attempt_no, proofs=proofs
        )
        scope = TaskScope(
            kind="task_attempt",
            selection=selection,
            task_id=task_id,
            attempt_no=attempt_no,
            attempt_id=stable_attempt_id(task_id, attempt_no),
            database=database,
        )
        token = self._scope_var.set(scope)
        try:
            yield scope
        finally:
            self._scope_var.reset(token)

    @contextmanager
    def acceptance_scope(
        self,
        attempt_id: str,
        *,
        proofs: ProofRegistry | tuple | None = None,
    ) -> Iterator[TaskScope]:
        """Scope a verification read to a signed acceptance's frozen list."""

        selection = self._planner.acceptance_for_commit(
            attempt_id, proofs=proofs
        )
        scope = TaskScope(
            kind="acceptance",
            selection=selection,
            attempt_id=attempt_id,
        )
        token = self._scope_var.set(scope)
        try:
            yield scope
        finally:
            self._scope_var.reset(token)

    @contextmanager
    def selection_scope(
        self, selection: BookmarkSelection
    ) -> Iterator[TaskScope]:
        """Scope reads to an already-resolved :class:`BookmarkSelection`."""

        scope = TaskScope(kind="selection", selection=selection)
        token = self._scope_var.set(scope)
        try:
            yield scope
        finally:
            self._scope_var.reset(token)
