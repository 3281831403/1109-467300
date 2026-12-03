"""Async task-scoped bookmark manager.

Async mirror of :class:`neo4j.archive_bookmarks.manager.TaskScopedBookmarkManager`
implementing :class:`neo4j.api.AsyncBookmarkManager`.  The task-scope context
managers are synchronous (they only set a :class:`contextvars.ContextVar`), so
they can wrap ``async with``-style session work without any event-loop change.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from .._async.bookmark_manager import AsyncNeo4jBookmarkManager
from ..api import AsyncBookmarkManager
from .compaction import ProofRegistry
from .flow import AcceptancePlanner, FlowTask, TaskDependency
from .ledger import CommitLedger, stable_attempt_id
from .manager import TaskScope, _normalize_initial_bookmarks
from .model import BookmarkSelection


class AsyncTaskScopedBookmarkManager(AsyncBookmarkManager):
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
        self._global = AsyncNeo4jBookmarkManager(
            initial_bookmarks=_normalize_initial_bookmarks(initial_bookmarks)
            if initial_bookmarks is not None
            else None,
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
            "neo4j_async_archive_task_scope", default=None
        )

    @property
    def ledger(self) -> CommitLedger:
        return self._ledger

    @property
    def planner(self) -> AcceptancePlanner:
        return self._planner

    @property
    def global_manager(self) -> AsyncNeo4jBookmarkManager:
        return self._global

    async def get_bookmarks(self) -> set[str]:
        scope = self._scope_var.get()
        if scope is None:
            return await self._global.get_bookmarks()
        raw = set(scope.selection.raw_values())
        scope.note_wire(raw)
        return raw

    async def update_bookmarks(
        self,
        previous_bookmarks,
        new_bookmarks,
    ) -> None:
        scope = self._scope_var.get()
        await self._global.update_bookmarks(previous_bookmarks, new_bookmarks)
        if scope is not None:
            scope.note_update(tuple(previous_bookmarks), tuple(new_bookmarks))

    def current_scope(self) -> TaskScope | None:
        return self._scope_var.get()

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
        selection = self._planner.acceptance_for_commit(
            attempt_id, proofs=proofs
        )
        scope = TaskScope(
            kind="acceptance", selection=selection, attempt_id=attempt_id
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
        scope = TaskScope(kind="selection", selection=selection)
        token = self._scope_var.set(scope)
        try:
            yield scope
        finally:
            self._scope_var.reset(token)
