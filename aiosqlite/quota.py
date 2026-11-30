# Copyright Amethyst Reese
# Licensed under the MIT license

"""
Cooperative SQLite execution-step budgets.

A budget lets a long-running read (for example a quality-control spot check
that pulls rows in repeated ``fetchmany`` batches) claim a cumulative cap on
the number of SQLite virtual-machine steps it may take.  Budgets are scoped
to a single :class:`~aiosqlite.Connection`, so the shared read connection used
by several concurrent checks can keep the limits of each check apart.

Three distinct outcomes can stop a budgeted operation, and each keeps its own
:class:`StopReason`:

``callback``
    A pre-existing :meth:`Connection.set_progress_handler
    <aiosqlite.Connection.set_progress_handler>` callback asked SQLite to
    abort.  Installing a budget never removes or silences that callback.

``budget``
    The cumulative step limit was reached.  Rows already handed back to the
    caller stay taken; the remaining allowance simply belongs to whoever runs
    next on the same connection.

``cancelled``
    The caller revoked the budget with :meth:`StepBudget.cancel` before the
    operation finished.  Cancellation is cooperative: when the worker thread
    has already moved on to an unrelated statement, that statement is never
    interrupted.
"""

import enum
import itertools
import sqlite3
from typing import Any, Callable, Optional

__all__ = [
    "StepBudget",
    "StepBudgetError",
    "StepBudgetExceeded",
    "StepBudgetCancelled",
    "StepBudgetRegistry",
    "StopReason",
]


class StopReason(enum.Enum):
    """Why a budgeted SQLite operation was stopped."""

    callback = "callback"
    budget = "budget"
    cancelled = "cancelled"


class StepBudgetError(sqlite3.OperationalError):
    """Raised when a budgeted SQLite operation is stopped early.

    Subclasses :class:`sqlite3.OperationalError` because SQLite itself reports
    an interrupted statement as ``OperationalError("interrupted")``; callers
    that only catch the standard library type keep working.  The concrete
    :class:`StopReason` is available on :attr:`reason`.
    """

    def __init__(self, budget: "StepBudget", reason: StopReason) -> None:
        super().__init__("interrupted")
        self._budget = budget
        self._reason = reason
        self._budget_id = budget.id
        self._limit = budget.limit
        self._steps_used = budget.steps_used
        self._rows_delivered = budget.rows_delivered
        self._cursor = budget.active_cursor

    @property
    def budget(self) -> "StepBudget":
        """The budget that was active when the operation stopped."""
        return self._budget

    @property
    def reason(self) -> StopReason:
        """The concrete stop reason."""
        return self._reason

    @property
    def budget_id(self) -> int:
        return self._budget_id

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def steps_used(self) -> int:
        """Steps already charged when the operation stopped."""
        return self._steps_used

    @property
    def rows_delivered(self) -> int:
        """Rows permanently handed to the caller before stopping."""
        return self._rows_delivered

    @property
    def cursor(self) -> Any:
        """The cursor reported by the round that stopped, if any."""
        return self._cursor


class StepBudgetExceeded(StepBudgetError):
    """The cumulative execution-step cap was reached."""

    def __init__(self, budget: "StepBudget") -> None:
        super().__init__(budget, StopReason.budget)


class StepBudgetCancelled(StepBudgetError):
    """The budget was revoked by the caller before completion."""

    def __init__(self, budget: "StepBudget") -> None:
        super().__init__(budget, StopReason.cancelled)


class StepBudget:
    """A cumulative SQLite execution-step budget for one connection.

    A budget is created with :meth:`Connection.create_step_budget
    <aiosqlite.Connection.create_step_budget>` and passed to read operations
    through the ``budget`` parameter.  The same budget can be attached to many
    operations over time; its counters only ever move forward, so a spot check
    split across several ``fetchmany`` calls gets one cumulative cap from the
    moment execution starts.

    Accounting fields are only touched from the connection's worker thread;
    :meth:`cancel` is a single flag flip safe to call from the event loop
    thread.
    """

    _id_counter = itertools.count(1)

    def __init__(
        self,
        limit: int,
        progress_handler: Optional[Callable[[], Optional[int]]] = None,
        progress_interval: int = 1,
    ) -> None:
        if limit <= 0:
            raise ValueError("step budget limit must be a positive integer")

        self._id = next(self._id_counter)
        self._limit = limit
        self._steps_used = 0
        self._rows_delivered = 0
        self._cancelled = False
        self._stop_reason: Optional[StopReason] = None
        self._progress_handler = progress_handler
        self._progress_interval = progress_interval
        self._cadence = 0
        self._active_cursor: Any = None

    @property
    def id(self) -> int:
        """Unique id, usable to tell which budget owns the next limit."""
        return self._id

    @property
    def limit(self) -> int:
        """The cumulative execution-step cap given at creation."""
        return self._limit

    @property
    def steps_used(self) -> int:
        """SQLite steps charged to this budget so far."""
        return self._steps_used

    @property
    def rows_delivered(self) -> int:
        """Rows permanently handed to the caller while budgeted."""
        return self._rows_delivered

    @property
    def remaining(self) -> int:
        """Steps still available before the cumulative cap is hit."""
        return max(0, self._limit - self._steps_used)

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def stop_reason(self) -> Optional[StopReason]:
        """Why the budget stopped, or ``None`` while it is still active."""
        return self._stop_reason

    @property
    def active_cursor(self) -> Any:
        """The cursor reported by the currently running budgeted round."""
        return self._active_cursor

    def set_active_cursor(self, cursor: Any) -> None:
        self._active_cursor = cursor

    def attach_progress_handler(
        self,
        handler: Optional[Callable[[], Optional[int]]],
        interval: int,
    ) -> None:
        """Bind the connection's current business handler for the next round.

        Refreshed before every budgeted operation so a handler installed after
        the budget was created still gets consulted, at its own cadence.
        """
        self._progress_handler = handler
        self._progress_interval = max(1, interval)
        self._cadence = 0

    def cancel(self) -> None:
        """Revoke the budget.

        Safe to call at any time, including before the worker thread has
        started the operation or after it has already released the queue head.
        A cancellation only interrupts statements that are still running under
        this budget; statements scheduled behind them run untouched.
        """
        self._cancelled = True

    def record_rows(self, count: int) -> None:
        if count > 0:
            self._rows_delivered += count

    def _charge_step(self) -> int:
        """Progress-handler entry point running on the worker thread.

        Returns a non-zero value to make SQLite abort the current statement.
        Any exception raised from a progress handler is translated by pysqlite
        into a plain ``OperationalError("interrupted")``, so the concrete
        outcome is recorded on the budget first and re-raised by the calling
        operation instead.
        """
        self._steps_used += 1
        self._cadence += 1

        if self._progress_handler is not None:
            if self._cadence >= self._progress_interval:
                self._cadence = 0
                result = self._progress_handler()
                if result:
                    self._finish(StopReason.callback)
                    return 1

        if self._cancelled:
            self._finish(StopReason.cancelled)
            return 1

        if self._steps_used >= self._limit:
            self._finish(StopReason.budget)
            return 1

        return 0

    def _finish(self, reason: StopReason) -> None:
        if self._stop_reason is None:
            self._stop_reason = reason

    def _make_exception(self) -> StepBudgetError:
        if self._stop_reason is StopReason.cancelled:
            return StepBudgetCancelled(self)
        if self._stop_reason is StopReason.budget:
            return StepBudgetExceeded(self)
        return StepBudgetError(self, StopReason.callback)


class StepBudgetRegistry:
    """Tracks the live budgets of one connection."""

    def __init__(self) -> None:
        self._budgets: list[StepBudget] = []

    def add(self, budget: StepBudget) -> None:
        self._budgets.append(budget)

    def discard(self, budget: StepBudget) -> None:
        try:
            self._budgets.remove(budget)
        except ValueError:
            pass

    def get(self, budget_id: int) -> Optional[StepBudget]:
        for budget in self._budgets:
            if budget.id == budget_id:
                return budget
        return None

    def all(self) -> list[StepBudget]:
        return list(self._budgets)
