# Copyright Amethyst Reese
# Licensed under the MIT license

import asyncio
import sqlite3
import threading
from unittest import IsolatedAsyncioTestCase

import aiosqlite
from aiosqlite.quota import StopReason


class StepBudgetTest(IsolatedAsyncioTestCase):
    """End-to-end behavior of cumulative SQLite execution-step budgets."""

    ROW_COUNT = 50
    BATCH_SIZE = 2

    async def asyncSetUp(self):
        self.db = await aiosqlite.connect(":memory:")
        await self.db.execute("create table spot_check (i integer)")
        await self.db.executemany(
            "insert into spot_check values (?)",
            [(i,) for i in range(self.ROW_COUNT)],
        )
        await self.db.commit()
        self.second_batch_limit = self._calibrate_second_batch_limit()

    async def asyncTearDown(self):
        await self.db.close()

    def _calibrate_second_batch_limit(self) -> int:
        """Find a deterministic limit that aborts inside the second batch.

        SQLite virtual-machine step counts are stable for a fixed statement on
        a given build, but calibrating them keeps the test portable across
        SQLite versions rather than hard-coding magic numbers.
        """
        probe = sqlite3.connect(":memory:")
        probe.execute("create table spot_check (i integer)")
        probe.executemany(
            "insert into spot_check values (?)",
            [(i,) for i in range(self.ROW_COUNT)],
        )
        total = [0]

        def count_step():
            total[0] += 1
            return 0

        probe.set_progress_handler(count_step, 1)
        cursor = probe.execute("select i from spot_check")
        cursor.fetchmany(self.BATCH_SIZE)
        after_first_batch = total[0]
        cursor.fetchmany(self.BATCH_SIZE)
        per_batch = total[0] - after_first_batch
        probe.set_progress_handler(None, 0)
        probe.close()

        # Strictly more than the first batch needs, strictly less than what
        # two batches need, so the second batch aborts before handing rows over.
        return after_first_batch + max(1, per_batch // 2)

    async def _open_budgeted_cursor(self, budget):
        cursor = await self.db.cursor()
        await cursor.execute("select i from spot_check", budget=budget)
        return cursor

    async def test_budget_counts_cumulatively_across_batches(self):
        budget = self.db.create_step_budget(100000)
        cursor = await self._open_budgeted_cursor(budget)

        first = await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        self.assertEqual(len(first), self.BATCH_SIZE)
        steps_after_first = budget.steps_used
        self.assertEqual(budget.rows_delivered, self.BATCH_SIZE)

        # A second spot check sharing the connection runs its own budget and
        # hands over a batch without touching the first budget's counters.
        other = self.db.create_step_budget(100000)
        other_cursor = await self.db.cursor()
        await other_cursor.execute("select i from spot_check", budget=other)
        other_rows = await other_cursor.fetchmany(4, budget=other)
        self.assertEqual(len(other_rows), 4)
        self.assertEqual(other.rows_delivered, 4)
        self.assertEqual(budget.steps_used, steps_after_first)
        self.assertNotEqual(budget.id, other.id)

        # An unbudgeted verification slips in with no meter attached.
        verification = await self.db.execute("select count(*) from spot_check")
        self.assertEqual(await verification.fetchone(), (self.ROW_COUNT,))
        self.assertEqual(budget.steps_used, steps_after_first)

        # Back to the first check: the cap is still one cumulative allowance.
        second = await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        self.assertEqual(len(second), self.BATCH_SIZE)
        self.assertGreater(budget.steps_used, steps_after_first)
        self.assertEqual(budget.rows_delivered, 2 * self.BATCH_SIZE)
        self.assertIsNone(budget.stop_reason)

    async def test_budget_exhausted_before_second_batch_delivers(self):
        limit = self.second_batch_limit
        budget = self.db.create_step_budget(limit)
        cursor = await self._open_budgeted_cursor(budget)

        first = await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        self.assertEqual(len(first), self.BATCH_SIZE)
        delivered_after_first = budget.rows_delivered

        with self.assertRaises(aiosqlite.StepBudgetExceeded) as caught:
            await cursor.fetchmany(self.BATCH_SIZE, budget=budget)

        error = caught.exception
        self.assertIsInstance(error, sqlite3.OperationalError)
        self.assertEqual(str(error), "interrupted")
        self.assertEqual(error.reason, StopReason.budget)
        self.assertEqual(error.budget_id, budget.id)
        self.assertEqual(error.limit, limit)
        self.assertGreaterEqual(error.steps_used, limit)
        # The second batch never handed rows over; the first two stay taken.
        self.assertEqual(error.rows_delivered, delivered_after_first)
        self.assertEqual(budget.rows_delivered, self.BATCH_SIZE)
        self.assertIs(error.cursor, cursor)
        self.assertEqual(budget.stop_reason, StopReason.budget)

        # The registry still answers who owns the (now exhausted) allowance.
        self.assertIs(self.db.get_step_budget(budget.id), budget)
        self.assertEqual(budget.remaining, 0)

    async def test_budget_exhaustion_and_cancellation_are_distinct_stops(self):
        # First run: the remaining steps stop because the budget runs out.
        exhausted = self.db.create_step_budget(self.second_batch_limit)
        exhausted_cursor = await self._open_budgeted_cursor(exhausted)
        await exhausted_cursor.fetchmany(self.BATCH_SIZE, budget=exhausted)
        with self.assertRaises(aiosqlite.StepBudgetExceeded) as caught:
            await exhausted_cursor.fetchmany(
                self.BATCH_SIZE, budget=exhausted
            )
        self.assertEqual(caught.exception.reason, StopReason.budget)

        # Second run on a fresh budget: the caller revokes it instead.
        cancelled = self.db.create_step_budget(100000)
        cancelled_cursor = await self._open_budgeted_cursor(cancelled)
        seen = await cancelled_cursor.fetchmany(
            self.BATCH_SIZE, budget=cancelled
        )
        self.assertEqual(len(seen), self.BATCH_SIZE)
        cancelled.cancel()
        with self.assertRaises(aiosqlite.StepBudgetCancelled) as caught:
            await cancelled_cursor.fetchmany(
                self.BATCH_SIZE, budget=cancelled
            )
        self.assertEqual(caught.exception.reason, StopReason.cancelled)
        self.assertEqual(caught.exception.rows_delivered, self.BATCH_SIZE)
        self.assertEqual(cancelled.rows_delivered, self.BATCH_SIZE)

    async def test_cancel_before_worker_starts_only_keeps_returned_rows(self):
        budget = self.db.create_step_budget(100000)
        cursor = await self._open_budgeted_cursor(budget)
        returned = await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        self.assertEqual(len(returned), self.BATCH_SIZE)

        # Revoke before queuing the next fetch, so the worker has not started.
        budget.cancel()
        with self.assertRaises(aiosqlite.StepBudgetCancelled) as caught:
            await cursor.fetchmany(self.BATCH_SIZE, budget=budget)

        self.assertEqual(caught.exception.reason, StopReason.cancelled)
        self.assertEqual(budget.rows_delivered, self.BATCH_SIZE)
        self.assertIs(caught.exception.cursor, cursor)

    async def test_cancel_while_worker_is_running(self):
        entered = threading.Event()
        gate = threading.Event()

        def slow_function():
            entered.set()
            gate.wait(5)
            return 1

        await self.db.create_function("slow_udf", 0, slow_function)
        budget = self.db.create_step_budget(100000)
        cursor = await self.db.cursor()
        await cursor.execute(
            "select i, slow_udf() from spot_check", budget=budget
        )

        task = asyncio.ensure_future(cursor.fetchall(budget=budget))
        self.assertTrue(entered.wait(2))
        # The worker is actively running; cancellation must not interrupt the
        # connection globally, only this budgeted statement.
        budget.cancel()
        gate.set()

        with self.assertRaises(aiosqlite.StepBudgetCancelled) as caught:
            await task
        self.assertEqual(caught.exception.reason, StopReason.cancelled)

        # The next, unrelated statement on the same connection stays healthy.
        verification = await self.db.execute("select count(*) from spot_check")
        self.assertEqual(await verification.fetchone(), (self.ROW_COUNT,))

    async def test_late_cancel_does_not_interrupt_the_queued_verification(self):
        budget = self.db.create_step_budget(100000)
        cursor = await self._open_budgeted_cursor(budget)
        returned = await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        self.assertEqual(len(returned), self.BATCH_SIZE)

        # The first check has released the queue head.  An unbudgeted
        # verification is now waiting for the worker when the cancel lands.
        verification_task = asyncio.ensure_future(
            self.db.execute("select count(*) from spot_check")
        )
        budget.cancel()
        verification_cursor = await verification_task
        self.assertEqual(
            await verification_cursor.fetchone(), (self.ROW_COUNT,)
        )

        with self.assertRaises(aiosqlite.StepBudgetCancelled):
            await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        self.assertEqual(budget.rows_delivered, self.BATCH_SIZE)

    async def test_business_progress_handler_can_still_reject(self):
        business_calls = []

        def business_handler():
            business_calls.append(1)
            return 1

        await self.db.set_progress_handler(business_handler, 1)
        budget = self.db.create_step_budget(100000)
        cursor = await self.db.cursor()

        with self.assertRaises(aiosqlite.StepBudgetError) as caught:
            await cursor.execute(
                "select count(*) from spot_check", budget=budget
            )
        self.assertEqual(caught.exception.reason, StopReason.callback)
        self.assertTrue(business_calls)
        self.assertEqual(budget.stop_reason, StopReason.callback)

        # Removing the business handler restores normal budgeted operation.
        await self.db.set_progress_handler(None, 0)
        fresh = self.db.create_step_budget(100000)
        ok_cursor = await self._open_budgeted_cursor(fresh)
        rows = await ok_cursor.fetchmany(self.BATCH_SIZE, budget=fresh)
        self.assertEqual(len(rows), self.BATCH_SIZE)

    async def test_business_handler_keeps_its_own_cadence(self):
        calls = []

        def business_handler():
            calls.append(1)
            return 0

        await self.db.set_progress_handler(business_handler, 5)
        budget = self.db.create_step_budget(100000)
        cursor = await self._open_budgeted_cursor(budget)
        await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        self.assertTrue(calls)
        self.assertLess(len(calls), budget.steps_used)

    async def test_unbudgeted_sql_keeps_original_progress_interface(self):
        await self.db.set_progress_handler(lambda: 1, 1)
        with self.assertRaises(sqlite3.OperationalError) as caught:
            await self.db.execute("select count(*) from spot_check")
        self.assertEqual(str(caught.exception), "interrupted")
        self.assertNotIsInstance(caught.exception, aiosqlite.StepBudgetError)

        await self.db.set_progress_handler(None, 0)
        cursor = await self.db.execute("select count(*) from spot_check")
        self.assertEqual(await cursor.fetchone(), (self.ROW_COUNT,))

    async def test_connection_keeps_reading_after_budget_stops(self):
        budget = self.db.create_step_budget(self.second_batch_limit)
        cursor = await self._open_budgeted_cursor(budget)
        await cursor.fetchmany(self.BATCH_SIZE, budget=budget)
        with self.assertRaises(aiosqlite.StepBudgetExceeded):
            await cursor.fetchmany(self.BATCH_SIZE, budget=budget)

        # The interrupted statement is done, but the same connection reads on.
        follow_up = await self.db.execute("select count(*) from spot_check")
        self.assertEqual(await follow_up.fetchone(), (self.ROW_COUNT,))

        new_budget = self.db.create_step_budget(100000)
        new_cursor = await self._open_budgeted_cursor(new_budget)
        self.assertEqual(
            len(
                await new_cursor.fetchmany(
                    self.BATCH_SIZE, budget=new_budget
                )
            ),
            self.BATCH_SIZE,
        )

    async def test_two_budgets_share_connection_without_cross_accounting(self):
        first = self.db.create_step_budget(100000)
        second = self.db.create_step_budget(100000)
        first_cursor = await self._open_budgeted_cursor(first)
        second_cursor = await self._open_budgeted_cursor(second)

        await first_cursor.fetchmany(self.BATCH_SIZE, budget=first)
        await second_cursor.fetchmany(3, budget=second)
        await first_cursor.fetchmany(self.BATCH_SIZE, budget=first)

        self.assertEqual(first.rows_delivered, 2 * self.BATCH_SIZE)
        self.assertEqual(second.rows_delivered, 3)
        self.assertEqual(
            {budget.id for budget in self.db.step_budgets},
            {first.id, second.id},
        )
        self.assertIs(self.db.get_step_budget(second.id), second)

        self.db.release_step_budget(second)
        self.assertIsNone(self.db.get_step_budget(second.id))
        self.assertIs(self.db.get_step_budget(first.id), first)

    async def test_invalid_limit_rejected(self):
        for bad_limit in (0, -1):
            with self.assertRaises(ValueError):
                self.db.create_step_budget(bad_limit)

    async def test_concurrent_checks_interleave_with_one_verification(self):
        first = self.db.create_step_budget(100000)
        second = self.db.create_step_budget(100000)
        first_cursor = await self._open_budgeted_cursor(first)

        async def first_check():
            rows = await first_cursor.fetchmany(
                self.BATCH_SIZE, budget=first
            )
            # Yield so the second check and the verification can interleave.
            await asyncio.sleep(0)
            rows += await first_cursor.fetchmany(
                self.BATCH_SIZE, budget=first
            )
            return rows

        async def second_check():
            await asyncio.sleep(0)
            cursor = await self._open_budgeted_cursor(second)
            return await cursor.fetchmany(3, budget=second)

        async def verification():
            await asyncio.sleep(0)
            cursor = await self.db.execute("select count(*) from spot_check")
            return await cursor.fetchone()

        first_rows, second_rows, verified = await asyncio.gather(
            first_check(), second_check(), verification()
        )

        self.assertEqual(len(first_rows), 2 * self.BATCH_SIZE)
        self.assertEqual(len(second_rows), 3)
        self.assertEqual(verified, (self.ROW_COUNT,))
        self.assertEqual(first.rows_delivered, 2 * self.BATCH_SIZE)
        self.assertEqual(second.rows_delivered, 3)
