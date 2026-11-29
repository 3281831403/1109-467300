# Copyright 2016-2018 Julien Danjou
# Copyright 2017 Elisey Zanko
# Copyright 2016 Étienne Bersac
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
import asyncio as _asyncio
import dataclasses
import enum
import functools
import inspect
import sys
import threading
import time
import typing as t
import warnings
from abc import ABC, abstractmethod
from concurrent import futures

from . import _utils
from ._utils import override

# Import all built-in after strategies for easier usage.
from .after import after_log, after_nothing

# Import all built-in before strategies for easier usage.
from .before import before_log, before_nothing

# Import all built-in before sleep strategies for easier usage.
from .before_sleep import before_sleep_log, before_sleep_nothing

# Import all nap strategies for easier usage.
from .nap import sleep, sleep_using_event

# Import all built-in retry strategies for easier usage.
from .retry import (
    retry_all,
    retry_always,
    retry_any,
    retry_base,
    retry_if_exception,
    retry_if_exception_cause_type,
    retry_if_exception_message,
    retry_if_exception_type,
    retry_if_not_exception_message,
    retry_if_not_exception_type,
    retry_if_not_result,
    retry_if_result,
    retry_never,
    retry_unless_exception_type,
)

# Import all built-in stop strategies for easier usage.
from .stop import (
    stop_after_attempt,
    stop_after_delay,
    stop_all,
    stop_any,
    stop_before_delay,
    stop_never,
    stop_when_event_set,
)

# Import all built-in wait strategies for easier usage.
from .wait import (
    wait_chain,
    wait_combine,
    wait_exception,
    wait_exponential,
    wait_exponential_jitter,
    wait_fixed,
    wait_incrementing,
    wait_none,
    wait_random,
    wait_random_exponential,
)
from .wait import wait_random_exponential as wait_full_jitter

try:
    import tornado
except ImportError:
    tornado = None  # type: ignore[assignment]


def _has_tornado() -> bool:
    # A function, not a module-level constant: test suites force the
    # non-tornado path by setting `tenacity.tornado = None`, so the answer has
    # to be computed from the live global every time it is asked for.
    return tornado is not None


if t.TYPE_CHECKING:
    if sys.version_info >= (3, 11):
        from typing import Self
    else:
        from typing_extensions import Self

    import types

    from . import asyncio as tasyncio
    from .retry import RetryBaseT
    from .stop import StopBaseT
    from .wait import WaitBaseT


WrappedFnReturnT = t.TypeVar("WrappedFnReturnT")
WrappedFn = t.TypeVar("WrappedFn", bound=t.Callable[..., t.Any])
P = t.ParamSpec("P")
R = t.TypeVar("R")


@dataclasses.dataclass(slots=True)
class IterState:
    actions: list[t.Callable[["RetryCallState"], t.Any]] = dataclasses.field(
        default_factory=list
    )
    retry_run_result: bool = False
    stop_run_result: bool = False
    is_explicit_retry: bool = False

    def reset(self) -> None:
        self.actions = []
        self.retry_run_result = False
        self.stop_run_result = False
        self.is_explicit_retry = False


class TryAgain(Exception):
    """Always retry the executed function when raised."""


NO_RESULT = object()


class DoAttempt:
    pass


class DoSleep(float):
    pass


class BaseAction:
    """Base class for representing actions to take by retry object.

    Concrete implementations must define:
    - __init__: to initialize all necessary fields
    - REPR_FIELDS: class variable specifying attributes to include in repr(self)
    - NAME: for identification in retry object methods and callbacks
    """

    REPR_FIELDS: t.ClassVar[t.Sequence[str]] = ()
    NAME: t.ClassVar[str | None] = None

    @override
    def __repr__(self) -> str:
        state_str = ", ".join(
            f"{field}={getattr(self, field)!r}" for field in self.REPR_FIELDS
        )
        return f"{self.__class__.__name__}({state_str})"

    @override
    def __str__(self) -> str:
        return repr(self)


class RetryAction(BaseAction):
    REPR_FIELDS: t.ClassVar[t.Sequence[str]] = ("sleep",)
    NAME: t.ClassVar[str | None] = "retry"

    def __init__(self, sleep: t.SupportsFloat) -> None:
        self.sleep = float(sleep)


_unset = object()


def _first_set(first: t.Any | object, second: t.Any) -> t.Any:
    return second if first is _unset else first


def _is_no_wait(wait: object) -> bool:
    # `wait` is annotated as a strategy, but untyped callers legitimately
    # pass `None` or `0` to mean "no wait", and `sum([])` over an empty list
    # of strategies yields the int 0. Match those values explicitly rather
    # than by truthiness, so a callable strategy that happens to be falsy is
    # still called.
    return wait is None or wait == 0


class RetryError(Exception):
    """Encapsulates the last attempt instance right before giving up."""

    def __init__(self, last_attempt: "Future") -> None:
        self.last_attempt = last_attempt
        super().__init__(last_attempt)

    def reraise(self) -> t.NoReturn:
        if self.last_attempt.failed:
            exc = self.last_attempt.exception()
            # When the user explicitly raises TryAgain (typically from within
            # an "except" block), surface the underlying exception that caused
            # the retry rather than the opaque TryAgain sentinel.
            if isinstance(exc, TryAgain):
                cause = exc.__cause__ or exc.__context__
                if cause is not None:
                    raise cause.with_traceback(cause.__traceback__) from None
            raise self.last_attempt.result()
        raise self

    @override
    def __str__(self) -> str:
        return f"{self.__class__.__name__}[{self.last_attempt}]"


class AttemptStatus(str, enum.Enum):
    """Terminal classification of a single attempt."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    CLEANUP_FAILED = "cleanup_failed"

    @override
    def __str__(self) -> str:
        return self.value


@dataclasses.dataclass
class AttemptReceipt:
    """Observable record of one attempt that actually started.

    The receipt deliberately keeps the business outcome and the cleanup
    outcome separate.  A cancellation is recorded on its own axis so callers
    can tell "the platform cancelled us" apart from "the attempt failed" and
    "cleanup failed".  ``cleanup_exception`` is filled in whenever the
    attempt-owned cleanup raised, even when cancellation ultimately wins.
    """

    attempt_number: int
    retry_state: "RetryCallState | None" = None
    started_at: float = dataclasses.field(default_factory=time.monotonic)
    finished_at: float | None = None

    started: bool = False
    result: t.Any = NO_RESULT
    business_exception: BaseException | None = None
    cancellation: BaseException | None = None
    cleanup_state: str = "not_started"

    cleanup_started: bool = False
    cleanup_finished: bool = False
    cleanup_result: t.Any = NO_RESULT
    cleanup_exception: BaseException | None = None
    cleanup_calls: int = 0
    resource_closed: bool = False
    cleanup_owner: str | None = None

    cancellation_count: int = 0
    cleanup_cancellation_count: int = 0

    @property
    def cancelled_requested(self) -> bool:
        """Whether a cancellation was requested at any termination phase."""
        return self.cancellation is not None

    @property
    def terminal_cancelled(self) -> bool:
        return self.cancellation is not None

    @property
    def cancellation_signal(self) -> BaseException | None:
        return self.cancellation

    @property
    def business_failed(self) -> bool:
        return self.business_exception is not None

    @property
    def cleanup_calls_count(self) -> int:
        return self.cleanup_calls

    @property
    def cleanup_finalized(self) -> bool:
        return self.cleanup_finished

    @property
    def resource_was_closed(self) -> bool:
        return self.resource_closed

    @property
    def body_exception(self) -> BaseException | None:
        """Alias for the exception raised by the attempt body."""
        return self.business_exception

    @property
    def error(self) -> BaseException | None:
        """Alias for the exception raised by the attempt body."""
        return self.business_exception

    @property
    def exception(self) -> BaseException | None:
        """Alias for the exception raised by the attempt body."""
        return self.business_exception

    @property
    def business_error(self) -> BaseException | None:
        """Alias for the exception raised by the attempt body."""
        return self.business_exception

    @property
    def cleanup_error(self) -> BaseException | None:
        """Alias for the exception raised by the cleanup callback."""
        return self.cleanup_exception

    @property
    def cancelled_error(self) -> BaseException | None:
        """Alias for the cancellation that terminated the attempt."""
        return self.cancellation

    @property
    def business_failure(self) -> BaseException | None:
        return self.business_exception

    @property
    def cleanup_failure(self) -> BaseException | None:
        return self.cleanup_exception

    @property
    def cancelled(self) -> bool:
        return self.cancellation is not None

    @property
    def is_cancelled(self) -> bool:
        return self.cancelled

    @property
    def cleanup_completed(self) -> bool:
        return self.cleanup_finished

    @property
    def cleanup_failed(self) -> bool:
        return self.cleanup_exception is not None

    @property
    def closed(self) -> bool:
        """Whether cleanup reported the resource as closed."""
        return self.resource_closed

    @property
    def is_closed(self) -> bool:
        return self.resource_closed

    @property
    def attempt_layer(self) -> str | None:
        return "attempt" if self.business_exception is not None else None

    @property
    def layer(self) -> str | None:
        """The layer that owns the terminal error, if any.

        A cleanup exception takes precedence when both a business failure and
        a cleanup failure are present: the receipt still exposes the business
        failure separately via :attr:`business_exception`.
        """
        if self.cleanup_exception is not None:
            return "cleanup"
        if self.business_exception is not None:
            return "attempt"
        return None

    @property
    def failure_layer(self) -> str | None:
        return self.layer

    @property
    def cleanup_layer(self) -> str | None:
        return "cleanup" if self.cleanup_exception is not None else None

    @property
    def phase(self) -> str | None:
        return self.layer

    @property
    def status(self) -> AttemptStatus:
        if self.cancellation is not None:
            return AttemptStatus.CANCELLED
        if self.cleanup_exception is not None:
            return AttemptStatus.CLEANUP_FAILED
        if self.business_exception is not None:
            return AttemptStatus.FAILED
        return AttemptStatus.SUCCEEDED

    @property
    def outcome(self) -> str:
        return self.status.value

    @property
    def terminal(self) -> bool:
        return self.finished_at is not None

    @property
    def failures(self) -> tuple[BaseException, ...]:
        """Business and cleanup failures, in that order, when present."""
        return tuple(
            exc
            for exc in (self.business_exception, self.cleanup_exception)
            if exc is not None
        )

    def __getattr__(self, name: str) -> t.Any:
        # A cleanup callback is normally invoked with the RetryCallState, but
        # accepting either object keeps the contract convenient.  Delegate
        # unknown attributes to the owning state so cleanup(receipt) and
        # cleanup(retry_state) can both inspect the usual retry metadata.
        state = self.__dict__.get("retry_state")
        if state is not None:
            return getattr(state, name)
        raise AttributeError(name)


class AttemptManager:
    """Manage attempt context.

    An attempt owns exactly one cleanup action.  It is started when the
    attempt body terminates (success, failure, or cancellation) and is never
    restarted: a cancellation that arrives while cleanup is already running
    waits for cleanup to finish instead of invoking it a second time.
    """

    def __init__(self, retry_state: "RetryCallState") -> None:
        self.retry_state = retry_state
        self._finished = False
        self._cancellation: BaseException | None = None
        self._body_exception: BaseException | None = None
        self._deferred = False

    @property
    def receipt(self) -> AttemptReceipt | None:
        return self.retry_state.receipt

    def cleanup(self, callback: t.Callable[..., t.Any] | None) -> "AttemptManager":
        """Register the cleanup owned by this particular attempt.

        This overrides the controller-level ``cleanup`` for this attempt only.
        It is the natural form inside ``async for attempt in ...`` blocks,
        where the resource is opened by the body rather than by the controller.
        """
        self.retry_state.attempt_cleanup = callback
        return self

    def _start(self) -> None:
        if self.receipt is not None:
            self.receipt.started = True

    def _record_success(self) -> None:
        if self.receipt is not None:
            self.receipt.business_exception = None

    def _record_exception(self, exc: BaseException) -> None:
        if self.receipt is None:
            return
        retry_object = self.retry_state.retry_object
        if retry_object._is_cancellation(exc):  # noqa: SLF001
            self.receipt.cancellation = exc
            self.receipt.cancellation_count = max(self.receipt.cancellation_count, 1)
            self._cancellation = exc
        else:
            self.receipt.business_exception = exc
            self._body_exception = exc

    def _defer_finalization(self) -> None:
        self._deferred = True
        self.retry_state.pending_attempt_manager = self
        retry_state = self.retry_state
        if (
            retry_state.cleanup_task is None
            and retry_state.retry_object._cleanup_is_async(retry_state)  # noqa: SLF001
        ):
            receipt = retry_state.receipt
            if receipt is not None:
                receipt.cleanup_started = True
                receipt.cleanup_calls += 1
                receipt.cleanup_state = "running"
                receipt.cleanup_owner = (
                    "attempt"
                    if retry_state.attempt_cleanup is not None
                    else "controller"
                )
            retry_state.cleanup_task = _asyncio.ensure_future(
                retry_state.retry_object._invoke_cleanup_async(retry_state)  # noqa: SLF001
            )

    def __enter__(self) -> None:
        self._start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: "types.TracebackType | None",
    ) -> bool | None:
        if self._finished:
            return None

        if exc_type is not None and exc_value is not None:
            self._record_exception(exc_value)
            self.retry_state.set_exception((exc_type, exc_value, traceback))
            if self._cancellation is not None:
                # A cancellation is never allowed to be retried.  For a sync
                # cleanup we can finish here and let the cancellation
                # propagate.  Async cleanup has to be awaited from
                # AsyncRetrying.__anext__.
                retry_object = self.retry_state.retry_object
                if (
                    retry_object._cleanup_is_async(self.retry_state)  # noqa: SLF001
                    and retry_object._supports_async_cleanup()  # noqa: SLF001
                ):
                    self._defer_finalization()
                    return True
                self._finish_sync()
                return False
            self._finish_or_defer()
            if self.receipt is not None and self.receipt.cleanup_exception:
                raise self.receipt.cleanup_exception
            return True  # Swallow exception, retry policy decides.
        # We don't have the result, actually.
        self._record_success()
        self.retry_state.set_result(None)
        self._finish_or_defer()
        if self.receipt is not None and self.receipt.cleanup_exception:
            raise self.receipt.cleanup_exception
        return None

    async def __aenter__(self) -> None:
        self._start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: "types.TracebackType | None",
    ) -> bool | None:
        if self._finished:
            return None

        if exc_type is not None and exc_value is not None:
            self._record_exception(exc_value)
            self.retry_state.set_exception((exc_type, exc_value, traceback))
            cancellation = await self._finalize_async(
                pending_cancellation=self._cancellation
            )
            if cancellation is not None:
                # Re-raise the cancellation, not any cleanup error that
                # happened at the same time.
                return False
            if self.receipt is not None and self.receipt.cleanup_exception:
                raise self.receipt.cleanup_exception
            return True  # Swallow exception, retry policy decides.
        self._record_success()
        self.retry_state.set_result(None)
        cancellation = await self._finalize_async()
        if cancellation is not None:
            raise cancellation
        if self.receipt is not None and self.receipt.cleanup_exception:
            raise self.receipt.cleanup_exception
        return None

    def _finish_or_defer(self) -> None:
        # ``with attempt`` cannot await an async cleanup callback.  Defer it
        # until the retry iterator asks for the next attempt; that is also
        # where a cancellation is re-raised.
        retry_object = self.retry_state.retry_object
        if (
            retry_object._cleanup_is_async(self.retry_state)  # noqa: SLF001
            and retry_object._supports_async_cleanup()  # noqa: SLF001
        ):
            self._defer_finalization()
        else:
            self._finish_sync()

    def _finish_sync(self) -> None:
        if self._finished:
            return
        retry_state = self.retry_state
        retry_state.retry_object._finalize_attempt_sync(retry_state)  # noqa: SLF001
        self._finished = True

    async def _finalize_async(
        self, pending_cancellation: BaseException | None = None
    ) -> BaseException | None:
        if self._finished:
            return pending_cancellation
        cancellation = await self.retry_state.retry_object._finalize_attempt_async(  # noqa: SLF001
            self.retry_state, pending_cancellation=pending_cancellation
        )
        self._finished = True
        return cancellation

    async def finish_in_iterator(self) -> None:
        """Complete a deferred attempt from inside ``AsyncRetrying.__anext__``."""
        if self._finished:
            return
        cancellation = await self._finalize_async(self._cancellation)
        if cancellation is not None:
            raise cancellation
        receipt = self.receipt
        if receipt is not None and receipt.cleanup_exception is not None:
            raise receipt.cleanup_exception


class BaseRetrying(ABC):
    def __init__(
        self,
        sleep: t.Callable[[int | float], None] = sleep,
        stop: "StopBaseT" = stop_never,
        wait: "WaitBaseT" = wait_none(),
        retry: "RetryBaseT" = retry_if_exception_type(),
        before: t.Callable[["RetryCallState"], None] = before_nothing,
        after: t.Callable[["RetryCallState"], None] = after_nothing,
        before_sleep: t.Callable[["RetryCallState"], None] | None = None,
        reraise: bool = False,
        retry_error_cls: type[RetryError] = RetryError,
        retry_error_callback: t.Callable[["RetryCallState"], t.Any] | None = None,
        name: str | None = None,
        enabled: bool = True,
        cleanup: t.Callable[..., t.Any] | None = None,
        cancel_exceptions: tuple[type[BaseException], ...] | None = None,
    ) -> None:
        self.sleep = sleep
        self.stop = stop
        self.wait = wait_none() if _is_no_wait(wait) else wait
        self.retry = retry
        self.before = before
        self.after = after
        self.before_sleep = before_sleep
        self.reraise = reraise
        self._local = threading.local()
        self.retry_error_cls = retry_error_cls
        self.retry_error_callback = retry_error_callback
        self._name = name
        self.enabled = enabled
        self.cleanup = cleanup
        self.cancel_exceptions = cancel_exceptions

    def copy(
        self,
        sleep: t.Callable[[int | float], None] | object = _unset,
        stop: "StopBaseT | object" = _unset,
        wait: "WaitBaseT | object" = _unset,
        retry: retry_base | object = _unset,
        before: t.Callable[["RetryCallState"], None] | object = _unset,
        after: t.Callable[["RetryCallState"], None] | object = _unset,
        before_sleep: t.Callable[["RetryCallState"], None] | object | None = _unset,
        reraise: bool | object = _unset,
        retry_error_cls: type[RetryError] | object = _unset,
        retry_error_callback: t.Callable[["RetryCallState"], t.Any]
        | object
        | None = _unset,
        name: str | object | None = _unset,
        enabled: bool | object = _unset,
        cleanup: t.Callable[..., t.Any] | object | None = _unset,
        cancel_exceptions: tuple[type[BaseException], ...] | object | None = _unset,
    ) -> "Self":
        """Copy this object with some parameters changed if needed."""
        kwargs: dict[str, t.Any] = {
            "sleep": _first_set(sleep, self.sleep),
            "stop": _first_set(stop, self.stop),
            "wait": _first_set(wait, self.wait),
            "retry": _first_set(retry, self.retry),
            "before": _first_set(before, self.before),
            "after": _first_set(after, self.after),
            "before_sleep": _first_set(before_sleep, self.before_sleep),
            "reraise": _first_set(reraise, self.reraise),
            "retry_error_cls": _first_set(retry_error_cls, self.retry_error_cls),
            "retry_error_callback": _first_set(
                retry_error_callback, self.retry_error_callback
            ),
            "name": _first_set(name, self._name),
            "enabled": _first_set(enabled, self.enabled),
            "cleanup": _first_set(cleanup, self.cleanup),
            "cancel_exceptions": _first_set(cancel_exceptions, self.cancel_exceptions),
        }
        return self.__class__(**kwargs)

    # No @override: object.__getstate__ only exists from Python 3.11 on.
    def __getstate__(self) -> dict[str, t.Any]:
        # Exclude threading.local which cannot be pickled
        return {k: v for k, v in self.__dict__.items() if k != "_local"}

    def __setstate__(self, state: dict[str, t.Any]) -> None:
        self.__dict__.update(state)
        self._local = threading.local()

    @override
    def __str__(self) -> str:
        return self._name if self._name is not None else "<unknown>"

    @override
    def __repr__(self) -> str:
        return (
            f"<{self.__class__.__name__} object at 0x{id(self):x} ("
            f"stop={self.stop}, "
            f"wait={self.wait}, "
            f"sleep={self.sleep}, "
            f"retry={self.retry}, "
            f"before={self.before}, "
            f"after={self.after}, "
            f"name={self._name!r})>"
        )

    @property
    def statistics(self) -> dict[str, t.Any]:
        """Return a dictionary of runtime statistics.

        This dictionary will be empty when the controller has never been
        ran. When it is running or has ran previously it should have (but
        may not) have useful and/or informational keys and values when
        running is underway and/or completed.

        .. warning:: The keys in this dictionary **should** be somewhat
                     stable (not changing), but their existence **may**
                     change between major releases as new statistics are
                     gathered or removed so before accessing keys ensure that
                     they actually exist and handle when they do not.

        .. note:: The values in this dictionary are local to the thread
                  running call (so if multiple threads share the same retrying
                  object - either directly or indirectly) they will each have
                  their own view of statistics they have collected (in the
                  future we may provide a way to aggregate the various
                  statistics from each thread).
        """
        if not hasattr(self._local, "statistics"):
            self._local.statistics = t.cast("dict[str, t.Any]", {})
        return self._local.statistics  # type: ignore[no-any-return]

    @property
    def iter_state(self) -> IterState:
        if not hasattr(self._local, "iter_state"):
            self._local.iter_state = IterState()
        return self._local.iter_state  # type: ignore[no-any-return]

    @property
    def receipts(self) -> list[AttemptReceipt]:
        """Receipts for attempts started by this controller.

        Receipts are created when an attempt actually starts, and are kept in
        the same thread-local scope as :attr:`statistics` so concurrent runs
        of the same controller do not clobber each other.
        """
        if not hasattr(self._local, "receipts"):
            self._local.receipts = []
        return self._local.receipts  # type: ignore[no-any-return]

    @property
    def receipt(self) -> AttemptReceipt | None:
        """The most recent attempt receipt, if any."""
        return self.receipts[-1] if self.receipts else None

    @property
    def last_receipt(self) -> AttemptReceipt | None:
        return self.receipt

    def cancellation_types(self) -> tuple[type[BaseException], ...]:
        """Exception types treated as a cancellation signal.

        ``asyncio.CancelledError`` (and ``trio.Cancelled`` when Trio is
        loaded) are recognised out of the box.  Callers can override the set
        with ``cancel_exceptions``; this matters when a legacy retry policy
        accepts ``BaseException`` and would otherwise retry a cancellation.
        """
        if self.cancel_exceptions is not None:
            return tuple(self.cancel_exceptions)

        types: list[type[BaseException]] = [_asyncio.CancelledError]
        trio = sys.modules.get("trio")
        if trio is not None:
            cancelled = getattr(trio, "Cancelled", None)
            if isinstance(cancelled, type) and issubclass(cancelled, BaseException):
                types.append(cancelled)
        return tuple(types)

    def _is_cancellation(self, exc: BaseException) -> bool:
        return isinstance(exc, self.cancellation_types())

    @staticmethod
    def _attempt_cleanup(
        retry_state: "RetryCallState",
    ) -> t.Callable[..., t.Any] | None:
        if retry_state.attempt_cleanup is not None:
            return retry_state.attempt_cleanup
        return retry_state.retry_object.cleanup

    def _supports_async_cleanup(self) -> bool:
        """Whether this controller can await cleanup callbacks."""
        return False

    def _cleanup_is_async(
        self, retry_state: t.Optional["RetryCallState"] = None
    ) -> bool:
        callback = self.cleanup
        if retry_state is not None and retry_state.attempt_cleanup is not None:
            callback = retry_state.attempt_cleanup
        return callback is not None and _utils.is_coroutine_callable(callback)

    def _begin_attempt(self, retry_state: "RetryCallState") -> AttemptReceipt:
        receipt = retry_state.receipt
        if receipt is not None and not receipt.terminal:
            receipt.started = True
            return receipt

        receipt = AttemptReceipt(
            attempt_number=retry_state.attempt_number,
            retry_state=retry_state,
            started=True,
        )
        retry_state.receipt = receipt
        self.receipts.append(receipt)
        return receipt

    def _note_run_cancellation(self, exc: BaseException) -> bool:
        """Attach a cancellation raised outside the attempt body.

        This covers cancellations that arrive while ``iter()`` is evaluating
        retry policy or while sleeping/before_sleep.  The attempt is already
        finalized (cleanup has run once), so only the receipt is updated.
        """
        if not self._is_cancellation(exc):
            return False
        if self.receipts:
            receipt = self.receipts[-1]
            if receipt.cancellation is None:
                receipt.cancellation = exc
            receipt.cancellation_count += 1
        return True

    def _note_pending_cancellation(
        self,
        receipt: AttemptReceipt | None,
        pending_cancellation: BaseException | None,
    ) -> BaseException | None:
        if receipt is None:
            return pending_cancellation
        if pending_cancellation is not None:
            if receipt.cancellation is None:
                receipt.cancellation = pending_cancellation
            return receipt.cancellation
        return receipt.cancellation

    @staticmethod
    def _record_cleanup_value(receipt: AttemptReceipt, value: t.Any) -> None:
        if value is not None:
            receipt.cleanup_result = value
        closed: bool | None = None
        if isinstance(value, bool):
            closed = value
        elif value is not None:
            candidate = getattr(value, "closed", None)
            if isinstance(candidate, bool):
                closed = candidate
            else:
                candidate = getattr(value, "resource_closed", None)
                if isinstance(candidate, bool):
                    closed = candidate
        if closed is not None:
            receipt.resource_closed = closed

    def _finish_receipt(
        self,
        receipt: AttemptReceipt | None,
        *,
        cleanup_ran: bool = True,
    ) -> None:
        if receipt is None:
            return
        receipt.cleanup_finished = True
        receipt.finished_at = time.monotonic()
        if receipt.cleanup_exception is None:
            receipt.cleanup_state = (
                "skipped" if not receipt.cleanup_started else "completed"
            )
            if (
                cleanup_ran
                and receipt.cleanup_started
                and receipt.cleanup_result is NO_RESULT
            ):
                # A cleanup callback that returned without raising or saying
                # otherwise is taken to have closed its resource.
                receipt.resource_closed = True
        else:
            receipt.cleanup_state = "failed"
            if receipt.cleanup_cancellation_count and not receipt.resource_closed:
                receipt.cleanup_state = "cancelled"

    def _cleanup_argument(
        self,
        cleanup: t.Callable[[t.Any], t.Any],
        retry_state: "RetryCallState",
    ) -> t.Any:
        """Pick the argument shape the cleanup callback expects.

        ``cleanup()`` takes no argument, ``cleanup(receipt)`` wants the
        receipt, and the conventional ``cleanup(retry_state)`` form is kept
        for compatibility with the other tenacity callbacks.
        """
        receipt = retry_state.receipt
        try:
            parameters = inspect.signature(cleanup).parameters.values()
        except (TypeError, ValueError):
            return retry_state
        positional = [
            p
            for p in parameters
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        if not positional and not any(
            p.kind is inspect.Parameter.VAR_POSITIONAL for p in parameters
        ):
            return None
        name = positional[0].name if positional else ""
        if name in ("receipt", "attempt_receipt"):
            return receipt if receipt is not None else retry_state
        return retry_state

    def _invoke_cleanup_sync(self, retry_state: "RetryCallState") -> t.Any:
        cleanup = self._attempt_cleanup(retry_state)
        assert cleanup is not None
        if _utils.is_coroutine_callable(cleanup):
            raise TypeError(
                "async cleanup callbacks require AsyncRetrying; use "
                "AsyncRetrying(...) or a synchronous cleanup callback"
            )
        argument = self._cleanup_argument(cleanup, retry_state)
        if argument is None:
            return cleanup()
        return cleanup(argument)

    async def _invoke_cleanup_async(self, retry_state: "RetryCallState") -> t.Any:
        cleanup = self._attempt_cleanup(retry_state)
        assert cleanup is not None
        argument = self._cleanup_argument(cleanup, retry_state)
        if argument is None:
            result = cleanup()
        else:
            result = cleanup(argument)
        if inspect.isawaitable(result):
            return await result
        return result

    def _run_cleanup_sync(
        self,
        retry_state: "RetryCallState",
        pending_cancellation: BaseException | None = None,
    ) -> BaseException | None:
        receipt = retry_state.receipt
        if receipt is None:
            return pending_cancellation
        cancellation = self._note_pending_cancellation(receipt, pending_cancellation)

        if receipt.cleanup_finished:
            return cancellation

        if receipt.cleanup_started:
            # Re-entrant termination (for example a cancellation while a
            # synchronous cleanup is unwinding) must not invoke cleanup again.
            return cancellation

        if self._attempt_cleanup(retry_state) is None:
            self._finish_receipt(receipt, cleanup_ran=False)
            return cancellation

        receipt.cleanup_started = True
        receipt.cleanup_calls += 1
        receipt.cleanup_state = "running"
        receipt.cleanup_owner = (
            "attempt" if retry_state.attempt_cleanup is not None else "controller"
        )

        try:
            value = self._invoke_cleanup_sync(retry_state)
        except BaseException as exc:
            if self._is_cancellation(exc):
                receipt.cleanup_cancellation_count += 1
                if cancellation is None:
                    cancellation = exc
            receipt.cleanup_exception = exc
        else:
            self._record_cleanup_value(receipt, value)
        self._finish_receipt(receipt)
        return cancellation

    async def _run_cleanup_async(
        self,
        retry_state: "RetryCallState",
        pending_cancellation: BaseException | None = None,
    ) -> BaseException | None:
        receipt = retry_state.receipt
        if receipt is None:
            return pending_cancellation
        cancellation = self._note_pending_cancellation(receipt, pending_cancellation)

        if receipt.cleanup_finished:
            return cancellation

        cleanup_task = retry_state.cleanup_task
        if cleanup_task is None:
            if self._attempt_cleanup(retry_state) is None:
                self._finish_receipt(receipt, cleanup_ran=False)
                return cancellation
            receipt.cleanup_started = True
            receipt.cleanup_calls += 1
            receipt.cleanup_state = "running"
            receipt.cleanup_owner = (
                "attempt" if retry_state.attempt_cleanup is not None else "controller"
            )
            cleanup_task = _asyncio.ensure_future(
                self._invoke_cleanup_async(retry_state)
            )
            retry_state.cleanup_task = cleanup_task

        # A cancellation received while cleanup is in flight must not cancel
        # the cleanup itself: we shield it, remember the signal, and let the
        # cleanup finish.  Further cancellations while we wait do not start
        # cleanup again; they are simply accumulated.
        while not cleanup_task.done():
            try:
                await _asyncio.shield(cleanup_task)
            except _asyncio.CancelledError as exc:  # noqa: PERF203
                if cancellation is None:
                    cancellation = exc
                    if receipt.cancellation is None:
                        receipt.cancellation = exc
                receipt.cancellation_count += 1
            except BaseException:
                # The cleanup task itself failed; inspect it below.
                break

        if cleanup_task.cancelled():
            receipt.cleanup_cancellation_count += 1
            receipt.cleanup_exception = _asyncio.CancelledError()
        elif cleanup_task.exception() is not None:
            receipt.cleanup_exception = cleanup_task.exception()
            if isinstance(receipt.cleanup_exception, _asyncio.CancelledError):
                receipt.cleanup_cancellation_count += 1
        else:
            self._record_cleanup_value(receipt, cleanup_task.result())
        self._finish_receipt(receipt)
        retry_state.cleanup_task = None
        return cancellation

    def _finalize_attempt_sync(
        self,
        retry_state: "RetryCallState",
        pending_cancellation: BaseException | None = None,
    ) -> BaseException | None:
        return self._run_cleanup_sync(retry_state, pending_cancellation)

    async def _finalize_attempt_async(
        self,
        retry_state: "RetryCallState",
        pending_cancellation: BaseException | None = None,
    ) -> BaseException | None:
        return await self._run_cleanup_async(retry_state, pending_cancellation)

    def _raise_cleanup_error(self, retry_state: "RetryCallState") -> None:
        receipt = retry_state.receipt
        if receipt is not None and receipt.cleanup_exception is not None:
            raise receipt.cleanup_exception

    def wraps(self, f: t.Callable[P, R]) -> "_RetryDecorated[P, R]":
        """Wrap a function for retrying.

        :param f: A function to wrap for retrying.
        """

        @functools.wraps(
            f, functools.WRAPPER_ASSIGNMENTS + ("__defaults__", "__kwdefaults__")
        )
        def wrapped_f(*args: t.Any, **kw: t.Any) -> t.Any:
            if not self.enabled:
                return f(*args, **kw)
            # Always create a copy to prevent overwriting the local contexts when
            # calling the same wrapped functions multiple times in the same stack
            copy = self.copy()
            # Reuse the same statistics dict rather than rebinding the attribute
            # so that the stats stay visible through additional decorators that
            # copy attributes via functools.wraps (which copies the reference to
            # this dict into the outer wrapper's __dict__). See issue #519.
            stats = wrapped_f.statistics  # type: ignore[attr-defined]
            stats.clear()
            copy._local.statistics = stats  # noqa: SLF001
            self._local.statistics = stats
            receipts = wrapped_f.receipts  # type: ignore[attr-defined]
            copy._local.receipts = receipts  # noqa: SLF001
            self._local.receipts = receipts
            return copy(f, *args, **kw)

        def retry_with(*args: t.Any, **kwargs: t.Any) -> "_RetryDecorated[P, R]":
            return self.copy(*args, **kwargs).wraps(f)

        # Preserve attributes
        wrapped_f.retry = self  # type: ignore[attr-defined]
        wrapped_f.retry_with = retry_with  # type: ignore[attr-defined]
        wrapped_f.statistics = {}  # type: ignore[attr-defined]
        wrapped_f.receipts = []  # type: ignore[attr-defined]

        return t.cast("_RetryDecorated[P, R]", wrapped_f)

    def begin(self) -> None:
        self.statistics.clear()
        self.receipts.clear()
        self.statistics["start_time"] = time.monotonic()
        self.statistics["attempt_number"] = 1
        self.statistics["idle_for"] = 0
        self.statistics["delay_since_first_attempt"] = 0

    def _add_action_func(self, fn: t.Callable[..., t.Any]) -> None:
        self.iter_state.actions.append(fn)

    def _run_retry(self, retry_state: "RetryCallState") -> None:
        self.iter_state.retry_run_result = self.retry(retry_state)

    def _run_wait(self, retry_state: "RetryCallState") -> None:
        retry_state.upcoming_sleep = self.wait(retry_state)

    def _run_stop(self, retry_state: "RetryCallState") -> None:
        self.statistics["delay_since_first_attempt"] = retry_state.seconds_since_start
        self.iter_state.stop_run_result = self.stop(retry_state)

    def iter(self, retry_state: "RetryCallState") -> DoAttempt | DoSleep | t.Any:
        self._begin_iter(retry_state)
        result = None
        for action in self.iter_state.actions:
            result = action(retry_state)
        return result

    def _begin_iter(self, retry_state: "RetryCallState") -> None:
        self.iter_state.reset()

        fut = retry_state.outcome
        if fut is None:
            if self.before is not None:
                self._add_action_func(self.before)
            self._add_action_func(lambda rs: DoAttempt())
            return

        if fut.failed:
            exc = fut.exception()
            if exc is not None and self._is_cancellation(exc):
                # A cancellation is a site stop signal.  It is never handed
                # to retry strategies, which may broadly accept exceptions.
                raise exc

        self.iter_state.is_explicit_retry = fut.failed and isinstance(
            fut.exception(), TryAgain
        )
        if not self.iter_state.is_explicit_retry:
            self._add_action_func(self._run_retry)
        self._add_action_func(self._post_retry_check_actions)

    def _post_retry_check_actions(self, retry_state: "RetryCallState") -> None:
        if not (self.iter_state.is_explicit_retry or self.iter_state.retry_run_result):
            self._add_action_func(lambda rs: rs.outcome.result())
            return

        if self.after is not None:
            self._add_action_func(self.after)

        self._add_action_func(self._run_wait)
        self._add_action_func(self._run_stop)
        self._add_action_func(self._post_stop_check_actions)

    def _post_stop_check_actions(self, retry_state: "RetryCallState") -> None:
        if self.iter_state.stop_run_result:
            if self.retry_error_callback:
                self._add_action_func(self.retry_error_callback)
                return

            def exc_check(rs: "RetryCallState") -> None:
                fut = t.cast("Future", rs.outcome)
                retry_exc = self.retry_error_cls(fut)
                if self.reraise:
                    retry_exc.reraise()
                raise retry_exc from fut.exception()

            self._add_action_func(exc_check)
            return

        def next_action(rs: "RetryCallState") -> None:
            sleep = rs.upcoming_sleep
            rs.next_action = RetryAction(sleep)
            rs.idle_for += sleep
            self.statistics["idle_for"] += sleep
            self.statistics["attempt_number"] += 1

        self._add_action_func(next_action)

        if self.before_sleep is not None:
            self._add_action_func(self.before_sleep)

        self._add_action_func(lambda rs: DoSleep(rs.upcoming_sleep))

    def __iter__(self) -> t.Generator[AttemptManager, None, None]:
        if not self.enabled:
            retry_state = RetryCallState(self, fn=None, args=(), kwargs={})
            yield AttemptManager(retry_state=retry_state)
            if retry_state.outcome is not None and retry_state.outcome.failed:
                raise retry_state.outcome.exception()  # type: ignore[misc]
            return

        self.begin()

        retry_state = RetryCallState(self, fn=None, args=(), kwargs={})
        while True:
            do = self.iter(retry_state=retry_state)
            if isinstance(do, DoAttempt):
                yield AttemptManager(retry_state=retry_state)
            elif isinstance(do, DoSleep):
                retry_state.prepare_for_next_attempt()
                self.sleep(do)
            else:
                break

    @abstractmethod
    def __call__(
        self,
        fn: t.Callable[..., WrappedFnReturnT],
        *args: t.Any,
        **kwargs: t.Any,
    ) -> WrappedFnReturnT:
        pass


class Retrying(BaseRetrying):
    """Retrying controller."""

    @override
    def __call__(
        self,
        fn: t.Callable[..., WrappedFnReturnT],
        *args: t.Any,
        **kwargs: t.Any,
    ) -> WrappedFnReturnT:
        if not self.enabled:
            return fn(*args, **kwargs)

        self.begin()

        retry_state = RetryCallState(retry_object=self, fn=fn, args=args, kwargs=kwargs)
        while True:
            do = self.iter(retry_state=retry_state)
            if isinstance(do, DoAttempt):
                self._begin_attempt(retry_state)
                cancellation: BaseException | None = None
                try:
                    result = fn(*args, **kwargs)
                except BaseException as exc:
                    receipt = retry_state.receipt
                    if receipt is not None:
                        if self._is_cancellation(exc):
                            receipt.cancellation = exc
                            receipt.cancellation_count += 1
                        else:
                            receipt.business_exception = exc
                    retry_state.set_exception(sys.exc_info())  # type: ignore[arg-type]
                    if self._is_cancellation(exc):
                        cancellation = exc
                else:
                    retry_state.set_result(result)
                cancellation = self._finalize_attempt_sync(
                    retry_state, pending_cancellation=cancellation
                )
                if cancellation is not None:
                    raise cancellation
                receipt = retry_state.receipt
                if receipt is not None and receipt.cleanup_exception is not None:
                    raise receipt.cleanup_exception
            elif isinstance(do, DoSleep):
                retry_state.prepare_for_next_attempt()
                self.sleep(do)
            else:
                return do  # type: ignore[no-any-return]


class Future(futures.Future[t.Any]):
    """Encapsulates a (future or past) attempted call to a target function."""

    def __init__(self, attempt_number: int) -> None:
        super().__init__()
        self.attempt_number = attempt_number

    @property
    def failed(self) -> bool:
        """Return whether a exception is being held in this future."""
        return self.exception() is not None

    @classmethod
    def construct(
        cls, attempt_number: int, value: t.Any, has_exception: bool
    ) -> "Future":
        """Construct a new Future object."""
        fut = cls(attempt_number)
        if has_exception:
            fut.set_exception(value)
        else:
            fut.set_result(value)
        return fut


class RetryCallState:
    """State related to a single call wrapped with Retrying."""

    def __init__(
        self,
        retry_object: BaseRetrying,
        fn: WrappedFn | None,
        args: t.Any,
        kwargs: t.Any,
    ) -> None:
        #: Retry call start timestamp
        self.start_time = time.monotonic()
        #: Retry manager object
        self.retry_object = retry_object
        #: Function wrapped by this retry call
        self.fn = fn
        #: Arguments of the function wrapped by this retry call
        self.args = args
        #: Keyword arguments of the function wrapped by this retry call
        self.kwargs = kwargs

        #: The number of the current attempt
        self.attempt_number: int = 1
        #: Last outcome (result or exception) produced by the function
        self.outcome: Future | None = None
        #: Timestamp of the last outcome
        self.outcome_timestamp: float | None = None
        #: Time spent sleeping in retries
        self.idle_for: float = 0.0
        #: Next action as decided by the retry manager
        self.next_action: RetryAction | None = None
        #: Next sleep time as decided by the retry manager.
        self.upcoming_sleep: float = 0.0
        #: Receipt for the attempt currently being tracked.
        self.receipt: AttemptReceipt | None = None
        #: Attempt manager whose cleanup was deferred to the iterator.
        self.pending_attempt_manager: AttemptManager | None = None
        #: Per-attempt cleanup registered through AttemptManager.cleanup().
        self.attempt_cleanup: t.Callable[..., t.Any] | None = None
        #: In-flight async cleanup, shared between duplicate cancellations.
        self.cleanup_task: _asyncio.Future[t.Any] | None = None

    def get_fn_name(self) -> str:
        """Get the name of the function being retried.

        Returns the fully-qualified name of the wrapped function when used as a
        decorator, the ``name`` passed to the retrying object when used as a
        context manager, or ``"<unknown>"`` if neither is available.
        """
        if self.fn is not None:
            return _utils.get_callback_name(self.fn)
        return str(self.retry_object)

    @property
    def seconds_since_start(self) -> float | None:
        if self.outcome_timestamp is None:
            return None
        return self.outcome_timestamp - self.start_time

    def prepare_for_next_attempt(self) -> None:
        self.outcome = None
        self.outcome_timestamp = None
        self.attempt_number += 1
        self.next_action = None
        self.receipt = None
        self.attempt_cleanup = None
        self.cleanup_task = None
        self.pending_attempt_manager = None

    def set_result(self, val: t.Any) -> None:
        ts = time.monotonic()
        fut = Future(self.attempt_number)
        fut.set_result(val)
        self.outcome, self.outcome_timestamp = fut, ts
        if self.receipt is not None:
            self.receipt.result = val

    def set_exception(
        self,
        exc_info: tuple[
            type[BaseException], BaseException, "types.TracebackType | None"
        ],
    ) -> None:
        ts = time.monotonic()
        fut = Future(self.attempt_number)
        fut.set_exception(exc_info[1])
        self.outcome, self.outcome_timestamp = fut, ts
        receipt = self.receipt
        if receipt is not None:
            exc = exc_info[1]
            retry_object = self.retry_object
            if retry_object._is_cancellation(exc):  # noqa: SLF001
                if receipt.cancellation is None:
                    receipt.cancellation = exc
                receipt.cancellation_count = max(receipt.cancellation_count, 1)
            elif receipt.business_exception is None:
                receipt.business_exception = exc

    @override
    def __repr__(self) -> str:
        if self.outcome is None:
            result = "none yet"
        elif self.outcome.failed:
            exception = self.outcome.exception()
            result = f"failed ({exception.__class__.__name__} {exception})"
        else:
            result = f"returned {self.outcome.result()}"

        slept = float(round(self.idle_for, 2))
        clsname = self.__class__.__name__
        return f"<{clsname} {id(self)}: attempt #{self.attempt_number}; slept for {slept}; last result: {result}>"


class _RetryDecorated(t.Protocol[P, R]):
    """Protocol for functions decorated with @retry.

    Provides the original callable signature plus retry control attributes.
    """

    retry: "BaseRetrying"
    statistics: dict[str, t.Any]
    receipts: list["AttemptReceipt"]
    # Set by functools.wraps on the retry wrapper. Declared so that the
    # statistics stay accessible in a type-safe way even when the decorated
    # function is further wrapped by another functools.wraps-based decorator
    # (which copies these attributes onto the outer wrapper). See issue #519.
    __wrapped__: "_RetryDecorated[P, R]"

    def retry_with(self, *args: t.Any, **kwargs: t.Any) -> "_RetryDecorated[P, R]": ...

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> R: ...

    # Without an explicit `__get__`, type checkers treat `_RetryDecorated` as a
    # plain callable attribute rather than a descriptor, so accessing a
    # decorated method through an instance keeps demanding the original
    # unbound signature (including `self`). Declaring `__get__` here fixes
    # attribute access on both the class and an instance; the runtime object
    # is a real function (see `wraps` above), which already binds correctly,
    # so this only affects static analysis. See issue #532.
    @t.overload
    def __get__(
        self, instance: None, owner: type | None = None
    ) -> "_RetryDecorated[P, R]": ...
    @t.overload
    def __get__(
        self, instance: object, owner: type | None = None
    ) -> "_RetryDecorated[..., R]": ...


class _AsyncRetryDecorator(t.Protocol):
    @t.overload
    def __call__(
        self, fn: "t.Callable[P, types.CoroutineType[t.Any, t.Any, R]]"
    ) -> "_RetryDecorated[P, types.CoroutineType[t.Any, t.Any, R]]": ...
    @t.overload
    def __call__(
        self, fn: t.Callable[P, t.Coroutine[t.Any, t.Any, R]]
    ) -> "_RetryDecorated[P, t.Coroutine[t.Any, t.Any, R]]": ...
    @t.overload
    def __call__(
        self, fn: t.Callable[P, t.Awaitable[R]]
    ) -> "_RetryDecorated[P, t.Awaitable[R]]": ...
    @t.overload
    def __call__(
        self, fn: t.Callable[P, R]
    ) -> "_RetryDecorated[P, t.Awaitable[R]]": ...


@t.overload
def retry(func: t.Callable[P, R]) -> _RetryDecorated[P, R]: ...


@t.overload
def retry(
    *,
    sleep: t.Callable[[int | float], t.Awaitable[None]],
    stop: "StopBaseT" = ...,
    wait: "WaitBaseT" = ...,
    retry: "RetryBaseT | tasyncio.retry.RetryBaseT" = ...,
    before: t.Callable[["RetryCallState"], t.Awaitable[None] | None] = ...,
    after: t.Callable[["RetryCallState"], t.Awaitable[None] | None] = ...,
    before_sleep: t.Callable[["RetryCallState"], t.Awaitable[None] | None] | None = ...,
    reraise: bool = ...,
    retry_error_cls: type["RetryError"] = ...,
    retry_error_callback: t.Callable[["RetryCallState"], t.Any | t.Awaitable[t.Any]]
    | None = ...,
    enabled: bool = ...,
    cleanup: t.Callable[..., t.Any | t.Awaitable[t.Any]] | None = ...,
    cancel_exceptions: tuple[type[BaseException], ...] | None = ...,
) -> _AsyncRetryDecorator: ...


@t.overload
def retry(
    sleep: t.Callable[[int | float], None] = sleep,
    stop: "StopBaseT" = stop_never,
    wait: "WaitBaseT" = wait_none(),
    retry: "RetryBaseT | tasyncio.retry.RetryBaseT" = retry_if_exception_type(),
    before: t.Callable[["RetryCallState"], t.Awaitable[None] | None] = before_nothing,
    after: t.Callable[["RetryCallState"], t.Awaitable[None] | None] = after_nothing,
    before_sleep: t.Callable[["RetryCallState"], t.Awaitable[None] | None]
    | None = None,
    reraise: bool = False,
    retry_error_cls: type["RetryError"] = RetryError,
    retry_error_callback: t.Callable[["RetryCallState"], t.Any | t.Awaitable[t.Any]]
    | None = None,
    enabled: bool = True,
    cleanup: t.Callable[..., t.Any | t.Awaitable[t.Any]] | None = None,
    cancel_exceptions: tuple[type[BaseException], ...] | None = None,
) -> t.Callable[[t.Callable[P, R]], _RetryDecorated[P, R]]: ...


def retry(*dargs: t.Any, **dkw: t.Any) -> t.Any:
    """Wrap a function with a new `Retrying` object.

    :param dargs: positional arguments passed to Retrying object
    :param dkw: keyword arguments passed to the Retrying object
    """
    # support both @retry and @retry() as valid syntax
    if len(dargs) == 1 and callable(dargs[0]):
        return retry()(dargs[0])

    def wrap(f: t.Callable[P, R]) -> _RetryDecorated[P, R]:
        if isinstance(f, retry_base):
            warnings.warn(
                f"Got retry_base instance ({f.__class__.__name__}) as callable argument, "
                f"this will probably hang indefinitely (did you mean retry={f.__class__.__name__}(...)?)",
                stacklevel=2,
            )
        r: BaseRetrying
        sleep = dkw.get("sleep")
        if _utils.is_coroutine_callable(f) or (
            sleep is not None and _utils.is_coroutine_callable(sleep)
        ):
            r = AsyncRetrying(*dargs, **dkw)
        elif (
            _has_tornado()
            and hasattr(tornado.gen, "is_coroutine_function")
            and tornado.gen.is_coroutine_function(f)
        ):
            r = TornadoRetrying(*dargs, **dkw)
        else:
            r = Retrying(*dargs, **dkw)

        return r.wraps(f)

    return wrap


from tenacity.asyncio import AsyncRetrying  # noqa: E402

if _has_tornado():
    from tenacity.tornadoweb import TornadoRetrying


__all__ = [
    "NO_RESULT",
    "AsyncRetrying",
    "AttemptManager",
    "AttemptReceipt",
    "AttemptStatus",
    "BaseAction",
    "BaseRetrying",
    "DoAttempt",
    "DoSleep",
    "Future",
    "RetryAction",
    "RetryCallState",
    "RetryError",
    "Retrying",
    "TryAgain",
    "WrappedFn",
    "after_log",
    "after_nothing",
    "before_log",
    "before_nothing",
    "before_sleep_log",
    "before_sleep_nothing",
    "retry",
    "retry_all",
    "retry_always",
    "retry_any",
    "retry_base",
    "retry_if_exception",
    "retry_if_exception_cause_type",
    "retry_if_exception_message",
    "retry_if_exception_type",
    "retry_if_not_exception_message",
    "retry_if_not_exception_type",
    "retry_if_not_result",
    "retry_if_result",
    "retry_never",
    "retry_unless_exception_type",
    "sleep",
    "sleep_using_event",
    "stop_after_attempt",
    "stop_after_delay",
    "stop_all",
    "stop_any",
    "stop_before_delay",
    "stop_never",
    "stop_when_event_set",
    "wait_chain",
    "wait_combine",
    "wait_exception",
    "wait_exponential",
    "wait_exponential_jitter",
    "wait_fixed",
    "wait_full_jitter",
    "wait_incrementing",
    "wait_none",
    "wait_random",
    "wait_random_exponential",
]
