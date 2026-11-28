"""Combination operators."""

from __future__ import annotations

import builtins
import enum
import inspect
import math
from dataclasses import dataclass, replace
from typing import (
    Any,
    AsyncIterable,
    AsyncIterator,
    Callable,
    Generic,
    Hashable,
    Iterable,
    Protocol,
    Sequence,
    TypeVar,
    cast,
    overload,
)

from typing_extensions import ParamSpec

from ..aiter_utils import AsyncExitStack, anext
from ..core import Stream, pipable_operator, sources_operator, streamcontext
from ..manager import TaskGroup
from . import advanced, aggregate, create, select
from ._callbacks import AmapCallable, MapCallable, SmapCallable

__all__ = [
    "chain",
    "zip",
    "map",
    "merge",
    "ziplatest",
    "amap",
    "smap",
    "sampleat",
    "Reading",
    "Retraction",
    "Retime",
    "Batch",
    "Confirmation",
    "LaneStatus",
    "LaneResult",
    "Report",
    "RejectReason",
    "BatchRejected",
    "ConfirmationRejected",
]

T = TypeVar("T")
U = TypeVar("U")
K = TypeVar("K")
P = ParamSpec("P")


@sources_operator
async def chain(*sources: AsyncIterable[T]) -> AsyncIterator[T]:
    """Chain asynchronous sequences together, in the order they are given.

    Note: the sequences are not iterated until it is required,
    so if the operation is interrupted, the remaining sequences
    will be left untouched.
    """
    for source in sources:
        async with streamcontext(source) as streamer:
            async for item in streamer:
                yield item


_StopSentinelType = enum.Enum("_StopSentinelType", "STOP_SENTINEL")
STOP_SENTINEL = _StopSentinelType.STOP_SENTINEL


@sources_operator
async def zip(
    *sources: AsyncIterable[T], strict: bool = False
) -> AsyncIterator[tuple[T, ...]]:
    """Combine and forward the elements of several asynchronous sequences.

    Each generated value is a tuple of elements, using the same order as
    their respective sources. The generation continues until the shortest
    sequence is exhausted.

    With the `strict` argument set to `True`, the operator makes sure that
    all the sequences have the same length. If not, a `ValueError` is raised.

    Note: the different sequences are awaited in parrallel, so that their
    waiting times don't add up.
    """
    # No sources
    if not sources:
        return

    # One source
    if len(sources) == 1:
        (source,) = sources
        async with streamcontext(source) as streamer:
            async for item in streamer:
                yield (item,)
        return

    # N sources
    async with AsyncExitStack() as stack:

        # Handle resources
        streamers = [
            await stack.enter_async_context(streamcontext(source)) for source in sources
        ]

        # Loop over items
        while True:

            # Concurrency is handled with a TaskGroup to avoid leaving pending tasks if an exception is raised
            async with TaskGroup["T | _StopSentinelType"]() as group:

                # Strict mode requires that we wait for all sources to either produce an item or terminate
                if strict:
                    coros = (anext(streamer, STOP_SENTINEL) for streamer in streamers)
                    tasks = [group.create_task(coro) for coro in coros]
                    done = await group.wait_first_exception(tasks)
                    maybe_items = tuple(task.result() for task in done)
                    if all(item is STOP_SENTINEL for item in maybe_items):
                        break
                    elif any(item is STOP_SENTINEL for item in maybe_items):
                        raise ValueError("The provided sources have different lengths")

                # Non-strict mode requires that we stop at the first terminating source
                else:
                    coros = (anext(streamer) for streamer in streamers)
                    tasks = [group.create_task(coro) for coro in coros]
                    done = await group.wait_first_exception(tasks)
                    # Explicitly retrieve all exceptions to avoid warnings
                    exceptions = [task.exception() for task in done]
                    # Explicitly ignore other exceptions if one source is exhausted
                    if any(isinstance(e, StopAsyncIteration) for e in exceptions):
                        break
                    # Raise other exceptions here if any
                    maybe_items = tuple(task.result() for task in done)

            # `group.wait_first exception` guarantees order
            # and that all tasks have completed when no exception occurred
            assert len(maybe_items) == len(sources)

            # This holds because we've ruled out STOP_SENTINEL above
            yield cast("tuple[T, ...]", maybe_items)


@pipable_operator
async def smap(
    source: AsyncIterable[T],
    func: SmapCallable[T, U],
    *more_sources: AsyncIterable[T],
) -> AsyncIterator[U]:
    """Apply a given function to the elements of one or several
    asynchronous sequences.

    Each element is used as a positional argument, using the same order as
    their respective sources. The generation continues until the shortest
    sequence is exhausted. The function is treated synchronously.

    Note: if more than one sequence is provided, they're awaited concurrently
    so that their waiting times don't add up.
    """
    stream = zip(source, *more_sources)
    async with streamcontext(stream) as streamer:
        async for item in streamer:
            yield func(*item)


@pipable_operator
def amap(
    source: AsyncIterable[T],
    corofn: AmapCallable[T, U],
    *more_sources: AsyncIterable[T],
    ordered: bool = True,
    task_limit: int | None = None,
) -> AsyncIterator[U]:
    """Apply a given coroutine function to the elements of one or several
    asynchronous sequences.

    Each element is used as a positional argument, using the same order as
    their respective sources. The generation continues until the shortest
    sequence is exhausted.

    The results can either be returned in or out of order, depending on
    the corresponding ``ordered`` argument.

    The coroutines run concurrently but their amount can be limited using
    the ``task_limit`` argument. A value of ``1`` will cause the coroutines
    to run sequentially.

    If more than one sequence is provided, they're also awaited concurrently,
    so that their waiting times don't add up.
    """

    async def func(arg: T, *args: T) -> AsyncIterable[U]:
        yield await corofn(arg, *args)

    if ordered:
        return advanced.concatmap.raw(
            source, func, *more_sources, task_limit=task_limit
        )
    return advanced.flatmap.raw(source, func, *more_sources, task_limit=task_limit)


class MapOperator(Protocol):
    """Explicit type for the `map` operator.

    The generic `PipableOperator` type cannot be used here: the callback
    return type `Awaitable[U] | U` is ambiguous for coroutine functions,
    which leads mypy to infer `Never` for `U` (see issue #128). Instead,
    an overload for coroutine functions is checked first, before falling
    back to the original signature.

    Note that the type checkers cannot distinguish a coroutine function from
    a synchronous function returning a coroutine (which is not awaited by
    `map`, unless it is wrapped with `aiostream.async_`).
    """

    @overload
    def __call__(
        self,
        source: AsyncIterable[T],
        /,
        func: AmapCallable[T, U],
        *more_sources: AsyncIterable[T],
        ordered: bool = True,
        task_limit: int | None = None,
    ) -> Stream[U]: ...

    @overload
    def __call__(
        self,
        source: AsyncIterable[T],
        /,
        func: MapCallable[T, U],
        *more_sources: AsyncIterable[T],
        ordered: bool = True,
        task_limit: int | None = None,
    ) -> Stream[U]: ...

    @overload
    @staticmethod
    def raw(
        source: AsyncIterable[T],
        /,
        func: AmapCallable[T, U],
        *more_sources: AsyncIterable[T],
        ordered: bool = True,
        task_limit: int | None = None,
    ) -> AsyncIterator[U]: ...

    @overload
    @staticmethod
    def raw(
        source: AsyncIterable[T],
        /,
        func: MapCallable[T, U],
        *more_sources: AsyncIterable[T],
        ordered: bool = True,
        task_limit: int | None = None,
    ) -> AsyncIterator[U]: ...

    @overload
    @staticmethod
    def pipe(
        func: AmapCallable[T, U],
        *more_sources: AsyncIterable[T],
        ordered: bool = True,
        task_limit: int | None = None,
    ) -> Callable[[AsyncIterable[T]], Stream[U]]: ...

    @overload
    @staticmethod
    def pipe(
        func: MapCallable[T, U],
        *more_sources: AsyncIterable[T],
        ordered: bool = True,
        task_limit: int | None = None,
    ) -> Callable[[AsyncIterable[T]], Stream[U]]: ...


def _map_operator(func: Callable[..., AsyncIterator[Any]]) -> MapOperator:
    return cast("MapOperator", pipable_operator(func))


@_map_operator
def map(
    source: AsyncIterable[T],
    func: MapCallable[T, U],
    *more_sources: AsyncIterable[T],
    ordered: bool = True,
    task_limit: int | None = None,
) -> AsyncIterator[U]:
    """Apply a given function to the elements of one or several
    asynchronous sequences.

    Each element is used as a positional argument, using the same order as
    their respective sources. The generation continues until the shortest
    sequence is exhausted. The function can either be synchronous or
    asynchronous (coroutine function).

    If the function is asynchronous, the results can either be returned in
    or out of order, depending on the corresponding ``ordered`` argument.
    A ``ValueError`` is raised if this argument is provided and the provided
    function is synchronous.

    If the function is asynchronous, the coroutines run concurrently but their
    amount can be limited using the ``task_limit`` argument. A value of ``1``
    will cause the coroutines to run sequentially. A ``ValueError`` is raised
    if this argument is provided and the provided function is synchronous.

    If more than one sequence is provided, they're also awaited concurrently,
    so that their waiting times don't add up.

    It might happen that the provided function returns a coroutine but is not
    recognized as a coroutine function by ``inspect.iscoroutinefunction``.
    In this case, one can wrap the function with ``aiostream.async_`` in order
    to force ``map`` to await the resulting coroutine. The following example
    illustrates the use of ``async_`` with a lambda function::

        from aiostream import stream, async_
        ...
        ys = stream.map(xs, async_(lambda ms: asyncio.sleep(ms / 1000)))

    Instances with an asynchronous ``__call__`` method also need this explicit
    wrapper::

        class AsyncDouble:
            async def __call__(self, value):
                return value * 2

        ys = stream.map(xs, async_(AsyncDouble()))
    """
    if inspect.iscoroutinefunction(func):
        return amap.raw(
            source, func, *more_sources, ordered=ordered, task_limit=task_limit
        )

    if not ordered:
        raise ValueError(
            "The 'ordered' argument can only be used when the provided function is asynchronous."
        )

    if task_limit is not None:
        raise ValueError(
            "The 'task_limit' argument can only be used when the provided function is asynchronous."
        )

    sync_func = cast("SmapCallable[T, U]", func)
    return smap.raw(source, sync_func, *more_sources)


@sources_operator
def merge(
    *sources: AsyncIterable[T],
) -> AsyncIterator[T]:
    """Merge several asynchronous sequences together.

    All the sequences are iterated simultaneously and their elements
    are forwarded as soon as they're available. The generation continues
    until all the sequences are exhausted.
    """
    source_stream: AsyncIterable[AsyncIterable[T]] = create.iterate.raw(sources)
    return advanced.flatten.raw(source_stream)


@sources_operator
def ziplatest(
    *sources: AsyncIterable[T],
    partial: bool = True,
    default: T | None = None,
) -> AsyncIterator[tuple[T | None, ...]]:
    """Combine several asynchronous sequences together, producing a tuple with
    the lastest element of each sequence whenever a new element is received.

    The value to use when a sequence has not procuded any element yet is given
    by the ``default`` argument (defaulting to ``None``).

    The producing of partial results can be disabled by setting the optional
    argument ``partial`` to ``False``.

    All the sequences are iterated simultaneously and their elements
    are forwarded as soon as they're available. The generation continues
    until all the sequences are exhausted.
    """
    n = len(sources)

    # Custom getter
    def getter(dct: dict[int, T]) -> Callable[[int], T | None]:
        return lambda key: dct.get(key, default)

    # Add source index to the items
    def make_func(i: int) -> SmapCallable[T, dict[int, T]]:
        def func(x: T) -> dict[int, T]:
            return {i: x}

        return func

    new_sources = [smap.raw(source, make_func(i)) for i, source in enumerate(sources)]

    # Merge the sources
    merged = merge.raw(*new_sources)

    # Accumulate the current state in a dict
    accumulated = aggregate.accumulate.raw(merged, lambda x, e: {**x, **e})

    # Filter partial result
    filtered = (
        accumulated
        if partial
        else select.filter.raw(accumulated, lambda x: len(x) == n)
    )

    # Convert the state dict to a tuple
    def dict_to_tuple(x: dict[int, T]) -> tuple[T | None, ...]:
        return tuple(builtins.map(getter(x), range(n)))

    return smap.raw(filtered, dict_to_tuple)


@dataclass(frozen=True)
class Reading(Generic[T]):
    """A single reading, identified by its ``id`` and ``revision`` number.

    The ``time`` is the sampling time the reading refers to,
    and ``value`` is the measured value itself.
    """

    id: Hashable
    revision: int
    time: float
    value: T


@dataclass(frozen=True)
class Retraction:
    """The retraction of a reading, identified by its ``id`` and ``revision`` number."""

    id: Hashable
    revision: int


@dataclass(frozen=True)
class Retime:
    """The re-timing of a reading, identified by its ``id`` and ``revision`` number.

    The new version of the reading replaces the old one at the given ``time``.
    """

    id: Hashable
    revision: int
    time: float


@dataclass(frozen=True)
class Batch(Generic[T]):
    """An atomic package of reading changes submitted by a source.

    A batch is identified by its ``number`` and may contain additions,
    retractions and re-timings of readings. All the changes of a batch
    either take effect together or not at all.
    """

    number: int
    adds: Sequence[Reading[T]] = ()
    retractions: Sequence[Retraction] = ()
    retimes: Sequence[Retime] = ()


@dataclass(frozen=True)
class Confirmation:
    """A confirmation that a source has delivered all its readings
    up to the given sampling time, inclusive."""

    time: float


class LaneStatus(enum.Enum):
    """The status of a single source within a report."""

    #: The source confirmed the report time and a valid reading was used.
    READING = "reading"
    #: The source confirmed the report time but had no valid reading for it.
    NO_READING = "no_reading"
    #: The source ended without confirming the report time.
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class LaneResult(Generic[T]):
    """The result of a single source within a report."""

    status: LaneStatus
    reading: Reading[T] | None = None


@dataclass(frozen=True)
class Report(Generic[T]):
    """A report produced at a given sampling time.

    The ``lanes`` tuple contains one result per source, using the same
    order as their respective sources.
    """

    time: float
    lanes: tuple[LaneResult[T], ...]

    @property
    def confirmed(self) -> bool:
        """Whether all the sources confirmed the report time."""
        return all(lane.status is not LaneStatus.UNCONFIRMED for lane in self.lanes)

    @property
    def missing(self) -> tuple[int, ...]:
        """The indices of the sources whose confirmation is missing."""
        return tuple(
            index
            for index, lane in enumerate(self.lanes)
            if lane.status is LaneStatus.UNCONFIRMED
        )


class RejectReason(enum.Enum):
    """The reason why a batch was rejected."""

    #: The batch touches sampling times that are already confirmed.
    LATE = "late"
    #: The batch would exceed the pending reading limit of the source.
    OVER_LIMIT = "over_limit"


@dataclass(frozen=True)
class BatchRejected:
    """Notification that a batch was rejected and did not take effect.

    An over-limit batch is left to the collector for an identical resend.
    """

    source: int
    number: int
    reason: RejectReason


@dataclass(frozen=True)
class ConfirmationRejected:
    """Notification that a confirmation was rejected.

    This happens when a batch is waiting to be resent and the confirmation
    does not stop strictly before the earliest sampling time it affects.
    """

    source: int
    time: float


class _LaneState(Generic[T]):
    """Internal per-source state of the `sampleat` operator."""

    def __init__(self) -> None:
        # Valid readings, indexed by (id, revision)
        self.readings: dict[tuple[Hashable, int], Reading[T]] = {}
        # Last confirmed sampling time, inclusive
        self.confirmed = -math.inf
        # Whether the source has terminated normally
        self.ended = False
        # Over-limit batches waiting to be resent, as {number: earliest affected time}
        self.pending: dict[int, float] = {}


_SourceEndedType = enum.Enum("_SourceEndedType", "SOURCE_ENDED")
_SOURCE_ENDED = _SourceEndedType.SOURCE_ENDED


def _affected_times(
    batch: Batch[T], readings: dict[tuple[Hashable, int], Reading[T]]
) -> list[float]:
    """Compute the sampling times affected by a batch.

    Both the old and the new time of a re-timed reading are affected.
    """
    times = [reading.time for reading in batch.adds]
    for retraction in batch.retractions:
        old = readings.get((retraction.id, retraction.revision))
        if old is not None:
            times.append(old.time)
    for retime in batch.retimes:
        old = readings.get((retime.id, retime.revision))
        if old is not None:
            times.append(old.time)
            times.append(retime.time)
    return times


def _apply_batch(
    readings: dict[tuple[Hashable, int], Reading[T]], batch: Batch[T]
) -> dict[tuple[Hashable, int], Reading[T]]:
    """Compute the valid readings once a batch has taken effect."""
    new_readings = dict(readings)
    for retraction in batch.retractions:
        new_readings.pop((retraction.id, retraction.revision), None)
    for retime in batch.retimes:
        key = (retime.id, retime.revision)
        old = new_readings.get(key)
        if old is not None:
            new_readings[key] = replace(old, time=retime.time)
    for reading in batch.adds:
        new_readings[(reading.id, reading.revision)] = reading
    return new_readings


def _occupancy(
    readings: dict[tuple[Hashable, int], Reading[T]], last_closed: float
) -> int:
    """Count the valid readings not covered by a closed report.

    The confirmed reading carried over from the latest closing is
    accounted for separately, so it does not occupy a slot.
    """
    return sum(1 for reading in readings.values() if reading.time > last_closed)


def _lane_result(state: _LaneState[T], time: float) -> LaneResult[T]:
    """Compute the result of a single source for a closed report."""
    if state.confirmed >= time:
        reading = max(
            (item for item in state.readings.values() if item.time <= time),
            key=lambda item: item.time,
            default=None,
        )
        if reading is not None:
            return LaneResult(LaneStatus.READING, reading)
        return LaneResult(LaneStatus.NO_READING)
    return LaneResult(LaneStatus.UNCONFIRMED)


@sources_operator
async def sampleat(
    *sources: AsyncIterable[Batch[T] | Confirmation],
    times: Iterable[float],
    limits: int | Sequence[int | None] | None = None,
) -> AsyncIterator[Report[T] | BatchRejected | ConfirmationRejected]:
    """Combine several asynchronous sequences of reading changes into
    reports produced at the given sampling times.

    Each source is an asynchronous sequence of `Batch` and `Confirmation`
    items, read in parallel with the other sources:

    - A `Batch` atomically adds, retracts or re-times readings. A reading
      is identified by its id and revision number, and re-timing replaces
      the old version of the reading.
    - A `Confirmation` states that the source has delivered all its
      readings up to the given sampling time, inclusive.
    - A source that terminates normally keeps its last confirmed time.

    A report is produced for each of the given ``times``, in chronological
    order, as soon as every source has either confirmed the report time or
    terminated. Each confirmed source contributes its most recent valid
    reading not later than the report time, or is marked as
    `LaneStatus.NO_READING` if it has none. If a source terminated without
    confirming the report time, the report is unconfirmed: the source is
    marked as `LaneStatus.UNCONFIRMED` and listed in `Report.missing`.

    A batch is rejected as `RejectReason.LATE` if one of its changes
    touches a sampling time already confirmed by the source; reports that
    were already produced are left unchanged. Both the old and the new
    time of a re-timed reading count as affected.

    Each source may also be limited to a number of pending readings using
    the ``limits`` argument (a single value for all the sources, one value
    per source, or ``None`` for no limit). Every valid reading not yet
    covered by a closed report occupies one slot, while the confirmed
    reading carried over from the latest closing is accounted for
    separately. A batch whose effect would exceed the limit of its source
    is rejected as `RejectReason.OVER_LIMIT`, reporting the source and the
    batch number: the batch is left to the collector for an identical
    resend, and none of its changes take effect. While such a batch is
    waiting to be resent, the source may still confirm, but only strictly
    before the earliest sampling time affected by the batch; confirmations
    beyond this boundary are rejected with a `ConfirmationRejected` item.
    """
    # No sources
    if not sources:
        return

    # Reports are produced in chronological order
    report_times = sorted(times)

    # No report to produce
    if not report_times:
        return

    # Per-source pending reading limits
    lane_limits: list[int | None]
    if limits is None:
        lane_limits = [None] * len(sources)
    elif isinstance(limits, int):
        lane_limits = [limits] * len(sources)
    else:
        lane_limits = list(limits)
        if len(lane_limits) != len(sources):
            raise ValueError(
                "The number of limits does not match the number of sources"
            )

    lanes = [_LaneState[T]() for _ in sources]
    last_closed = -math.inf
    index = 0

    # Add the source index to the items
    def make_func(i: int) -> Callable[[Any], tuple[int, Any]]:
        def func(event: Any) -> tuple[int, Any]:
            return (i, event)

        return func

    # Append an end marker to each source
    tagged = [
        smap.raw(chain.raw(source, create.just.raw(_SOURCE_ENDED)), make_func(i))
        for i, source in enumerate(sources)
    ]

    # Merge the sources
    merged: AsyncIterator[tuple[int, Any]] = merge.raw(*tagged)

    # Process the events in arrival order
    async with streamcontext(merged) as streamer:
        async for i, event in streamer:
            lane = lanes[i]

            # The source has terminated normally
            if event is _SOURCE_ENDED:
                lane.ended = True

            # The source confirms a new sampling time
            elif isinstance(event, Confirmation):
                boundary = min(lane.pending.values(), default=math.inf)
                if event.time >= boundary:
                    yield ConfirmationRejected(source=i, time=event.time)
                elif event.time > lane.confirmed:
                    lane.confirmed = event.time

            # The source submits a batch of changes
            else:
                batch = cast("Batch[T]", event)
                affected = _affected_times(batch, lane.readings)
                if affected and min(affected) <= lane.confirmed:
                    # Late batch: reports already produced stay unchanged
                    yield BatchRejected(i, batch.number, RejectReason.LATE)
                    continue
                new_readings = _apply_batch(lane.readings, batch)
                limit = lane_limits[i]
                if limit is not None and _occupancy(new_readings, last_closed) > limit:
                    # Over-limit batch: left to the collector for an identical resend
                    lane.pending[batch.number] = min(affected, default=math.inf)
                    yield BatchRejected(i, batch.number, RejectReason.OVER_LIMIT)
                    continue
                lane.readings = new_readings
                lane.pending.pop(batch.number, None)

            # Close the reports whose confirmation conditions are met
            while index < len(report_times) and all(
                state.confirmed >= report_times[index] or state.ended for state in lanes
            ):
                time = report_times[index]
                index += 1
                last_closed = time
                yield Report(time, tuple(_lane_result(state, time) for state in lanes))

            # All the reports have been produced
            if index == len(report_times):
                return
