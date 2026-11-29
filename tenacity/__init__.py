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
import dataclasses
import functools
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

# Helpers for the opt-in "judge, then write a receipt" flow.
from .receipt import (
    ManifestSuperseded,
    PendingReceipt,
    Receipt,
    ReceiptBusy,
    ReceiptOutcome,
    ReceiptResult,
    ReceiptSource,
    ReceiptWriteError,
    Settlement,
    WriteBack,
    WriteReceipt,
    coerce_receipt_result,
    is_manifest_superseded,
    is_receipt_busy,
)
from .receipt import write_receipt as _write_receipt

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


class AttemptManager:
    """Manage attempt context."""

    def __init__(self, retry_state: "RetryCallState") -> None:
        self.retry_state = retry_state

    def __enter__(self) -> "Self":
        self.retry_state._in_block = True  # noqa: SLF001
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: "types.TracebackType | None",
    ) -> bool | None:
        self.retry_state._in_block = False  # noqa: SLF001
        if exc_type is not None and exc_value is not None:
            self.retry_state.discard_pending_result()
            self.retry_state.set_exception((exc_type, exc_value, traceback))
            return True  # Swallow exception.
        # A result staged inside the block is only judged on a normal exit.
        if not self.retry_state.capture_pending_result():
            self.retry_state.record_result(None)
        return None

    async def __aenter__(self) -> "Self":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: "types.TracebackType | None",
    ) -> bool | None:
        return self.__exit__(exc_type, exc_value, traceback)

    def set_result(
        self,
        result: t.Any,
        write: t.Callable[..., t.Any] | None = None,
        *,
        receipt: t.Callable[..., t.Any] | None = None,
        version: t.Any = None,
    ) -> None:
        """Hand a result (and optionally its receipt writer) to the retry loop.

        Inside an ``with attempt:`` block this requires a normal exit: the
        result is only judged once the block body has finished without raising.
        The write operation is called after the result passes the retry rules.
        """
        write = write if write is not None else receipt
        if write is not None:
            self.retry_state.stage_block_result(
                ReceiptResult(result, write, version=version)
            )
        else:
            self.retry_state.stage_block_result(result)

    def set_receipt(
        self,
        result: t.Any,
        write: t.Callable[..., t.Any],
        *,
        version: t.Any = None,
    ) -> None:
        """Alias for :meth:`set_result` with an explicit write operation."""
        self.set_result(result, write, version=version)

    def set_receipt_result(self, envelope: ReceiptResult) -> None:
        """Hand over a :class:`ReceiptResult` built elsewhere."""
        self.retry_state.stage_block_result(envelope)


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
        receipt: bool | t.Callable[..., t.Any] | None = False,
        write_receipt: bool | t.Callable[..., t.Any] | None = None,
        commit: bool | t.Callable[..., t.Any] | None = None,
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
        self.receipt = receipt
        self.write_receipt = write_receipt
        self.commit = commit
        self.last_receipt: t.Any = NO_RESULT
        self.last_receipt_source: str | None = None

    @property
    def receipt_value(self) -> t.Any:
        """The value delivered by the most recent receipt-enabled call."""
        return self.last_receipt

    @property
    def receipt_source(self) -> str | None:
        """Where :attr:`receipt_value` came from, or ``None`` if undelivered."""
        return self.last_receipt_source

    @property
    def receipt_enabled(self) -> bool:
        """Whether the opt-in receipt flow is active for this controller."""
        return bool(
            self.receipt is True
            or callable(self.receipt)
            or self.write_receipt is True
            or callable(self.write_receipt)
            or self.commit is True
            or callable(self.commit)
        )

    @property
    def default_write(self) -> t.Callable[..., t.Any] | None:
        """A configured write operation applied to results without their own."""
        for candidate in (self.receipt, self.write_receipt, self.commit):
            if callable(candidate):
                return candidate
        return None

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
        receipt: bool | t.Callable[..., t.Any] | None | object = _unset,
        write_receipt: bool | t.Callable[..., t.Any] | None | object = _unset,
        commit: bool | t.Callable[..., t.Any] | None | object = _unset,
    ) -> "Self":
        """Copy this object with some parameters changed if needed."""
        return self.__class__(
            sleep=_first_set(sleep, self.sleep),
            stop=_first_set(stop, self.stop),
            wait=_first_set(wait, self.wait),
            retry=_first_set(retry, self.retry),
            before=_first_set(before, self.before),
            after=_first_set(after, self.after),
            before_sleep=_first_set(before_sleep, self.before_sleep),
            reraise=_first_set(reraise, self.reraise),
            retry_error_cls=_first_set(retry_error_cls, self.retry_error_cls),
            retry_error_callback=_first_set(
                retry_error_callback, self.retry_error_callback
            ),
            name=_first_set(name, self._name),
            enabled=_first_set(enabled, self.enabled),
            receipt=_first_set(receipt, self.receipt),
            write_receipt=_first_set(write_receipt, self.write_receipt),
            commit=_first_set(commit, self.commit),
        )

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
            return copy(f, *args, **kw)

        def retry_with(*args: t.Any, **kwargs: t.Any) -> "_RetryDecorated[P, R]":
            return self.copy(*args, **kwargs).wraps(f)

        # Preserve attributes
        wrapped_f.retry = self  # type: ignore[attr-defined]
        wrapped_f.retry_with = retry_with  # type: ignore[attr-defined]
        wrapped_f.statistics = {}  # type: ignore[attr-defined]

        return t.cast("_RetryDecorated[P, R]", wrapped_f)

    def begin(self) -> None:
        self.statistics.clear()
        self.statistics["start_time"] = time.monotonic()
        self.statistics["attempt_number"] = 1
        self.statistics["idle_for"] = 0
        self.statistics["delay_since_first_attempt"] = 0
        self.last_receipt = NO_RESULT
        self.last_receipt_source = None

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
            if retry_state.receipt_pending and retry_state.receipt_write_only:
                # Only rewrite the receipt; do not enter the attempt body.
                self._add_action_func(self._run_receipt_write)
                return
            if self.before is not None:
                self._add_action_func(self.before)
            self._add_action_func(lambda rs: DoAttempt())
            return

        self.iter_state.is_explicit_retry = fut.failed and isinstance(
            fut.exception(), TryAgain
        )
        if not self.iter_state.is_explicit_retry:
            self._add_action_func(self._run_retry)
        if retry_state.receipt_enabled:
            self._add_action_func(self._after_receipt_judgement)
        else:
            self._add_action_func(self._post_retry_check_actions)

    def _after_receipt_judgement(self, retry_state: "RetryCallState") -> None:
        """React to the retry rules' verdict on the current outcome."""
        accepted = not (
            self.iter_state.is_explicit_retry or self.iter_state.retry_run_result
        )

        if accepted:
            fut = retry_state.outcome
            if fut is not None and fut.failed:
                # A write error that the rules chose not to retry: surface it.
                self._add_action_func(lambda rs: rs.outcome.result())
                return
            if retry_state.receipt_pending and not retry_state.receipt_write_done:
                self._add_action_func(self._run_receipt_write)
                return
            self._add_action_func(self._finish_with_result)
            return

        # The outcome was rejected. A rejected result is recomputed from the
        # attempt body; a write error has already set the state it needs.
        if self.iter_state.is_explicit_retry or (
            retry_state.receipt_pending
            and retry_state.outcome is not None
            and not retry_state.outcome.failed
        ):
            retry_state.clear_receipt()

        if self.after is not None:
            self._add_action_func(self.after)

        self._add_action_func(self._run_wait)
        self._add_action_func(self._run_stop)
        self._add_action_func(self._post_stop_check_actions)

    def _run_receipt_write(self, retry_state: "RetryCallState") -> t.Any:
        """Invoke the pending write operation and judge a reported failure."""
        envelope = retry_state.receipt_result
        if envelope is None or envelope.write is None:
            retry_state.clear_receipt()
            self._add_action_func(self._finish_with_result)
            return

        try:
            value = _write_receipt(envelope.write, envelope.result)
        except BaseException:
            error = sys.exc_info()[1]
            retry_state.receipt_error = error
            retry_state.receipt_write_done = False
            if error is not None and is_receipt_busy(error):
                # The write did not happen: keep the accepted result and only
                # attempt the same receipt again on the next try.
                retry_state.receipt_pending = True
                retry_state.receipt_write_only = True
                retry_state.receipt_needs_result = False
            elif error is not None and is_manifest_superseded(error):
                # The write did not happen and the manifest is stale: the
                # next try must read and judge a fresh result.
                retry_state.clear_receipt()
                retry_state.receipt_needs_result = True
            else:
                retry_state.clear_receipt()
            retry_state.set_attempt_exception(sys.exc_info())
            self._add_action_func(self._run_retry)
            self._add_action_func(self._after_receipt_judgement)
            return

        self._complete_receipt_write(retry_state, value)
        self._add_action_func(self._finish_with_receipt)

    def _complete_receipt_write(
        self, retry_state: "RetryCallState", value: t.Any
    ) -> t.Any:
        retry_state.receipt_write_done = True
        retry_state.receipt_pending = False
        retry_state.receipt_write_only = False
        retry_state.receipt_needs_result = False
        retry_state.receipt_error = None
        self._record_delivered(retry_state, value, ReceiptSource.RECEIPT)
        return value

    def _finish_with_result(self, retry_state: "RetryCallState") -> t.Any:
        fut = retry_state.outcome
        if fut is None:
            return None
        value = fut.result()
        if retry_state.receipt_source is None:
            self._record_delivered(retry_state, value, ReceiptSource.RESULT)
        return value

    def _finish_with_receipt(self, retry_state: "RetryCallState") -> t.Any:
        """Return the delivered receipt and expose it as the final outcome."""
        value = retry_state.delivered_receipt
        if retry_state.outcome is not None and not retry_state.outcome.failed:
            retry_state.record_result(value)
        return value

    def _record_delivered(
        self, retry_state: "RetryCallState", value: t.Any, source: str
    ) -> None:
        retry_state.delivered_receipt = value
        retry_state.receipt_source = source
        self.last_receipt = value
        self.last_receipt_source = source

    def _run_error_callback(self, retry_state: "RetryCallState") -> t.Any:
        assert self.retry_error_callback is not None
        value = self.retry_error_callback(retry_state)
        if retry_state.receipt_enabled:
            self._record_delivered(
                retry_state, value, ReceiptSource.RETRY_ERROR_CALLBACK
            )
        return value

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
                if retry_state.receipt_enabled:
                    self._add_action_func(self._run_error_callback)
                else:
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
                try:
                    result = fn(*args, **kwargs)
                except BaseException:
                    retry_state.set_exception(sys.exc_info())  # type: ignore[arg-type]
                else:
                    retry_state.set_attempt_result(
                        result, allow_receipt=self.receipt_enabled
                    )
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

        #: Receipt envelope currently awaiting judgement or write.
        self._receipt: ReceiptResult | None = None
        #: A receipt write is outstanding (accepted result or busy rewrite).
        self.receipt_pending: bool = False
        #: The next attempt must only rewrite the receipt, not the block body.
        self.receipt_write_only: bool = False
        #: The last write error requires reading and judging a new manifest.
        self.receipt_needs_result: bool = False
        #: The last receipt write error, if any.
        self.receipt_error: BaseException | None = None
        #: The value finally delivered to the caller.
        self.delivered_receipt: t.Any = NO_RESULT
        #: Where :attr:`delivered_receipt` came from (see :class:`ReceiptSource`).
        self.receipt_source: str | None = None
        #: Whether a receipt write has already succeeded for this attempt.
        self.receipt_write_done: bool = False
        #: Whether receipt handling is active for this call.
        self.receipt_enabled: bool = getattr(retry_object, "receipt_enabled", False)
        #: Result staged by an attempt block, applied on a normal exit.
        self._block_result: t.Any = _unset
        #: Whether an attempt block is currently executing.
        self._in_block: bool = False

    @property
    def receipt_value(self) -> t.Any:
        """Alias for the value finally delivered to the caller."""
        return self.delivered_receipt

    @property
    def delivered_value(self) -> t.Any:
        return self.delivered_receipt

    @property
    def source(self) -> str | None:
        return self.receipt_source

    def stage_block_result(
        self,
        result: t.Any,
        write: t.Callable[..., t.Any] | None = None,
        *,
        version: t.Any = None,
    ) -> None:
        """Hold a block result until the block exits without raising."""
        if write is not None:
            self._block_result = ReceiptResult(result, write, version=version)
        else:
            self._block_result = result

    def capture_pending_result(self) -> bool:
        """Apply a result staged by an attempt block.

        Returns whether an outcome was set from the staged result.
        """
        if self._block_result is _unset:
            return False
        value = self._block_result
        self._block_result = _unset
        self.set_attempt_result(value, allow_receipt=True)
        return True

    def discard_pending_result(self) -> None:
        self._block_result = _unset

    def set_attempt_result(self, value: t.Any, *, allow_receipt: bool) -> None:
        """Set the attempt outcome, unwrapping a receipt envelope if present."""
        envelope = coerce_receipt_result(value, allow_tuple=allow_receipt)
        default_write = getattr(self.retry_object, "default_write", None)
        if envelope is None and allow_receipt and default_write is not None:
            envelope = ReceiptResult(value, default_write)
        if envelope is not None and (
            envelope.write is not None or default_write is not None
        ):
            if envelope.write is None:
                envelope = ReceiptResult(
                    envelope.result,
                    t.cast("t.Callable[..., t.Any]", default_write),
                    version=envelope.version,
                )
            self._receipt = envelope
            self.receipt_pending = True
            self.receipt_write_only = False
            self.receipt_needs_result = False
            self.receipt_enabled = True
            self.receipt_write_done = False
            self.record_result(envelope.result)
            return
        self._receipt = None
        self.receipt_pending = False
        self.receipt_write_only = False
        self.receipt_needs_result = False
        self.record_result(value)

    def set_pending_result(self, value: t.Any) -> None:
        """Record a result that was handed over inside an attempt block."""
        self.set_attempt_result(value, allow_receipt=True)

    def set_receipt_result(self, envelope: ReceiptResult) -> None:
        """Record a receipt envelope handed over inside an attempt block."""
        self.set_attempt_result(envelope, allow_receipt=True)

    def clear_receipt(self) -> None:
        """Forget any pending receipt; the next attempt starts from the body."""
        self._receipt = None
        self.receipt_pending = False
        self.receipt_write_only = False
        self.receipt_needs_result = False

    @property
    def receipt_result(self) -> ReceiptResult | None:
        """The receipt envelope carried by the current attempt, if any."""
        return self._receipt

    @property
    def receipt(self) -> ReceiptResult | None:
        """Alias for :attr:`receipt_result`."""
        return self._receipt

    def set_receipt(
        self,
        result: t.Any,
        write: t.Callable[..., t.Any],
        *,
        version: t.Any = None,
    ) -> None:
        """Stage a result together with its receipt writer."""
        self.stage_block_result(ReceiptResult(result, write, version=version))

    def set_result_with_receipt(
        self,
        result: t.Any,
        write: t.Callable[..., t.Any],
        *,
        version: t.Any = None,
    ) -> None:
        """Alias for :meth:`set_receipt`."""
        self.set_receipt(result, write, version=version)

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
        self.receipt_write_done = False

    def set_result(self, val: t.Any) -> None:
        # A result supplied inside an attempt block is held until the block
        # body exits normally.  Outside a block it is recorded immediately.
        if self._in_block:
            self.stage_block_result(val)
            return
        self.record_result(val)

    def record_result(self, val: t.Any) -> None:
        """Record a result as the current outcome without block semantics."""
        ts = time.monotonic()
        fut = Future(self.attempt_number)
        fut.set_result(val)
        self.outcome, self.outcome_timestamp = fut, ts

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

    def set_attempt_exception(
        self,
        exc_info: tuple[
            type[BaseException] | None,
            BaseException | None,
            "types.TracebackType | None",
        ],
    ) -> None:
        """Record a failure without advancing the attempt count."""
        exc_type, exc_value, traceback = exc_info
        if exc_type is None or exc_value is None:
            return
        self.set_exception((exc_type, exc_value, traceback))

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
    receipt: bool | t.Callable[..., t.Any] | None = ...,
    write_receipt: bool | t.Callable[..., t.Any] | None = ...,
    commit: bool | t.Callable[..., t.Any] | None = ...,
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
    receipt: bool | t.Callable[..., t.Any] | None = False,
    write_receipt: bool | t.Callable[..., t.Any] | None = None,
    commit: bool | t.Callable[..., t.Any] | None = None,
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
    "BaseAction",
    "BaseRetrying",
    "DoAttempt",
    "DoSleep",
    "Future",
    "ManifestSuperseded",
    "PendingReceipt",
    "Receipt",
    "ReceiptBusy",
    "ReceiptOutcome",
    "ReceiptResult",
    "ReceiptSource",
    "ReceiptWriteError",
    "RetryAction",
    "RetryCallState",
    "RetryError",
    "Retrying",
    "Settlement",
    "TryAgain",
    "WrappedFn",
    "WriteBack",
    "WriteReceipt",
    "after_log",
    "after_nothing",
    "before_log",
    "before_nothing",
    "before_sleep_log",
    "before_sleep_nothing",
    "is_manifest_superseded",
    "is_receipt_busy",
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
