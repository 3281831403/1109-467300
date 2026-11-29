# Copyright 2026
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

"""Cross-process handover and takeover for retry runs.

A collection run (one logical read sequence against a supplier partition,
identified by ``run_id``) may outlive the process driving it: the on-duty
process can hand the run over while a confirmed failure is being waited on and
before the next read has been issued. A new process then takes over using:

* the :class:`Handover` record left by the previous process,
* the plan credentials registered with the scheduler (:class:`SchedulePlan`),
* the source-side read registry (:class:`ReadRegistry`) that looks up the real
  receipt of any read by ``(run_id, read_number)``, and
* the downtime confirmed by the on-duty operator.

Every remedial read keeps the read sequence number of the original run. The
source guarantees that re-submitting the same number performs at most one
physical read, and the registry distinguishes a read that was never accepted,
one accepted but with no result yet, a completed one, and a temporary
inability to answer.

Waiting credentials registered in a handover are bound to the exact failure
receipt and drawn sample of this run. A wait carried over from another
handover -- even one with the same partition, read number and error code -- is
reported as :class:`PlanMismatch`; in that case the engine neither waits, nor
queries later reads, nor issues any request.

All engine time is origin-relative seconds (seconds since the run began). A
fresh run anchors its clock at zero; a takeover anchors it at
``handover.created_at + downtime`` because monotonic clocks are not shared
across processes.
"""

import dataclasses
import enum
import inspect
import sys
import time
import typing as t
import uuid

from tenacity import (
    DoAttempt,
    DoSleep,
    Future,
    RetryCallState,
    _utils,
    after_nothing,
    before_nothing,
)

if t.TYPE_CHECKING:
    from tenacity import BaseRetrying

T = t.TypeVar("T")

#: Sentinel signalling "never accepted and the deadline has passed", i.e. the
#: run must settle on its last real failure without issuing another read.
_SETTLE = object()


class ReadStatus(enum.Enum):
    """Lifecycle state of a read known to the source registry."""

    #: The registry cannot answer right now (transient communication problem).
    UNKNOWN = "unknown"
    #: The source never accepted a read with this sequence number.
    NEVER_ACCEPTED = "never_accepted"
    #: The source accepted the read but it has not produced a result yet.
    PENDING = "pending"
    #: The read has a terminal result or failure.
    COMPLETED = "completed"


class ReadOutcome(enum.Enum):
    """Terminal outcome of a completed read."""

    SUCCESS = "success"
    FAILURE = "failure"


class PlanMismatch(Exception):
    """Raised when a handover does not match the registered plan.

    Raised before any waiting, registry query or request so that a foreign wait
    credential can never drive this run.
    """


class HandoverFailure(Exception):
    """Failure replayed in a takeover process from a handover record.

    The original exception usually cannot cross a process boundary, so only its
    :attr:`code` survives. The exception still carries ``code`` like the domain
    failures of the collection client, keeping code-based retry predicates
    working after takeover.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclasses.dataclass(frozen=True, slots=True)
class FailureReceipt:
    """Confirmed failure of a read.

    :param code: supplier error code, e.g. ``"INDEX_PENDING"``.
    :param attempt: read / attempt sequence number within the run.
    :param elapsed: origin-relative timestamp at which the failure was seen.
    :param exception: original exception, when the handover stays in process.
    """

    code: str
    attempt: int
    elapsed: float
    exception: BaseException | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class RegisteredWait:
    """A wait drawn and registered for a confirmed failure of this run."""

    #: Attempt whose failure triggered the wait.
    after_attempt: int
    #: Error code of the triggering failure receipt.
    failure_code: str
    #: Seconds to wait, as drawn for this run.
    seconds: float
    #: The drawn sample / nonce. Two handovers may share partition, read number
    #: and error code but never this credential.
    sample: t.Any


@dataclasses.dataclass(frozen=True, slots=True)
class ReadReceipt:
    """Receipt returned by ``ReadRegistry.look_up_read``."""

    status: ReadStatus
    outcome: ReadOutcome | None = None
    result: t.Any = None
    failure: FailureReceipt | None = None

    @classmethod
    def unknown(cls) -> "ReadReceipt":
        return cls(status=ReadStatus.UNKNOWN)

    @classmethod
    def never_accepted(cls) -> "ReadReceipt":
        return cls(status=ReadStatus.NEVER_ACCEPTED)

    @classmethod
    def pending(cls) -> "ReadReceipt":
        return cls(status=ReadStatus.PENDING)

    @classmethod
    def completed_success(cls, result: t.Any) -> "ReadReceipt":
        return cls(
            status=ReadStatus.COMPLETED, outcome=ReadOutcome.SUCCESS, result=result
        )

    @classmethod
    def completed_failure(cls, failure: FailureReceipt) -> "ReadReceipt":
        return cls(
            status=ReadStatus.COMPLETED, outcome=ReadOutcome.FAILURE, failure=failure
        )


class ReadRegistry(t.Protocol):
    """Synchronous source-side lookup of read receipts."""

    def look_up_read(self, run_id: str, read_number: int) -> ReadReceipt: ...


class AsyncReadRegistry(t.Protocol):
    """Asynchronous source-side lookup of read receipts."""

    async def look_up_read(self, run_id: str, read_number: int) -> ReadReceipt: ...


@dataclasses.dataclass(frozen=True, slots=True)
class SchedulePlan:
    """Plan credentials registered with the scheduler for a run.

    A takeover cross-checks the handover against this plan: the identity, the
    plan token and every registered wait (including its drawn sample) must
    match, otherwise a :class:`PlanMismatch` is raised.
    """

    run_id: str
    partition: str
    plan_token: str
    waits: tuple[RegisteredWait, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class CommittedOutcome:
    """A read outcome confirmed and owned by the run."""

    attempt: int
    elapsed: float
    failure_code: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class Handover:
    """Record handed from one on-duty process to the next.

    All timestamps are origin-relative seconds.
    """

    run_id: str
    partition: str
    plan_token: str
    created_at: float
    deadline: float
    max_attempts: int | None
    downtime: float
    first_failure: FailureReceipt
    committed: tuple[CommittedOutcome, ...]
    waits: tuple[RegisteredWait, ...]
    #: Read issued by the previous process that died before its response.
    in_flight: int | None = None

    def to_dict(self) -> dict[str, t.Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, t.Any]) -> "Handover":
        data = dict(data)
        data["first_failure"] = FailureReceipt(**data["first_failure"])
        data["committed"] = tuple(CommittedOutcome(**c) for c in data["committed"])
        data["waits"] = tuple(RegisteredWait(**w) for w in data["waits"])
        return cls(**data)


def failure_code_of(exception: BaseException) -> str:
    """Return the supplier error code carried by an exception.

    Domain failures expose a ``code`` attribute; exceptions without one are
    identified by their class name.
    """
    code = getattr(exception, "code", None)
    if code is not None:
        return str(code)
    return exception.__class__.__name__


class _ReplayedWait:
    """Wait strategy reusing registered draws before drawing new ones."""

    def __init__(
        self,
        original: t.Any,
        recorded: dict[tuple[int, str], RegisteredWait],
        on_new: t.Callable[[RegisteredWait], None],
    ) -> None:
        self._original = original
        self._recorded = recorded
        self._on_new = on_new

    def __call__(self, retry_state: RetryCallState) -> float:
        outcome = retry_state.outcome
        exception = (
            outcome.exception() if outcome is not None and outcome.failed else None
        )
        if exception is not None:
            key = (retry_state.attempt_number, failure_code_of(exception))
            registered = self._recorded.get(key)
            if registered is not None:
                # The draw already happened in this run: never draw again.
                return registered.seconds
        seconds = float(self._original(retry_state))
        if exception is not None:
            drawn = RegisteredWait(
                after_attempt=retry_state.attempt_number,
                failure_code=failure_code_of(exception),
                seconds=seconds,
                # A unique nonce, distinct from the duration itself: two runs may
                # draw the same backoff but never the same credential.
                sample=uuid.uuid4().hex,
            )
            self._recorded[(drawn.after_attempt, drawn.failure_code)] = drawn
            self._on_new(drawn)
        return seconds


def _guarded(callback: t.Any, done: set[int]) -> t.Any:
    """Wrap a callback so each attempt number is notified at most once."""
    if callback is None:
        return None

    def wrapped(retry_state: RetryCallState) -> t.Any:
        number = retry_state.attempt_number
        if number in done:
            return None
        done.add(number)
        return callback(retry_state)

    return wrapped


class _ReplayedRetry:
    """Retry policy honoring decisions already made before a handover.

    A :class:`HandoverFailure` only ever represents a failure the original run
    had already decided to continue -- it either carries a registered wait or
    its read was already issued -- so it is always retried, even though the
    replayed exception type no longer matches the business predicate. The stop
    strategy still enforces the attempt cap. Other outcomes are delegated to the
    original retry strategy.
    """

    def __init__(self, original: t.Any) -> None:
        self._original = original

    def __call__(self, retry_state: RetryCallState) -> bool:
        outcome = retry_state.outcome
        if (
            outcome is not None
            and outcome.failed
            and isinstance(outcome.exception(), HandoverFailure)
        ):
            return True
        return bool(self._original(retry_state))


@dataclasses.dataclass(slots=True)
class _RunConfig:
    run_id: str
    partition: str
    plan_token: str
    deadline: float
    max_attempts: int | None


class _BaseHandoverEngine:
    """Shared bookkeeping and drive loop for the sync and async engines."""

    def __init__(
        self,
        retrying: "BaseRetrying",
        *,
        registry: t.Any,
        schedule: SchedulePlan | None = None,
        poll_interval: float = 0.01,
        clock: t.Callable[[], float] = time.monotonic,
        on_dispatch: t.Callable[[int], t.Any] | None = None,
    ) -> None:
        self._retrying = retrying
        self._registry = registry
        self._schedule = schedule
        self._poll_interval = poll_interval
        self._clock = clock
        self._on_dispatch = on_dispatch
        self._offset = 0.0
        self._recorded_waits: dict[tuple[int, str], RegisteredWait] = {}
        self._history: list[CommittedOutcome] = []
        self._before_done: set[int] = set()
        self._after_done: set[int] = set()
        self._sleep_done: set[int] = set()
        self._in_flight: int | None = None
        self._read_number = 0
        self._config: _RunConfig | None = None
        self._handover: Handover | None = None

    # -- clock -------------------------------------------------------------
    def anchor_fresh(self) -> None:
        self._offset = -self._clock()

    def anchor_takeover(self, handover: Handover, downtime: float) -> None:
        self._offset = handover.created_at + downtime - self._clock()

    def _now(self) -> float:
        return self._clock() + self._offset

    @property
    def read_number(self) -> int:
        """Sequence number of the read currently being driven."""
        return self._read_number

    @property
    def handover(self) -> Handover | None:
        return self._handover

    # -- plan validation ---------------------------------------------------
    def _validate(self, handover: Handover) -> None:
        schedule = self._schedule
        if schedule is None:
            return
        if (
            handover.run_id != schedule.run_id
            or handover.partition != schedule.partition
        ):
            raise PlanMismatch(
                "handover run/partition does not match the scheduled plan"
            )
        if handover.plan_token != schedule.plan_token:
            raise PlanMismatch(
                f"plan token {handover.plan_token!r} does not match registered "
                f"{schedule.plan_token!r}"
            )
        committed = {c.attempt: c for c in handover.committed}
        registered = {(w.after_attempt, w.failure_code): w for w in schedule.waits}
        for wait in handover.waits:
            owner = committed.get(wait.after_attempt)
            if owner is None or owner.failure_code != wait.failure_code:
                raise PlanMismatch(
                    f"wait for attempt {wait.after_attempt} is not bound to its "
                    "confirmed failure receipt"
                )
            expected = registered.get((wait.after_attempt, wait.failure_code))
            if expected is None or expected.sample != wait.sample:
                raise PlanMismatch(
                    f"wait sample for attempt {wait.after_attempt}/"
                    f"{wait.failure_code!r} was never registered for this run"
                )

    # -- engine construction ----------------------------------------------
    def _record_wait(self, drawn: RegisteredWait) -> None:
        self._recorded_waits.setdefault(
            (drawn.after_attempt, drawn.failure_code), drawn
        )

    def _replica(self) -> "BaseRetrying":
        replay = _ReplayedWait(
            self._retrying.wait, self._recorded_waits, self._record_wait
        )
        before = _guarded(self._retrying.before, self._before_done)
        after = _guarded(self._retrying.after, self._after_done)
        before_sleep = _guarded(self._retrying.before_sleep, self._sleep_done)
        return self._retrying.copy(
            wait=replay,
            retry=_ReplayedRetry(self._retrying.retry),
            before=before or before_nothing,
            after=after or after_nothing,
            before_sleep=before_sleep,
        )

    def _new_state(
        self,
        replica: "BaseRetrying",
        fn: t.Any,
        args: tuple[t.Any, ...],
        kwargs: dict[str, t.Any],
    ) -> RetryCallState:
        replica.begin()
        state = RetryCallState(replica, fn=fn, args=args, kwargs=kwargs)
        state.start_time = 0.0
        return state

    def _load_handover(self, handover: Handover) -> None:
        """Populate bookkeeping before the replica (and its guards) is built."""
        for wait in handover.waits:
            self._recorded_waits[(wait.after_attempt, wait.failure_code)] = wait
        self._history = list(handover.committed)
        committed_numbers = {c.attempt for c in handover.committed}
        self._after_done = set(committed_numbers)
        self._sleep_done = set(committed_numbers)
        self._before_done = set(committed_numbers)
        if handover.in_flight is not None:
            # Its `before` notification already ran in the previous process.
            self._before_done.add(handover.in_flight)

    def _reconstruct(
        self,
        replica: "BaseRetrying",
        fn: t.Any,
        handover: Handover,
        args: tuple[t.Any, ...],
        kwargs: dict[str, t.Any],
    ) -> RetryCallState:
        replica.begin()
        state = RetryCallState(replica, fn=fn, args=args, kwargs=kwargs)
        state.start_time = 0.0
        last = handover.committed[-1]
        state.attempt_number = last.attempt
        state.outcome = self._failed_future(handover, last.attempt, last.failure_code)
        state.outcome_timestamp = last.elapsed

        if handover.in_flight is not None:
            # The backoff already elapsed and the read was issued: skip straight
            # to that read number with no outcome and no further waiting.
            state.attempt_number = handover.in_flight
            state.outcome = None
            state.outcome_timestamp = None
        return state

    def _failed_future(
        self, handover: Handover, attempt: int, code: str | None
    ) -> Future:
        exception: BaseException
        if (
            handover.first_failure.attempt == attempt
            and handover.first_failure.exception is not None
        ):
            exception = handover.first_failure.exception
        else:
            exception = HandoverFailure(code or "UNKNOWN")
        return Future.construct(attempt, exception, True)

    # -- history / handover snapshot --------------------------------------
    def _commit(self, state: RetryCallState) -> None:
        outcome = state.outcome
        exception = (
            outcome.exception() if outcome is not None and outcome.failed else None
        )
        code = failure_code_of(exception) if exception is not None else None
        entry = CommittedOutcome(
            attempt=state.attempt_number,
            elapsed=state.outcome_timestamp or self._now(),
            failure_code=code,
        )
        if self._history and self._history[-1].attempt == entry.attempt:
            self._history[-1] = entry
        else:
            self._history.append(entry)

    def _snapshot(self, downtime: float) -> Handover:
        config = t.cast("_RunConfig", self._config)
        first = next(c for c in self._history if c.failure_code is not None)
        receipt = FailureReceipt(
            code=first.failure_code or "UNKNOWN",
            attempt=first.attempt,
            elapsed=first.elapsed,
        )
        return Handover(
            run_id=config.run_id,
            partition=config.partition,
            plan_token=config.plan_token,
            created_at=self._now(),
            deadline=config.deadline,
            max_attempts=config.max_attempts,
            downtime=downtime,
            first_failure=receipt,
            committed=tuple(self._history),
            waits=tuple(self._recorded_waits.values()),
            in_flight=self._in_flight,
        )

    # -- exhaustion --------------------------------------------------------
    def _prepare_exhaust(self, state: RetryCallState) -> RetryCallState:
        # Settle on the last *real* confirmed failure, never on a read that was
        # not accepted.
        last = next(c for c in reversed(self._history) if c.failure_code is not None)
        state.attempt_number = last.attempt
        state.outcome = Future.construct(
            last.attempt, HandoverFailure(last.failure_code or "UNKNOWN"), True
        )
        state.outcome_timestamp = last.elapsed
        return state

    def _exhaust(self, state: RetryCallState) -> t.Any:
        self._prepare_exhaust(state)
        callback = self._retrying.retry_error_callback
        if callback is not None:
            return callback(state)
        error = self._retrying.retry_error_cls(t.cast("Future", state.outcome))
        if self._retrying.reraise:
            error.reraise()
        raise error

    def _update_handover(self, downtime: float) -> None:
        # A handover only exists once a confirmed failure is being waited on.
        if any(c.failure_code is not None for c in self._history):
            self._handover = self._snapshot(downtime)

    def _remaining_sleep(self, state: RetryCallState) -> float:
        due = (state.outcome_timestamp or 0.0) + state.upcoming_sleep
        return max(0.0, due - self._now())

    def _stamp(self, state: RetryCallState) -> None:
        # set_result/set_exception stamp wall monotonic time; the engine keeps
        # origin-relative time, so re-stamp in the run's own frame.
        state.outcome_timestamp = self._now()

    def _recovery_failure_state(
        self,
        handover: Handover,
        read_number: int,
        code: str,
        elapsed: float | None = None,
    ) -> RetryCallState:
        when = self._now() if elapsed is None else elapsed
        state = RetryCallState(self._retrying, fn=None, args=(), kwargs={})
        state.start_time = 0.0
        state.attempt_number = read_number
        state.outcome = Future.construct(read_number, HandoverFailure(code), True)
        state.outcome_timestamp = when
        self._commit(state)
        return state

    def _configure(
        self,
        run_id: str,
        partition: str,
        plan_token: str,
        deadline: float,
        max_attempts: int | None,
    ) -> None:
        self._config = _RunConfig(run_id, partition, plan_token, deadline, max_attempts)


class HandoverEngine(_BaseHandoverEngine):
    """Drives a synchronous :class:`~tenacity.Retrying` run across processes."""

    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._retrying.sleep(seconds)

    def _lookup(self, read_number: int) -> ReadReceipt:
        config = t.cast("_RunConfig", self._config)
        try:
            receipt = self._registry.look_up_read(config.run_id, read_number)
        except Exception:
            # Communication trouble is polled on, never treated as a read.
            return ReadReceipt.unknown()
        return t.cast("ReadReceipt", receipt)

    def _recover_in_flight(
        self, handover: Handover, read_number: int
    ) -> tuple[RetryCallState | None, t.Any]:
        while True:
            receipt = self._lookup(read_number)
            if receipt.status in (ReadStatus.UNKNOWN, ReadStatus.PENDING):
                self._sleep(self._poll_interval)
                continue
            if receipt.status == ReadStatus.NEVER_ACCEPTED:
                if self._now() >= handover.deadline:
                    return None, _SETTLE
                return None, None
            if receipt.outcome is ReadOutcome.SUCCESS:
                return None, receipt.result
            failure = t.cast("FailureReceipt", receipt.failure)
            return (
                self._recovery_failure_state(
                    handover, read_number, failure.code, failure.elapsed
                ),
                None,
            )

    def run_handover(
        self,
        fn: t.Callable[..., T],
        *,
        run_id: str,
        partition: str,
        plan_token: str,
        deadline: float,
        max_attempts: int | None = None,
        args: tuple[t.Any, ...] = (),
        kwargs: dict[str, t.Any] | None = None,
    ) -> T:
        """Start a fresh, handover-capable run.

        The returned run behaves like the wrapped ``Retrying`` call while it
        runs, but every drawn wait, confirmed outcome and the current read
        number are captured so the run can later be resumed from
        :attr:`handover` after an interruption.
        """
        kwargs = kwargs or {}
        self._configure(run_id, partition, plan_token, deadline, max_attempts)
        self.anchor_fresh()
        replica = self._replica()
        state = self._new_state(replica, fn, args, kwargs)
        try:
            return t.cast("T", self._drive(replica, state, fn, args, kwargs))
        finally:
            # If a sleep or dispatch was interrupted, stamp the true handover
            # time so the next process anchors its clock correctly.
            self._update_handover(0.0)

    def take_over(
        self,
        fn: t.Callable[..., T],
        handover: Handover,
        *,
        downtime: float = 0.0,
        args: tuple[t.Any, ...] = (),
        kwargs: dict[str, t.Any] | None = None,
    ) -> T:
        """Resume a run from another process's :class:`Handover`.

        The record is cross-checked against the :class:`SchedulePlan` first; a
        foreign wait credential raises :class:`PlanMismatch` before any wait,
        lookup or request. A read the previous process issued without hearing
        back is recovered through the registry before normal retries resume.
        ``downtime`` is the operator-confirmed outage used to re-anchor the run
        clock.
        """
        # Validate before anchoring the clock or touching the source.
        self._validate(handover)
        kwargs = kwargs or {}
        self._configure(
            handover.run_id,
            handover.partition,
            handover.plan_token,
            handover.deadline,
            handover.max_attempts,
        )
        self.anchor_takeover(handover, downtime)
        self._in_flight = handover.in_flight
        self._load_handover(handover)
        replica = self._replica()
        state = self._reconstruct(replica, fn, handover, args, kwargs)
        self._update_handover(downtime)
        try:
            return t.cast("T", self._drive(replica, state, fn, args, kwargs, handover))
        finally:
            self._update_handover(downtime)

    def _drive(
        self,
        replica: "BaseRetrying",
        state: RetryCallState,
        fn: t.Callable[..., T],
        args: tuple[t.Any, ...],
        kwargs: dict[str, t.Any],
        handover: Handover | None = None,
    ) -> t.Any:
        downtime = handover.downtime if handover is not None else 0.0
        # Recover a read the previous process issued but never heard back from.
        if self._in_flight is not None:
            recovered, final = self._recover_in_flight(
                t.cast("Handover", handover), self._in_flight
            )
            if final is _SETTLE:
                return self._exhaust(state)
            if recovered is not None:
                state = recovered
            elif final is not None:
                return final
            self._in_flight = None

        while True:
            do = replica.iter(state)
            if isinstance(do, DoAttempt):
                # The deadline gates initiation only; accepted reads are still
                # retrieved past it (handled by in-flight recovery above).
                if self._now() >= t.cast("_RunConfig", self._config).deadline:
                    return self._exhaust(state)
                self._read_number = state.attempt_number
                self._in_flight = state.attempt_number
                self._update_handover(downtime)
                if self._on_dispatch is not None:
                    self._on_dispatch(state.attempt_number)
                try:
                    result = fn(*args, **kwargs)
                except BaseException:
                    state.set_exception(sys.exc_info())  # type: ignore[arg-type]
                else:
                    state.set_result(result)
                self._in_flight = None
                self._stamp(state)
                self._commit(state)
                self._update_handover(downtime)
            elif isinstance(do, DoSleep):
                # The backoff was just drawn/decided inside iter(); capture it
                # in the handover before sleeping, so an interrupted wait still
                # carries its registered credential.
                self._update_handover(downtime)
                self._sleep(self._remaining_sleep(state))
                state.prepare_for_next_attempt()
            else:
                return do


class AsyncHandoverEngine(_BaseHandoverEngine):
    """Drives an :class:`~tenacity.AsyncRetrying` run across processes."""

    async def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            await self._retrying.sleep(seconds)  # type: ignore[misc]

    async def _lookup(self, read_number: int) -> ReadReceipt:
        config = t.cast("_RunConfig", self._config)
        look_up = self._registry.look_up_read
        try:
            if _utils.is_coroutine_callable(look_up):
                receipt = await look_up(config.run_id, read_number)
            else:
                receipt = look_up(config.run_id, read_number)
        except Exception:
            return ReadReceipt.unknown()
        return t.cast("ReadReceipt", receipt)

    async def _recover_in_flight(
        self, handover: Handover, read_number: int
    ) -> tuple[RetryCallState | None, t.Any]:
        while True:
            receipt = await self._lookup(read_number)
            if receipt.status in (ReadStatus.UNKNOWN, ReadStatus.PENDING):
                await self._sleep(self._poll_interval)
                continue
            if receipt.status == ReadStatus.NEVER_ACCEPTED:
                if self._now() >= handover.deadline:
                    return None, _SETTLE
                return None, None
            if receipt.outcome is ReadOutcome.SUCCESS:
                return None, receipt.result
            failure = t.cast("FailureReceipt", receipt.failure)
            return (
                self._recovery_failure_state(handover, read_number, failure.code),
                None,
            )

    async def run_handover(
        self,
        fn: t.Callable[..., t.Any],
        *,
        run_id: str,
        partition: str,
        plan_token: str,
        deadline: float,
        max_attempts: int | None = None,
        args: tuple[t.Any, ...] = (),
        kwargs: dict[str, t.Any] | None = None,
    ) -> t.Any:
        """Asynchronous counterpart of :meth:`HandoverEngine.run_handover`."""
        kwargs = kwargs or {}
        self._configure(run_id, partition, plan_token, deadline, max_attempts)
        self.anchor_fresh()
        replica = self._replica()
        state = self._new_state(replica, fn, args, kwargs)
        try:
            return await self._drive(replica, state, fn, args, kwargs)
        finally:
            self._update_handover(0.0)

    async def take_over(
        self,
        fn: t.Callable[..., t.Any],
        handover: Handover,
        *,
        downtime: float = 0.0,
        args: tuple[t.Any, ...] = (),
        kwargs: dict[str, t.Any] | None = None,
    ) -> t.Any:
        """Asynchronous counterpart of :meth:`HandoverEngine.take_over`."""
        self._validate(handover)
        kwargs = kwargs or {}
        self._configure(
            handover.run_id,
            handover.partition,
            handover.plan_token,
            handover.deadline,
            handover.max_attempts,
        )
        self.anchor_takeover(handover, downtime)
        self._in_flight = handover.in_flight
        self._load_handover(handover)
        replica = self._replica()
        state = self._reconstruct(replica, fn, handover, args, kwargs)
        self._update_handover(downtime)
        try:
            return await self._drive(replica, state, fn, args, kwargs, handover)
        finally:
            self._update_handover(downtime)

    async def _exhaust_async(self, state: RetryCallState) -> t.Any:
        self._prepare_exhaust(state)
        callback = self._retrying.retry_error_callback
        if callback is not None:
            if _utils.is_coroutine_callable(callback):
                return await callback(state)
            return callback(state)
        error = self._retrying.retry_error_cls(t.cast("Future", state.outcome))
        if self._retrying.reraise:
            error.reraise()
        raise error

    async def _drive(
        self,
        replica: "BaseRetrying",
        state: RetryCallState,
        fn: t.Callable[..., t.Any],
        args: tuple[t.Any, ...],
        kwargs: dict[str, t.Any],
        handover: Handover | None = None,
    ) -> t.Any:
        is_async = _utils.is_coroutine_callable(fn)
        downtime = handover.downtime if handover is not None else 0.0
        if self._in_flight is not None:
            recovered, final = await self._recover_in_flight(
                t.cast("Handover", handover), self._in_flight
            )
            if final is _SETTLE:
                return await self._exhaust_async(state)
            if recovered is not None:
                state = recovered
            elif final is not None:
                return final
            self._in_flight = None

        while True:
            do = await replica.iter(state)  # type: ignore[misc]
            if isinstance(do, DoAttempt):
                if self._now() >= t.cast("_RunConfig", self._config).deadline:
                    return await self._exhaust_async(state)
                self._read_number = state.attempt_number
                self._in_flight = state.attempt_number
                self._update_handover(downtime)
                if self._on_dispatch is not None:
                    dispatched = self._on_dispatch(state.attempt_number)
                    if inspect.isawaitable(dispatched):
                        await dispatched
                try:
                    if is_async:
                        result = await fn(*args, **kwargs)
                    else:
                        result = fn(*args, **kwargs)
                except BaseException:
                    state.set_exception(sys.exc_info())  # type: ignore[arg-type]
                else:
                    state.set_result(result)
                self._in_flight = None
                self._stamp(state)
                self._commit(state)
                self._update_handover(downtime)
            elif isinstance(do, DoSleep):
                self._update_handover(downtime)
                await self._sleep(self._remaining_sleep(state))
                state.prepare_for_next_attempt()
            else:
                return do


__all__ = [
    "AsyncHandoverEngine",
    "AsyncReadRegistry",
    "CommittedOutcome",
    "Handover",
    "HandoverEngine",
    "HandoverFailure",
    "PlanMismatch",
    "ReadOutcome",
    "ReadReceipt",
    "ReadRegistry",
    "ReadStatus",
    "RegisteredWait",
    "SchedulePlan",
    "failure_code_of",
]
