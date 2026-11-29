import asyncio
import typing

import pytest

import tenacity
from tenacity import (
    AsyncRetrying,
    ManifestSuperseded,
    ReceiptBusy,
    ReceiptResult,
    ReceiptSource,
    Retrying,
    retry_if_exception_type,
    retry_if_result,
    stop_after_attempt,
)
from tenacity.wait import wait_none


class World:
    def __init__(self, receipt_enabled: bool = True) -> None:
        self.reads: list[typing.Any] = [7, (41, 0), (42, 7), (43, 0)]
        self.read_index = 0
        self.result_seen: list[typing.Any] = []
        self.write_versions: list[int] = []
        self.sleep_outcomes: list[typing.Any] = []
        self.write_calls = 0
        self.receipt_enabled = receipt_enabled

    def write(self, manifest: int) -> str:
        self.write_versions.append(manifest)
        self.write_calls += 1
        if self.write_calls == 1:
            raise ReceiptBusy
        if self.write_calls == 2:
            raise ManifestSuperseded
        return f"R{manifest}-901"

    def read(self) -> typing.Any:
        value = self.reads[self.read_index]
        self.read_index += 1
        if isinstance(value, tuple):
            manifest, delta = value
            return ReceiptResult(
                delta, lambda m=manifest: self.write(m), version=manifest
            )
        return value

    def result_rule(self, value: typing.Any) -> bool:
        self.result_seen.append(value)
        return value == 7

    def before_sleep(self, state: tenacity.RetryCallState) -> None:
        self.sleep_outcomes.append(state.outcome)

    def retry_rule(self) -> typing.Any:
        return retry_if_result(self.result_rule) | retry_if_exception_type(
            (ReceiptBusy, ManifestSuperseded)
        )

    def expected_sleeps(self) -> list[typing.Any]:
        return [
            ("result", 7),
            ("error", "ReceiptBusy"),
            ("error", "ManifestSuperseded"),
            ("result", 7),
        ]

    def observed_sleeps(self) -> list[typing.Any]:
        return [
            ("error", type(outcome.exception()).__name__)
            if outcome.failed
            else ("result", outcome.result())
            for outcome in self.sleep_outcomes
        ]


def test_direct_call_writes_receipt_after_judgement() -> None:
    world = World()
    retrying = Retrying(
        retry=world.retry_rule(),
        stop=stop_after_attempt(10),
        wait=wait_none(),
        before_sleep=world.before_sleep,
        receipt=True,
    )

    assert retrying(world.read) == "R43-901"
    assert world.result_seen == [7, 0, 7, 0]
    assert world.write_versions == [41, 41, 43]
    assert world.observed_sleeps() == world.expected_sleeps()
    assert retrying.receipt_value == "R43-901"
    assert retrying.receipt_source == ReceiptSource.RECEIPT


def test_attempt_block_skips_body_for_write_only_retry() -> None:
    world = World()
    body_calls: list[int] = []
    retrying = Retrying(
        retry=world.retry_rule(),
        stop=stop_after_attempt(10),
        wait=wait_none(),
        before_sleep=world.before_sleep,
        receipt=True,
    )

    for attempt in retrying:
        with attempt:
            body_calls.append(attempt.retry_state.attempt_number)
            envelope = world.read()
            if isinstance(envelope, ReceiptResult):
                attempt.set_result(envelope.result, envelope.write)
            else:
                attempt.set_result(envelope)

    assert body_calls == [1, 2, 4, 5]
    assert world.result_seen == [7, 0, 7, 0]
    assert world.write_versions == [41, 41, 43]
    assert retrying.receipt_value == "R43-901"
    assert retrying.receipt_source == ReceiptSource.RECEIPT


def test_block_does_not_judge_result_until_normal_exit() -> None:
    judged: list[typing.Any] = []

    retrying = Retrying(
        retry=retry_if_result(lambda value: judged.append(value) or value == 7),
        stop=stop_after_attempt(2),
        wait=wait_none(),
        receipt=True,
    )

    with pytest.raises(RuntimeError, match="body failed"):
        for attempt in retrying:
            with attempt:
                attempt.set_result(0)
                raise RuntimeError("body failed")

    assert judged == []


def test_stop_shorter_than_receipt_busy_hands_callback_original_error() -> None:
    world = World()
    seen: list[typing.Any] = []

    def callback(state: tenacity.RetryCallState) -> None:
        outcome = typing.cast("tenacity.Future", state.outcome)
        if outcome.failed:
            seen.append(type(outcome.exception()).__name__)
        else:
            seen.append(outcome.result())

    retrying = Retrying(
        retry=world.retry_rule(),
        stop=stop_after_attempt(2),
        wait=wait_none(),
        retry_error_callback=callback,
        receipt=True,
    )

    assert retrying(world.read) is None
    assert seen == ["ReceiptBusy"]
    assert world.write_versions == [41]
    assert retrying.receipt_source == ReceiptSource.RETRY_ERROR_CALLBACK


def test_none_receipt_is_distinct_from_manual_triage() -> None:
    def write() -> None:
        return None

    retrying = Retrying(
        retry=retry_if_result(lambda value: value == 7),
        stop=stop_after_attempt(3),
        wait=wait_none(),
        receipt=True,
    )

    assert retrying(lambda: ReceiptResult(0, write)) is None
    assert retrying.receipt_source == ReceiptSource.RECEIPT


def test_attempt_block_exposes_delivered_value_and_source() -> None:
    world = World()
    retrying = Retrying(
        retry=world.retry_rule(),
        stop=stop_after_attempt(10),
        wait=wait_none(),
        receipt=True,
    )

    for attempt in retrying:
        with attempt:
            envelope = world.read()
            if isinstance(envelope, ReceiptResult):
                attempt.set_result(envelope.result, envelope.write)
            else:
                attempt.set_result(envelope)

    assert retrying.receipt_value == "R43-901"
    assert retrying.receipt_source == ReceiptSource.RECEIPT


def test_unopt_in_calls_keep_existing_behaviour() -> None:
    values = iter([7, 0])

    def call() -> int:
        return next(values)

    retrying = Retrying(
        retry=retry_if_result(lambda value: value == 7),
        stop=stop_after_attempt(5),
        wait=wait_none(),
    )

    assert retrying(call) == 0


def test_manifest_superseded_requires_result_to_be_read_again() -> None:
    world = World()
    retrying = Retrying(
        retry=world.retry_rule(),
        stop=stop_after_attempt(10),
        wait=wait_none(),
        receipt=True,
    )

    assert retrying(world.read) == "R43-901"
    assert world.read_index == 4
    assert world.result_seen == [7, 0, 7, 0]


def _async_world() -> tuple[World, typing.Callable[[], typing.Awaitable[typing.Any]]]:
    world = World()
    reads = list(world.reads)
    state = {"index": 0}

    async def write(manifest: int) -> str:
        await asyncio.sleep(0)
        return world.write(manifest)

    async def read() -> typing.Any:
        await asyncio.sleep(0)
        value = reads[state["index"]]
        state["index"] += 1
        if isinstance(value, tuple):
            manifest, delta = value
            return ReceiptResult(delta, lambda: write(manifest), version=manifest)
        return value

    return world, read


def test_async_direct_call_awaits_writer() -> None:
    world, read = _async_world()

    async def main() -> typing.Any:
        retrying = AsyncRetrying(
            retry=world.retry_rule(),
            stop=stop_after_attempt(10),
            wait=wait_none(),
            before_sleep=world.before_sleep,
            receipt=True,
        )
        result = await retrying(read)
        return retrying, result

    retrying, result = asyncio.run(main())
    assert result == "R43-901"
    assert world.result_seen == [7, 0, 7, 0]
    assert world.write_versions == [41, 41, 43]
    assert world.observed_sleeps() == world.expected_sleeps()
    assert retrying.receipt_source == ReceiptSource.RECEIPT


def test_async_attempt_block_skips_body_for_write_only_retry() -> None:
    world, read = _async_world()
    body_calls: list[int] = []

    async def main() -> AsyncRetrying:
        retrying = AsyncRetrying(
            retry=world.retry_rule(),
            stop=stop_after_attempt(10),
            wait=wait_none(),
            receipt=True,
        )
        async for attempt in retrying:
            with attempt:
                body_calls.append(attempt.retry_state.attempt_number)
                envelope = await read()
                if isinstance(envelope, ReceiptResult):
                    attempt.set_result(envelope.result, envelope.write)
                else:
                    attempt.set_result(envelope)
        return retrying

    retrying = asyncio.run(main())
    assert body_calls == [1, 2, 4, 5]
    assert world.write_versions == [41, 41, 43]
    assert retrying.receipt_value == "R43-901"
    assert retrying.receipt_source == ReceiptSource.RECEIPT


def test_receipt_result_accepts_keyword_aliases() -> None:
    calls: list[object] = []

    def writer() -> str:
        calls.append("called")
        return "R1"

    envelope = ReceiptResult(delta=0, writer=writer, version=1)
    assert envelope.result == 0
    assert envelope.value == 0
    assert envelope.discrepancy == 0
    assert envelope.write is writer
    assert envelope.commit is writer
    assert envelope.receipt is writer


def test_writer_receives_result_only_when_declared() -> None:
    received: list[object] = []

    def takes_result(delta: object) -> str:
        received.append(delta)
        return "R"

    retrying = Retrying(
        retry=retry_if_result(lambda value: value == 7),
        stop=stop_after_attempt(2),
        wait=wait_none(),
        receipt=True,
    )
    assert retrying(lambda: ReceiptResult(0, takes_result)) == "R"
    assert received == [0]

    without: list[bool] = []

    def takes_nothing() -> str:
        without.append(True)
        return "R2"

    assert retrying(lambda: ReceiptResult(0, takes_nothing)) == "R2"
    assert without


def test_receipt_source_result_for_plain_result() -> None:
    retrying = Retrying(
        retry=retry_if_result(lambda value: value == 7),
        stop=stop_after_attempt(2),
        wait=wait_none(),
        receipt=True,
    )
    assert retrying(lambda: 0) == 0
    assert retrying.receipt_source == ReceiptSource.RESULT


def test_write_error_not_retried_propagates() -> None:
    def write() -> str:
        raise RuntimeError("disk full")

    retrying = Retrying(
        retry=retry_if_result(lambda value: value == 7)
        | retry_if_exception_type((ReceiptBusy, ManifestSuperseded)),
        stop=stop_after_attempt(3),
        wait=wait_none(),
        receipt=True,
    )
    with pytest.raises(RuntimeError, match="disk full"):
        retrying(lambda: ReceiptResult(0, write))
