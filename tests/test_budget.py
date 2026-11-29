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

"""Tests for the shared read-budget ledger and its retry integration."""

import asyncio
import typing as t

import pytest

from tenacity import (
    OUTCOME_CANCELLED,
    OUTCOME_FAILURE,
    OUTCOME_SUCCESS,
    AsyncRetrying,
    BudgetExhausted,
    ReadBudget,
    RetryCallState,
    RetryError,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    stop_after_budget,
)
from tenacity.stop import StopBaseT

T = t.TypeVar("T")


def _run(coro: t.Coroutine[t.Any, t.Any, T]) -> T:
    return asyncio.run(coro)


class FlakySource:
    """A stand-in source whose ``read`` counts every real source read."""

    def __init__(
        self,
        name: str,
        *,
        fail_times: int = 1,
        park_read: int | None = None,
        entered_event: asyncio.Event | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self.name = name
        self.fail_times = fail_times
        self.park_read = park_read
        self.entered_event = entered_event
        self.gate = gate
        self.reads = 0

    async def read(self) -> str:
        self.reads += 1
        if self.park_read is not None and self.reads == self.park_read:
            # Park *inside* the billed body, after the read has started.
            if self.entered_event is not None:
                self.entered_event.set()
            assert self.gate is not None
            await self.gate.wait()
        await asyncio.sleep(0)
        if self.reads <= self.fail_times:
            raise OSError(f"{self.name} transient failure")
        return f"{self.name}-ok"


def parking_before(
    park_event: asyncio.Event, gate: asyncio.Event, park_attempt: int = 2
) -> t.Callable[[RetryCallState], t.Awaitable[None]]:
    """A before hook that parks a specific attempt before its body starts."""

    async def before(retry_state: RetryCallState) -> None:
        if retry_state.attempt_number == park_attempt:
            park_event.set()
            await gate.wait()

    return before


def make_async_child(
    source: FlakySource,
    budget: ReadBudget,
    owner: str,
    *,
    stop: StopBaseT,
    before: t.Callable[[RetryCallState], t.Awaitable[None]] | None = None,
    wait: bool = False,
) -> t.Callable[[], t.Coroutine[t.Any, t.Any, str]]:
    kwargs: dict[str, t.Any] = {
        "retry": retry_if_exception_type(OSError),
        "stop": stop,
        "read_budget": budget,
        "budget_owner": owner,
        "budget_wait": wait,
    }
    if before is not None:
        kwargs["before"] = before
    retrying = AsyncRetrying(**kwargs)

    async def runner() -> str:
        return await retrying(source.read)

    return runner


# ---------------------------------------------------------------------------
# Pure ledger behaviour
# ---------------------------------------------------------------------------


class TestReadBudget:
    def test_capacity_must_be_non_negative(self) -> None:
        with pytest.raises(ValueError):
            ReadBudget(-1)

    def test_reserve_release_consume_lifecycle(self) -> None:
        budget = ReadBudget(3, name="batch")
        assert budget.remaining == 3 and budget.used == 0

        seq = budget.reserve(owner="A", source="src:1")
        assert budget.remaining == 2 and budget.open_reservations == 1

        # An un-entered reservation is returned untouched.
        budget.release(seq)
        assert (
            budget.remaining == 3 and budget.open_reservations == 0 and budget.used == 0
        )

        seq = budget.reserve(owner="A", source="src:2")
        budget.consume(seq, outcome=OUTCOME_FAILURE)
        assert (
            budget.remaining == 2 and budget.used == 1 and budget.open_reservations == 0
        )

    def test_denial_reasons_distinguish_exhausted_and_reserved(self) -> None:
        budget = ReadBudget(1, name="batch")
        held = budget.reserve(owner="A", source="s")

        # The only unit is promised but not yet spent: "reserved", not "exhausted".
        with pytest.raises(BudgetExhausted) as exc:
            budget.reserve(owner="B", source="s")
        assert exc.value.reason == "reserved"
        assert exc.value.open_reservations == 1

        budget.consume(held)
        with pytest.raises(BudgetExhausted) as exc:
            budget.reserve(owner="B", source="s")
        assert exc.value.reason == "exhausted"
        assert exc.value.open_reservations == 0

    def test_report_lists_ownership_usages_and_denials(self) -> None:
        budget = ReadBudget(1, name="warehouse-7")
        first = budget.reserve(owner="A", source="read:1")
        budget.consume(first, outcome=OUTCOME_SUCCESS)
        with pytest.raises(BudgetExhausted):
            budget.reserve(owner="B", source="read:2")
        with pytest.raises(BudgetExhausted):
            budget.reserve(owner="C", source="read:3")

        report = budget.report()
        assert report["name"] == "warehouse-7"
        assert report["capacity"] == 1
        assert report["remaining"] == 0 and report["used"] == 1
        assert report["usages"] == [
            {"seq": first, "owner": "A", "source": "read:1", "outcome": "success"}
        ]
        assert [d["owner"] for d in report["denials"]] == ["B", "C"]
        assert all(d["reason"] == "exhausted" for d in report["denials"])
        assert all(d["capacity"] == 1 for d in report["denials"])

    def test_charge_context_manager_bills_all_outcomes(self) -> None:
        budget = ReadBudget(3, name="ctx")

        with budget.charge(owner="ok", source="s"):
            pass
        assert budget.used == 1

        with pytest.raises(ValueError), budget.charge(owner="bad", source="s"):
            raise ValueError("boom")
        assert budget.used == 2

        report = budget.report()
        assert [u["outcome"] for u in report["usages"]] == [
            OUTCOME_SUCCESS,
            OUTCOME_FAILURE,
        ]

    def test_waiting_request_is_pending_not_denied(self) -> None:
        async def scenario() -> None:
            budget = ReadBudget(1, name="wait")
            held = budget.reserve(owner="A", source="s")

            async def waiter() -> int:
                return await budget.areserve(owner="B", source="s", wait=True)

            task = asyncio.create_task(waiter())
            await budget.wait_until_waiting()
            assert budget.report()["denials"] == []

            budget.release(held)
            seq = await asyncio.wait_for(task, timeout=1)
            assert budget.open_reservations == 1
            budget.consume(seq)
            # The held unit was released (not spent); only the waiter's unit is.
            assert budget.used == 1 and budget.remaining == 0

        _run(scenario())

    def test_cancel_while_waiting_unregisters_waiter(self) -> None:
        async def scenario() -> None:
            budget = ReadBudget(1, name="cancel-wait")
            budget.reserve(owner="A", source="s")
            task = asyncio.create_task(
                budget.areserve(owner="B", source="s", wait=True)
            )
            await budget.wait_until_waiting()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert budget.waiting == 0
            assert budget.open_reservations == 1
            assert budget.report()["denials"] == []

        _run(scenario())

    def test_two_async_users_race_for_last_unit(self) -> None:
        async def once(trial: int) -> None:
            budget = ReadBudget(1, name=f"race-{trial}")
            source_a = FlakySource("A", fail_times=0)
            source_b = FlakySource("B", fail_times=0)
            runner_a = make_async_child(
                source_a, budget, "A", stop=stop_after_attempt(1)
            )
            runner_b = make_async_child(
                source_b, budget, "B", stop=stop_after_attempt(1)
            )
            results = await asyncio.gather(
                runner_a(), runner_b(), return_exceptions=True
            )
            winners = [r for r in results if not isinstance(r, BaseException)]
            losers = [r for r in results if isinstance(r, BudgetExhausted)]
            assert len(winners) == 1 and len(losers) == 1
            assert budget.used == 1 and budget.remaining == 0
            assert losers[0].reason in ("exhausted", "reserved")

        for trial in range(25):
            _run(once(trial))


# ---------------------------------------------------------------------------
# Synchronous Retrying integration
# ---------------------------------------------------------------------------


class TestSyncBudgetIntegration:
    def test_budget_is_hard_ceiling_when_stop_is_more_permissive(self) -> None:
        budget = ReadBudget(3, name="sync-batch")
        reads = {"n": 0}

        def body() -> None:
            reads["n"] += 1
            raise OSError("boom")

        retrying = Retrying(
            retry=retry_if_exception_type(OSError),
            stop=stop_after_attempt(99),
            read_budget=budget,
            budget_owner="sync",
        )
        with pytest.raises(BudgetExhausted) as exc:
            retrying(body)

        assert reads["n"] == 3
        assert exc.value.reason == "exhausted"
        assert budget.used == 3 and budget.remaining == 0
        assert all(u["owner"] == "sync" for u in budget.report()["usages"])

    def test_own_stop_strategy_never_exceeds_budget(self) -> None:
        budget = ReadBudget(10, name="plenty")
        calls = {"n": 0}

        def body() -> None:
            calls["n"] += 1
            raise OSError("boom")

        retrying = Retrying(
            retry=retry_if_exception_type(OSError),
            stop=stop_after_attempt(4),
            read_budget=budget,
            budget_owner="sync2",
        )
        with pytest.raises(RetryError):
            retrying(body)

        assert calls["n"] == 4
        assert budget.used == 4 and budget.remaining == 6

    def test_stop_after_budget_ends_cleanly_at_capacity(self) -> None:
        budget = ReadBudget(2, name="adapter")
        calls = {"n": 0}

        def body() -> None:
            calls["n"] += 1
            raise OSError("boom")

        retrying = Retrying(
            retry=retry_if_exception_type(OSError),
            stop=stop_after_budget(budget),
            read_budget=budget,
            budget_owner="sync3",
        )
        with pytest.raises(RetryError):
            retrying(body)

        assert calls["n"] == 2
        assert budget.used == 2 and budget.remaining == 0

    def test_manual_attempt_block_releases_when_body_never_entered(self) -> None:
        budget = ReadBudget(1, name="manual-release")
        for _attempt in Retrying(
            stop=stop_after_attempt(5),
            read_budget=budget,
            budget_owner="manual",
        ):
            break  # Abandoned before `with attempt:` -> no real read.

        assert budget.remaining == 1 and budget.used == 0
        assert budget.open_reservations == 0

    def test_manual_attempt_block_charges_entered_body(self) -> None:
        budget = ReadBudget(1, name="manual-charge")
        bodies = {"n": 0}
        with pytest.raises((RetryError, BudgetExhausted)):
            for attempt in Retrying(
                stop=stop_after_attempt(5),
                read_budget=budget,
                budget_owner="manual5",
            ):
                with attempt:
                    bodies["n"] += 1
                    raise OSError("once")

        assert bodies["n"] == 1
        assert budget.used == 1 and budget.remaining == 0

    def test_before_hook_failure_before_body_releases_reservation(self) -> None:
        budget = ReadBudget(1, name="before-boom")
        bodies = {"n": 0}

        def boom_before(_retry_state: RetryCallState) -> None:
            raise RuntimeError("decision hook failed")

        def body() -> None:
            bodies["n"] += 1

        retrying = Retrying(
            before=boom_before,
            read_budget=budget,
            budget_owner="hook",
        )
        with pytest.raises(RuntimeError):
            retrying(body)

        # Reserved but the body never started: the unit must be returned.
        assert bodies["n"] == 0
        assert budget.used == 0 and budget.remaining == 1
        assert budget.open_reservations == 0

    def test_nested_entry_shares_one_auditable_budget_object(self) -> None:
        budget = ReadBudget(2, name="nested")
        outer_retry = Retrying(read_budget=budget, budget_owner="outer")
        inner_retry = Retrying(read_budget=budget, budget_owner="inner")

        # Copies made on nested/re-entrant calls keep the same ledger.
        assert outer_retry.copy().read_budget is budget
        assert inner_retry.copy().read_budget is budget

        state = {"real_reads": 0, "outer_attempts": 0}

        def source() -> None:
            state["real_reads"] += 1
            raise OSError("downstream")

        inner = Retrying(
            retry=retry_if_exception_type(OSError),
            stop=stop_after_attempt(99),
            read_budget=budget,
            budget_owner="inner",
        )
        parent = Retrying(
            retry=retry_if_exception_type(BudgetExhausted),
            stop=stop_after_attempt(2),
            reraise=True,
        )

        def outer_body() -> None:
            state["outer_attempts"] += 1
            inner(source)

        with pytest.raises(BudgetExhausted):
            parent(outer_body)

        # The two ledgers reconcile independently: 2 real reads, 2 outer attempts.
        assert state["real_reads"] == 2
        assert state["outer_attempts"] == 2
        assert budget.used == 2 and budget.remaining == 0
        assert {u["owner"] for u in budget.report()["usages"]} == {"inner"}
        assert all(d["owner"] == "inner" for d in budget.report()["denials"])

    def test_manual_attempt_block_parent_reconciles_separately(self) -> None:
        # The synchronous manual attempt block is the parent's local control:
        # only the inner source reads bill the budget, while the parent's own
        # iteration count is reconciled independently against its stop strategy.
        budget = ReadBudget(2, name="manual-parent")
        counters = {"real_reads": 0, "outer_attempts": 0}

        def source() -> None:
            counters["real_reads"] += 1
            raise OSError("downstream")

        inner = Retrying(
            retry=retry_if_exception_type(OSError),
            stop=stop_after_attempt(99),
            read_budget=budget,
            budget_owner="inner",
        )

        with pytest.raises(RetryError):
            for attempt in Retrying(
                retry=retry_if_exception_type(BudgetExhausted),
                stop=stop_after_attempt(3),
            ):
                with attempt:
                    counters["outer_attempts"] += 1
                    inner(source)

        # Two real, budget-capped reads, but three outer formatting attempts.
        assert counters["real_reads"] == 2
        assert counters["outer_attempts"] == 3
        assert budget.used == 2 and budget.remaining == 0


# ---------------------------------------------------------------------------
# Asynchronous A/B choreography
# ---------------------------------------------------------------------------


async def _drive(
    budget: ReadBudget, *, cancel_after_start: bool
) -> tuple[FlakySource, FlakySource, asyncio.Task[str], asyncio.Task[str]]:
    """Run the A/B batch up to the point where B is parked waiting."""
    a_gate = asyncio.Event()
    a_park = asyncio.Event()
    b_start = asyncio.Event()

    if cancel_after_start:
        body_gate = asyncio.Event()
        body_entered = asyncio.Event()
        source_a = FlakySource(
            "A",
            fail_times=99,
            park_read=2,
            entered_event=body_entered,
            gate=body_gate,
        )
        before_a = None
        parked = body_entered
    else:
        source_a = FlakySource("A", fail_times=99)
        before_a = parking_before(a_park, a_gate)
        parked = a_park

    source_b = FlakySource("B", fail_times=1)
    runner_a = make_async_child(
        source_a, budget, "A", stop=stop_after_attempt(10), before=before_a
    )
    runner_b = make_async_child(
        source_b, budget, "B", stop=stop_after_attempt(2), wait=True
    )

    task_a = asyncio.create_task(runner_a())
    await parked.wait()

    async def b_job() -> str:
        await b_start.wait()
        return await runner_b()

    task_b = asyncio.create_task(b_job())
    b_start.set()
    await budget.wait_until_waiting()

    return source_a, source_b, task_a, task_b


class TestAsyncBudgetChoreography:
    def test_cancel_before_body_returns_unit_to_waiting_peer(self) -> None:
        async def scenario() -> None:
            budget = ReadBudget(3, name="batch")
            source_a, source_b, task_a, task_b = await _drive(
                budget, cancel_after_start=False
            )

            # A holds the last reservation but has not entered its body.
            assert budget.remaining == 0
            assert budget.open_reservations == 1
            assert source_a.reads == 1 and source_b.reads == 1
            assert budget.report()["denials"] == []

            task_a.cancel()
            result = await asyncio.wait_for(task_b, timeout=1)
            await asyncio.gather(task_a, return_exceptions=True)

            assert result == "B-ok"
            assert source_a.reads == 1
            assert source_b.reads == 2
            report = budget.report()
            assert report["used"] == 3 and report["remaining"] == 0
            assert report["reservations"] == []
            assert [(u["owner"], u["outcome"]) for u in report["usages"]] == [
                ("A", OUTCOME_FAILURE),
                ("B", OUTCOME_FAILURE),
                ("B", OUTCOME_SUCCESS),
            ]

        _run(scenario())

    def test_parent_reentry_on_zero_budget_never_touches_source(self) -> None:
        async def scenario() -> None:
            budget = ReadBudget(3, name="batch")
            _source_a, _source_b, task_a, task_b = await _drive(
                budget, cancel_after_start=False
            )
            task_a.cancel()
            await asyncio.wait_for(task_b, timeout=1)
            await asyncio.gather(task_a, return_exceptions=True)
            assert budget.used == 3 and budget.remaining == 0

            # External re-entry: a parent retries once, every attempt finds the
            # shared budget exhausted before reaching the source.
            fresh_source = FlakySource("C", fail_times=0)
            outer_attempts = {"n": 0}
            child = make_async_child(
                fresh_source,
                budget,
                "reentry",
                stop=stop_after_attempt(99),
            )
            parent = AsyncRetrying(
                retry=retry_if_exception_type(BudgetExhausted),
                stop=stop_after_attempt(2),
                reraise=True,
            )

            async def outer_body() -> None:
                outer_attempts["n"] += 1
                await child()

            with pytest.raises(BudgetExhausted) as exc:
                await parent(outer_body)

            assert exc.value.reason == "exhausted"
            assert outer_attempts["n"] == 2
            assert fresh_source.reads == 0  # never fell through to the real source
            assert budget.used == 3  # ledger unchanged by the denied re-entries

        _run(scenario())

    def test_cancel_after_body_start_keeps_unit_peer_cannot_read(self) -> None:
        async def scenario() -> None:
            budget = ReadBudget(3, name="batch-fresh")
            source_a, source_b, task_a, task_b = await _drive(
                budget, cancel_after_start=True
            )

            # A is already inside its second billed body when cancelled.
            assert source_a.reads == 2 and source_b.reads == 1
            assert budget.open_reservations == 1

            task_a.cancel()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(task_b, timeout=0.1)
            task_b.cancel()
            await asyncio.gather(task_a, task_b, return_exceptions=True)

            assert source_a.reads == 2
            assert source_b.reads == 1  # B never obtained another unit
            report = budget.report()
            assert report["used"] == 3 and report["remaining"] == 0
            assert report["waiting"] == 0 and report["reservations"] == []
            a_usages = [u for u in report["usages"] if u["owner"] == "A"]
            assert [u["outcome"] for u in a_usages] == [
                OUTCOME_FAILURE,
                OUTCOME_CANCELLED,
            ]

        _run(scenario())

    def test_reservation_denial_happens_before_before_hook_and_body(self) -> None:
        async def scenario() -> None:
            events: list[str] = []
            budget = ReadBudget(0, name="zero")

            async def before(_retry_state: RetryCallState) -> None:
                events.append("before")

            async def body() -> str:
                events.append("body")
                return "ok"

            retrying = AsyncRetrying(
                read_budget=budget,
                budget_owner="z",
                before=before,
            )
            with pytest.raises(BudgetExhausted) as exc:
                await retrying(body)

            assert exc.value.reason == "exhausted"
            assert events == []
            assert budget.used == 0

        _run(scenario())

    def test_async_before_hook_failure_releases_reservation(self) -> None:
        async def scenario() -> None:
            budget = ReadBudget(1, name="async-before-boom")
            bodies = {"n": 0}

            async def boom_before(_retry_state: RetryCallState) -> None:
                raise RuntimeError("decision hook failed")

            async def body() -> None:
                bodies["n"] += 1

            retrying = AsyncRetrying(
                before=boom_before,
                read_budget=budget,
                budget_owner="hook",
            )
            with pytest.raises(RuntimeError):
                await retrying(body)

            assert bodies["n"] == 0
            assert budget.used == 0 and budget.remaining == 1
            assert budget.open_reservations == 0

        _run(scenario())
