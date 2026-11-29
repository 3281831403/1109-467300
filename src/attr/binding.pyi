from typing import Any, TypeVar

from . import Attribute

_T = TypeVar("_T")

class BindingFailure:
    attribute: Attribute[Any]
    raw_value: Any
    slice: int | slice | None
    converted_value: Any
    error: Exception
    def __init__(
        self,
        attribute: Attribute[Any],
        raw_value: Any,
        slice: int | None,
        converted_value: Any,
        error: Exception,
    ) -> None: ...

class Binding(list[_T]):
    def __init__(self, values: list[_T] = ...) -> None: ...
    def attach(self, instance: Any, attribute: Attribute[Any]) -> None: ...
    def detach(self, instance: Any, attribute: Attribute[Any]) -> None: ...
    def replace(self, position: int | slice, raw_value: Any) -> None: ...
    def take_over(
        self,
        other: "Binding[Any]",
        instance: Any,
        attribute: Attribute[Any],
    ) -> None: ...
    def accept_takeover(
        self,
        instance: Any,
        attribute: Attribute[Any],
        current: Any,
    ) -> "Binding[Any]": ...
    def copy(self) -> list[_T]: ...

def binding_setattr(
    instance: Any, attribute: Attribute[Any], new_value: Any
) -> Any: ...
