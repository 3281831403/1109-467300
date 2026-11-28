"""Tests for generator round-trip validation enabled through `validate_call(roundtrip=True)`."""

from __future__ import annotations

import asyncio
import contextvars
import gc
from collections.abc import AsyncGenerator, Generator
from functools import partial
from typing import Any

import pytest

from pydantic import (
    AcknowledgementConflict,
    BaseModel,
    PydanticUserError,
    Rescan,
    StaleAcknowledgement,
    StreamClosedError,
    ValidationError,
    validate_call,
)


class Reading(BaseModel):
    qty: int


class SyncCleaner:
    """Synchronous cleaner: each confirmation adds the received count to a running total."""

    @validate_call(roundtrip=True)
    def clean(self, base: int) -> Generator[Reading, int, int]:
        total = base
        while True:
            try:
                received = yield Reading(qty=total)
            except Rescan:
                yield Reading(qty=total)
                continue
            if received is None:
                continue
            total += received
            if total >= 10:
                return total


def test_roundtrip_validates_each_yield_send_and_return() -> None:
    cleaner = SyncCleaner()
    stream = cleaner.clean(1)

    first = next(stream)
    assert isinstance(first, Reading)
    assert first.qty == 1

    second = stream.send(2)
    assert second.qty == 3

    with pytest.raises(StopIteration) as exc_info:
        stream.send(7)
    # The normal return value is the validated total, exposed through StopIteration.value.
    assert exc_info.value.value == 10


def test_roundtrip_none_advances_without_validation() -> None:
    cleaner = SyncCleaner()
    stream = cleaner.clean(0)

    first = next(stream)
    assert first.qty == 0
    again = stream.send(None)
    assert again.qty == 0


def test_roundtrip_batch_arguments_are_validated() -> None:
    with pytest.raises(ValidationError) as exc_info:
        SyncCleaner().clean(base='not-an-int')
    assert exc_info.value.errors()[0]['loc'] == ('base',)


def test_roundtrip_rescan_keeps_occurrence_and_validates_replacement() -> None:
    cleaner = SyncCleaner()
    stream = cleaner.clean(0)

    first = next(stream)
    assert first.qty == 0

    replacement = stream.throw(Rescan())
    assert replacement.qty == 0

    # The scanning position did not move: the next confirmation still produces reading 0.
    assert next(stream).qty == 0


def test_roundtrip_rescan_replacement_is_validated() -> None:
    @validate_call(roundtrip=True)
    def cleaner() -> Generator[Reading, int, int]:
        try:
            yield Reading(qty=1)
        except Rescan:
            yield {'qty': 'bad'}
        return 0

    stream = cleaner()
    next(stream)
    with pytest.raises(ValidationError) as exc_info:
        stream.throw(Rescan())
    assert exc_info.value.errors()[0]['loc'] == ('output', 0, 'qty')

    # A bad output finalizes the generator once and then the stream is over.
    with pytest.raises(StopIteration):
        next(stream)


def test_roundtrip_bad_send_points_to_current_reading_and_keeps_position() -> None:
    cleaner = SyncCleaner()
    stream = cleaner.clean(0)
    next(stream)
    stream.send(2)  # moves to reading occurrence 1

    with pytest.raises(ValidationError) as exc_info:
        stream.send('nope')
    assert exc_info.value.errors()[0]['loc'] == ('input', 1)

    # The cleaner stays on this reading: a valid value still drives the same position.
    next_reading = stream.send(3)
    assert next_reading.qty == 5
    assert stream.send(None).qty == 5


def test_roundtrip_bad_yield_points_to_occurrence_and_field() -> None:
    finalized = []

    @validate_call(roundtrip=True)
    def cleaner() -> Generator[Reading, int, int]:
        try:
            yield Reading(qty=1)
            yield {'qty': 'bad'}
        finally:
            finalized.append(True)
        return 0

    stream = cleaner()
    next(stream)
    with pytest.raises(ValidationError) as exc_info:
        next(stream)
    error = exc_info.value.errors()[0]
    assert error['loc'] == ('output', 1, 'qty')

    # Finalization happens exactly once; afterwards the stream is finished.
    assert finalized == [True]
    with pytest.raises(StopIteration):
        next(stream)
    stream.close()
    assert finalized == [True]


def test_roundtrip_bad_return_value_is_validated() -> None:
    @validate_call(roundtrip=True)
    def cleaner() -> Generator[Reading, int, int]:
        yield Reading(qty=1)
        return 'not-a-total'

    stream = cleaner()
    next(stream)
    with pytest.raises(ValidationError) as exc_info:
        stream.send(1)
    assert exc_info.value.errors()[0]['loc'] == ('output',)


def test_roundtrip_close_is_idempotent() -> None:
    cleaner = SyncCleaner()
    stream = cleaner.clean(0)
    next(stream)
    stream.close()
    stream.close()
    with pytest.raises(StopIteration):
        next(stream)


def test_roundtrip_supports_partial() -> None:
    def cleaner(base: int) -> Generator[Reading, int, int]:
        total = base
        while True:
            received = yield Reading(qty=total)
            total += received
            if total > 5:
                return total

    wrapped = validate_call(partial(cleaner, 1), roundtrip=True)
    stream = wrapped()
    assert next(stream).qty == 1
    with pytest.raises(StopIteration) as exc_info:
        stream.send(5)
    assert exc_info.value.value == 6


def test_roundtrip_requires_generator_function() -> None:
    with pytest.raises(PydanticUserError, match='generator function'):

        @validate_call(roundtrip=True)
        def plain(value: int) -> int:
            return value


def test_roundtrip_bare_annotation_falls_back_to_any() -> None:
    @validate_call(roundtrip=True)
    def cleaner() -> Generator:
        received = yield {'qty': 'untyped'}
        return received

    stream = cleaner()
    assert next(stream) == {'qty': 'untyped'}
    with pytest.raises(StopIteration) as exc_info:
        stream.send(object())
    assert exc_info.value.value is not None


def test_validate_call_without_roundtrip_leaves_generator_untouched() -> None:
    @validate_call
    def cleaner() -> Generator[Reading, int, int]:
        received = yield Reading(qty=1)
        return received

    stream = cleaner()
    # Without round-trip validation the raw generator is returned, no wrapper protocol.
    assert inspect_isgenerator(stream)
    assert next(stream).qty == 1
    with pytest.raises(StopIteration) as exc_info:
        stream.send(2)
    assert exc_info.value.value == 2


def inspect_isgenerator(obj: Any) -> bool:
    import inspect

    return inspect.isgenerator(obj)


class AsyncWarehouse:
    """Async cleaner whose device side blocks on an event to simulate acknowledgement latency."""

    def __init__(self) -> None:
        self.device_received: list[int] = []
        self.release = asyncio.Event()

    @validate_call(roundtrip=True)
    async def clean(self) -> AsyncGenerator[Reading, int]:
        total = 0
        while True:
            received = yield Reading(qty=total)
            self.device_received.append(received)
            await self.release.wait()
            total += received


def test_async_roundtrip_validates_yield_and_send() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()

        first = await stream.__anext__()
        assert first.qty == 0
        assert stream.current_occurrence == 0

        warehouse.release.set()
        second = await stream.acknowledge(2, occurrence=0, request='K')
        assert second.qty == 2
        assert stream.current_occurrence == 1
        assert warehouse.device_received == [2]

        with pytest.raises(ValidationError) as exc_info:
            await stream.asend('bad')
        assert exc_info.value.errors()[0]['loc'] == ('input', 1)

        await stream.aclose()
        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()

    asyncio.run(run())


def test_async_acknowledgement_is_cached_and_drives_device_once() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()
        await stream.__anext__()

        warehouse.release.set()
        first = await stream.acknowledge(2, occurrence=0, request='K')
        second = await stream.acknowledge(2, occurrence=0, request='K')

        assert first == second
        assert warehouse.device_received == [2]
        await stream.aclose()

    asyncio.run(run())


def test_async_same_content_gets_new_occurrence() -> None:
    @validate_call(roundtrip=True)
    async def cleaner() -> AsyncGenerator[Reading, int]:
        for _ in range(2):
            yield Reading(qty=7)

    async def run() -> None:
        stream = cleaner()
        first = await stream.__anext__()
        assert first.qty == 7
        assert stream.current_occurrence == 0

        # The confirmation hands back a reading with identical content but a new occurrence.
        second = await stream.acknowledge(0, occurrence=0, request='K')
        assert second.qty == 7
        assert stream.current_occurrence == 1
        assert second is not first

        await stream.aclose()

    asyncio.run(run())


def test_async_conflicting_value_never_reaches_device() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()
        await stream.__anext__()

        async def acknowledge() -> Reading:
            return await stream.acknowledge(2, occurrence=0, request='K')

        waiting = asyncio.create_task(acknowledge())
        await asyncio.sleep(0.01)

        with pytest.raises(AcknowledgementConflict):
            await stream.acknowledge(3, occurrence=0, request='K')
        assert warehouse.device_received == [2]

        warehouse.release.set()
        assert (await waiting).qty == 2
        assert warehouse.device_received == [2]
        await stream.aclose()

    asyncio.run(run())


def test_async_unknown_request_on_handed_over_occurrence_is_stale() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()
        await stream.__anext__()
        warehouse.release.set()
        await stream.acknowledge(2, occurrence=0, request='K')

        with pytest.raises(StaleAcknowledgement):
            await stream.acknowledge(4, occurrence=0, request='L')
        assert warehouse.device_received == [2]
        await stream.aclose()

    asyncio.run(run())


def test_async_headline_timeout_conflict_close_and_refetch() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()
        await stream.__anext__()  # first order delivered, occurrence 0

        # Task A times out while waiting for its confirmation.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(stream.acknowledge(2, occurrence=0, request='K'), timeout=0.02)
        assert warehouse.device_received == [2]

        # Task B keeps waiting with the original occurrence, request and value.
        waiting = asyncio.create_task(stream.acknowledge(2, occurrence=0, request='K'))
        await asyncio.sleep(0)

        # Another call reuses request K with a different value: conflict, no second device drive.
        with pytest.raises(AcknowledgementConflict):
            await stream.acknowledge(3, occurrence=0, request='K')

        # Closing starts while the confirmation is still in flight and waits for the device.
        closing = asyncio.create_task(stream.aclose())
        await asyncio.sleep(0.01)
        assert not closing.done()

        # Task A's retry with value 3 still conflicts with the cached request K.
        with pytest.raises(AcknowledgementConflict):
            await stream.acknowledge(3, occurrence=0, request='K')

        warehouse.release.set()
        second_reading = await waiting
        await closing
        assert second_reading.qty == 2
        assert warehouse.device_received == [2]

        # Even after close, the original request returns the same validated result.
        refetched = await stream.acknowledge(2, occurrence=0, request='K')
        assert refetched == second_reading

        # New confirmations are rejected once closing has started.
        with pytest.raises(StreamClosedError):
            await stream.acknowledge(5, occurrence=1, request='M')

    asyncio.run(run())


def test_async_timed_out_confirmation_survives_garbage_collection() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()
        await stream.__anext__()

        # The caller gives up waiting, but the confirmation keeps driving the device.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(stream.acknowledge(2, occurrence=0, request='K'), timeout=0.02)
        assert warehouse.device_received == [2]

        for _ in range(3):
            gc.collect()
            await asyncio.sleep(0)

        # Releasing the device and reusing the original request still yields the result once.
        warehouse.release.set()
        result = await stream.acknowledge(2, occurrence=0, request='K')
        assert result.qty == 2
        assert warehouse.device_received == [2]
        await stream.aclose()

    asyncio.run(run())


def test_async_close_keeps_inflight_confirmation_result() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()
        await stream.__anext__()

        in_flight = asyncio.create_task(stream.acknowledge(2, occurrence=0, request='K'))
        await asyncio.sleep(0)

        closing = asyncio.create_task(stream.aclose())
        await asyncio.sleep(0.01)
        assert not closing.done()

        with pytest.raises(StreamClosedError):
            await stream.acknowledge(3, occurrence=0, request='L')

        warehouse.release.set()
        assert (await in_flight).qty == 2
        await closing

    asyncio.run(run())


def test_async_close_delivers_inflight_validation_error() -> None:
    @validate_call(roundtrip=True)
    async def cleaner() -> AsyncGenerator[Reading, int]:
        yield Reading(qty=1)
        yield {'qty': 'bad'}

    async def run() -> None:
        stream = cleaner()
        await stream.__anext__()

        in_flight = asyncio.create_task(stream.acknowledge(2, occurrence=0, request='K'))
        await asyncio.sleep(0)

        closing = asyncio.create_task(stream.aclose())
        with pytest.raises(ValidationError) as exc_info:
            await in_flight
        assert exc_info.value.errors()[0]['loc'] == ('output', 1, 'qty')
        await closing

        # The cached error is still retrievable after closing, validation is not rerun.
        with pytest.raises(ValidationError) as refetched:
            await stream.acknowledge(2, occurrence=0, request='K')
        assert refetched.value.errors()[0]['loc'] == ('output', 1, 'qty')

    asyncio.run(run())


def test_async_final_confirmation_exhausts_stream() -> None:
    @validate_call(roundtrip=True)
    async def cleaner() -> AsyncGenerator[Reading, int]:
        yield Reading(qty=1)

    async def run() -> None:
        stream = cleaner()
        await stream.__anext__()
        result = await stream.acknowledge(2, occurrence=0, request='K')
        assert result is None

        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()
        # Closing an exhausted stream is a no-op rather than an error.
        await stream.aclose()

    asyncio.run(run())


def test_async_independent_streams_have_own_progress_for_same_request() -> None:
    async def run() -> None:
        first_warehouse = AsyncWarehouse()
        second_warehouse = AsyncWarehouse()
        first = first_warehouse.clean()
        second = second_warehouse.clean()

        await first.__anext__()
        await second.__anext__()
        first_warehouse.release.set()
        second_warehouse.release.set()

        first_result = await first.acknowledge(2, occurrence=0, request='K')
        second_result = await second.acknowledge(5, occurrence=0, request='K')

        assert first_result.qty == 2
        assert second_result.qty == 5
        assert first_warehouse.device_received == [2]
        assert second_warehouse.device_received == [5]

        await first.aclose()
        await second.aclose()

    asyncio.run(run())


def test_async_validation_uses_originating_context_and_refetch_does_not_rerun() -> None:
    warehouse_var = contextvars.ContextVar('warehouse', default='root')
    seen: list[tuple[Any, str]] = []

    def record(value: Any) -> Any:
        seen.append((value, warehouse_var.get()))
        return value

    from typing import Annotated

    from pydantic import BeforeValidator

    send_type = Annotated[int, BeforeValidator(record)]
    yield_type = Annotated[Reading, BeforeValidator(record)]

    @validate_call(roundtrip=True)
    async def cleaner() -> AsyncGenerator[yield_type, send_type]:
        total = 0
        while True:
            received = yield Reading(qty=total)
            total += received

    async def run() -> None:
        stream = cleaner()
        await stream.__anext__()
        before = list(seen)

        context_a = contextvars.copy_context()
        context_a.run(warehouse_var.set, 'A')

        async def acknowledge() -> Reading:
            return await stream.acknowledge(2, occurrence=0, request='K')

        result = await asyncio.create_task(acknowledge(), context=context_a)
        assert result.qty == 2
        # Both the sent value and the produced reading validate in the originating context.
        during = seen[len(before) :]
        assert (2, 'A') in during
        assert all(context == 'A' for _, context in during)

        # A second task with a different context sees the cached result; validation does not rerun.
        snapshot = list(seen)
        context_b = contextvars.copy_context()
        context_b.run(warehouse_var.set, 'B')
        refetched = await asyncio.create_task(acknowledge(), context=context_b)
        assert refetched == result
        assert seen == snapshot

        await stream.aclose()

    asyncio.run(run())


def test_async_validation_error_is_cached_with_stable_location() -> None:
    async def run() -> None:
        warehouse = AsyncWarehouse()
        stream = warehouse.clean()
        await stream.__anext__()

        async def bad_acknowledgement() -> ValidationError:
            try:
                await stream.acknowledge('bad', occurrence=0, request='K')
            except ValidationError as error:
                return error
            raise AssertionError('expected a validation error')

        first_error = await bad_acknowledgement()
        assert first_error.errors()[0]['loc'] == ('input', 0)

        second_error = await bad_acknowledgement()
        assert second_error is first_error
        assert second_error.errors()[0]['loc'] == ('input', 0)

        # The stream stays open at occurrence 0 for a valid retry.
        warehouse.release.set()
        reading = await stream.acknowledge(2, occurrence=0, request='L')
        assert reading.qty == 2
        await stream.aclose()

    asyncio.run(run())


def test_async_bad_yield_finalizes_generator_once() -> None:
    @validate_call(roundtrip=True)
    async def cleaner() -> AsyncGenerator[Reading, int]:
        try:
            yield Reading(qty=1)
            yield {'qty': 'bad'}
        finally:
            pass

    async def run() -> None:
        stream = cleaner()
        await stream.__anext__()
        with pytest.raises(ValidationError) as exc_info:
            await stream.__anext__()
        assert exc_info.value.errors()[0]['loc'] == ('output', 1, 'qty')

        await stream.aclose()
        await stream.aclose()
        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()

    asyncio.run(run())


def test_async_rescan_through_athrow_keeps_occurrence() -> None:
    @validate_call(roundtrip=True)
    async def cleaner() -> AsyncGenerator[Reading, int]:
        while True:
            try:
                yield Reading(qty=1)
            except Rescan:
                yield Reading(qty=2)

    async def run() -> None:
        stream = cleaner()
        assert (await stream.__anext__()).qty == 1
        assert stream.current_occurrence == 0

        replacement = await stream.athrow(Rescan())
        assert replacement.qty == 2
        assert stream.current_occurrence == 0

        await stream.aclose()

    asyncio.run(run())
