import asyncio
from functools import partial
from typing import Awaitable

import pytest
from typing_extensions import assert_type

from aiostream import Stream, async_, await_, pipe, stream
from aiostream.test_utils import add_resource


@pytest.mark.asyncio
async def test_chain(assert_run, assert_cleanup):
    with assert_cleanup():
        xs = stream.range(5) + stream.range(5, 10)
        await assert_run(xs, list(range(10)))

    with assert_cleanup():
        xs = stream.range(10, 15) | add_resource.pipe(1)
        xs += stream.range(15, 20) | add_resource.pipe(1)
        await assert_run(xs, list(range(10, 20)))

    # Empty chain (issue #95)
    xs = stream.chain()
    await assert_run(xs, [])


class ThrowsInEquality:

    def __eq__(self, other):
        raise Exception("We should not reach this!")


@pytest.fixture(
    params=[stream.range, partial(stream.repeat, ThrowsInEquality())],
    ids=["range", "iterator_of_items_that_throw"],
)
def make_range(request):
    return request.param


@pytest.mark.asyncio
async def test_zip_strict(make_range):
    xs = make_range(3)
    ys = make_range(2)
    zs = stream.zip(xs, ys, strict=True)
    with pytest.raises(ValueError, match="The provided sources have different lengths"):
        await zs


@pytest.mark.asyncio
async def test_zip(assert_run):
    xs = stream.range(5) | add_resource.pipe(1.0)
    ys = xs | pipe.zip(xs, xs)
    expected = [(x,) * 3 for x in range(5)]
    await assert_run(ys, expected)

    # Zip with the same interval
    xs = stream.range(5, interval=1) | add_resource.pipe(1.0)
    ys = xs | pipe.zip(xs, xs)
    expected = [(x,) * 3 for x in range(5)]
    await assert_run(ys, expected)

    # Zip with two different intervals
    xs = stream.range(5, interval=1) | add_resource.pipe(1.0)
    ys = xs | pipe.zip(stream.range(10, 15, interval=2))
    expected = [(x, x + 10) for x in range(5)]
    await assert_run(ys, expected)

    # Exceptions from iterables are propagated
    xs = stream.zip(stream.range(2), stream.throw(AttributeError))
    with pytest.raises(AttributeError):
        await xs

    # Empty zip (issue #95)
    xs = stream.zip()
    await assert_run(xs, [])

    # Strict mode (issue #118): Iterable length mismatch raises
    xs = stream.zip(stream.range(2), stream.range(1), strict=True)
    with pytest.raises(ValueError):
        await xs

    # Strict mode (issue #118): No raise for matching-length iterables
    xs = stream.zip(stream.range(2), stream.range(2), strict=True)
    await assert_run(xs, [(0, 0), (1, 1)])

    # Strict mode (issue #118): Exceptions from iterables are propagated
    xs = stream.zip(stream.range(2), stream.throw(AttributeError), strict=True)
    with pytest.raises(AttributeError):
        await xs

    # Strict mode (issue #118): Non-strict mode works as before
    xs = stream.zip(stream.range(2), stream.range(1))
    await assert_run(xs, [(0, 0)])

    # Strict mode (issue #118): In particular, we stop immediately if any
    # one iterable is exhausted, not waiting for the others
    slow_iterable_continued_after_sleep = asyncio.Event()

    async def fast_iterable():
        yield 0
        await asyncio.sleep(1)

    async def slow_iterable():
        yield 0
        await asyncio.sleep(2)
        slow_iterable_continued_after_sleep.set()

    xs = stream.zip(fast_iterable(), slow_iterable())
    await assert_run(xs, [(0, 0)])
    assert not slow_iterable_continued_after_sleep.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "strict, error",
    [
        (False, None),
        (False, ValueError("source failed")),
        (True, ValueError("source failed")),
    ],
    ids=("non_strict", "non_strict_with_error", "strict_with_error"),
)
async def test_zip_closes_pending_source(strict, error):
    started = asyncio.Event()
    closed = asyncio.Event()
    pending = []

    async def stopping_source():
        yield 0
        await started.wait()
        if error is not None:
            raise error

    async def pending_source():
        try:
            yield 1
            pending.append(asyncio.current_task())
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    async with stream.zip(
        stopping_source(), pending_source(), strict=strict
    ).stream() as streamer:
        assert await streamer.__anext__() == (0, 1)
        with pytest.raises(
            type(error) if error is not None else StopAsyncIteration
        ) as exc_info:
            await streamer.__anext__()
        if error is not None:
            assert exc_info.value is error

    assert closed.is_set()
    assert all(task.done() for task in pending)


class ClosingSource:
    """Async iterable recording real closures and applying backpressure."""

    def __init__(self, items, gate=None):
        self.items = items
        self.gate = gate
        self.pulled = []
        self.closes = 0

    async def __aiter__(self):
        try:
            for item in self.items:
                if self.gate is not None:
                    await self.gate.wait()
                self.pulled.append(item)
                yield item
        finally:
            self.closes += 1


@pytest.mark.asyncio
async def test_zip_remainder_hands_over_pending_measurement():
    measurements = ClosingSource([11, 12, 13, 14])
    photos = ClosingSource(["p1", "p2"])

    pairs, remainder = stream.zip_remainder(measurements, photos)

    assert await pairs.__anext__() == (11, "p1")
    assert await pairs.__anext__() == (12, "p2")
    with pytest.raises(StopAsyncIteration):
        await pairs.__anext__()

    # Pairing stopped as soon as the photos ended while the measurement 13
    # fetch was in flight.  The handover reader takes that fetch over
    # untouched instead of skipping to 14.
    assert measurements.pulled == [11, 12, 13]
    assert await remainder.__anext__() == 13
    assert await remainder.__anext__() == 14
    with pytest.raises(StopAsyncIteration):
        await remainder.__anext__()
    assert measurements.pulled == [11, 12, 13, 14]
    assert photos.pulled == ["p1", "p2"]

    await pairs.aclose()
    await remainder.aclose()
    assert measurements.closes == 1
    assert photos.closes == 1


@pytest.mark.asyncio
async def test_zip_remainder_takes_over_pending_anext():
    allow_13 = asyncio.Event()

    async def measurements():
        yield 11
        yield 12
        await allow_13.wait()
        yield 13
        yield 14

    async def photos():
        yield "p1"
        yield "p2"

    pairs, remainder = stream.zip_remainder(measurements(), photos())
    assert await pairs.__anext__() == (11, "p1")
    assert await pairs.__anext__() == (12, "p2")

    # The third photo anext has already ended, while the measurement anext
    # for 13 is still waiting.  Pairing stops without draining measurements.
    with pytest.raises(StopAsyncIteration):
        await pairs.__anext__()

    pending = asyncio.ensure_future(remainder.__anext__())
    await asyncio.sleep(0)
    assert not pending.done()

    allow_13.set()
    assert await pending == 13
    assert await remainder.__anext__() == 14
    with pytest.raises(StopAsyncIteration):
        await remainder.__anext__()


@pytest.mark.asyncio
async def test_zip_remainder_cancel_leaves_handover_readable():
    allow_13 = asyncio.Event()
    closes = {"measurements": 0, "photos": 0}

    async def measurements():
        try:
            yield 11
            yield 12
            await allow_13.wait()
            yield 13
            yield 14
        finally:
            closes["measurements"] += 1

    async def photos():
        try:
            yield "p1"
            yield "p2"
            await asyncio.Event().wait()
        finally:
            closes["photos"] += 1

    zs = stream.zip_remainder(measurements(), photos())
    pairs, remainder = zs
    assert await pairs.__anext__() == (11, "p1")
    assert await pairs.__anext__() == (12, "p2")

    pending = asyncio.ensure_future(pairs.__anext__())
    await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    # Cancelling pairing keeps the handover source (measurements) open while
    # the unfinished photo source is also still open; the handover reader can
    # continue the measurements and then close everything exactly once.
    assert closes == {"measurements": 0, "photos": 0}
    allow_13.set()
    assert await remainder.__anext__() == 13
    assert await remainder.__anext__() == 14
    with pytest.raises(StopAsyncIteration):
        await remainder.__anext__()
    assert closes == {"measurements": 1, "photos": 0}

    await pairs.aclose()
    await remainder.aclose()
    await zs.aclose()
    assert closes == {"measurements": 1, "photos": 1}


@pytest.mark.asyncio
async def test_zip_remainder_does_not_read_ahead_in_remainder():
    measurements = ClosingSource([11, 12, 13, 14])
    photos = ClosingSource(["p1", "p2"])

    zs = stream.zip_remainder(measurements, photos)
    pairs, remainder = zs
    assert [pair async for pair in pairs] == [(11, "p1"), (12, "p2")]

    # The second measurement round waits for the photo to finish while the
    # 13 fetch is in flight; reading 13 must not consume 14 first.
    assert await remainder.__anext__() == 13
    assert measurements.pulled == [11, 12, 13]
    assert await remainder.__anext__() == 14
    assert measurements.pulled == [11, 12, 13, 14]


@pytest.mark.asyncio
async def test_zip_remainder_photo_failure_keeps_measurement():
    measured_13 = asyncio.Event()

    async def measurements():
        for value in (11, 12, 13, 14):
            if value == 13:
                measured_13.set()
            yield value

    async def failing_photos():
        yield "p1"
        yield "p2"
        await measured_13.wait()
        raise ValueError("photos failed")

    zs = stream.zip_remainder(measurements(), failing_photos())
    pairs, remainder = zs

    assert await pairs.__anext__() == (11, "p1")
    assert await pairs.__anext__() == (12, "p2")
    with pytest.raises(ValueError, match="photos failed"):
        await pairs.__anext__()

    # The measurement fetched concurrently with the failure is not turned
    # into a successful pair, but it is not lost either.
    assert [value async for value in remainder] == [13, 14]
    await pairs.aclose()
    await remainder.aclose()


@pytest.mark.asyncio
async def test_zip_remainder_cancellation_controls_close_count():
    measurements = ClosingSource([11, 12, 13, 14])
    photos = ClosingSource(["p1", "p2"])

    zs = stream.zip_remainder(measurements, photos)
    pairs, remainder = zs
    assert [pair async for pair in pairs] == [(11, "p1"), (12, "p2")]

    # Closing the pairing side releases the finished photo source but keeps
    # the measurement source for the handover reader.
    await pairs.aclose()
    assert photos.closes == 1
    assert measurements.closes == 0
    assert [value async for value in remainder] == [13, 14]
    assert measurements.closes == 1

    # Abandoning the handover is idempotent, as is closing the session.
    await remainder.aclose()
    await zs.aclose()
    assert measurements.closes == 1
    assert photos.closes == 1


@pytest.mark.asyncio
async def test_zip_remainder_failure_and_normal_end():
    # A source failure surfaces as the pairing conclusion.
    zs = stream.zip_remainder(stream.range(2), stream.throw(AttributeError))
    pairs, remainder = zs
    with pytest.raises(AttributeError):
        async for _ in pairs:
            pass

    # A normal end surfaces as StopAsyncIteration, with the rest intact.
    zs = stream.zip_remainder(stream.range(3), stream.range(2))
    pairs, remainder = zs
    assert [pair async for pair in pairs] == [(0, 0), (1, 1)]
    assert [value async for value in remainder] == [2]

    # Strict mode still reports length mismatches.
    zs = stream.zip_remainder(stream.range(2), stream.range(1), strict=True)
    with pytest.raises(ValueError, match="different lengths"):
        async for _ in zs.pairs:
            pass


@pytest.mark.asyncio
async def test_zip_remainder_default_handover_follows_unpaired_side():
    # Measurements first: the default handover reads the measurements.
    zs = stream.zip_remainder(stream.range(11, 15), stream.range(2))
    pairs, remainder = zs
    assert [pair async for pair in pairs] == [(11, 0), (12, 1)]
    assert [value async for value in remainder] == [13, 14]

    # Photos first: the default handover is the first source (photos), while
    # the measurements stay addressable by index.
    zs = stream.zip_remainder(stream.range(2), stream.range(11, 15))
    pairs, remainder = zs
    assert [pair async for pair in pairs] == [(0, 11), (1, 12)]
    assert [value async for value in remainder] == []
    assert [value async for value in zs.remainders[1]] == [13, 14]
    assert zs.remainder_for(1).index == 1

    # The explicit first-source reader remains addressable too.
    zs = stream.zip_remainder(stream.range(11, 15), stream.range(2))
    pairs, _ = zs
    assert [pair async for pair in pairs] == [(11, 0), (12, 1)]
    assert [value async for value in zs.remainders[0]] == [13, 14]
    assert zs.remainder_for(0).index == 0


@pytest.mark.asyncio
async def test_zip_remainder_source_failure_does_not_pair_leftover():
    cancelled = asyncio.Event()

    async def measurements():
        try:
            yield 11
            yield 12
            yield 13
        finally:
            cancelled.set()

    async def photos():
        yield "p1"
        raise ValueError("photos failed")

    zs = stream.zip_remainder(measurements(), photos())
    pairs, remainder = zs
    assert await pairs.__anext__() == (11, "p1")
    with pytest.raises(ValueError, match="photos failed"):
        await pairs.__anext__()

    # 12 was fetched concurrently with the failure, but it is not reported
    # as a successful pair; it is handed over as unpaired content.
    assert await remainder.__anext__() == 12
    assert not cancelled.is_set()
    assert await remainder.__anext__() == 13
    with pytest.raises(StopAsyncIteration):
        await remainder.__anext__()
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_zip_remainder_closes_sources_once(assert_cleanup):
    with assert_cleanup():
        xs = stream.zip_remainder(
            stream.range(3) | add_resource.pipe(0),
            stream.range(2) | add_resource.pipe(0),
        )
        pairs, remainder = xs
        assert [pair async for pair in pairs] == [(0, 0), (1, 1)]
        assert [value async for value in remainder] == [2]
        await xs.aclose()


@pytest.mark.asyncio
async def test_map(assert_run, assert_cleanup):
    def square_target(arg: int, *_) -> int:
        return arg**2

    def sum_target(a: int, b: int, *_) -> int:
        return a + b

    async def sleep_only(arg: float, *_) -> None:
        return await asyncio.sleep(arg)

    async def sleep_and_result(arg: float, result: int, *_) -> int:
        return await asyncio.sleep(arg, result)

    def not_a_coro_function(arg: int, *_) -> Awaitable[int]:
        return asyncio.sleep(arg, arg)

    # Synchronous/simple
    with assert_cleanup():
        xs = stream.range(5) | pipe.map(square_target)
        expected = [x**2 for x in range(5)]
        await assert_run(xs, expected)

    # Synchronous/multiple
    with assert_cleanup():
        xs = stream.range(5)
        ys = xs | pipe.map(sum_target, xs)
        expected = [x * 2 for x in range(5)]
        await assert_run(ys, expected)

    # Asynchronous/simple/concurrent
    with assert_cleanup() as loop:
        xs = stream.range(1, 4) | pipe.map(sleep_only)
        expected = [None] * 3
        await assert_run(xs, expected)
        assert loop.steps == [1, 1, 1]

    # Asynchronous/simple/sequential
    with assert_cleanup() as loop:
        xs = stream.range(1, 4) | pipe.map(sleep_only, task_limit=1)
        expected = [None] * 3
        await assert_run(xs, expected)
        assert loop.steps == [1, 2, 3]

    # Asynchronous/multiple/concurrent
    with assert_cleanup() as loop:
        xs = stream.range(1, 4)
        ys = xs | pipe.map(sleep_and_result, xs)
        await assert_run(ys, [1, 2, 3])
        assert loop.steps == [1, 1, 1]

    # Asynchronous/multiple/sequential
    with assert_cleanup() as loop:
        xs = stream.range(1, 4)
        ys = xs | pipe.map(sleep_and_result, xs, task_limit=1)
        await assert_run(ys, [1, 2, 3])
        assert loop.steps == [1, 2, 3]

    # As completed
    with assert_cleanup() as loop:
        xs = stream.iterate([2, 4, 1, 3, 5])
        ys = xs | pipe.map(sleep_and_result, xs, ordered=False)
        await assert_run(ys, [1, 2, 3, 4, 5])
        assert loop.steps == [1, 1, 1, 1, 1]

    # Invalid arguments
    with pytest.raises(ValueError):
        await (stream.range(1, 4) | pipe.map(sleep_only, task_limit=0))
    with pytest.raises(ValueError):
        await (stream.range(1, 4) | pipe.map(square_target, task_limit=3))
    with pytest.raises(ValueError):
        await (stream.range(1, 4) | pipe.map(square_target, ordered=False))

    # Break
    with assert_cleanup() as loop:
        xs = stream.count(1)
        ys = xs | pipe.map(sleep_and_result, xs, task_limit=10)
        await assert_run(ys[:3], [1, 2, 3])
        assert loop.steps == [1, 1, 1]

    # Stuck
    with assert_cleanup():
        xs = stream.count(1)
        ys = xs | pipe.map(sleep_and_result, xs, task_limit=1) | pipe.timeout(5)
        await assert_run(ys, [1, 2, 3, 4], asyncio.TimeoutError())

    # Force await
    with assert_cleanup():
        xs = stream.iterate([1, 2, 3])
        ys = xs | pipe.map(async_(not_a_coro_function))
        await assert_run(ys, [1, 2, 3])
        assert loop.steps == [1, 1, 1]

    # Map await_
    with assert_cleanup() as loop:
        xs = stream.iterate(map(lambda x: asyncio.sleep(x, x), [1, 2, 3]))
        ys = xs | pipe.map(await_)  # type: ignore
        await assert_run(ys, [1, 2, 3])
        assert loop.steps == [1, 1, 1]


@pytest.mark.asyncio
async def test_map_typing() -> None:
    # Regression test for issue #128, statically checked by mypy and pyright
    async def async_func(value: int, *_: int) -> str:
        return str(value)

    def sync_func(value: int, *_: int) -> str:
        return str(value)

    async def async_single(value: int) -> str:
        return str(value)

    def sync_single(value: int) -> str:
        return str(value)

    xs = stream.range(3)
    expected = ["0", "1", "2"]
    for ys in [
        assert_type(stream.map(xs, async_func), Stream[str]),
        assert_type(stream.map(xs, sync_func), Stream[str]),
        assert_type(stream.map(xs, async_(async_func)), Stream[str]),
        assert_type(stream.map(xs, async_func, ordered=False), Stream[str]),
        assert_type(xs | pipe.map(async_func), Stream[str]),
        assert_type(xs | pipe.map(sync_func), Stream[str]),
        assert_type(xs | pipe.map(async_(async_func)), Stream[str]),
        assert_type(xs | pipe.map(async_func, task_limit=1), Stream[str]),
        assert_type(xs | pipe.amap(async_(async_func)), Stream[str]),
        assert_type(stream.map(xs, async_single), Stream[str]),
        assert_type(stream.map(xs, sync_single), Stream[str]),
        assert_type(xs | pipe.map(async_single), Stream[str]),
        assert_type(xs | pipe.map(sync_single), Stream[str]),
        assert_type(xs | pipe.smap(sync_single), Stream[str]),
        assert_type(xs | pipe.amap(async_single), Stream[str]),
    ]:
        assert sorted(await (ys | pipe.list())) == expected


@pytest.mark.asyncio
async def test_merge(assert_run, assert_cleanup):
    with assert_cleanup() as loop:
        xs = stream.range(1, 5, 2, interval=2) | pipe.delay(1)
        ys = stream.range(0, 5, 2, interval=2) | pipe.merge(xs)
        await assert_run(ys, [0, 1, 2, 3, 4])
        assert loop.steps == [1, 1, 1, 1]

    with assert_cleanup():
        xs = stream.range(1, 5, 2, interval=2) | pipe.delay(1)
        ys = stream.range(0, 5, 2, interval=2) | pipe.merge(xs)
        await assert_run(ys[:3], [0, 1, 2])
        assert loop.steps == [1, 1]

    with assert_cleanup():
        xs = stream.just(1) + stream.never()
        ys = xs | pipe.merge(xs) | pipe.timeout(1)
        await assert_run(ys, [1, 1], asyncio.TimeoutError())
        assert loop.steps == [1]

    # Reproduce issue #65
    with assert_cleanup():
        xs = stream.iterate([1, 2])
        ys = stream.iterate([3, 4])
        zs = stream.merge(xs, ys) | pipe.take(3)
        await assert_run(zs, [1, 2, 3])

    with assert_cleanup():
        xs = stream.iterate([1, 2, 3])
        ys = stream.throw(ZeroDivisionError())
        zs = stream.merge(xs, ys) | pipe.delay(1) | pipe.take(3)
        await assert_run(zs, [1, 2, 3])

    # Silencing of a CancelledError

    async def agen1():
        if False:
            yield
        try:
            await asyncio.sleep(2)
        except asyncio.CancelledError:
            return

    async def agen2():
        yield 1

    with assert_cleanup():
        xs = stream.merge(agen1(), agen2()) | pipe.delay(1) | pipe.take(1)
        await assert_run(xs, [1])

    # Empty merge (issue #95)
    xs = stream.merge()
    await assert_run(xs, [])


@pytest.mark.asyncio
async def test_ziplatest(assert_run, assert_cleanup):
    with assert_cleanup() as loop:
        xs = stream.range(0, 5, 2, interval=2)
        ys = stream.range(1, 5, 2, interval=2) | pipe.delay(1)
        zs = stream.ziplatest(xs, ys, default="▲")
        await assert_run(zs, [(0, "▲"), (0, 1), (2, 1), (2, 3), (4, 3)])
        assert loop.steps == [1, 1, 1, 1]

    with assert_cleanup() as loop:
        xs = stream.range(0, 5, 2, interval=2)
        ys = stream.range(1, 5, 2, interval=2) | pipe.delay(1)
        zs = stream.ziplatest(xs, ys, partial=False)
        await assert_run(zs, [(0, 1), (2, 1), (2, 3), (4, 3)])
        assert loop.steps == [1, 1, 1, 1]

    # Empty ziplatest (issue #95)
    xs = stream.ziplatest()
    await assert_run(xs, [])
