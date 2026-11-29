# Copyright 2016-2026 Julien Danjou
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
"""Helpers for the opt-in "judge, then write a receipt" retry flow.

A call opts in by passing ``receipt=True`` to :class:`tenacity.Retrying` or
:class:`tenacity.AsyncRetrying`, or by handing a :class:`ReceiptResult` back
from the attempted function/block.  The result carried by
:class:`ReceiptResult` is what the normal retry result rules judge.  The write
operation is only invoked once that judgement has accepted the result.
"""

import inspect
import typing

from tenacity._utils import override

_unset = object()


class ReceiptWriteError(Exception):
    """Base class for errors reported by a receipt writer.

    A receipt writer raising one of these signals that the receipt was **not**
    written.
    """


class ReceiptBusy(ReceiptWriteError):
    """The receipt store was busy; the receipt was not written.

    The already-judged result remains valid, so a retry only needs to attempt
    the same receipt write again.
    """


class ManifestSuperseded(ReceiptWriteError):
    """The manifest the receipt belongs to has been superseded.

    The receipt was not written.  The caller must read and judge the new
    manifest again before writing its receipt.
    """


class ReceiptResult:
    """Pair a value awaiting judgement with the operation that writes its receipt.

    Both ``ReceiptResult(delta, write)`` and keyword forms such as
    ``ReceiptResult(result=delta, write=write)`` are accepted.  The write
    operation is called without arguments when it does not require any, or
    with the result when it declares a required positional argument.  It must
    return the receipt value; that value is passed back to the caller
    unchanged.
    """

    __slots__ = ("result", "version", "write")

    def __init__(
        self,
        result: typing.Any = _unset,
        write: typing.Callable[..., typing.Any] | None = None,
        *,
        value: typing.Any = _unset,
        delta: typing.Any = _unset,
        discrepancy: typing.Any = _unset,
        writer: typing.Callable[..., typing.Any] | None = None,
        commit: typing.Callable[..., typing.Any] | None = None,
        receipt: typing.Callable[..., typing.Any] | None = None,
        version: typing.Any = None,
    ) -> None:
        if result is _unset:
            for candidate in (value, delta, discrepancy):
                if candidate is not _unset:
                    result = candidate
                    break
        if result is _unset:
            raise TypeError("ReceiptResult() requires a result")

        for candidate in (writer, commit, receipt):
            if candidate is not None:
                write = candidate
                break

        self.result = result
        self.write = write
        self.version = version

    @property
    def value(self) -> typing.Any:
        return self.result

    @property
    def delta(self) -> typing.Any:
        return self.result

    @property
    def discrepancy(self) -> typing.Any:
        return self.result

    @property
    def writer(self) -> typing.Callable[..., typing.Any] | None:
        return self.write

    @property
    def commit(self) -> typing.Callable[..., typing.Any] | None:
        return self.write

    @property
    def receipt(self) -> typing.Callable[..., typing.Any] | None:
        return self.write

    @override
    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(result={self.result!r}, "
            f"write={self.write!r}, version={self.version!r})"
        )


# Friendly aliases for the envelope.  They all refer to the same class so
# callers do not need to care which spelling a helper uses.
Settlement = ReceiptResult
ReceiptOutcome = ReceiptResult
PendingReceipt = ReceiptResult
WriteBack = ReceiptResult
WriteReceipt = ReceiptResult
Receipt = ReceiptResult


class ReceiptSource:
    """Where the value delivered by a receipt-enabled retry came from."""

    #: The receipt value returned by the write operation.
    RECEIPT = "receipt"
    #: Alias for :attr:`RECEIPT`.
    WRITE = "receipt"
    #: The ordinary result of the attempted function or block.
    RESULT = "result"
    #: The value returned by ``retry_error_callback`` (manual triage).
    RETRY_ERROR_CALLBACK = "retry_error_callback"
    #: Alias for :attr:`RETRY_ERROR_CALLBACK`.
    MANUAL = "retry_error_callback"
    #: Nothing has been delivered yet.
    NONE = None


def coerce_receipt_result(
    value: typing.Any,
    *,
    allow_tuple: bool = False,
    default_write: typing.Callable[..., typing.Any] | None = None,
) -> ReceiptResult | None:
    """Return *value* as a :class:`ReceiptResult`, or ``None`` if it is not one.

    Explicit :class:`ReceiptResult` instances (and aliases) are always
    recognised.  Two-tuples of ``(result, write)``, mappings, and duck-typed
    objects are recognised only when the caller explicitly opted into receipt
    mode or supplies a default write operation.
    """
    if isinstance(value, ReceiptResult):
        if value.write is None and default_write is not None:
            return ReceiptResult(value.result, default_write, version=value.version)
        return value

    if (
        isinstance(value, tuple)
        and len(value) == 2
        and callable(value[1])
        and (allow_tuple or isinstance(value[0], ReceiptResult))
    ):
        inner = value[0]
        if isinstance(inner, ReceiptResult):
            return ReceiptResult(
                inner.result,
                inner.write or value[1],
                version=inner.version,
            )
        return ReceiptResult(value[0], value[1])

    if isinstance(value, dict) and (allow_tuple or default_write is not None):
        result_key = next(
            (
                key
                for key in ("result", "value", "delta", "discrepancy")
                if key in value
            ),
            None,
        )
        write_key = next(
            (
                key
                for key in (
                    "write",
                    "writer",
                    "commit",
                    "receipt",
                    "write_receipt",
                    "receipt_fn",
                )
                if callable(value.get(key))
            ),
            None,
        )
        if result_key is not None and (write_key is not None or default_write):
            return ReceiptResult(
                value[result_key],
                value[write_key] if write_key is not None else default_write,
                version=value.get("version"),
            )
        return None

    if not allow_tuple and default_write is None:
        return None

    result_name = None
    for candidate in ("result", "value", "delta", "discrepancy"):
        if hasattr(value, candidate):
            result_name = candidate
            break
    if result_name is None:
        return None

    write = None
    for candidate in (
        "write",
        "writer",
        "commit",
        "receipt",
        "write_receipt",
        "receipt_fn",
    ):
        operation = getattr(value, candidate, None)
        if callable(operation):
            write = operation
            break
    if write is None:
        write = default_write
    if write is None:
        return None

    return ReceiptResult(
        getattr(value, result_name),
        write,
        version=getattr(value, "version", None),
    )


def is_receipt_busy(error: BaseException) -> bool:
    """Whether *error* is a :class:`ReceiptBusy` (including same-named import)."""
    return isinstance(error, ReceiptBusy) or any(
        cls.__name__ == "ReceiptBusy" for cls in type(error).__mro__
    )


def is_manifest_superseded(error: BaseException) -> bool:
    """Whether *error* is a :class:`ManifestSuperseded`."""
    return isinstance(error, ManifestSuperseded) or any(
        cls.__name__ == "ManifestSuperseded" for cls in type(error).__mro__
    )


def _wants_result(write: typing.Callable[..., typing.Any]) -> bool:
    try:
        signature = inspect.signature(write)
    except (TypeError, ValueError):
        return False
    return any(
        (
            parameter.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
            and parameter.default is inspect.Parameter.empty
        )
        or parameter.kind is inspect.Parameter.VAR_POSITIONAL
        for parameter in signature.parameters.values()
    )


def write_receipt(
    write: typing.Callable[..., typing.Any], result: typing.Any
) -> typing.Any:
    """Invoke a receipt writer, passing *result* only if it wants an argument.

    Most writers close over the manifest version and take no arguments; a
    writer declaring a required positional parameter receives the result.
    """
    if _wants_result(write):
        return write(result)
    return write()


async def async_write_receipt(
    write: typing.Callable[..., typing.Any], result: typing.Any
) -> typing.Any:
    """Await a (possibly async) receipt writer and return its real value."""
    value = write(result) if _wants_result(write) else write()
    if inspect.isawaitable(value):
        value = await value
    return value
