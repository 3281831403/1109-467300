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

"""Tests for notification-driven supplementary reads on AsyncRetrying.

The narrative uses seconds 5/6/7; the tests scale those down to a few hundred
milliseconds while preserving the relative ordering (a notice at the limit
before the timeout settles, one after settlement, and a slow worker that only
recovers later).
"""

import asyncio
import contextlib
import unittest
from collections.abc import Coroutine, Hashable, Mapping
from typing import Any, TypeVar, cast

from tenacity import (
    RetryCallState,
    RetryError,
    retry_if_result,
    stop_after_attempt,
)
from tenacity.asyncio import (
    AsyncRetrying,
    NotificationBus,
    NotificationRetry,
    NotificationTrigger,
    ReadReceipt,
)
from tenacity.wait import wait_fixed

_T = TypeVar("_T")


def notice_seq(trigger: NotificationTrigger) -> int:
    """Narrow a non-timeout trigger to its notification sequence."""
    assert trigger.notification is not None
    return trigger.notification.sequence


# (attempt number, (trigger kind, notification sequence or None), observed map)
LogEntry = tuple[int, tuple[str, int | None], dict[Hashable, int]]


def run(coro: Coroutine[Any, Any, _T]) -> _T:
    return asyncio.run(coro)


class PartitionStore:
    """In-memory read source: every read reports the current sequence per part."""

    def __init__(self, initial: dict[str, int]) -> None:
        self._sequences: dict[str, int] = dict(initial)

    def advance(self, partition: str, sequence: int) -> None:
        self._sequences[partition] = sequence

    def read(self) -> ReadReceipt:
        # A receipt is always produced, even when the read finds nothing new.
        return ReadReceipt(cast("Mapping[Hashable, int]", self._sequences))


def trigger_kind(retry_state: RetryCallState) -> tuple[str, int | None]:
    trigger = retry_state.notification_trigger
    if trigger is None:
        return ("initial", None)
    if trigger.timed_out:
        return ("timeout", None)
    assert trigger.notification is not None
    return ("notification", trigger.notification.sequence)


async def drive(
    retrying: AsyncRetrying, store: PartitionStore, log: list[LogEntry]
) -> None:
    # The predicate always asks to retry, so the loop ends with a RetryError once
    # the stop rule is reached; the per-attempt log is what we assert against.
    with contextlib.suppress(RetryError):
        async for attempt in retrying:
            with attempt:
                pass
            state = attempt.retry_state
            receipt = store.read()
            log.append(
                (state.attempt_number, trigger_kind(state), dict(receipt.observed))
            )
            state.set_result(receipt)


def make_retrying(
    config: NotificationRetry, max_attempts: int, limit: float
) -> AsyncRetrying:
    return AsyncRetrying(
        stop=stop_after_attempt(max_attempts),
        wait=wait_fixed(limit),
        retry=retry_if_result(lambda _receipt: True),
        notification=config,
    )


def kinds(log: list[LogEntry]) -> list[tuple[int, tuple[str, int | None]]]:
    return [(attempt, kind) for (attempt, kind, _receipt) in log]


def receipts(log: list[LogEntry]) -> list[dict[Hashable, int]]:
    return [receipt for (_attempt, _kind, receipt) in log]


class NotificationWaitUnitTests(unittest.TestCase):
    def test_already_published_notification_releases_immediately(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            bus.publish("west", 9)
            session = NotificationRetry(
                bus, ["west"], initial_observed={"west": 7}
            ).start_session()
            trigger = await session.wait(10.0)
            assert not trigger.timed_out
            assert trigger.notification is not None
            assert trigger.notification.partition == "west"
            assert trigger.notification.sequence == 9

        run(scenario())

    def test_no_notification_hits_wait_limit(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            session = NotificationRetry(
                bus, ["east"], initial_observed={"east": 1}
            ).start_session()
            trigger = await session.wait(0.02)
            assert trigger.timed_out
            assert trigger.notification is None

        run(scenario())

    def test_one_notification_triggers_at_most_once_per_call(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            session = NotificationRetry(
                bus, ["west"], initial_observed={"west": 7}
            ).start_session()
            bus.publish("west", 8)

            first = await session.wait(10.0)
            assert notice_seq(first) == 8
            # Re-sending the same sequence must not release another read.
            bus.publish("west", 8)
            second = await session.wait(0.02)
            assert second.timed_out

        run(scenario())

    def test_observed_version_blocks_stale_notification(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            session = NotificationRetry(
                bus, ["west"], initial_observed={"west": 7}
            ).start_session()
            # The call has now actually read up to 9.
            session.record(ReadReceipt({"west": 9}))
            bus.publish("west", 9)
            assert (await session.wait(0.02)).timed_out
            # A strictly newer notice can still release it.
            bus.publish("west", 10)
            trigger = await session.wait(10.0)
            assert notice_seq(trigger) == 10

        run(scenario())

    def test_calls_are_independent(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            first = config.start_session()
            second = config.start_session()
            bus.publish("west", 8)

            assert notice_seq(await first.wait(10.0)) == 8
            # The first call consuming notice 8 does not consume it for the
            # second call.
            assert notice_seq(await second.wait(10.0)) == 8

        run(scenario())

    def test_other_partitions_are_ignored(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            session = NotificationRetry(
                bus, ["west"], initial_observed={"west": 7}
            ).start_session()
            bus.publish("east", 100)
            assert (await session.wait(0.02)).timed_out

        run(scenario())


class AsyncRetryingNotificationTests(unittest.TestCase):
    def test_notice_at_limit_before_settlement_releases_read(self) -> None:
        async def scenario() -> None:
            limit = 0.05
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            retrying = make_retrying(config, max_attempts=2, limit=limit)
            store = PartitionStore({"west": 7})
            log: list[LogEntry] = []

            async def publish_then_recover() -> None:
                # Notice 8 lands at the limit instant, before the timeout
                # settles. The data it announces is served by the time the
                # released supplementary read actually runs.
                await asyncio.sleep(limit)
                bus.publish("west", 8)
                store.advance("west", 8)

            worker = asyncio.create_task(publish_then_recover())
            await drive(retrying, store, log)
            await worker

            # Attempt 1 is the immediate read; the single supplementary read
            # (attempt 2) was released by notice 8, whose receipt reports west 8.
            assert kinds(log) == [
                (1, ("initial", None)),
                (2, ("notification", 8)),
            ]
            assert receipts(log)[1]["west"] == 8

        run(scenario())

    def test_notice_after_settlement_makes_first_supplement_a_timeout(self) -> None:
        async def scenario() -> None:
            limit = 0.05
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            retrying = make_retrying(config, max_attempts=2, limit=limit)
            store = PartitionStore({"west": 7})
            log: list[LogEntry] = []

            async def late_notice() -> None:
                # Published only after the timeout has settled.
                await asyncio.sleep(limit + 0.03)
                bus.publish("west", 8)

            worker = asyncio.create_task(late_notice())
            await drive(retrying, store, log)
            await worker

            assert kinds(log) == [
                (1, ("initial", None)),
                (2, ("timeout", None)),
            ]

        run(scenario())

    def test_timeout_then_newer_notice_releases_next_round(self) -> None:
        async def scenario() -> None:
            limit = 0.04
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            # Three attempts -> two waits: the first times out (the notices
            # arrive after it settles), then the already-published newest notice
            # releases the second wait.
            retrying = make_retrying(config, max_attempts=3, limit=limit)
            store = PartitionStore({"west": 7})
            log: list[LogEntry] = []

            async def notices() -> None:
                await asyncio.sleep(limit + 0.03)
                # Both are published only after round 1's timeout settled, and
                # well before round 2 reaches its wait limit.
                bus.publish("west", 8)
                bus.publish("west", 9)

            worker = asyncio.create_task(notices())
            await drive(retrying, store, log)
            await worker

            assert kinds(log) == [
                (1, ("initial", None)),
                (2, ("timeout", None)),
                (3, ("notification", 9)),
            ]

        run(scenario())

    def test_resend_of_same_sequence_does_not_trigger(self) -> None:
        async def scenario() -> None:
            limit = 0.03
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            retrying = make_retrying(config, max_attempts=4, limit=limit)
            store = PartitionStore({"west": 7})
            log: list[LogEntry] = []

            async def notices() -> None:
                await asyncio.sleep(0.01)
                bus.publish("west", 8)
                for _ in range(2):
                    await asyncio.sleep(0.02)
                    bus.publish("west", 8)  # duplicate re-sends

            worker = asyncio.create_task(notices())
            await drive(retrying, store, log)
            await worker

            observed = kinds(log)
            assert observed[0] == (1, ("initial", None))
            assert observed[1] == (2, ("notification", 8))
            # Without a newer notice, later rounds only read on the timeout.
            assert observed[2] == (3, ("timeout", None))
            assert observed[3] == (4, ("timeout", None))

        run(scenario())

    def test_observed_version_prevents_renotification(self) -> None:
        async def scenario() -> None:
            limit = 0.03
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            retrying = make_retrying(config, max_attempts=2, limit=limit)
            store = PartitionStore({"west": 7})
            log: list[LogEntry] = []

            async def notices() -> None:
                await asyncio.sleep(0.01)
                bus.publish("west", 9)
                # The data announced by notice 9 is served from now on.
                store.advance("west", 9)

            worker = asyncio.create_task(notices())
            await drive(retrying, store, log)
            await worker
            assert kinds(log)[1] == (2, ("notification", 9))
            assert receipts(log)[1]["west"] == 9

            # A follow-up call continuing from sequence 9 must not be re-released
            # by the already-seen notice 9; it waits out the limit.
            config2 = NotificationRetry(bus, ["west"], initial_observed={"west": 9})
            retrying2 = make_retrying(config2, max_attempts=2, limit=limit)
            log2: list[LogEntry] = []
            await drive(retrying2, store, log2)
            assert kinds(log2)[1] == (2, ("timeout", None))

        run(scenario())

    def test_late_starting_call_uses_newest_published_notification(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            bus.publish("west", 8)
            bus.publish("west", 9)
            # A call that only starts waiting long after 9 was published goes
            # straight to the newest notice rather than replaying notice 8.
            session = NotificationRetry(
                bus, ["west"], initial_observed={"west": 7}
            ).start_session()
            trigger = await session.wait(10.0)
            assert notice_seq(trigger) == 9

        run(scenario())

    def test_waiting_and_resending_do_not_consume_attempts(self) -> None:
        async def scenario() -> None:
            limit = 0.02
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            retrying = make_retrying(config, max_attempts=3, limit=limit)
            store = PartitionStore({"west": 7})
            log: list[LogEntry] = []

            async def notices() -> None:
                for _ in range(5):
                    await asyncio.sleep(0.005)
                    bus.publish("west", 8)  # repeated, same sequence

            worker = asyncio.create_task(notices())
            await drive(retrying, store, log)
            await worker

            # Exactly three reads regardless of how many notices/timeouts fired.
            assert [entry[0] for entry in log] == [1, 2, 3]

        run(scenario())

    def test_partition_without_notification_only_times_out(self) -> None:
        async def scenario() -> None:
            limit = 0.03
            bus = NotificationBus()
            config = NotificationRetry(bus, ["east"], initial_observed={"east": 0})
            retrying = make_retrying(config, max_attempts=2, limit=limit)
            store = PartitionStore({"east": 0})
            log: list[LogEntry] = []

            async def west_noise() -> None:
                await asyncio.sleep(0.01)
                bus.publish("west", 8)  # different partition, must be ignored

            worker = asyncio.create_task(west_noise())
            await drive(retrying, store, log)
            await worker

            assert kinds(log)[1] == (2, ("timeout", None))

        run(scenario())

    def test_concurrent_calls_share_a_bus_without_interference(self) -> None:
        async def scenario() -> None:
            limit = 0.05
            bus = NotificationBus()
            west = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            east = NotificationRetry(bus, ["east"], initial_observed={"east": 0})
            retrying_west = make_retrying(west, max_attempts=2, limit=limit)
            retrying_east = make_retrying(east, max_attempts=2, limit=limit)
            west_store = PartitionStore({"west": 7})
            east_store = PartitionStore({"east": 0})
            west_log: list[LogEntry] = []
            east_log: list[LogEntry] = []

            async def notices() -> None:
                await asyncio.sleep(0.01)
                bus.publish("west", 8)
                west_store.advance("west", 8)
                # No east notification: that call must only read on the timeout.

            worker = asyncio.create_task(notices())
            await asyncio.gather(
                drive(retrying_west, west_store, west_log),
                drive(retrying_east, east_store, east_log),
            )
            await worker

            assert kinds(west_log)[1] == (2, ("notification", 8))
            assert kinds(east_log)[1] == (2, ("timeout", None))

        run(scenario())

    def test_receipt_of_extracts_observed_versions(self) -> None:
        async def scenario() -> None:
            bus = NotificationBus()
            config = NotificationRetry(
                bus,
                ["west"],
                initial_observed={"west": 7},
                receipt_of=lambda payload: payload["versions"],
            )
            session = config.start_session()
            session.record({"versions": {"west": 9}})
            bus.publish("west", 9)
            # 9 has been observed, so it cannot release another read.
            assert (await session.wait(0.02)).timed_out

        run(scenario())

    def test_direct_call_path_exposes_trigger_via_before(self) -> None:
        async def scenario() -> None:
            limit = 0.03
            bus = NotificationBus()
            config = NotificationRetry(bus, ["west"], initial_observed={"west": 7})
            store = PartitionStore({"west": 7})
            seen: list[tuple[int, tuple[str, int | None]]] = []

            async def before(retry_state: RetryCallState) -> None:
                # Runs immediately before each attempt, so it observes the
                # trigger (if any) that released the upcoming read.
                seen.append((retry_state.attempt_number, trigger_kind(retry_state)))

            retrying = AsyncRetrying(
                stop=stop_after_attempt(2),
                wait=wait_fixed(limit),
                retry=retry_if_result(lambda _receipt: True),
                notification=config,
                before=before,
            )

            async def publish() -> None:
                await asyncio.sleep(0.01)
                bus.publish("west", 8)
                store.advance("west", 8)

            async def read() -> ReadReceipt:
                return store.read()

            worker = asyncio.create_task(publish())
            with contextlib.suppress(RetryError):
                await retrying(read)
            await worker

            assert seen == [
                (1, ("initial", None)),
                (2, ("notification", 8)),
            ]

        run(scenario())


if __name__ == "__main__":
    unittest.main()
