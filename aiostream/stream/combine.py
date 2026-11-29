"""Combination operators."""

from __future__ import annotations

import asyncio
import builtins
import enum
import inspect
from collections import deque
from typing import (
    Any,
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Generic,
    Iterator,
    Protocol,
    TypeVar,
    cast,
    overload,
)

from typing_extensions import ParamSpec

from ..aiter_utils import AsyncExitStack, anext
from ..core import (
    Stream,
    StreamEmpty,
    Streamer,
    pipable_operator,
    sources_operator,
    streamcontext,
)
from ..manager import TaskGroup
from . import advanced, aggregate, create, select
from ._callbacks import AmapCallable, MapCallable, SmapCallable

__all__ = [
    "chain",
    "zip",
    "ZipRemainder",
    "zip_remainder",
    "zip_with_remainder",
    "zip_remainders",
    "zip_leftover",
    "zip_unpaired",
    "zip_rest",
    "zip_split",
    "zip_handover",
    "zip_ownership",
    "zip_partition",
    "map",
    "merge",
    "ziplatest",
    "amap",
    "smap",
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

_MissingType = enum.Enum("_MissingType", "MISSING")
MISSING = _MissingType.MISSING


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


class _ZipRemainderState(Generic[T]):
    """Fetch state shared by the paired and remainder readers of one source."""

    def __init__(self, index: int) -> None:
        self.index = index
        self.task: asyncio.Task[T | _StopSentinelType] | None = None
        self.produced: T | _MissingType = MISSING
        self.buffer: deque[T] = deque()
        self.terminal: BaseException | None = None
        self.closed = False

    def flush(self) -> None:
        produced = self.produced
        if produced is not MISSING:
            self.buffer.append(produced)
            self.produced = MISSING


class _ZipRemainderContext(Generic[T]):
    """Concurrent pairing with explicit ownership of the unpaired items.

    Pairing and leftover reads share one pending fetch per source.  When the
    paired sequence stops because another source terminated or failed, an
    item that was already obtained is transferred to that source's leftover
    buffer.  A still-pending fetch is left untouched, so a remainder reader
    can take it over without reading ahead or losing its result.

    Sources are released at most once.  Closing the paired reader only stops
    pairing; the remainder readers can then either be closed or continue.
    """

    def __init__(
        self,
        sources: tuple[AsyncIterable[T], ...],
        strict: bool,
        owner: int | None,
    ) -> None:
        self._sources = sources
        self._strict = strict
        self._owner = owner
        self._stack = AsyncExitStack()
        self._group: TaskGroup[T | _StopSentinelType] | None = None
        self._streamers: list[Streamer[T]] = []
        self._states = [_ZipRemainderState[T](i) for i in range(len(sources))]
        self._started = False
        self._closed = False
        self._pair_closed = False
        self._pair_terminal: BaseException | None = None
        self.pairs: _ZipRemainderPairReader[T] | None = None
        self.remainders: tuple[_ZipRemainderReader[T], ...] = ()

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        await self._stack.__aenter__()
        try:
            self._group = await self._stack.enter_async_context(
                TaskGroup[T | _StopSentinelType]()
            )
            for source in self._sources:
                streamer = streamcontext(source)
                await self._stack.enter_async_context(streamer)
                self._streamers.append(streamer)
        except BaseException:
            await self.aclose()
            raise

    @property
    def group(self) -> TaskGroup[T | _StopSentinelType]:
        if self._group is None:
            raise RuntimeError("The remainder context has not started")
        return self._group

    def reader(self, index: int) -> _ZipRemainderReader[T]:
        if not self._states:
            return _ZipRemainderReader(self, index)
        if not self.remainders:
            self.remainders = tuple(
                _ZipRemainderReader(self, state.index) for state in self._states
            )
        return self.remainders[index]

    def _task(self, index: int) -> asyncio.Task[T | _StopSentinelType]:
        state = self._states[index]
        if state.terminal is not None:
            raise state.terminal
        if state.task is None:
            coro = anext(self._streamers[index], STOP_SENTINEL)
            state.task = self.group.create_task(coro)
        return state.task

    async def _release_source(self, index: int) -> None:
        state = self._states[index]
        if state.closed:
            return
        state.closed = True
        task = state.task
        state.task = None
        if task is not None:
            await self.group.cancel_task(task)
        await self._streamers[index].aclose()

    async def _stop_source(self, index: int, terminal: BaseException) -> None:
        state = self._states[index]
        if state.terminal is None:
            state.terminal = terminal
        await self._release_source(index)

    def _finish_pairing(self, terminal: BaseException) -> None:
        self._pair_closed = True
        for state in self._states:
            state.flush()
        if self._pair_terminal is None or isinstance(
            self._pair_terminal, StopAsyncIteration
        ):
            self._pair_terminal = terminal

    async def _next_pair(self) -> tuple[T, ...]:
        if self._pair_closed or self._closed:
            if self._pair_terminal is not None:
                raise self._pair_terminal
            raise StopAsyncIteration
        if not self._states:
            self._finish_pairing(StopAsyncIteration())
            raise StopAsyncIteration

        await self.start()
        while True:
            try:
                tasks = [
                    self._task(state.index)
                    for state in self._states
                    if state.produced is MISSING
                ]
            except StopAsyncIteration:
                self._finish_pairing(StopAsyncIteration())
                raise
            except BaseException as exc:
                self._finish_pairing(exc)
                raise
            try:
                if self._strict:
                    done = await self.group.wait_first_exception(tasks)
                else:
                    done = await self.group.wait_any(tasks)
            except asyncio.CancelledError:
                await self.close_pairing()
                raise

            stopped: list[int] = []
            failures: list[tuple[int, BaseException]] = []
            for index, task in enumerate(self._state_tasks()):
                if task is None or task not in done:
                    continue
                state = self._states[index]
                state.task = None
                error = task.exception()
                if error is not None:
                    if isinstance(error, StopAsyncIteration):
                        stopped.append(index)
                    else:
                        failures.append((index, error))
                    continue
                result = task.result()
                if result is STOP_SENTINEL:
                    stopped.append(index)
                elif state.produced is MISSING:
                    state.produced = result

            if failures:
                self._finish_pairing(failures[0][1])
                for index, failed in failures:
                    await self._stop_source(index, failed)
                for index in stopped:
                    await self._stop_source(index, StopAsyncIteration())
                raise self._pair_terminal  # type: ignore[misc]

            if stopped:
                mismatch = self._strict and any(
                    state.index not in stopped for state in self._states
                )
                terminal: BaseException
                if mismatch:
                    terminal = ValueError("The provided sources have different lengths")
                else:
                    terminal = StopAsyncIteration()
                self._finish_pairing(terminal)
                for index in stopped:
                    await self._stop_source(index, StopAsyncIteration())
                if mismatch:
                    for state in self._states:
                        if state.terminal is None:
                            state.terminal = terminal
                        await self._release_source(state.index)
                raise terminal

            if all(state.produced is not MISSING for state in self._states):
                pair = tuple(state.produced for state in self._states)
                for state in self._states:
                    state.produced = MISSING
                return cast("tuple[T, ...]", pair)

    def _state_tasks(self) -> list[asyncio.Task[T | _StopSentinelType] | None]:
        return [state.task for state in self._states]

    async def _next_remainder(self, index: int) -> T:
        if index >= len(self._states):
            raise StopAsyncIteration
        if self._closed or self._states[index].closed:
            raise StopAsyncIteration
        await self.start()
        state = self._states[index]
        state.flush()
        if state.buffer:
            return state.buffer.popleft()
        if state.terminal is not None:
            raise state.terminal
        task = self._task(index)
        try:
            result = await task
        except asyncio.CancelledError:
            raise
        except BaseException as exception:
            state.task = None
            await self._stop_source(index, exception)
            raise
        state.task = None
        if result is STOP_SENTINEL:
            await self._stop_source(index, StopAsyncIteration())
            raise StopAsyncIteration
        return result

    async def close_source(self, index: int) -> None:
        if self._closed:
            return
        await self._release_source(index)

    async def close_pairing(self) -> None:
        """Stop pairing and release the sources that already terminated.

        Items that were obtained concurrently are flushed to their remainder
        buffers.  Sources still alive stay open for the handover reader,
        which can then either abandon or continue them.
        """
        if self._pair_terminal is None:
            self._pair_terminal = StopAsyncIteration()
        self._pair_closed = True
        for state in self._states:
            state.flush()
        if not self._started:
            return
        for state in self._states:
            if state.terminal is not None:
                await self._release_source(state.index)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pair_closed = True
        if self._started:
            for state in self._states:
                await self._release_source(state.index)
            await self._stack.__aexit__(None, None, None)
            self._streamers.clear()


class _ZipRemainderPairReader(AsyncIterator[tuple[T, ...]]):
    def __init__(self, context: _ZipRemainderContext[T]) -> None:
        self._context = context
        self._closed = False

    def __aiter__(self) -> _ZipRemainderPairReader[T]:
        return self

    async def __anext__(self) -> tuple[T, ...]:
        if self._closed:
            raise StopAsyncIteration
        try:
            return await self._context._next_pair()
        except asyncio.CancelledError:
            self._closed = True
            await self._context.close_pairing()
            raise
        except StopAsyncIteration:
            self._closed = True
            raise
        except BaseException:
            self._closed = True
            raise

    async def aclose(self) -> None:
        """Stop pairing and release the non-handover sources."""
        if self._closed:
            return
        self._closed = True
        await self._context.close_pairing()

    close = aclose

    @property
    def paired(self) -> _ZipRemainderPairReader[T]:
        return self

    @property
    def pairs(self) -> _ZipRemainderPairReader[T]:
        return self

    @property
    def owner(self) -> int:
        return self._context._owner or 0

    @property
    def remainder(self) -> _ZipRemainderReader[T]:
        return self._context.reader(self.owner)

    @property
    def remainders(self) -> tuple[_ZipRemainderReader[T], ...]:
        return tuple(
            self._context.reader(index) for index in range(len(self._context._states))
        )

    def stream(self) -> _ZipRemainderPairReader[T]:
        return self

    async def __aenter__(self) -> _ZipRemainderPairReader[T]:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    def __or__(self, func: Callable[[AsyncIterable[tuple[T, ...]]], U]) -> U:
        return func(self)

    def __await__(self) -> Any:
        async def last() -> tuple[T, ...]:
            last_item: tuple[T, ...] | None = None
            try:
                async for item in self:
                    last_item = item
            finally:
                await self._context.aclose()
            if last_item is None:
                raise StreamEmpty()
            return last_item

        return last().__await__()


class _ZipRemainderReader(AsyncIterator[T]):
    def __init__(self, context: _ZipRemainderContext[T], index: int) -> None:
        self._context = context
        self._index = index
        self._closed = False

    @property
    def index(self) -> int:
        return self._index

    def __len__(self) -> int:
        return len(self._context._states)

    def __getitem__(self, index: int) -> _ZipRemainderReader[T]:
        return self._context.reader(index)

    def __call__(self, index: int = 0) -> _ZipRemainderReader[T]:
        return self._context.reader(index)

    def __aiter__(self) -> _ZipRemainderReader[T]:
        return self

    async def __anext__(self) -> T:
        if self._closed:
            raise StopAsyncIteration
        return await self._context._next_remainder(self._index)

    async def aclose(self) -> None:
        """Abandon the handover, releasing every source at most once."""
        if self._closed:
            return
        self._closed = True
        await self._context.aclose()

    close = aclose

    @property
    def paired(self) -> _ZipRemainderPairReader[T] | None:
        return self._context.pairs

    @property
    def pairs(self) -> _ZipRemainderPairReader[T] | None:
        return self._context.pairs

    def stream(self) -> _ZipRemainderReader[T]:
        return self

    async def __aenter__(self) -> _ZipRemainderReader[T]:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    def __or__(self, func: Callable[[AsyncIterable[T]], U]) -> U:
        return func(self)

    def __await__(self) -> Any:
        async def last() -> T:
            last_item: T | _MissingType = MISSING
            try:
                async for item in self:
                    last_item = item
            finally:
                await self._context.aclose()
            if last_item is MISSING:
                raise StreamEmpty()
            return last_item

        return last().__await__()


class ZipRemainder(Generic[T]):
    """Concurrent pairing that keeps the unpaired items addressable.

    The object is an asynchronous iterator over paired tuples, and also an
    asynchronous context manager.  The ``pairs`` reader yields the tuples,
    while ``remainder`` yields the unpaired items of the first source.
    ``remainders`` exposes one reader per source.

    Items fetched concurrently with a terminating or failing source are
    transferred to the corresponding remainder buffer rather than discarded,
    and a still-pending fetch is taken over as-is, without reading ahead.
    A failed source never turns an already-fetched item into a pair.

    The handover reader can either abandon its source with ``aclose`` or keep
    consuming it.  Every source is released at most once, including when the
    pairing reader is cancelled.

    It can be unpacked into ``(pairs, remainder)`` without a context manager::

        pairs, measurements = stream.zip_remainder(measures, photos)
        async for measure, photo in pairs:
            ...
        async for measure in measurements:
            ...
    """

    def __init__(
        self,
        sources: tuple[AsyncIterable[T], ...],
        strict: bool = False,
        owner: int | None = None,
    ) -> None:
        self._context = _ZipRemainderContext(sources, strict, owner)

    def __aiter__(self) -> ZipRemainder[T]:
        return self

    def __anext__(self) -> Awaitable[tuple[T, ...]]:
        return self.pairs.__anext__()

    def __iter__(self) -> Iterator[Any]:
        return iter(self.split())

    @property
    def pairs(self) -> _ZipRemainderPairReader[T]:
        if self._context.pairs is None:
            self._context.pairs = _ZipRemainderPairReader(self._context)
        return self._context.pairs

    @property
    def pair(self) -> _ZipRemainderPairReader[T]:
        return self.pairs

    @property
    def paired(self) -> _ZipRemainderPairReader[T]:
        return self.pairs

    @property
    def remainders(self) -> tuple[_ZipRemainderReader[T], ...]:
        return tuple(
            self._context.reader(index) for index in range(len(self._context._states))
        )

    @property
    def leftovers(self) -> tuple[_ZipRemainderReader[T], ...]:
        return self.remainders

    @property
    def remainder(self) -> _ZipRemainderReader[T]:
        return self._context.reader(self._context._owner or 0)

    @property
    def handover(self) -> _ZipRemainderReader[T]:
        return self.remainder

    @property
    def leftover(self) -> _ZipRemainderReader[T]:
        return self.remainder

    @property
    def unpaired(self) -> _ZipRemainderReader[T]:
        return self.remainder

    def remainder_for(self, index: int) -> _ZipRemainderReader[T]:
        return self._context.reader(index)

    def split(
        self,
    ) -> tuple[_ZipRemainderPairReader[T], _ZipRemainderReader[T]]:
        return self.pairs, self.remainder

    def __len__(self) -> int:
        return len(self._context._states)

    def __getitem__(self, index: int) -> _ZipRemainderReader[T]:
        return self._context.reader(index)

    async def __aenter__(self) -> ZipRemainder[T]:
        await self._context.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._context.aclose()

    close = aclose

    def stream(self) -> ZipRemainder[T]:
        return self

    def __or__(self, func: Callable[[AsyncIterable[tuple[T, ...]]], U]) -> U:
        return func(self)

    def __await__(self) -> Any:
        async def last() -> tuple[T, ...]:
            last_item: tuple[T, ...] | None = None
            try:
                async for item in self.pairs:
                    last_item = item
            finally:
                await self.aclose()
            if last_item is None:
                raise StreamEmpty()
            return last_item

        return last().__await__()


class _ZipRemainderOperator:
    """Callable operator exposing ``raw`` and ``pipe`` helpers."""

    __name__ = "zip_remainder"
    __qualname__ = "zip_remainder"
    __module__ = __name__

    def __call__(
        self,
        *sources: AsyncIterable[T],
        strict: bool = False,
        owner: int | None = None,
    ) -> ZipRemainder[T]:
        return ZipRemainder(sources, strict, owner)

    @staticmethod
    def raw(
        *sources: AsyncIterable[T],
        strict: bool = False,
        owner: int | None = None,
    ) -> ZipRemainder[T]:
        return ZipRemainder(sources, strict, owner)

    @staticmethod
    def pipe(
        *sources: AsyncIterable[T],
        strict: bool = False,
        owner: int | None = None,
    ) -> Callable[[AsyncIterable[T]], ZipRemainder[T]]:
        return lambda source: ZipRemainder((source, *sources), strict, owner)

    def __repr__(self) -> str:
        return f"{__name__}.zip_remainder"

    def __str__(self) -> str:
        return f"{__name__}.zip_remainder"


zip_remainder = _ZipRemainderOperator()
zip_remainder.original = staticmethod(  # type: ignore[attr-defined]
    lambda *sources, strict=False, owner=None: ZipRemainder(sources, strict, owner)
)
zip_with_remainder = zip_remainder
zip_remainders = zip_remainder
zip_leftover = zip_remainder
zip_unpaired = zip_remainder
zip_rest = zip_remainder
zip_split = zip_remainder
zip_handover = zip_remainder
zip_ownership = zip_remainder
zip_partition = zip_remainder
zip_remainder_operator = zip_remainder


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
