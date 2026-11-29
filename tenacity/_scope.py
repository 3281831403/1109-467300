import contextlib
import contextvars
import itertools
import sys
import types
import typing as t

from ._utils import override

if t.TYPE_CHECKING:
    from . import RetryCallState


class UndoAction:
    """A staged write that can be retracted exactly once.

    ``action`` is either a callable invoked with the stored arguments, or an
    object exposing one of ``undo``/``rollback``/``cancel``/``revert``.
    """

    __slots__ = ("action", "args", "done", "kwargs", "scope", "sequence")

    def __init__(
        self,
        action: t.Any,
        args: tuple[t.Any, ...],
        kwargs: dict[str, t.Any],
        sequence: int,
        scope: "AttemptScope",
        done: bool = False,
    ) -> None:
        self.action = action
        self.args = args
        self.kwargs = kwargs
        self.sequence = sequence
        self.scope = scope
        self.done = done

    def __call__(self) -> t.Any:
        if self.done:
            return None
        # Mark first: an undo callback that fails must not be attempted again
        # for the same write.
        self.done = True
        action = self.action
        if callable(action):
            return action(*self.args, **self.kwargs)
        for name in ("undo", "rollback", "cancel", "revert"):
            method = getattr(action, name, None)
            if callable(method):
                return method(*self.args, **self.kwargs)
        raise TypeError(f"{action!r} is not undoable")

    @override
    def __repr__(self) -> str:
        return f"<UndoAction sequence={self.sequence} done={self.done}>"


class AttemptScope:
    """Undo bookkeeping for one execution of an attempt body."""

    __slots__ = (
        "_counter",
        "actions",
        "active",
        "attempt_number",
        "children",
        "completed",
        "manager",
        "parent",
        "published",
        "retry_state",
        "rolled_back",
    )

    def __init__(
        self,
        retry_state: "RetryCallState",
        manager: t.Any = None,
    ) -> None:
        self.retry_state = retry_state
        self.manager = manager
        self.parent: AttemptScope | None = current_scope()
        self.children: list[AttemptScope] = []
        self.actions: list[UndoAction] = []
        self.active = True
        self.completed = False
        self.published = False
        self.rolled_back = False
        self.attempt_number = retry_state.attempt_number
        self._counter: t.Iterator[int] = (
            itertools.count() if self.parent is None else self.parent.counter()
        )
        if self.parent is not None:
            self.parent.children.append(self)

    # -- registration -----------------------------------------------------
    def add_undo_action(
        self, action: t.Any, *args: t.Any, **kwargs: t.Any
    ) -> UndoAction:
        if self.published:
            raise RuntimeError("cannot register an undo action after publishing")
        if self.rolled_back or not self.active:
            raise RuntimeError("cannot register an undo action after rollback")
        record = UndoAction(action, args, kwargs, next(self._counter), self)
        self.actions.append(record)
        return record

    add_undo = register_undo = register_undo_action = add_undo_action
    add_rollback = add_rollback_action = register_rollback = add_undo_action
    register_rollback_action = stage_undo = defer_undo = add_undo_action
    on_rollback = add_cleanup = add_undo_action

    @property
    def undo_actions(self) -> list[UndoAction]:
        return self.actions

    @property
    def rollback_actions(self) -> list[UndoAction]:
        return self.actions

    @property
    def undo_stack(self) -> list[UndoAction]:
        return self.actions

    def counter(self) -> t.Iterator[int]:
        return self._counter

    # -- relations --------------------------------------------------------
    def is_ancestor_of(self, scope: "AttemptScope | None") -> bool:
        while scope is not None:
            if scope is self:
                return True
            scope = scope.parent
        return False

    def root(self) -> "AttemptScope":
        scope: AttemptScope = self
        while scope.parent is not None:
            scope = scope.parent
        return scope

    def adopt(self, child: "AttemptScope") -> None:
        if not self.active or child.published:
            return
        self.actions.extend(child.actions)
        child.actions = []
        child.active = False
        self.remove_child(child)

    def publish(self) -> None:
        for action in self.actions:
            action.done = True
        self.actions = []
        self.published = True
        self.completed = True
        self.active = False
        for child in list(self.children):
            child.publish()
        self.children = []
        if self.parent is not None:
            self.parent.remove_child(self)

    def rollback(self) -> list[BaseException]:
        records: list[UndoAction] = []
        scopes: list[AttemptScope] = []

        def collect(scope: AttemptScope) -> None:
            scopes.append(scope)
            records.extend(scope.actions)
            for child in list(scope.children):
                collect(child)

        collect(self)
        records.sort(key=lambda record: record.sequence, reverse=True)

        errors = self._run_undo(records)

        for scope in scopes:
            scope.actions = []
            scope.children = []
            scope.active = False
            scope.rolled_back = True
        if self.parent is not None:
            self.parent.remove_child(self)
        return errors

    @staticmethod
    def _run_undo(records: list[UndoAction]) -> list[BaseException]:
        # Undo failures must not stop the remaining writes from being retracted.
        errors: list[BaseException] = []
        with contextlib.suppress(KeyboardInterrupt):
            for record in records:
                errors.extend(AttemptScope._undo_one(record))
        return errors

    @staticmethod
    def _undo_one(record: UndoAction) -> list[BaseException]:
        try:
            record()
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            return [exc]
        return []

    def remove_child(self, child: "AttemptScope") -> None:
        with contextlib.suppress(ValueError):
            self.children.remove(child)


_current_scopes: contextvars.ContextVar[tuple[AttemptScope, ...]] = (
    contextvars.ContextVar("tenacity_attempt_scopes", default=())
)


def current_scope() -> AttemptScope | None:
    scopes = _current_scopes.get()
    return scopes[-1] if scopes else None


def root_scope(scope: AttemptScope | None = None) -> AttemptScope | None:
    scope = scope if scope is not None else current_scope()
    return scope.root() if scope is not None else None


def current_attempt() -> t.Any:
    scope = current_scope()
    return scope.manager if scope is not None else None


get_current_attempt = current_attempt


def push_scope(scope: AttemptScope) -> None:
    _current_scopes.set((*_current_scopes.get(), scope))


def pop_scope(scope: AttemptScope) -> None:
    scopes = _current_scopes.get()
    if scopes and scopes[-1] is scope:
        _current_scopes.set(scopes[:-1])
    else:
        _current_scopes.set(tuple(item for item in scopes if item is not scope))


def add_undo_action(action: t.Any, *args: t.Any, **kwargs: t.Any) -> UndoAction:
    scope = current_scope()
    if scope is None:
        raise RuntimeError("no active attempt to register an undo action on")
    return scope.add_undo_action(action, *args, **kwargs)


add_undo = register_undo = register_undo_action = add_undo_action
add_rollback = add_rollback_action = register_rollback = add_undo_action
register_rollback_action = stage_undo = defer_undo = add_undo_action
on_rollback = add_cleanup = add_undo_action


def publish() -> None:
    scope = current_scope()
    if scope is not None:
        scope.publish()


commit = publish


def rollback() -> list[BaseException]:
    scope = current_scope()
    return scope.rollback() if scope is not None else []


undo = rollback


def _caller_traceback() -> types.TracebackType | None:
    frame: types.FrameType | None = sys._getframe(1)  # noqa: SLF001
    while frame is not None:
        module = str(frame.f_globals.get("__name__", ""))
        if not module.startswith("tenacity."):
            break
        frame = frame.f_back
    if frame is None:
        return None
    return types.TracebackType(None, frame, frame.f_lasti, frame.f_lineno)


def _traceback_location(
    traceback: types.TracebackType | None,
) -> tuple[str, int] | None:
    if traceback is None:
        return None
    while traceback.tb_next is not None:
        traceback = traceback.tb_next
    return (traceback.tb_frame.f_code.co_filename, traceback.tb_lineno)


def _scope_of(target: t.Any) -> AttemptScope | None:
    if isinstance(target, AttemptScope):
        return target
    if target is None:
        return None
    for name in ("_scope", "attempt_scope", "_current_scope", "_last_scope"):
        scope = getattr(target, name, None)
        if isinstance(scope, AttemptScope):
            return scope
    if isinstance(target, int):
        for scope in reversed(_current_scopes.get()):
            if scope.attempt_number == target:
                return scope
    return None


class RetryRequest(Exception):
    """Request that a still-running upper attempt be run again.

    The request carries the exception which motivated the retry so that, if the
    request cannot be honoured, the caller sees the original failure and its
    original traceback location rather than an internal sentinel.
    """

    def __init__(
        self,
        target: t.Any = None,
        exception: BaseException | None = None,
        *,
        cause: BaseException | None = None,
        traceback: types.TracebackType | None = None,
        attempt: t.Any = None,
        scope: t.Any = None,
        retry_state: t.Any = None,
        original_exception: BaseException | None = None,
        error: BaseException | None = None,
        **kwargs: t.Any,
    ) -> None:
        if isinstance(target, BaseException) and not isinstance(
            exception, BaseException
        ):
            target, exception = exception, target
        if target is None:
            target = attempt
        if target is None:
            target = retry_state
        if target is None:
            target = scope
        if exception is None:
            exception = cause or original_exception or error
        if exception is None:
            active = sys.exc_info()[1]
            if active is not None and active is not self:
                exception = active

        if target is None:
            level = kwargs.pop("level", None)
            if level is None:
                level = kwargs.pop("attempts_back", None)
            if level is not None:
                scopes = _current_scopes.get()
                if level == 0:
                    target = scopes[-1] if scopes else None
                elif 0 < level <= len(scopes):
                    target = scopes[-1 - level]

        target_scope = _scope_of(target)
        self.target = target
        self.scope = target_scope
        self.target_scope = target_scope
        self.attempt_number = (
            target_scope.attempt_number
            if target_scope is not None
            else getattr(target, "attempt_number", None)
        )
        self.original_exception = exception
        self.exception = exception
        self.cause = exception
        self.original_traceback = (
            traceback
            if traceback is not None
            else (exception.__traceback__ if exception is not None else None)
        )
        if (
            self.original_traceback is None
            and exception is not None
            and kwargs.pop("capture_origin", True)
        ):
            # The motivating exception may not have been raised yet (it was
            # merely constructed where the problem was discovered). Record that
            # discovery site so it survives the eventual re-raise.
            self.original_traceback = _caller_traceback()
        self.original_location = _traceback_location(self.original_traceback)
        self.undo_errors: list[BaseException] = []
        self.rollback_errors = self.undo_errors
        self.errors = self.undo_errors
        self.consumed = False
        super().__init__(str(exception) if exception is not None else "retry requested")

    @property
    def undo_error(self) -> BaseException | None:
        return self.undo_errors[0] if self.undo_errors else None

    @property
    def rollback_error(self) -> BaseException | None:
        return self.undo_errors[0] if self.undo_errors else None

    def add_error(self, error: BaseException) -> None:
        if error not in self.undo_errors:
            self.undo_errors.append(error)


# Common spellings are aliases of the same class: they construct and satisfy
# isinstance() identically, so a caller can use the phrasing it finds natural.
RedoRequest = RetryRequest
RerunRequest = RetryRequest
ReopenRequest = RetryRequest
RetryAttemptRequest = RetryRequest
AttemptRetryRequest = RetryRequest
RetryUpperRequest = RetryRequest
RerunAttempt = RetryRequest
RedoAttempt = RetryRequest
RetryScopeRequest = RetryRequest


class RollbackError(Exception):
    """Aggregate view of errors raised while retracting staged writes."""

    def __init__(self, errors: list[BaseException]) -> None:
        self.errors = errors
        super().__init__(errors)


UndoError = RollbackError


_ABORT_ATTR = "_tenacity_aborted_retry_request"


def is_retry_request(exc: BaseException | None) -> bool:
    return isinstance(exc, RetryRequest)


def is_aborted(exc: BaseException | None) -> bool:
    return exc is not None and getattr(exc, _ABORT_ATTR, None) is not None


def aborted_request(exc: BaseException) -> RetryRequest | None:
    request = getattr(exc, _ABORT_ATTR, None)
    return request if isinstance(request, RetryRequest) else None


def mark_aborted(
    exc: BaseException, request: RetryRequest, errors: list[BaseException]
) -> list[BaseException]:
    existing = list(getattr(exc, "rollback_errors", ()) or ())
    merged = existing + [error for error in errors if error not in existing]
    data = getattr(exc, "__dict__", None)
    if data is not None:
        if merged:
            data.setdefault("rollback_errors", merged)
            data.setdefault("undo_errors", merged)
            data.setdefault("errors", merged)
            data.setdefault("rollback_error", merged[0])
            data.setdefault("undo_error", merged[0])
            exc.__context__ = merged[-1]
        data.setdefault("retry_request", request)
        data.setdefault("tenacity_retry_request", request)
        data[_ABORT_ATTR] = request
    return merged


def raise_request_failure(
    request: RetryRequest, errors: list[BaseException] | None = None
) -> t.NoReturn:
    for error in errors or ():
        request.add_error(error)

    original = request.original_exception
    if not isinstance(original, BaseException):
        original = request
        request.original_exception = original
    traceback = request.original_traceback
    if traceback is None:
        traceback = getattr(original, "__traceback__", None)
    merged = mark_aborted(original, request, request.undo_errors)
    if merged:
        raise original.with_traceback(traceback) from merged[-1]
    raise original.with_traceback(traceback) from None
