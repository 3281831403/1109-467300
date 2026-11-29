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
from ._scope import (
    AttemptScope,
    RedoRequest,
    RerunRequest,
    RetryRequest,
    RollbackError,
    UndoAction,
    UndoError,
    add_undo,
    add_undo_action,
    current_attempt,
    current_scope,
    get_current_attempt,
    is_aborted,
    is_retry_request,
    mark_aborted,
    pop_scope,
    publish,
    push_scope,
    raise_request_failure,
    register_undo,
)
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
    is_retry_request: bool = False
    is_aborted: bool = False
    retry_request: RetryRequest | None = None

    def reset(self) -> None:
        self.actions = []
        self.retry_run_result = False
        self.stop_run_result = False
        self.is_explicit_retry = False
        self.is_retry_request = False
        self.is_aborted = False
        self.retry_request = None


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
        self._scope: AttemptScope | None = None
        self._pushed = False
        self._captured = False
        self._entry_outcome = retry_state.outcome

    @property
    def scope(self) -> AttemptScope | None:
        return (
            self._scope if self._scope is not None else self.retry_state.attempt_scope
        )

    @property
    def attempt_number(self) -> int:
        return self.retry_state.attempt_number

    def add_undo_action(
        self, action: t.Any, *args: t.Any, **kwargs: t.Any
    ) -> UndoAction:
        return self._ensure_scope().add_undo_action(action, *args, **kwargs)

    add_undo = register_undo = register_undo_action = add_undo_action
    add_rollback = add_rollback_action = register_rollback = add_undo_action
    register_rollback_action = stage_undo = defer_undo = add_undo_action
    on_rollback = add_cleanup = add_undo_action

    def request_retry(
        self,
        target: t.Any = None,
        exception: BaseException | None = None,
        **kwargs: t.Any,
    ) -> t.NoReturn:
        raise RetryRequest(
            target=self if target is None else target,
            exception=exception,
            **kwargs,
        )

    request_redo = request_rerun = request_retry
    retry_attempt = redo_attempt = rerun_attempt = request_retry
    retry_upper = redo_upper = rerun_upper = request_retry
    request_retry_of = request_redo_of = request_rerun_of = request_retry

    def make_retry_request(
        self,
        target: t.Any = None,
        exception: BaseException | None = None,
        **kwargs: t.Any,
    ) -> RetryRequest:
        return RetryRequest(
            target=self if target is None else target,
            exception=exception,
            **kwargs,
        )

    make_redo_request = make_rerun_request = make_retry_request
    new_retry_request = create_retry_request = make_retry_request

    def __enter__(self) -> None:
        self._entry_outcome = self.retry_state.outcome
        self._ensure_scope()

    def _ensure_scope(self) -> AttemptScope:
        if self._scope is not None:
            return self._scope
        scope = self.retry_state.start_attempt_scope(self)
        self._scope = scope
        self._pushed = True
        return scope

    def _driver_leave(self) -> None:
        if self._pushed:
            pop_scope(self._scope)  # type: ignore[arg-type]
            self._pushed = False

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: "types.TracebackType | None",
    ) -> bool | None:
        self._driver_leave()
        if exc_type is not None and exc_value is not None:
            self.retry_state.set_exception((exc_type, exc_value, traceback))
            self._captured = True
            if self._scope is not None:
                self._scope.completed = False
            return True  # Swallow exception.
        # A nested attempt block may already have recorded an outcome for this
        # attempt (for example a retry request aimed at an upper layer). Do not
        # mask it with the implicit success of the surrounding block.
        if self.retry_state.outcome is not self._entry_outcome:
            return None
        # We don't have the result, actually.
        self.retry_state.set_result(None)
        self._captured = True
        if self._scope is not None:
            self._scope.completed = True
        return None

    async def __aenter__(self) -> None:
        self._ensure_scope()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: "types.TracebackType | None",
    ) -> bool | None:
        return self.__exit__(exc_type, exc_value, traceback)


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

        exception = fut.exception() if fut.failed else None
        if is_aborted(exception):
            self.iter_state.is_aborted = True
            self._add_action_func(self._raise_aborted)
            return

        self.iter_state.is_explicit_retry = fut.failed and isinstance(
            exception, TryAgain
        )
        if isinstance(exception, RetryRequest):
            self.iter_state.is_retry_request = True
            self.iter_state.retry_request = exception
            target = exception.target_scope
            if target is not None and target.retry_state is not retry_state:
                # Request aimed at another layer: relay it without consuming
                # this layer's retry decision or exhaustion handling.
                self._add_action_func(self._raise_forwarded_request)
            else:
                self._add_action_func(self._handle_retry_request)
            return
        if not self.iter_state.is_explicit_retry:
            self._add_action_func(self._run_retry)
        self._add_action_func(self._post_retry_check_actions)

    def _raise_aborted(self, retry_state: "RetryCallState") -> t.NoReturn:
        outcome = retry_state.outcome
        assert outcome is not None and outcome.failed
        raise outcome.exception()  # type: ignore[misc]

    def _post_retry_check_actions(self, retry_state: "RetryCallState") -> None:
        if not (self.iter_state.is_explicit_retry or self.iter_state.retry_run_result):
            self._add_action_func(self._raise_outcome)
            return

        if self.after is not None:
            self._add_action_func(self.after)

        self._add_action_func(self._run_wait)
        self._add_action_func(self._run_stop)
        self._add_action_func(self._post_stop_check_actions)

    def _request_disposition(
        self, retry_state: "RetryCallState"
    ) -> tuple[str, AttemptScope | None]:
        request = self.iter_state.retry_request
        scope = retry_state.attempt_scope or current_scope()
        if request is None:
            return "current", scope
        target = request.target_scope
        if target is None:
            return "forward", scope
        if target.retry_state is not retry_state:
            return "forward", scope
        if target is not scope:
            return "stale", scope
        return "current", scope

    def _raise_forwarded_request(self, retry_state: "RetryCallState") -> t.NoReturn:
        assert retry_state.outcome is not None
        request = retry_state.outcome.exception()
        assert isinstance(request, RetryRequest)
        raise request

    def _handle_retry_request(self, retry_state: "RetryCallState") -> None:
        request = self.iter_state.retry_request
        if request is None:
            return
        disposition, scope = self._request_disposition(retry_state)

        if disposition == "forward":
            # This layer only relays the request. It must not run its own
            # retry predicate, wait, exhaustion handling, or rollback: the
            # target layer retracts the whole attempt scope, including this
            # nested one, in global write order.
            raise request

        if disposition == "stale":
            # The target attempt already ended: never start another outer
            # attempt. Retract only what the current, unpublished round left
            # behind (earlier rounds are already marked done), then surface the
            # request's original failure and location.
            root = scope.root() if scope is not None else None
            errors = root.rollback() if root is not None else []
            raise_request_failure(request, errors)

        # This layer owns the requested attempt. Retract everything that
        # attempt (and its nested scopes) staged, in reverse write order, once.
        errors = scope.rollback() if scope is not None else []
        if errors:
            raise_request_failure(request, errors)
        request.undo_errors.clear()

        # A request is an explicit retry: it bypasses the retry predicate but
        # still honours this layer's configured wait/stop handling.
        self.iter_state.is_explicit_retry = True
        if self.after is not None:
            self._add_action_func(self.after)
        self._add_action_func(self._run_wait)
        self._add_action_func(self._run_stop)
        self._add_action_func(self._post_stop_check_actions)

    def _raise_outcome(self, retry_state: "RetryCallState") -> t.Any:
        outcome = retry_state.outcome
        assert outcome is not None
        if not outcome.failed:
            return outcome.result()
        # The layer itself does not retry this failure, so whatever its
        # current attempt staged is not part of a published result.
        errors = self._rollback_current(retry_state)
        if errors:
            mark_aborted(
                outcome.exception(),  # type: ignore[arg-type]
                self.iter_state.retry_request or RetryRequest(),
                errors,
            )
        raise outcome.exception()  # type: ignore[misc]

    def _post_stop_check_actions(self, retry_state: "RetryCallState") -> None:
        if self.iter_state.stop_run_result:
            request = self.iter_state.retry_request
            if self.retry_error_callback:
                scope = retry_state.attempt_scope or current_scope()
                errors = scope.rollback() if scope is not None else []
                if errors:
                    outcome = retry_state.outcome
                    if outcome is not None and outcome.failed:
                        mark_aborted(
                            outcome.exception(),  # type: ignore[arg-type]
                            request or RetryRequest(),
                            errors,
                        )
                self._add_action_func(self.retry_error_callback)
                return

            def exc_check(rs: "RetryCallState") -> None:
                fut = t.cast("Future", rs.outcome)
                if request is not None and self.reraise:
                    # The request already retracted this attempt. With
                    # reraise, surface the failure which motivated it, with its
                    # original location, rather than an opaque wrapper.
                    raise_request_failure(request)
                errors = self._rollback_current(rs)
                retry_exc = self.retry_error_cls(fut)
                if errors and fut.failed:
                    mark_aborted(
                        fut.exception(),  # type: ignore[arg-type]
                        RetryRequest(),
                        errors,
                    )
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

    def _rollback_current(self, retry_state: "RetryCallState") -> list[BaseException]:
        scope = retry_state.attempt_scope or current_scope()
        return scope.rollback() if scope is not None else []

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
            try:
                do = self.iter(retry_state=retry_state)
            except BaseException as exc:
                self._discard_attempt_scope(retry_state, exc)
                raise
            if isinstance(do, DoAttempt):
                attempt = AttemptManager(retry_state=retry_state)
                attempt._ensure_scope()  # noqa: SLF001
                yield attempt
            elif isinstance(do, DoSleep):
                retry_state.prepare_for_next_attempt()
                self.sleep(do)
            else:
                retry_state.finalize_attempt(success=True)
                break

    def _discard_attempt_scope(
        self, retry_state: "RetryCallState", exc: BaseException | None = None
    ) -> None:
        scope = retry_state.attempt_scope
        forwarded = (
            isinstance(exc, RetryRequest)
            and exc.target_scope is not None
            and exc.target_scope.retry_state is not retry_state
        )
        if scope is not None and not scope.rolled_back and not forwarded:
            scope.rollback()
        if retry_state.attempt_manager is not None:
            retry_state.attempt_manager._driver_leave()  # noqa: SLF001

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
            try:
                do = self.iter(retry_state=retry_state)
            except BaseException as exc:
                self._discard_attempt_scope(retry_state, exc)
                raise
            if isinstance(do, DoAttempt):
                attempt = AttemptManager(retry_state=retry_state)
                attempt._ensure_scope()  # noqa: SLF001
                try:
                    result = fn(*args, **kwargs)
                except BaseException:
                    if retry_state.outcome is None:
                        retry_state.set_exception(sys.exc_info())  # type: ignore[arg-type]
                else:
                    if not attempt._captured:  # noqa: SLF001
                        retry_state.set_result(result)
                finally:
                    attempt._driver_leave()  # noqa: SLF001
            elif isinstance(do, DoSleep):
                retry_state.prepare_for_next_attempt()
                self.sleep(do)
            else:
                retry_state.finalize_attempt(success=True)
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
        #: Undo bookkeeping for the attempt currently being executed.
        self.attempt_scope: AttemptScope | None = None
        #: Manager handle for the attempt currently being executed.
        self.attempt_manager: AttemptManager | None = None

    def add_undo_action(
        self, action: t.Any, *args: t.Any, **kwargs: t.Any
    ) -> UndoAction:
        scope = self.attempt_scope
        if scope is None or not scope.active:
            scope = current_scope()
        if scope is None:
            raise RuntimeError("no active attempt to register an undo action on")
        return scope.add_undo_action(action, *args, **kwargs)

    add_undo = register_undo = register_undo_action = add_undo_action
    add_rollback = add_rollback_action = register_rollback = add_undo_action
    register_rollback_action = stage_undo = defer_undo = add_undo_action
    on_rollback = add_cleanup = add_undo_action

    def request_retry(
        self,
        target: t.Any = None,
        exception: BaseException | None = None,
        **kwargs: t.Any,
    ) -> t.NoReturn:
        if target is None:
            target = self.attempt_manager or self.attempt_scope or self
        raise RetryRequest(target=target, exception=exception, **kwargs)

    request_redo = request_rerun = request_retry
    retry_attempt = redo_attempt = rerun_attempt = request_retry
    retry_upper = redo_upper = rerun_upper = request_retry
    request_retry_of = request_redo_of = request_rerun_of = request_retry

    def make_retry_request(
        self,
        target: t.Any = None,
        exception: BaseException | None = None,
        **kwargs: t.Any,
    ) -> RetryRequest:
        if target is None:
            target = self.attempt_manager or self.attempt_scope or self
        return RetryRequest(target=target, exception=exception, **kwargs)

    make_redo_request = make_rerun_request = make_retry_request
    new_retry_request = create_retry_request = make_retry_request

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
        # Every completed attempt settles its own scope before the next try.
        if self.attempt_scope is not None:
            self._finish_attempt(
                success=self.outcome is not None and not self.outcome.failed
            )
        self.outcome = None
        self.outcome_timestamp = None
        self.attempt_number += 1
        self.next_action = None
        self.attempt_scope = None
        self.attempt_manager = None

    def _finish_attempt(self, success: bool) -> list[BaseException]:
        scope = self.attempt_scope
        errors: list[BaseException] = []
        if scope is not None:
            if success and not scope.published:
                scope.completed = True
                if scope.parent is not None:
                    scope.parent.adopt(scope)
                else:
                    scope.active = False
            elif not success:
                errors = scope.rollback()
        if self.attempt_manager is not None:
            self.attempt_manager._driver_leave()  # noqa: SLF001
        return errors

    def finalize_attempt(self, success: bool) -> list[BaseException]:
        """Settle the last attempt, rolling it back on failure."""
        return self._finish_attempt(success)

    def start_attempt_scope(self, manager: "AttemptManager") -> AttemptScope:
        scope = AttemptScope(self, manager)
        self.attempt_scope = scope
        self.attempt_manager = manager
        push_scope(scope)
        return scope

    def rollback(self) -> list[BaseException]:
        scope = self.attempt_scope
        if scope is None:
            scope = current_scope()
        if scope is None:
            return []
        return scope.rollback()

    undo = rollback

    def publish(self) -> None:
        scope = self.attempt_scope
        if scope is None:
            scope = current_scope()
        if scope is not None:
            scope.publish()

    commit = publish

    def set_result(self, val: t.Any) -> None:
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
    "AttemptScope",
    "BaseAction",
    "BaseRetrying",
    "DoAttempt",
    "DoSleep",
    "Future",
    "RedoRequest",
    "RerunRequest",
    "RetryAction",
    "RetryCallState",
    "RetryError",
    "RetryRequest",
    "Retrying",
    "RollbackError",
    "TryAgain",
    "UndoAction",
    "UndoError",
    "WrappedFn",
    "add_undo",
    "add_undo_action",
    "after_log",
    "after_nothing",
    "before_log",
    "before_nothing",
    "before_sleep_log",
    "before_sleep_nothing",
    "current_attempt",
    "current_scope",
    "get_current_attempt",
    "is_retry_request",
    "publish",
    "register_undo",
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
