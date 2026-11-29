import sys

from collections.abc import Callable, Sequence
from typing import Any

if sys.version_info >= (3, 11):
    from builtins import BaseExceptionGroup, ExceptionGroup
else:
    from exceptiongroup import BaseExceptionGroup, ExceptionGroup

# A split/subgroup selector: an exception type, a tuple of them, or a
# callable predicate receiving every visited node.
_ExceptionGroupCondition = (
    type[BaseException]
    | tuple[type[BaseException], ...]
    | Callable[[BaseException], bool]
)

# Root-relative index path of a leaf inside the originally registered batch.
_LeafPath = tuple[int, ...]

class FrozenError(AttributeError):
    msg: str = ...

class FrozenInstanceError(FrozenError): ...
class FrozenAttributeError(FrozenError): ...
class AttrsAttributeNotFoundError(ValueError): ...
class NotAnAttrsClassError(ValueError): ...
class DefaultAlreadySetError(RuntimeError): ...
class UnannotatedAttributeError(RuntimeError): ...
class PythonTooOldError(RuntimeError): ...

class NotCallableError(TypeError):
    msg: str = ...
    value: Any = ...

    def __init__(self, msg: str, value: Any) -> None: ...

class ReceiptError(ValueError): ...

class BatchReport(ExceptionGroup[Exception]):
    batch: Any

    def __init__(
        self,
        message: str,
        exceptions: Sequence[BaseException],
        /,
        *,
        batch: Any = ...,
    ) -> None: ...
    @property
    def leaf_paths(self) -> tuple[_LeafPath, ...]: ...

    # The built-in traversal rules are preserved, but every derived group is
    # itself a BatchReport carrying the same batch field and leaf positions.
    def subgroup(  # type: ignore[override]
        self, condition: _ExceptionGroupCondition, /
    ) -> BatchReport | None: ...
    def split(  # type: ignore[override]
        self, condition: _ExceptionGroupCondition, /
    ) -> tuple[BatchReport | None, BatchReport | None]: ...
    def submit(self) -> tuple[_LeafPath, ...]: ...

class BatchSubmission:
    @property
    def batch(self) -> Any: ...
    @property
    def open_paths(self) -> tuple[_LeafPath, ...]: ...
    def submit(self, report: BatchReport) -> tuple[_LeafPath, ...]: ...
    def remaining_report(
        self, message: str | None = ...
    ) -> BatchReport | None: ...

class BatchScheduler:
    def __init__(
        self,
        *,
        batch_converter: Callable[[Any], Any] | None = ...,
    ) -> None: ...
    def register(self, report: BatchReport) -> BatchSubmission: ...
