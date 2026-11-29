# SPDX-License-Identifier: MIT

"""
Exception groups with *attrs* fields and position-tracked processing receipts.

The reports are regular :exc:`ExceptionGroup` subclasses that keep working
with the native ``except*`` machinery, ``split()``/``subgroup()`` semantics and
raise/repr behavior.  On top of that they carry *attrs* fields (most notably the
business batch identifier) and remember the exact position of every leaf
exception inside the originally registered batch, so that reports derived via
:meth:`BatchReport.split` and :meth:`BatchReport.subgroup` can be handed back as
processing receipts that close precisely the right todos.
"""

from __future__ import annotations

import sys

from typing import Any, Callable

from ._make import attrib, attrs, fields


if sys.version_info >= (3, 11):
    from builtins import BaseExceptionGroup, ExceptionGroup
else:  # pragma: no cover
    from exceptiongroup import BaseExceptionGroup, ExceptionGroup


__all__ = [
    "BatchReport",
    "BatchScheduler",
    "BatchSubmission",
    "ReceiptError",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalize_predicate(
    predicate: Any,
) -> Callable[[BaseException], bool]:
    """
    Return a callable predicate, accepting exception types, tuples thereof and
    callables, mirroring the validation of the built-in group methods.
    """
    if isinstance(predicate, tuple):
        if not all(
            isinstance(item, type) and issubclass(item, BaseException)
            for item in predicate
        ):
            msg = (
                "expected a function, exception type or tuple of exception "
                "types"
            )
            raise TypeError(msg)

        return lambda exc: isinstance(exc, predicate)

    if isinstance(predicate, type):
        if not issubclass(predicate, BaseException):
            msg = (
                "expected a function, exception type or tuple of exception "
                "types"
            )
            raise TypeError(msg)

        return lambda exc: isinstance(exc, predicate)

    if callable(predicate):
        return predicate

    msg = "expected a function, exception type or tuple of exception types"
    raise TypeError(msg)


def _leaf_count(exc: BaseException) -> int:
    if isinstance(exc, BaseExceptionGroup):
        return sum(_leaf_count(child) for child in exc.exceptions)

    return 1


def _compute_leaf_paths(
    exceptions: tuple[BaseException, ...], prefix: tuple[int, ...] = ()
) -> tuple[tuple[int, ...], ...]:
    """
    Return the root-relative index path of every leaf, in traversal order.
    """
    paths: list[tuple[int, ...]] = []
    for index, exc in enumerate(exceptions):
        path = (*prefix, index)
        if isinstance(exc, BaseExceptionGroup):
            paths.extend(_compute_leaf_paths(exc.exceptions, path))
        else:
            paths.append(path)

    return tuple(paths)


def _get_notes(exc: BaseException) -> list[str] | None:
    return getattr(exc, "__notes__", None)


def _copy_exception_state(
    source: BaseException, target: BaseException, *, top_level: bool
) -> None:
    """
    Copy the bookkeeping metadata that the built-in ``split()``/``subgroup()``
    propagate from a source group to a freshly derived group node.

    Every derived group is created with context suppression enabled and keeps
    the cause and notes of its own source node.  Only the outermost derived
    group inherits the implicit context and traceback of the group the method
    was called on.
    """
    target.__cause__ = source.__cause__
    target.__suppress_context__ = True
    notes = _get_notes(source)
    if notes is not None:
        target.__notes__ = list(notes)

    if top_level:
        target.__context__ = source.__context__
        target.__traceback__ = source.__traceback__


# ---------------------------------------------------------------------------
# Registration bookkeeping
# ---------------------------------------------------------------------------


class _Registration:
    """
    Mutable settlement state shared by one registered batch and every report
    derived from it.
    """

    __slots__ = ("key", "leaf_paths", "open", "root", "submission")

    def __init__(
        self, key: Any, leaf_paths: tuple[tuple[int, ...], ...]
    ) -> None:
        self.key = key
        self.leaf_paths = leaf_paths
        # Membership lives in a set, while the original tuple keeps ordering.
        self.open: set[tuple[int, ...]] = set(leaf_paths)
        self.submission: BatchSubmission | None = None
        self.root: BatchReport | None = None


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


@attrs(slots=True, init=False, eq=False, repr=False, auto_attribs=True)
class BatchReport(ExceptionGroup):
    """
    An exception group with *attrs* fields that can be registered with a
    :class:`BatchScheduler` and settled through derived reports.

    The constructor mirrors :class:`ExceptionGroup`: ``message`` and
    ``exceptions`` are positional, the business fields are keyword-only.

    ``split()`` and ``subgroup()`` follow the built-in traversal, pruning and
    call-order rules exactly, but derived groups keep the actual subclass, the
    batch field and the root-relative positions of their surviving leaves, so
    they can be submitted as processing receipts.
    """

    #: Business batch identifier; normalized once by the scheduler at
    #: registration time and never converted again afterwards.
    batch: Any = attrib(default=None)
    _paths: tuple[tuple[int, ...], ...] | None = attrib(
        default=None, repr=False, eq=False
    )
    _registration: _Registration | None = attrib(
        default=None, repr=False, eq=False
    )

    def __init__(
        self,
        message: str,
        exceptions: list[BaseException] | tuple[BaseException, ...],
        *,
        batch: Any = None,
    ) -> None:
        ExceptionGroup.__init__(self, message, exceptions)
        self.batch = batch
        self._paths = None
        self._registration = None

    @property
    def leaf_paths(self) -> tuple[tuple[int, ...], ...]:
        """
        Root-relative index path of every leaf currently in this report.
        """
        if self._paths is None:
            self._paths = _compute_leaf_paths(self.exceptions)

        return self._paths

    def subgroup(
        self, condition: Any
    ) -> BatchReport | BaseExceptionGroup | None:
        predicate = _normalize_predicate(condition)
        matched, _ = _walk(
            self,
            predicate,
            self.leaf_paths,
            registration=self._registration,
        )

        if matched is None:
            return None

        return matched[0]

    def split(
        self, condition: Any
    ) -> tuple[
        BatchReport | BaseExceptionGroup | None,
        BatchReport | BaseExceptionGroup | None,
    ]:
        predicate = _normalize_predicate(condition)
        matched, rested = _walk(
            self,
            predicate,
            self.leaf_paths,
            registration=self._registration,
        )

        return (
            matched[0] if matched is not None else None,
            rested[0] if rested is not None else None,
        )

    def submit(self) -> tuple[tuple[int, ...], ...]:
        """
        Hand this report back to the batch submission it belongs to.

        Late and duplicate submissions are allowed; duplicates close nothing.
        """
        registration = self._registration
        if registration is None:
            msg = "report has not been registered with a batch scheduler"
            raise ReceiptError(msg)

        submission = registration.submission
        if submission is None:  # pragma: no cover
            msg = "report has not been registered with a batch scheduler"
            raise ReceiptError(msg)

        return submission.submit(self)


# ---------------------------------------------------------------------------
# Traversal
# ---------------------------------------------------------------------------

# A walk result pair: the kept object (original on wholesale matches, a freshly
# derived group otherwise) and the root-relative leaf paths it covers.
_WalkPair = tuple[BaseException, list[tuple[int, ...]]]


def _rebuild(
    source: BaseExceptionGroup,
    kept: list[BaseException],
    paths: list[tuple[int, ...]],
    *,
    registration: _Registration | None,
    message: str | None = None,
    top_level: bool = False,
) -> BaseExceptionGroup:
    """
    Rebuild a group node from its surviving children, preserving the concrete
    subclass, message, metadata and -- for batch reports -- attrs fields.

    Every derived :class:`BatchReport` node is anchored to *registration* (the
    root batch's shared settlement state) and to the root-relative *paths*, even
    when its source is a nested report that originally carried neither.  Pass
    *message* to give the new node a different group message.
    """
    new_message = source.message if message is None else message
    if isinstance(source, BatchReport):
        derived = type(source).__new__(type(source), new_message, list(kept))
        # Copy every attrs field (the batch field and any fields added by
        # subclasses), then re-anchor the shared registration and the surviving
        # leaf positions.
        for field in fields(type(source)):
            if field.name == "_paths":
                derived._paths = tuple(paths)
            elif field.name == "_registration":
                derived._registration = registration
            else:
                setattr(derived, field.name, getattr(source, field.name))
    else:
        derived = type(source).__new__(type(source), new_message, list(kept))

    _copy_exception_state(source, derived, top_level=top_level)

    return derived


def _walk(
    group: BaseExceptionGroup,
    predicate: Callable[[BaseException], bool],
    paths: tuple[tuple[int, ...], ...],
    *,
    registration: _Registration | None,
    top_level: bool = True,
) -> tuple[_WalkPair | None, _WalkPair | None]:
    """
    Single preorder traversal producing both the matching and the remaining
    side.  When *predicate* selects a whole group, its descendants are not
    visited, matching the built-in behavior.
    """
    if predicate(group):
        # Wholesale match: plain groups are reused as-is (the native identity
        # guarantee), while batch reports are re-anchored to the root batch.
        if isinstance(group, BatchReport) and not top_level:
            matched_group = _rebuild(
                group,
                list(group.exceptions),
                list(paths),
                registration=registration,
            )
        else:
            matched_group = group
        return (matched_group, list(paths)), None

    matched: list[BaseException] = []
    matched_paths: list[tuple[int, ...]] = []
    rested: list[BaseException] = []
    rested_paths: list[tuple[int, ...]] = []

    cursor = 0
    for child in group.exceptions:
        if isinstance(child, BaseExceptionGroup):
            width = _leaf_count(child)
            child_paths = paths[cursor : cursor + width]
            cursor += width

            child_match, child_rest = _walk(
                child,
                predicate,
                child_paths,
                registration=registration,
                top_level=False,
            )
            if child_match is not None:
                matched.append(child_match[0])
                matched_paths.extend(child_match[1])
            if child_rest is not None:
                rested.append(child_rest[0])
                rested_paths.extend(child_rest[1])
        else:
            path = paths[cursor]
            cursor += 1
            if predicate(child):
                matched.append(child)
                matched_paths.append(path)
            else:
                rested.append(child)
                rested_paths.append(path)

    match_pair = (
        (
            _rebuild(
                group,
                matched,
                matched_paths,
                registration=registration,
                top_level=top_level,
            ),
            matched_paths,
        )
        if matched
        else None
    )
    rest_pair = (
        (
            _rebuild(
                group,
                rested,
                rested_paths,
                registration=registration,
                top_level=top_level,
            ),
            rested_paths,
        )
        if rested
        else None
    )

    return match_pair, rest_pair


def _filter_by_paths(
    group: BaseExceptionGroup,
    open_paths: set[tuple[int, ...]],
    paths: tuple[tuple[int, ...], ...],
    *,
    registration: _Registration | None,
    top_level: bool = True,
) -> _WalkPair | None:
    """
    Build the subgroup still covering *open_paths*, pruning emptied groups.
    """
    kept: list[BaseException] = []
    kept_paths: list[tuple[int, ...]] = []
    cursor = 0

    for child in group.exceptions:
        if isinstance(child, BaseExceptionGroup):
            width = _leaf_count(child)
            child_paths = paths[cursor : cursor + width]
            cursor += width

            result = _filter_by_paths(
                child,
                open_paths,
                child_paths,
                registration=registration,
                top_level=False,
            )
            if result is not None:
                kept.append(result[0])
                kept_paths.extend(result[1])
        else:
            path = paths[cursor]
            cursor += 1
            if path in open_paths:
                kept.append(child)
                kept_paths.append(path)

    if not kept:
        return None

    return (
        _rebuild(
            group,
            kept,
            kept_paths,
            registration=registration,
            top_level=top_level,
        ),
        kept_paths,
    )


# ---------------------------------------------------------------------------
# Scheduler and receipts
# ---------------------------------------------------------------------------


class ReceiptError(ValueError):
    """
    A processing receipt could not be accepted by a batch submission.
    """


class BatchSubmission:
    """
    A handle to one registered batch.  Reports derived from that batch are
    settled through :meth:`submit`, independently of any other submission --
    even one reusing the same exception tree and business batch number.
    """

    __slots__ = ("_registration",)

    def __init__(self, registration: _Registration) -> None:
        self._registration = registration

    @property
    def batch(self) -> Any:
        return self._registration.key

    @property
    def open_paths(self) -> tuple[tuple[int, ...], ...]:
        """
        Positions still pending, in their original batch order.
        """
        return tuple(
            path
            for path in self._registration.leaf_paths
            if path in self._registration.open
        )

    def submit(self, report: BatchReport) -> tuple[tuple[int, ...], ...]:
        """
        Settle the leaves covered by *report* at their original positions.

        Returns the positions closed by this particular call.  Reports may
        arrive late or be submitted repeatedly; a repeat closes nothing.
        Reports belonging to another submission are rejected.
        """
        if not isinstance(report, BatchReport):
            msg = "processing receipts must be BatchReport instances"
            raise ReceiptError(msg)

        registration = report._registration
        if registration is None:
            msg = "report has not been registered with a batch scheduler"
            raise ReceiptError(msg)

        if registration is not self._registration:
            msg = "report belongs to a different batch submission"
            raise ReceiptError(msg)

        newly_closed = tuple(
            path for path in report.leaf_paths if path in registration.open
        )
        registration.open.difference_update(newly_closed)

        return newly_closed

    def remaining_report(
        self, message: str | None = None
    ) -> BatchReport | None:
        """
        Send a fresh report containing exactly the still-pending leaves,
        preserving the original tree order and pruning emptied groups.
        """
        registration = self._registration
        root = registration.root
        if root is None:  # pragma: no cover
            msg = "report has not been registered with a batch scheduler"
            raise ReceiptError(msg)
        result = _filter_by_paths(
            root,
            registration.open,
            registration.leaf_paths,
            registration=registration,
        )
        if result is None:
            return None

        report, paths = result

        if message is not None and message != report.message:
            # ``message`` is immutable group state, so re-wrap with the new
            # name while keeping every leaf, position and the shared state.
            report = _rebuild(
                report,
                list(report.exceptions),
                list(paths),
                registration=registration,
                message=message,
                top_level=True,
            )

        return report


class BatchScheduler:
    """
    Registers :class:`BatchReport` batches and settles their processing
    receipts by original leaf position.
    """

    __slots__ = ("_batch_converter",)

    def __init__(
        self,
        *,
        batch_converter: Callable[[Any], Any] | None = None,
    ) -> None:
        self._batch_converter = batch_converter

    def register(self, report: BatchReport) -> BatchSubmission:
        """
        Register *report* as a new batch and return its submission handle.

        The optional batch converter runs exactly once here; every later
        derived report reuses the converted value.
        """
        if not isinstance(report, BatchReport):
            msg = "only BatchReport instances can be registered"
            raise TypeError(msg)

        if report._registration is not None:
            msg = "report has already been registered"
            raise ReceiptError(msg)

        if self._batch_converter is not None:
            report.batch = self._batch_converter(report.batch)

        leaf_paths = report.leaf_paths
        registration = _Registration(report.batch, leaf_paths)
        report._registration = registration

        submission = BatchSubmission(registration)
        registration.submission = submission
        registration.root = report

        return submission
