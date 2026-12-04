"""Query facade for the on-call workflow.

The on-call operator only knows the original Taskiq task id.
:class:`ResumableTaskHandle` keeps the stock :class:`~taskiq.task.AsyncTaskiqTask`
entry exactly as-is (``is_ready`` / ``get_result`` / ``wait_result`` /
``get_progress``) and adds the resume side entry :meth:`resume` returning
the lease-fenced progress, sealed cursors and receipts.
"""

from typing import Any, Generic, TypeVar

from taskiq.resume.backend import FaultyLocalResultBackend
from taskiq.resume.ledger import ResumeLedger
from taskiq.resume.models import ResumeSnapshot
from taskiq.task import AsyncTaskiqTask

_ReturnType = TypeVar("_ReturnType")


class ResumeQuery:
    """Read-only access to resume state keyed by original task id."""

    def __init__(self, ledger: ResumeLedger) -> None:
        self.ledger = ledger

    async def snapshot(self, task_id: str) -> ResumeSnapshot:
        """Return the full resume snapshot for one original task id."""
        return await self.ledger.snapshot(task_id)

    async def phase(self, task_id: str) -> str:
        """Return the visible phase (terminal phases are sticky)."""
        return (await self.ledger.snapshot(task_id)).phase

    async def sealed_cursor(self, task_id: str, partition: str = "pages") -> int:
        """Return the explicit sealed cursor used to resume a partition."""
        return (await self.ledger.snapshot(task_id)).sealed_cursor(partition)


class ResumableTaskHandle(Generic[_ReturnType]):
    """Bundle the unchanged Taskiq result entry with the resume entry.

    Example::

        handle = ResumableTaskHandle(task_id, backend)
        result = await handle.get_result()          # ordinary entry
        view = await handle.resume()                # new resume side entry
    """

    def __init__(
        self,
        task_id: str,
        backend: FaultyLocalResultBackend,
        ledger: ResumeLedger | None = None,
        return_type: type[_ReturnType] | None = None,
    ) -> None:
        self.task_id = task_id
        self.backend = backend
        self.ledger = ledger or ResumeLedger(backend)
        self.resume_query = ResumeQuery(self.ledger)
        self._task: AsyncTaskiqTask[_ReturnType] = AsyncTaskiqTask(
            task_id=task_id,
            result_backend=backend,
            return_type=return_type,
        )

    async def is_ready(self) -> bool:
        """Delegate to the unchanged Taskiq readiness entry."""
        return await self._task.is_ready()

    async def get_result(
        self,
        with_logs: bool = False,
    ) -> Any:
        """Delegate to the unchanged Taskiq result fetch entry."""
        return await self._task.get_result(with_logs=with_logs)

    async def wait_result(
        self,
        check_interval: float = 0.2,
        timeout: float = -1.0,
        with_logs: bool = False,
    ) -> Any:
        """Delegate to the unchanged Taskiq wait-for-result entry."""
        return await self._task.wait_result(
            check_interval=check_interval,
            timeout=timeout,
            with_logs=with_logs,
        )

    async def get_progress(self) -> Any:
        """Delegate to the unchanged Taskiq progress entry."""
        return await self._task.get_progress()

    async def resume(self) -> ResumeSnapshot:
        """Fetch the lease-fenced resume progress and receipt snapshot."""
        return await self.resume_query.snapshot(self.task_id)

    async def sealed_cursor(self, partition: str = "pages") -> int:
        """Return the explicit sealed cursor for the given partition."""
        return await self.resume_query.sealed_cursor(self.task_id, partition)
