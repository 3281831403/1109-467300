# Copyright 2026 Julien Danjou
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Shared read budgets for batching source reads across retry controllers.

A :class:`ReadBudget` caps the number of *real* source reads that a batch may
perform, independently of how many retry attempts the participating
:class:`~tenacity.Retrying` / :class:`~tenacity.AsyncRetrying` controllers
would otherwise run. The same budget instance is passed explicitly to every
controller that takes part in the batch, so nested and concurrent entries all
settle against one auditable ledger.

Lifecycle of one billed attempt::

    reserve()            # a unit is promised; nothing has been read yet
        ... before hooks run, scheduling decisions may park here ...
    mark entered body    # the real source call is about to start
        ... body runs ...
    consume()            # success, failure or cancellation all cost the unit

A reservation whose body never starts is :meth:`ReadBudget.release`-ed back,
so a cancelled attempt can hand its unit to another attempt in the same
batch. Once a body has been entered, the unit is spent no matter how the body
ends.
"""

import asyncio
import contextlib
import sys
import threading
import typing as t
from dataclasses import dataclass

__all__ = [
    "BudgetExhausted",
    "ReadBudget",
]

# Outcomes recorded on the ledger when a billed body finishes.
OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"
OUTCOME_CANCELLED = "cancelled"

# Reasons recorded when a reservation request is turned down.
REASON_EXHAUSTED = "exhausted"
REASON_RESERVED = "reserved"


class BudgetExhausted(Exception):
    """Raised when a read reservation cannot be granted.

    The exception carries the :attr:`reason` why the request was rejected so
    callers (and the budget's audit report) can distinguish "every unit has
    been spent on real reads" from "every unit is currently reserved by
    attempts that have not started their source read yet".
    """

    def __init__(
        self,
        *,
        budget_name: str | None,
        owner: str,
        source: str,
        reason: str,
        remaining: int,
        capacity: int,
        open_reservations: int,
    ) -> None:
        self.budget_name = budget_name
        self.owner = owner
        self.source = source
        self.reason = reason
        self.remaining = remaining
        self.capacity = capacity
        self.open_reservations = open_reservations
        super().__init__(
            f"read budget {budget_name!r} rejected a reservation for "
            f"owner={owner!r} source={source!r}: {reason} "
            f"(capacity={capacity}, remaining={remaining}, "
            f"open_reservations={open_reservations})"
        )


@dataclass(slots=True)
class _Reservation:
    seq: int
    owner: str
    source: str


@dataclass(slots=True)
class _Usage:
    seq: int
    owner: str
    source: str
    outcome: str


@dataclass(slots=True)
class _Denial:
    seq: int
    owner: str
    source: str
    reason: str
    remaining: int
    capacity: int
    open_reservations: int


class ReadBudget:
    """A fixed-capacity ledger of real source reads for one batch.

    :param capacity: maximum number of real source reads allowed.
    :param name: optional identifier of the owning batch, used in reports and
        error messages ("额度所属").

    The object is safe to share between synchronous retry controllers and
    asyncio tasks. Reservation requests are serialised, so when several
    asyncio users race for the last unit exactly one wins and the losers are
    either denied (:class:`BudgetExhausted`) or, when they ask to wait, parked
    until a not-yet-entered reservation is released.
    """

    def __init__(self, capacity: int, *, name: str | None = None) -> None:
        if capacity < 0:
            raise ValueError("capacity must be non-negative")
        self.capacity = capacity
        self._name = name
        self._remaining = capacity
        self._lock = threading.RLock()
        self._async_lock = asyncio.Lock()
        self._reservations: dict[int, _Reservation] = {}
        self._usages: list[_Usage] = []
        self._denials: list[_Denial] = []
        self._waiters: set[asyncio.Event] = set()
        # Pulsed whenever a request registers as waiting, so coordinators can
        # block until the batch has pending reservation requests.
        self._waiter_added = asyncio.Event()
        self._next_seq = 0

    @property
    def name(self) -> str | None:
        """Name of the batch that owns this budget."""
        return self._name

    @property
    def remaining(self) -> int:
        """Units still available for new reservations."""
        with self._lock:
            return self._remaining

    @property
    def used(self) -> int:
        """Number of units already spent on entered bodies."""
        with self._lock:
            return len(self._usages)

    @property
    def open_reservations(self) -> int:
        """Number of units promised to attempts that have not entered a body."""
        with self._lock:
            return len(self._reservations)

    @property
    def waiting(self) -> int:
        """Number of async requests parked waiting for a returned unit."""
        with self._lock:
            return len(self._waiters)

    def report(self) -> dict[str, t.Any]:
        """Return a point-in-time, auditable snapshot of the ledger.

        The report groups entries by budget ownership (``name``/``capacity``),
        the users that actually spent units (``usages``) and every rejected
        request with its reason (``denials``). Open, not-yet-entered
        reservations are listed separately so released units can be traced.
        """
        with self._lock:
            return {
                "name": self._name,
                "capacity": self.capacity,
                "remaining": self._remaining,
                "used": len(self._usages),
                "waiting": len(self._waiters),
                "reservations": [
                    {
                        "seq": item.seq,
                        "owner": item.owner,
                        "source": item.source,
                    }
                    for item in self._reservations.values()
                ],
                "usages": [
                    {
                        "seq": item.seq,
                        "owner": item.owner,
                        "source": item.source,
                        "outcome": item.outcome,
                    }
                    for item in self._usages
                ],
                "denials": [
                    {
                        "seq": item.seq,
                        "owner": item.owner,
                        "source": item.source,
                        "reason": item.reason,
                        "remaining": item.remaining,
                        "capacity": item.capacity,
                        "open_reservations": item.open_reservations,
                    }
                    for item in self._denials
                ],
            }

    def _next_sequence_locked(self) -> int:
        self._next_seq += 1
        return self._next_seq

    def _try_reserve_locked(self, owner: str, source: str) -> int | None:
        """Grant a unit without recording anything, or return None."""
        if self._remaining <= 0:
            return None
        self._remaining -= 1
        seq = self._next_sequence_locked()
        self._reservations[seq] = _Reservation(seq=seq, owner=owner, source=source)
        return seq

    def _reserve_locked(self, owner: str, source: str) -> int:
        """Grant a unit or record a hard denial and raise.

        Used by callers that want an immediate answer; callers that opt into
        waiting park on :meth:`_try_reserve_locked` instead, so a request that
        is merely pending never shows up as a denial in the report.
        """
        seq = self._try_reserve_locked(owner, source)
        if seq is not None:
            return seq

        reason = REASON_RESERVED if self._reservations else REASON_EXHAUSTED
        denial = _Denial(
            seq=self._next_sequence_locked(),
            owner=owner,
            source=source,
            reason=reason,
            remaining=self._remaining,
            capacity=self.capacity,
            open_reservations=len(self._reservations),
        )
        self._denials.append(denial)
        raise BudgetExhausted(
            budget_name=self._name,
            owner=owner,
            source=source,
            reason=reason,
            remaining=self._remaining,
            capacity=self.capacity,
            open_reservations=len(self._reservations),
        )

    def _release_locked(self, seq: int) -> None:
        reservation = self._reservations.pop(seq, None)
        if reservation is None:
            return
        self._remaining += 1
        # Wake every parked request; each re-checks availability under the
        # lock, so only one can actually claim the returned unit.
        for waiter in self._waiters:
            waiter.set()

    def _consume_locked(self, seq: int, outcome: str) -> None:
        reservation = self._reservations.pop(seq, None)
        if reservation is None:
            return
        self._usages.append(
            _Usage(
                seq=reservation.seq,
                owner=reservation.owner,
                source=reservation.source,
                outcome=outcome,
            )
        )

    def reserve(self, *, owner: str, source: str) -> int:
        """Promise one unit to ``owner`` or raise :class:`BudgetExhausted`.

        The unit stays booked as an open reservation until :meth:`consume` or
        :meth:`release` is called with the returned sequence number.
        """
        with self._lock:
            return self._reserve_locked(owner, source)

    async def areserve(self, *, owner: str, source: str, wait: bool = False) -> int:
        """Async variant of :meth:`reserve`.

        When ``wait`` is true and no unit is available, park on a per-caller
        event until a not-yet-entered reservation is released, then try
        again. When false, raise :class:`BudgetExhausted` immediately.
        Cancellation while parked propagates normally: no reservation has
        been taken, so the caller simply unregisters its waiter.
        """
        if not wait:
            async with self._async_lock:
                with self._lock:
                    return self._reserve_locked(owner, source)

        waiter: asyncio.Event | None = None
        while True:
            async with self._async_lock:
                with self._lock:
                    seq = self._try_reserve_locked(owner, source)
                    if seq is not None:
                        if waiter is not None:
                            # The parked request is taking a unit now; stop
                            # tracking it as waiting.
                            self._waiters.discard(waiter)
                        return seq
                    if waiter is None:
                        waiter = asyncio.Event()
                        self._waiters.add(waiter)
                        self._waiter_added.set()
            try:
                await waiter.wait()
            except BaseException:
                with self._lock:
                    self._waiters.discard(waiter)
                raise
            waiter.clear()

    async def wait_until_waiting(self) -> None:
        """Block until at least one request is parked waiting for a unit.

        Coordinators use this instead of polling :attr:`waiting` in a loop.
        """
        self._waiter_added.clear()
        while not self.waiting:
            await self._waiter_added.wait()
            # Clear only after being woken so a registration that races the
            # loop condition can never be lost.
            self._waiter_added.clear()

    def release(self, seq: int) -> None:
        """Return a reservation whose body was never entered."""
        with self._lock:
            self._release_locked(seq)

    def consume(self, seq: int, *, outcome: str = OUTCOME_SUCCESS) -> None:
        """Book a reservation as spent, whatever the body's outcome was."""
        with self._lock:
            self._consume_locked(seq, outcome)

    @contextlib.contextmanager
    def charge(self, *, owner: str, source: str) -> t.Iterator[int]:
        """Context manager covering a synchronous billed body."""
        seq = self.reserve(owner=owner, source=source)
        try:
            yield seq
        except BaseException:
            exc = sys.exc_info()[1]
            outcome = (
                OUTCOME_CANCELLED if not isinstance(exc, Exception) else OUTCOME_FAILURE
            )
            self.consume(seq, outcome=outcome)
            raise
        else:
            self.consume(seq, outcome=OUTCOME_SUCCESS)

    @contextlib.asynccontextmanager
    async def acharge(self, *, owner: str, source: str) -> t.AsyncIterator[int]:
        """Context manager covering an async billed body."""
        seq = await self.areserve(owner=owner, source=source)
        try:
            yield seq
        except BaseException as exc:
            outcome = (
                OUTCOME_CANCELLED
                if isinstance(exc, asyncio.CancelledError)
                else OUTCOME_FAILURE
            )
            self.consume(seq, outcome=outcome)
            raise
        else:
            self.consume(seq, outcome=OUTCOME_SUCCESS)
