"""Local result-backend double with concurrency control and fault hooks.

``FaultyLocalResultBackend`` is a drop-in :class:`AsyncResultBackend`
implementation for tests and local reproductions. It keeps the ordinary
Taskiq result/progress stores with the same semantics as
:class:`taskiq.brokers.inmemory_broker.InmemoryResultBackend`, and
additionally hosts the :mod:`taskiq.resume.models` ledger state behind
per-task asyncio locks.

Fault behavior is entirely scripted through :class:`FaultController`, so
the same backend can simulate a crashed final publication, a blocked
page publish, or delayed writes.
"""

import asyncio
from typing import Any

from taskiq.abc.result_backend import AsyncResultBackend
from taskiq.depends.progress_tracker import TaskProgress
from taskiq.result import TaskiqResult
from taskiq.resume.faults import FaultController
from taskiq.resume.models import ResumeTaskState


class FaultyLocalResultBackend(AsyncResultBackend[Any]):
    """In-memory result backend double with locks and fault injection."""

    def __init__(self, faults: FaultController | None = None) -> None:
        self.faults = faults or FaultController()
        # Ordinary Taskiq query-entry stores.
        self.results: dict[str, TaskiqResult[Any]] = {}
        self.progress: dict[str, TaskProgress[Any]] = {}
        # Resume ledger state keyed by the original task id.
        self._resume_states: dict[str, ResumeTaskState] = {}
        self._task_locks: dict[str, asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()
        self._store_lock = asyncio.Lock()

    async def set_result(self, task_id: str, result: TaskiqResult[Any]) -> None:
        """Store the final Taskiq result (common result-query entry)."""
        await self.faults.check("backend.set_result")
        async with self._store_lock:
            self.results[task_id] = result

    async def is_result_ready(self, task_id: str) -> bool:
        """Return whether a final Taskiq result is stored for the task."""
        await self.faults.check("backend.is_result_ready")
        async with self._store_lock:
            return task_id in self.results

    async def get_result(
        self,
        task_id: str,
        with_logs: bool = False,
    ) -> TaskiqResult[Any]:
        """Fetch the stored Taskiq result; raises ``KeyError`` if absent."""
        await self.faults.check("backend.get_result")
        async with self._store_lock:
            return self.results[task_id]

    async def set_progress(
        self,
        task_id: str,
        progress: TaskProgress[Any],
    ) -> None:
        """Store ordinary Taskiq progress via the standard entry."""
        await self.faults.check("backend.set_progress")
        async with self._store_lock:
            self.progress[task_id] = progress

    async def get_progress(
        self,
        task_id: str,
    ) -> TaskProgress[Any] | None:
        """Fetch ordinary Taskiq progress via the standard entry."""
        async with self._store_lock:
            return self.progress.get(task_id)

    async def task_lock(self, task_id: str) -> asyncio.Lock:
        """Return the per-task lock serializing ledger read-modify-write."""
        async with self._locks_guard:
            lock = self._task_locks.get(task_id)
            if lock is None:
                lock = asyncio.Lock()
                self._task_locks[task_id] = lock
            return lock

    def ensure_resume_state(self, task_id: str) -> ResumeTaskState:
        """Get or create the mutable resume state for a task id."""
        state = self._resume_states.get(task_id)
        if state is None:
            state = ResumeTaskState(task_id=task_id)
            self._resume_states[task_id] = state
        return state

    def peek_resume_state(self, task_id: str) -> ResumeTaskState | None:
        """Return resume state without creating it."""
        return self._resume_states.get(task_id)

    def known_task_ids(self) -> list[str]:
        """List every original task id that has ledger or result data."""
        ids = set(self._resume_states) | set(self.results) | set(self.progress)
        return sorted(ids)
