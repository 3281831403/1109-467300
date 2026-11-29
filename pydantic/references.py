"""Reference-export support for shared model instances."""

from __future__ import annotations

from typing import Annotated, Any, TypeVar

from pydantic_core import core_schema

from ._internal import _ref_export

__all__ = ('Reference',)

T = TypeVar('T')


class _ReferenceInfo:
    def __get_pydantic_core_schema__(self, source_type: Any, handler: Any) -> core_schema.CoreSchema:
        schema = handler(source_type)
        schema['serialization'] = core_schema.wrap_serializer_function_ser_schema(
            _ref_export.serialize_reference_field, info_arg=True
        )
        return schema


class Reference:
    """Annotate a field to export it as a reference to a shared model instance.

    ```python
    from pydantic import BaseModel, Reference


    class Pallet(BaseModel):
        number: str


    class Manifest(BaseModel):
        review: Reference[Pallet]
        rows: list[Pallet]


    pallet = Pallet(number='P-17')
    print(Manifest(review=pallet, rows=[pallet]).model_dump(serialize_references=True))
    #> {'review': {'$ref': 1}, 'rows': [{'number': 'P-17'}]}
    ```

    The referenced object's body must be delivered elsewhere in the same output.
    """

    def __class_getitem__(cls, item: Any) -> Any:
        return Annotated[item, _ReferenceInfo()]
