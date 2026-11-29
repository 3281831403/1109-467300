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

"""Tests for cross-process handover / takeover of retry runs.

The virtual clock is the single run timeline: it starts at zero and advances
only through sleeps and (simulated) read latency. A takeover begins at
``handover.created_at + downtime`` on that same timeline.
"""

import asyncio
import typing
from unittest import mock

import pytest

import tenacity
from tenacity.handover import (
    AsyncHandoverEngine,
    CommittedOutcome,
    FailureReceipt,
    Handover,
    HandoverEngine,
    HandoverFailure,
    PlanMismatch,
    ReadReceipt,
    RegisteredWait,
    SchedulePlan,
)


class ReadError(Exception):
    """Domain failure carrying a supplier error code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class ProcessDied(Exception):
    """Raised from a dispatch hook to simulate an abrupt process exit."""


class HandoverNow(Exception):
    """Raised from the fake clock to interrupt a sleep and hand over."""


def _failure_code(state: tenacity.RetryCallState) -> str:
    """Type-narrowing accessor for the failure code in exhaustion callbacks."""
    outcome = state.outcome
    assert outcome is not None
    exception = outcome.exception()
    assert isinstance(exception, (ReadError, HandoverFailure))
    return exception.code


class FakeClock:
    """Deterministic monotonic clock that only advances through sleeps."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []
        self.stop_at: float | None = None

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        target = self.t + seconds
        if self.stop_at is not None and target > self.stop_at:
            slept = self.stop_at - self.t
            self.sleeps.append(slept)
            self.t = self.stop_at
            raise HandoverNow
        self.sleeps.append(seconds)
        self.t = target

    async def asleep(self, seconds: float) -> None:
        self.sleep(seconds)


class ScriptedWait:
    """Wait strategy returning a pre-drawn backoff per attempt number."""

    def __init__(self, table: dict[int, float]) -> None:
        self.table = table
        self.draws: list[tuple[int, float]] = []

    def __call__(self, retry_state: tenacity.RetryCallState) -> float:
        value = self.table[retry_state.attempt_number]
        self.draws.append((retry_state.attempt_number, value))
        return value


class FakeSource:
    """Source guaranteeing at most one physical read per read number."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.physical_reads = 0
        self.latency: dict[int, float] = {}
        self.state: dict[int, dict[str, typing.Any]] = {}
        self.script: dict[int, tuple[str, typing.Any]] = {}
        self.queued: dict[int, list[ReadReceipt]] = {}
        self.lookup_calls: list[tuple[str, int]] = []
        self.run_id = "run-west"

    def submit(self, read_number: int) -> typing.Any:
        existing = self.state.get(read_number)
        if existing is not None:
            # Re-submission never performs another physical read.
            terminal = existing["terminal"]
            if terminal is None:
                raise RuntimeError("read still pending")
            kind, value = terminal
            if kind == "fail":
                raise ReadError(value)
            return value
        self.physical_reads += 1
        self.clock.t += self.latency.get(read_number, 0.0)
        action = self.script[read_number]
        if action[0] == "fail":
            self.state[read_number] = {
                "terminal": ("fail", action[1]),
                "at": self.clock.t,
            }
            raise ReadError(action[1])
        self.state[read_number] = {
            "terminal": ("ok", action[1]),
            "at": self.clock.t,
        }
        return action[1]

    def accept_only(self, read_number: int) -> None:
        """Accept a read but leave it without a result (process dies)."""
        self.physical_reads += 1
        self.state[read_number] = {"terminal": None, "at": self.clock.t}

    def look_up_read(self, run_id: str, read_number: int) -> ReadReceipt:
        self.lookup_calls.append((run_id, read_number))
        queue = self.queued.get(read_number)
        if queue:
            return queue.pop(0)
        record = self.state.get(read_number)
        if record is None:
            return ReadReceipt.never_accepted()
        if record["terminal"] is None:
            return ReadReceipt.pending()
        kind, value = record["terminal"]
        if kind == "ok":
            return ReadReceipt.completed_success(value)
        return ReadReceipt.completed_failure(
            FailureReceipt(code=value, attempt=read_number, elapsed=self.clock.t)
        )


def make_engine(
    clock: FakeClock,
    source: FakeSource,
    wait: ScriptedWait,
    *,
    schedule: SchedulePlan | None = None,
    on_dispatch: typing.Callable[[int], typing.Any] | None = None,
    exhausted: typing.Callable[[tenacity.RetryCallState], typing.Any] | None = None,
    before: typing.Callable[[tenacity.RetryCallState], None] | None = None,
    after: typing.Callable[[tenacity.RetryCallState], None] | None = None,
    before_sleep: typing.Callable[[tenacity.RetryCallState], None] | None = None,
    poll_interval: float = 0.5,
    max_attempts: int = 3,
) -> HandoverEngine:
    retrying = tenacity.Retrying(
        sleep=clock.sleep,
        stop=tenacity.stop_after_attempt(max_attempts),
        wait=wait,
        retry=tenacity.retry_if_exception_type(ReadError),
        retry_error_callback=exhausted,
        before=before or tenacity.before_nothing,
        after=after or tenacity.after_nothing,
        before_sleep=before_sleep,
    )
    return HandoverEngine(
        retrying,
        registry=source,
        schedule=schedule,
        clock=clock.monotonic,
        poll_interval=poll_interval,
        on_dispatch=on_dispatch,
    )


def make_async_engine(
    clock: FakeClock,
    source: FakeSource,
    wait: ScriptedWait,
    *,
    schedule: SchedulePlan | None = None,
    on_dispatch: typing.Callable[[int], typing.Any] | None = None,
    exhausted: typing.Callable[[tenacity.RetryCallState], typing.Any] | None = None,
    poll_interval: float = 0.5,
) -> AsyncHandoverEngine:
    retrying = tenacity.AsyncRetrying(
        sleep=clock.asleep,
        stop=tenacity.stop_after_attempt(3),
        wait=wait,
        retry=tenacity.retry_if_exception_type(ReadError),
        retry_error_callback=exhausted,
    )
    return AsyncHandoverEngine(
        retrying,
        registry=source,
        schedule=schedule,
        clock=clock.monotonic,
        poll_interval=poll_interval,
        on_dispatch=on_dispatch,
    )


def registered_wait(handover: Handover, after_attempt: int) -> RegisteredWait:
    return next(w for w in handover.waits if w.after_attempt == after_attempt)


def schedule_for(handover: Handover) -> SchedulePlan:
    return SchedulePlan(
        run_id=handover.run_id,
        partition=handover.partition,
        plan_token=handover.plan_token,
        waits=handover.waits,
    )


def fail_first_process(
    clock: FakeClock,
    source: FakeSource,
    wait: ScriptedWait,
    *,
    exhausted: typing.Callable[[tenacity.RetryCallState], typing.Any] | None = None,
    before: typing.Callable[[tenacity.RetryCallState], None] | None = None,
    after: typing.Callable[[tenacity.RetryCallState], None] | None = None,
    before_sleep: typing.Callable[[tenacity.RetryCallState], None] | None = None,
) -> Handover:
    """Run process 1: read 1 fails at t=2; hand over during the wait at t=5."""
    source.latency[1] = 2.0
    source.script[1] = ("fail", "INDEX_PENDING")
    engine = make_engine(
        clock,
        source,
        wait,
        exhausted=exhausted,
        before=before,
        after=after,
        before_sleep=before_sleep,
    )
    clock.stop_at = 5.0
    with pytest.raises(HandoverNow):
        engine.run_handover(
            lambda: source.submit(engine.read_number),
            run_id="run-west",
            partition="west",
            plan_token="plan-1",
            deadline=20.0,
            max_attempts=3,
        )
    clock.stop_at = None
    assert engine.handover is not None
    return engine.handover


def accept_then_die_factory(source: FakeSource) -> typing.Callable[[int], None]:
    def accept_then_die(read_number: int) -> None:
        source.accept_only(read_number)
        raise ProcessDied

    return accept_then_die


def die_before_accept(read_number: int) -> None:
    raise ProcessDied


class TestHandoverTakeover:
    def test_west_region_recovers_in_flight_success(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0, 2: 4.0})
        exhausted: list[tuple[int, str]] = []

        def exhaust_cb(state: tenacity.RetryCallState) -> str:
            exhausted.append((state.attempt_number, _failure_code(state)))
            return "EXHAUSTED"

        handover1 = fail_first_process(clock, source, wait, exhausted=exhaust_cb)
        assert handover1.committed == (
            CommittedOutcome(attempt=1, elapsed=2.0, failure_code="INDEX_PENDING"),
        )
        assert registered_wait(handover1, 1).seconds == 10.0
        assert handover1.in_flight is None
        assert source.physical_reads == 1

        # Takeover 1 begins at t = 5 (handover) + 4 (downtime) = 9. Only 3s of
        # the registered 10s wait remain, so read 2 is issued at t=12 and the
        # process dies before its response.
        clock.t = 9.0
        engine2 = make_engine(
            clock,
            source,
            wait,
            on_dispatch=accept_then_die_factory(source),
            exhausted=exhaust_cb,
        )
        with pytest.raises(ProcessDied):
            engine2.take_over(
                lambda: source.submit(engine2.read_number),
                handover1,
                downtime=4.0,
            )
        handover2 = engine2.handover
        assert handover2 is not None and handover2.in_flight == 2
        assert clock.t == 12.0
        assert source.physical_reads == 2
        # No new draw: the 10s wait was registered in process 1.
        assert wait.draws == [(1, 10.0)]

        # Takeover 2 at t=21 (past the deadline) recovers the accepted read.
        clock.t = 21.0
        source.queued[2] = [
            ReadReceipt.unknown(),
            ReadReceipt.completed_success("west-42"),
        ]
        engine3 = make_engine(clock, source, wait, exhausted=exhaust_cb)
        result = engine3.take_over(
            lambda: source.submit(engine3.read_number),
            handover2,
            downtime=9.0,
        )
        assert result == "west-42"
        assert source.physical_reads == 2
        assert exhausted == []
        assert source.lookup_calls == [("run-west", 2), ("run-west", 2)]
        # No backoff and no new submission during recovery.
        assert all(number != 2 for number, _ in wait.draws)

    def test_recovered_failure_continues_with_registered_wait(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0, 2: 4.0, 3: 1.0})
        exhausted: list[tuple[int, str]] = []

        def exhaust_cb(state: tenacity.RetryCallState) -> tuple[int, str]:
            entry = (state.attempt_number, _failure_code(state))
            exhausted.append(entry)
            return entry

        handover1 = fail_first_process(clock, source, wait, exhausted=exhaust_cb)

        clock.t = 9.0
        engine2 = make_engine(
            clock,
            source,
            wait,
            on_dispatch=accept_then_die_factory(source),
            exhausted=exhaust_cb,
        )
        with pytest.raises(ProcessDied):
            engine2.take_over(
                lambda: source.submit(engine2.read_number),
                handover1,
                downtime=4.0,
            )
        handover2 = engine2.handover
        assert handover2 is not None

        # At t=15 the source confirms read 2 failed (at t=13) with CURSOR_MOVED.
        clock.t = 15.0
        source.queued[2] = [
            ReadReceipt.completed_failure(
                FailureReceipt(code="CURSOR_MOVED", attempt=2, elapsed=13.0)
            )
        ]
        source.script[3] = ("fail", "STILL_BAD")
        engine3 = make_engine(clock, source, wait, exhausted=exhaust_cb)
        result = engine3.take_over(
            lambda: source.submit(engine3.read_number),
            handover2,
            downtime=3.0,
        )
        # Read 3 is initiated at failure(13) + wait(4) = 17, then exhausts.
        assert clock.t == 17.0
        assert result == (3, "STILL_BAD")
        assert exhausted == [(3, "STILL_BAD")]
        assert source.physical_reads == 3
        assert wait.draws.count((2, 4.0)) == 1

    def test_never_accepted_after_deadline_settles_on_first_failure(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0, 2: 4.0})
        exhausted: list[tuple[int, str]] = []

        def exhaust_cb(state: tenacity.RetryCallState) -> tuple[int, str]:
            entry = (state.attempt_number, _failure_code(state))
            exhausted.append(entry)
            return entry

        handover1 = fail_first_process(clock, source, wait, exhausted=exhaust_cb)

        # Process 2 dies at dispatch, before the source accepts read 2.
        clock.t = 9.0
        engine2 = make_engine(
            clock,
            source,
            wait,
            on_dispatch=die_before_accept,
            exhausted=exhaust_cb,
        )
        with pytest.raises(ProcessDied):
            engine2.take_over(
                lambda: source.submit(engine2.read_number),
                handover1,
                downtime=4.0,
            )
        handover2 = engine2.handover
        assert handover2 is not None and handover2.in_flight == 2
        assert 2 not in source.state

        clock.t = 21.0  # past the origin deadline of 20
        source.queued[2] = [ReadReceipt.never_accepted()]
        engine3 = make_engine(clock, source, wait, exhausted=exhaust_cb)
        result = engine3.take_over(
            lambda: source.submit(engine3.read_number),
            handover2,
            downtime=9.0,
        )
        assert result == (1, "INDEX_PENDING")
        assert exhausted == [(1, "INDEX_PENDING")]
        assert source.physical_reads == 1

    def test_recovered_failure_at_cap_exhausts_without_another_read(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0, 2: 4.0})
        exhausted: list[tuple[int, str]] = []

        def exhaust_cb(state: tenacity.RetryCallState) -> tuple[int, str]:
            entry = (state.attempt_number, _failure_code(state))
            exhausted.append(entry)
            return entry

        handover1 = fail_first_process(clock, source, wait, exhausted=exhaust_cb)

        # Only two reads are allowed. Read 2 is issued then the process dies.
        clock.t = 9.0
        engine2 = make_engine(
            clock,
            source,
            wait,
            on_dispatch=accept_then_die_factory(source),
            exhausted=exhaust_cb,
            max_attempts=2,
        )
        with pytest.raises(ProcessDied):
            engine2.take_over(
                lambda: source.submit(engine2.read_number),
                handover1,
                downtime=4.0,
            )
        handover2 = engine2.handover
        assert handover2 is not None
        physical_before = source.physical_reads

        clock.t = 15.0
        source.queued[2] = [
            ReadReceipt.completed_failure(
                FailureReceipt(code="CURSOR_MOVED", attempt=2, elapsed=13.0)
            )
        ]
        engine3 = make_engine(clock, source, wait, exhausted=exhaust_cb, max_attempts=2)
        result = engine3.take_over(
            lambda: source.submit(engine3.read_number),
            handover2,
            downtime=6.0,
        )
        # The cap is reached on the recovered read 2 itself: the exhaustion
        # callback sees read 2 / CURSOR_MOVED and no third read is initiated.
        assert result == (2, "CURSOR_MOVED")
        assert exhausted == [(2, "CURSOR_MOVED")]
        assert source.physical_reads == physical_before

    def test_plan_mismatch_blocks_everything(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0})
        handover = fail_first_process(clock, source, wait)

        bogus = Handover(
            run_id=handover.run_id,
            partition=handover.partition,
            plan_token=handover.plan_token,
            created_at=handover.created_at,
            deadline=handover.deadline,
            max_attempts=handover.max_attempts,
            downtime=0.0,
            first_failure=handover.first_failure,
            committed=handover.committed,
            waits=(
                RegisteredWait(
                    after_attempt=1,
                    failure_code="INDEX_PENDING",
                    seconds=10.0,
                    sample="foreign-sample",
                ),
            ),
            in_flight=None,
        )
        plan = schedule_for(handover)
        lookups_before = len(source.lookup_calls)
        engine2 = make_engine(clock, source, wait, schedule=plan)
        clock.t = 9.0
        with pytest.raises(PlanMismatch):
            engine2.take_over(lambda: source.submit(1), bogus, downtime=4.0)
        # No waiting, no lookup, no request after the mismatch.
        assert len(source.lookup_calls) == lookups_before
        assert source.physical_reads == 1
        # Only the interrupted process-1 sleep (5 - 2 = 3) is on the clock.
        assert clock.sleeps == [3.0]

    def test_pending_and_unknown_poll_without_retry_or_exhaustion(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0})
        exhausted: list[tuple[int, str]] = []

        def exhaust_cb(state: tenacity.RetryCallState) -> None:
            exhausted.append((state.attempt_number, _failure_code(state)))

        handover1 = fail_first_process(clock, source, wait, exhausted=exhaust_cb)

        clock.t = 9.0
        engine2 = make_engine(
            clock,
            source,
            wait,
            on_dispatch=accept_then_die_factory(source),
            exhausted=exhaust_cb,
        )
        with pytest.raises(ProcessDied):
            engine2.take_over(
                lambda: source.submit(engine2.read_number),
                handover1,
                downtime=4.0,
            )
        handover2 = engine2.handover
        assert handover2 is not None
        physical_before = source.physical_reads

        clock.t = 21.0
        source.queued[2] = [
            ReadReceipt.unknown(),
            ReadReceipt.pending(),
            ReadReceipt.completed_success("west-42"),
        ]
        engine3 = make_engine(clock, source, wait, exhausted=exhaust_cb)
        result = engine3.take_over(
            lambda: source.submit(engine3.read_number),
            handover2,
            downtime=9.0,
        )
        assert result == "west-42"
        assert source.physical_reads == physical_before
        assert exhausted == []
        assert len(source.lookup_calls) == 3

    def test_historical_notifications_and_draws_are_not_replayed(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0, 2: 4.0})
        source.script[2] = ("ok", "west-42")
        before = mock.Mock()
        after = mock.Mock()
        before_sleep = mock.Mock()

        handover = fail_first_process(
            clock,
            source,
            wait,
            before=before,
            after=after,
            before_sleep=before_sleep,
        )
        assert before.call_count == 1
        assert after.call_count == 1
        assert before_sleep.call_count == 1

        clock.t = 9.0
        engine2 = make_engine(
            clock,
            source,
            wait,
            before=before,
            after=after,
            before_sleep=before_sleep,
        )
        result = engine2.take_over(
            lambda: source.submit(engine2.read_number), handover, downtime=4.0
        )
        assert result == "west-42"
        # Attempt 1 keeps its single notifications. `after` only fires after a
        # retried failure, so the successful read 2 adds a `before` only; there
        # is no second before_sleep and no new draw.
        assert before.call_count == 2
        assert after.call_count == 1
        assert before_sleep.call_count == 1
        assert wait.draws == [(1, 10.0)]

    def test_handover_round_trips_through_dict(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        wait = ScriptedWait({1: 10.0})
        handover = fail_first_process(clock, source, wait)
        restored = Handover.from_dict(handover.to_dict())
        assert restored == handover


class TestAsyncHandoverTakeover:
    def test_async_recovers_in_flight_success(self) -> None:
        clock = FakeClock()
        source = FakeSource(clock)
        source.latency[1] = 2.0
        source.script[1] = ("fail", "INDEX_PENDING")
        wait = ScriptedWait({1: 10.0, 2: 4.0})

        async def submit(read_number: int) -> typing.Any:
            return source.submit(read_number)

        async def main() -> str:
            engine1 = make_async_engine(clock, source, wait)

            async def read1() -> typing.Any:
                return await submit(engine1.read_number)

            clock.stop_at = 5.0
            with pytest.raises(HandoverNow):
                await engine1.run_handover(
                    read1,
                    run_id="run-west",
                    partition="west",
                    plan_token="plan-1",
                    deadline=20.0,
                    max_attempts=3,
                )
            clock.stop_at = None
            handover1 = engine1.handover
            assert handover1 is not None

            clock.t = 9.0

            async def accept_then_die(read_number: int) -> None:
                source.accept_only(read_number)
                raise ProcessDied

            engine2 = make_async_engine(
                clock, source, wait, on_dispatch=accept_then_die
            )

            async def read2() -> typing.Any:
                return await submit(engine2.read_number)

            with pytest.raises(ProcessDied):
                await engine2.take_over(read2, handover1, downtime=4.0)
            handover2 = engine2.handover
            assert handover2 is not None

            clock.t = 21.0
            source.queued[2] = [
                ReadReceipt.unknown(),
                ReadReceipt.completed_success("west-42"),
            ]
            engine3 = make_async_engine(clock, source, wait)

            async def read3() -> typing.Any:
                return await submit(engine3.read_number)

            result = await engine3.take_over(read3, handover2, downtime=9.0)
            return str(result)

        result = asyncio.run(main())
        assert result == "west-42"
        assert source.physical_reads == 2
        assert wait.draws == [(1, 10.0)]
