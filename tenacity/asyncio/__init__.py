# Copyright 2016 Étienne Bersac
# Copyright 2016 Julien Danjou
# Copyright 2016 Joshua Harlow
# Copyright 2013-2014 Ray Holder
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

import functools
import sys
import typing as t

import tenacity
from tenacity import (
    AttemptManager,
    BaseRetrying,
    DoAttempt,
    DoSleep,
    RetryCallState,
    RetryError,
    _RetryDecorated,
    _utils,
    after_nothing,
    before_nothing,
)
from tenacity._utils import override

from .notify import (
    NotificationBus,
    NotificationRetry,
    NotificationTrigger,
    PartitionNotification,
    ReadReceipt,
)

# Import all built-in retry strategies for easier usage.
from .retry import (
    RetryBaseT,
    retry_all,
    retry_any,
    retry_if_exception,
    retry_if_result,
)

if t.TYPE_CHECKING:
    if sys.version_info >= (3, 11):
        from typing import Self
    else:
        from typing_extensions import Self

    from tenacity.retry import RetryBaseT as SyncRetryBaseT
    from tenacity.stop import StopBaseT
    from tenacity.wait import WaitBaseT

    from .notify import NotificationRetrySession

WrappedFnReturnT = t.TypeVar("WrappedFnReturnT")
WrappedFn = t.TypeVar("WrappedFn", bound=t.Callable[..., t.Awaitable[t.Any]])
P = t.ParamSpec("P")
R = t.TypeVar("R")

# The very same sentinel as ``tenacity._unset``, but fetched through the
# package dict so mypy does not have to resolve the private name across the
# circular parent/submodule import.
_UNSET: t.Final[object] = tenacity.__dict__["_unset"]


def _portable_async_sleep(seconds: float) -> t.Awaitable[None]:
    # If trio is already imported, then importing it is cheap.
    # If trio isn't already imported, then it's definitely not running, so we
    # can skip further checks.
    if "trio" in sys.modules:
        # If trio is available, then sniffio is too
        import sniffio
        import trio

        if sniffio.current_async_library() == "trio":
            return trio.sleep(seconds)  # noqa: ASYNC105
    # Otherwise, assume asyncio
    # Lazy import asyncio as it's expensive (responsible for 25-50% of total import overhead).
    import asyncio

    return asyncio.sleep(seconds)


class AsyncRetrying(BaseRetrying):
    def __init__(
        self,
        sleep: t.Callable[
            [int | float], t.Awaitable[None] | None
        ] = _portable_async_sleep,
        stop: "StopBaseT" = tenacity.stop.stop_never,
        wait: "WaitBaseT" = tenacity.wait.wait_none(),
        retry: "SyncRetryBaseT | RetryBaseT" = tenacity.retry_if_exception_type(),
        before: t.Callable[
            ["RetryCallState"], t.Awaitable[None] | None
        ] = before_nothing,
        after: t.Callable[["RetryCallState"], t.Awaitable[None] | None] = after_nothing,
        before_sleep: t.Callable[["RetryCallState"], t.Awaitable[None] | None]
        | None = None,
        reraise: bool = False,
        retry_error_cls: type["RetryError"] = RetryError,
        retry_error_callback: t.Callable[["RetryCallState"], t.Any | t.Awaitable[t.Any]]
        | None = None,
        name: str | None = None,
        enabled: bool = True,
        notification: NotificationRetry | None = None,
    ) -> None:
        super().__init__(
            sleep=sleep,  # type: ignore[arg-type]
            stop=stop,
            wait=wait,
            retry=retry,  # type: ignore[arg-type]
            before=before,  # type: ignore[arg-type]
            after=after,  # type: ignore[arg-type]
            before_sleep=before_sleep,  # type: ignore[arg-type]
            reraise=reraise,
            retry_error_cls=retry_error_cls,
            retry_error_callback=retry_error_callback,
            name=name,
            enabled=enabled,
        )
        self.notification = notification

    @override
    def copy(
        self,
        sleep: t.Any = _UNSET,
        stop: t.Any = _UNSET,
        wait: t.Any = _UNSET,
        retry: t.Any = _UNSET,
        before: t.Any = _UNSET,
        after: t.Any = _UNSET,
        before_sleep: t.Any = _UNSET,
        reraise: t.Any = _UNSET,
        retry_error_cls: t.Any = _UNSET,
        retry_error_callback: t.Any = _UNSET,
        name: t.Any = _UNSET,
        enabled: t.Any = _UNSET,
        notification: NotificationRetry | None | object = _UNSET,
    ) -> "Self":
        new = t.cast(
            "AsyncRetrying",
            super().copy(
                sleep=sleep,
                stop=stop,
                wait=wait,
                retry=retry,
                before=before,
                after=after,
                before_sleep=before_sleep,
                reraise=reraise,
                retry_error_cls=retry_error_cls,
                retry_error_callback=retry_error_callback,
                name=name,
                enabled=enabled,
            ),
        )
        new.notification = (
            self.notification
            if notification is _UNSET
            else t.cast("NotificationRetry | None", notification)
        )
        return t.cast("Self", new)

    def _begin_notification_session(self) -> None:
        if self.notification is not None:
            self._local.notification_session = self.notification.start_session()

    def _notification_session(self) -> "NotificationRetrySession | None":
        return getattr(self._local, "notification_session", None)

    async def _await_sleep(self, do: "DoSleep", retry_state: "RetryCallState") -> None:
        session = self._notification_session()
        if session is None:
            await self.sleep(do)  # type: ignore[misc]
            return
        trigger = await session.wait(float(do))
        # Expose the trigger on the retry state so the upcoming read can be
        # traced to the exact notification, or to a wait-limit timeout.
        retry_state.notification_trigger = trigger

    def _record_outcome(self, retry_state: "RetryCallState") -> None:
        # Record the receipt of the read that just finished, before the next
        # wait. Runs before prepare_for_next_attempt() clears the outcome.
        session = self._notification_session()
        outcome = retry_state.outcome
        if session is not None and outcome is not None and not outcome.failed:
            session.record(outcome.result())

    @override
    async def __call__(  # type: ignore[override]
        self, fn: WrappedFn, *args: t.Any, **kwargs: t.Any
    ) -> WrappedFnReturnT:
        is_async = _utils.is_coroutine_callable(fn)
        if not self.enabled:
            if is_async:
                return await fn(*args, **kwargs)  # type: ignore[no-any-return]
            return fn(*args, **kwargs)  # type: ignore[return-value]

        self.begin()
        self._begin_notification_session()

        retry_state = RetryCallState(retry_object=self, fn=fn, args=args, kwargs=kwargs)
        while True:
            do = await self.iter(retry_state=retry_state)
            if isinstance(do, DoAttempt):
                try:
                    if is_async:
                        result = await fn(*args, **kwargs)
                    else:
                        result = fn(*args, **kwargs)
                except BaseException:
                    retry_state.set_exception(sys.exc_info())  # type: ignore[arg-type]
                else:
                    retry_state.set_result(result)
            elif isinstance(do, DoSleep):
                self._record_outcome(retry_state)
                retry_state.prepare_for_next_attempt()
                await self._await_sleep(do, retry_state)
            else:
                return do  # type: ignore[no-any-return]

    @override
    def _add_action_func(self, fn: t.Callable[..., t.Any]) -> None:
        self.iter_state.actions.append(_utils.wrap_to_async_func(fn))

    @override
    async def _run_retry(self, retry_state: "RetryCallState") -> None:  # type: ignore[override]
        self.iter_state.retry_run_result = await _utils.wrap_to_async_func(self.retry)(
            retry_state
        )

    @override
    async def _run_wait(self, retry_state: "RetryCallState") -> None:  # type: ignore[override]
        retry_state.upcoming_sleep = await _utils.wrap_to_async_func(self.wait)(
            retry_state
        )

    @override
    async def _run_stop(self, retry_state: "RetryCallState") -> None:  # type: ignore[override]
        self.statistics["delay_since_first_attempt"] = retry_state.seconds_since_start
        self.iter_state.stop_run_result = await _utils.wrap_to_async_func(self.stop)(
            retry_state
        )

    @override
    async def iter(self, retry_state: "RetryCallState") -> DoAttempt | DoSleep | t.Any:
        self._begin_iter(retry_state)
        result = None
        for action in self.iter_state.actions:
            result = await action(retry_state)
        return result

    @override
    def __iter__(self) -> t.Generator[AttemptManager, None, None]:
        raise TypeError("AsyncRetrying object is not iterable")

    def __aiter__(self) -> "AsyncRetrying":
        if not self.enabled:
            self._retry_state = RetryCallState(self, fn=None, args=(), kwargs={})
            self._disabled_iter_done = False
            return self

        self.begin()
        self._begin_notification_session()
        self._retry_state = RetryCallState(self, fn=None, args=(), kwargs={})
        return self

    async def __anext__(self) -> AttemptManager:
        if not self.enabled:
            if self._disabled_iter_done:
                outcome = self._retry_state.outcome
                if outcome is not None and outcome.failed:
                    raise outcome.exception()  # type: ignore[misc]
                raise StopAsyncIteration
            self._disabled_iter_done = True
            return AttemptManager(retry_state=self._retry_state)

        while True:
            do = await self.iter(retry_state=self._retry_state)
            if do is None:
                raise StopAsyncIteration
            if isinstance(do, DoAttempt):
                return AttemptManager(retry_state=self._retry_state)
            if isinstance(do, DoSleep):
                self._record_outcome(self._retry_state)
                self._retry_state.prepare_for_next_attempt()
                await self._await_sleep(do, self._retry_state)
            else:
                raise StopAsyncIteration

    @override
    def wraps(self, fn: t.Callable[P, R]) -> _RetryDecorated[P, R]:
        wrapped = super().wraps(fn)
        # Ensure wrapper is recognized as a coroutine function.

        @functools.wraps(
            fn, functools.WRAPPER_ASSIGNMENTS + ("__defaults__", "__kwdefaults__")
        )
        async def async_wrapped(*args: t.Any, **kwargs: t.Any) -> t.Any:
            if not self.enabled:
                return await fn(*args, **kwargs)  # type: ignore[misc]
            # Always create a copy to prevent overwriting the local contexts when
            # calling the same wrapped functions multiple times in the same stack
            copy = self.copy()
            # Reuse the same statistics dict rather than rebinding the attribute
            # so that the stats stay visible through additional decorators that
            # copy attributes via functools.wraps (which copies the reference to
            # this dict into the outer wrapper's __dict__). See issue #519.
            stats = async_wrapped.statistics  # type: ignore[attr-defined]
            stats.clear()
            copy._local.statistics = stats  # noqa: SLF001
            self._local.statistics = stats
            return await copy(fn, *args, **kwargs)  # type: ignore[type-var]

        # Preserve attributes
        async_wrapped.retry = self  # type: ignore[attr-defined]
        async_wrapped.retry_with = wrapped.retry_with  # type: ignore[attr-defined]
        async_wrapped.statistics = {}  # type: ignore[attr-defined]

        return t.cast("_RetryDecorated[P, R]", async_wrapped)


__all__ = [
    "AsyncRetrying",
    "NotificationBus",
    "NotificationRetry",
    "NotificationTrigger",
    "PartitionNotification",
    "ReadReceipt",
    "WrappedFn",
    "retry_all",
    "retry_any",
    "retry_if_exception",
    "retry_if_result",
]
