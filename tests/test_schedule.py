# Copyright 2026 the tenacity authors.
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

"""Tests for windowed retry scheduling (`tenacity.schedule`)."""

import asyncio
import typing
import unittest

import pytest

from tenacity import (
    AsyncRetrying,
    RetryCallState,
    RetryError,
    Retrying,
    retry_if_exception_type,
    wait_fixed,
)
from tenacity._utils import override
from tenacity.schedule import WindowUnavailable, intersect_windows, retry_schedule

# Licensed collection windows granted by the provider.
PROVIDER_WINDOWS: typing.Final[tuple[tuple[float, float], ...]] = (
    (4.0, 5.0),
    (8.0, 10.0),
    (12.0, 14.0),
)
# Review shifts during which a supplementary read is allowed.
REVIEW_WINDOWS: typing.Final[tuple[tuple[float, float], ...]] = (
    (6.0, 9.0),
    (11.0, 13.0),
)
# Half-open intersection of the two sets: the only legal retry slots.
LEGAL_WINDOWS: typing.Final[tuple[tuple[float, float], ...]] = (
    (8.0, 9.0),
    (12.0, 13.0),
)
DEADLINE = 12.5
# The original read fails at t=1 and the backoff asks to wait until t=3.
START_TIME = 1.0
BACKOFF = 2.0


class SourceReadError(RuntimeError):
    """The error raised by the flaky upstream read."""


class FakeClock:
    """Deterministic clock whose sleeps can wake up later than requested.

    ``planned_wakes`` records when each sleep *should* have ended,
    ``actual_wakes`` when it really ended (a descheduled worker may overshoot),
    and callers separately record the real entry times of the target function,
    so planning, waking and actual starting are each independently inspectable.
    """

    def __init__(
        self,
        start: float = START_TIME,
        wake_overrides: list[float | None] | None = None,
    ) -> None:
        self.time = float(start)
        self.wake_overrides: list[float | None] = list(wake_overrides or [])
        self.planned_wakes: list[float] = []
        self.actual_wakes: list[float] = []

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        target = self.time + float(seconds)
        self.planned_wakes.append(target)
        override = self.wake_overrides.pop(0) if self.wake_overrides else None
        self.time = target if override is None else float(override)
        self.actual_wakes.append(self.time)

    def set(self, value: float) -> None:
        self.time = float(value)


def make_schedule(clock: FakeClock) -> retry_schedule:
    return retry_schedule(LEGAL_WINDOWS, deadline=DEADLINE, clock=clock.now)


class RecordingRead:
    """Target callable that fails on the first real read."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.start_times: list[float] = []
        self.calls = 0

    def __call__(self) -> str:
        self.start_times.append(self.clock.now())
        self.calls += 1
        if self.calls == 1:
            raise SourceReadError("upstream unavailable at t=1")
        return "payload"


class TestIntersectWindows(unittest.TestCase):
    def test_intersection_of_the_two_constraint_sets(self) -> None:
        assert intersect_windows(PROVIDER_WINDOWS, REVIEW_WINDOWS) == LEGAL_WINDOWS

    def test_tangent_windows_produce_no_zero_width_slot(self) -> None:
        # Moving the first review shift to end exactly when a provider window
        # starts leaves only a touching boundary, which is not a legal slot.
        tangent_review = ((6.0, 8.0), (11.0, 13.0))
        assert intersect_windows(PROVIDER_WINDOWS, tangent_review) == ((12.0, 13.0),)

    def test_disjoint_sets_intersect_to_nothing(self) -> None:
        assert intersect_windows(PROVIDER_WINDOWS, ((20.0, 21.0),)) == ()

    def test_requires_at_least_one_set(self) -> None:
        with pytest.raises(ValueError, match="at least one"):
            intersect_windows()


class TestRetrySchedule(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.schedule = make_schedule(self.clock)

    def test_plans_first_compliant_retry_at_eight(self) -> None:
        # Backoff only asks for t=3; the schedule must push the retry into the
        # first legal window at t=8.
        assert self.schedule.next_start(START_TIME + BACKOFF) == 8.0

    def test_half_open_window_end_is_excluded(self) -> None:
        assert self.schedule.is_legal_now(8.0)
        assert not self.schedule.is_legal_now(9.0)
        assert self.schedule.next_start(9.0) == 12.0

    def test_deadline_is_exclusive(self) -> None:
        # A start exactly at the deadline is too late.
        assert not self.schedule.is_legal_now(DEADLINE)
        with pytest.raises(WindowUnavailable):
            self.schedule.next_start(DEADLINE)

    def test_no_window_after_last_one(self) -> None:
        with pytest.raises(WindowUnavailable):
            self.schedule.next_start(13.0)

    def test_zero_width_window_is_never_legal(self) -> None:
        tangent = retry_schedule(((8.0, 8.0), (12.0, 13.0)), clock=self.clock.now)
        assert not tangent.is_legal_now(8.0)
        assert tangent.next_start(8.0) == 12.0

    def test_window_validation(self) -> None:
        with pytest.raises(ValueError, match="at least one window"):
            retry_schedule(())
        with pytest.raises(ValueError, match=r"start .* after end"):
            retry_schedule(((12.0, 11.0),))
        with pytest.raises(ValueError, match="overlaps"):
            retry_schedule(((8.0, 10.0), (9.0, 11.0)))
        with pytest.raises(ValueError, match="ordered"):
            retry_schedule(((12.0, 14.0), (8.0, 10.0)))

    def test_call_defaults_to_the_clock(self) -> None:
        self.clock.set(8.5)
        assert self.schedule() == 8.5
        self.clock.set(9.5)
        assert self.schedule() == 12.0


class TestScheduledRetrying(unittest.TestCase):
    def _build(
        self,
        clock: FakeClock,
        before: typing.Callable[[RetryCallState], None] | None = None,
    ) -> Retrying:
        kwargs: dict[str, typing.Any] = {
            "sleep": clock.sleep,
            "wait": wait_fixed(BACKOFF),
            "retry": retry_if_exception_type(SourceReadError),
            "schedule": make_schedule(clock),
        }
        if before is not None:
            kwargs["before"] = before
        return Retrying(**kwargs)

    def test_late_wakeup_rebooks_without_consuming_an_attempt(self) -> None:
        # The sleep planned for t=8 only resumes at t=9.2: the missed window
        # must be rebooked to t=12, where the second real read happens.
        clock = FakeClock(wake_overrides=[9.2])
        read = RecordingRead(clock)
        result = self._build(clock)(read)

        assert result == "payload"
        # Planning, waking and real starts are each separately observable.
        assert clock.planned_wakes == [8.0, 12.0]
        assert clock.actual_wakes == [9.2, 12.0]
        assert read.start_times == [1.0, 12.0]
        assert read.calls == 2

    def test_stall_before_entry_settles_without_a_second_read(self) -> None:
        # Same late wakeup, but a `before` hook stalls past the t=12 window
        # before the function is entered. No later window exists, so the run
        # settles with the original error and only one real source read.
        clock = FakeClock(wake_overrides=[9.2])
        read = RecordingRead(clock)

        def stall_before_entry(state: RetryCallState) -> None:
            # Only stall the supplementary read; the first call runs at t=1.
            if state.attempt_number > 1:
                clock.set(13.2)

        with pytest.raises(RetryError) as exc_info:
            self._build(clock, before=stall_before_entry)(read)

        assert read.calls == 1
        assert read.start_times == [1.0]
        assert isinstance(exc_info.value.last_attempt.exception(), SourceReadError)
        assert clock.planned_wakes == [8.0, 12.0]
        assert clock.actual_wakes == [9.2, 12.0]

    def test_rebooking_keeps_attempt_counter_and_records_stats(self) -> None:
        clock = FakeClock(wake_overrides=[9.2])
        read = RecordingRead(clock)
        retrying = self._build(clock)
        retrying(read)

        # Two real attempts only; the rebooking nap did not add a third.
        assert retrying.statistics["attempt_number"] == 2
        assert retrying.statistics["schedule_rebooks"] == 1
        assert retrying.statistics["scheduled_start"] == 12.0
        # Requested sleeps: 1 -> 8 backoff, then the 9.2 -> 12 rebook.
        assert retrying.statistics["idle_for"] == pytest.approx(9.8)

    def test_no_future_window_terminates_preserving_last_error(self) -> None:
        clock = FakeClock(start=13.0)
        read = RecordingRead(clock)
        with pytest.raises(RetryError) as exc_info:
            self._build(clock)(read)
        assert read.calls == 1
        assert isinstance(exc_info.value.last_attempt.exception(), SourceReadError)

    def test_tangent_window_is_skipped_at_runtime(self) -> None:
        tangent = intersect_windows(PROVIDER_WINDOWS, ((6.0, 8.0), (11.0, 13.0)))
        clock = FakeClock()
        read = RecordingRead(clock)
        retrying = Retrying(
            sleep=clock.sleep,
            wait=wait_fixed(BACKOFF),
            retry=retry_if_exception_type(SourceReadError),
            schedule=retry_schedule(tangent, deadline=DEADLINE, clock=clock.now),
        )
        retrying(read)
        # The zero-width intersection at t=8 cannot host the retry; the first
        # compliant re-read happens at t=12 instead.
        assert read.start_times == [1.0, 12.0]


class TestScheduleDisabled(unittest.TestCase):
    def test_plain_fixed_wait_runs_immediately_without_schedule(self) -> None:
        clock = FakeClock()
        read = RecordingRead(clock)
        retrying = Retrying(
            sleep=clock.sleep,
            wait=wait_fixed(BACKOFF),
            retry=retry_if_exception_type(SourceReadError),
        )
        assert retrying.schedule is None
        retrying(read)
        # No window gating: backoff alone decides the second attempt.
        assert read.start_times == [1.0, 3.0]
        assert "scheduled_start" not in retrying.statistics

    def test_stop_before_delay_still_works_without_schedule(self) -> None:
        from tenacity import stop_before_delay

        clock = FakeClock()
        read = RecordingRead(clock)
        retrying = Retrying(
            sleep=clock.sleep,
            wait=wait_fixed(10.0),
            stop=stop_before_delay(5.0),
            retry=retry_if_exception_type(SourceReadError),
        )
        with pytest.raises(RetryError):
            retrying(read)
        assert read.calls == 1


class TestAsyncScheduledRetrying(unittest.TestCase):
    """The same fake-clock scenarios as the sync suite, driven by asyncio."""

    def _make_retrying(
        self,
        clock: FakeClock,
        before: typing.Callable[[RetryCallState], typing.Awaitable[None] | None]
        | None = None,
    ) -> AsyncRetrying:
        async def fake_sleep(seconds: float) -> None:
            clock.sleep(seconds)

        kwargs: dict[str, typing.Any] = {
            "sleep": fake_sleep,
            "wait": wait_fixed(BACKOFF),
            "retry": retry_if_exception_type(SourceReadError),
            "schedule": make_schedule(clock),
        }
        if before is not None:
            kwargs["before"] = before
        return AsyncRetrying(**kwargs)

    def test_late_wakeup_rebooks_under_async(self) -> None:
        clock = FakeClock(wake_overrides=[9.2])
        read = RecordingRead(clock)
        retrying = self._make_retrying(clock)

        # AsyncRetrying runs plain sync callables too (the is_async branch).
        asyncio.run(retrying(read))  # type: ignore[type-var]

        assert read.start_times == [1.0, 12.0]
        assert read.calls == 2
        assert clock.planned_wakes == [8.0, 12.0]
        assert clock.actual_wakes == [9.2, 12.0]
        assert retrying.statistics["schedule_rebooks"] == 1
        assert retrying.statistics["attempt_number"] == 2

    def test_stall_before_entry_under_async_settles_with_one_read(self) -> None:
        clock = FakeClock(wake_overrides=[9.2])
        read = RecordingRead(clock)

        async def stall_before_entry(state: RetryCallState) -> None:
            # Only stall the supplementary read; the first call runs at t=1.
            if state.attempt_number > 1:
                clock.set(13.2)

        retrying = self._make_retrying(clock, before=stall_before_entry)

        async def scenario() -> None:
            with pytest.raises(RetryError) as exc_info:
                await retrying(read)  # type: ignore[type-var]
            assert isinstance(exc_info.value.last_attempt.exception(), SourceReadError)

        asyncio.run(scenario())
        assert read.calls == 1
        assert read.start_times == [1.0]
        assert clock.planned_wakes == [8.0, 12.0]
        assert clock.actual_wakes == [9.2, 12.0]
