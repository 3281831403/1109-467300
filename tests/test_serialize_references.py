"""Tests for exporting shared model references."""

from __future__ import annotations

from typing import Any, Literal

import pytest

from pydantic import BaseModel, Field, Reference, field_serializer
from pydantic_core import PydanticSerializationError


class Pallet(BaseModel):
    warehouse: str = Field(alias='wh')
    number: str = Field(alias='no')
    pieces: int


class EastPallet(Pallet):
    seal: str

    @field_serializer('pieces')
    def format_pieces(self, v: int) -> str:
        return f'{v:03d}'


class Row(BaseModel):
    kind: Literal['void', 'active', 'reweigh', 'west']
    pallet: Pallet


class Manifest(BaseModel):
    review: Reference[Pallet]
    rows: list[Row]

    @field_serializer('rows', mode='wrap')
    def group_rows(self, rows: list[Row], handler: Any) -> Any:
        serialized = handler(rows)
        return {'shift': 'N1', 'rows': [row for row in serialized if row['kind'] != 'void']}


def build() -> Manifest:
    east = EastPallet(wh='EAST', no='P-17', pieces=7, seal='SEAL')
    west = Pallet(wh='WEST', no='P-17', pieces=2)
    return Manifest(
        review=east,
        rows=[
            Row(kind='void', pallet=east),
            Row(kind='active', pallet=east),
            Row(kind='reweigh', pallet=east),
            Row(kind='west', pallet=west),
        ],
    )


def test_graph_export_python() -> None:
    manifest = build()
    dump = manifest.model_dump(
        by_alias=True,
        polymorphic_serialization=True,
        serialize_references=True,
        exclude={'rows': {1: {'pallet': {'seal'}}}},
    )
    assert dump == {
        'review': {'$ref': 2},
        'rows': {
            'shift': 'N1',
            'rows': [
                {'kind': 'active', 'pallet': {'wh': 'EAST', 'no': 'P-17', 'pieces': '007'}},
                {'kind': 'reweigh', 'pallet': {'$ref': 2}},
                {'kind': 'west', 'pallet': {'wh': 'WEST', 'no': 'P-17', 'pieces': 2}},
            ],
        },
    }


def test_graph_export_json() -> None:
    manifest = build()
    dump = manifest.model_dump_json(
        by_alias=True,
        polymorphic_serialization=True,
        serialize_references=True,
        exclude={'rows': {1: {'pallet': {'seal'}}}},
    )
    assert dump == (
        '{"review":{"$ref":2},"rows":{"shift":"N1","rows":['
        '{"kind":"active","pallet":{"wh":"EAST","no":"P-17","pieces":"007"}},'
        '{"kind":"reweigh","pallet":{"$ref":2}},'
        '{"kind":"west","pallet":{"wh":"WEST","no":"P-17","pieces":2}}]}}'
    )


def test_default_tree_export_unchanged() -> None:
    manifest = build()
    dump = manifest.model_dump(by_alias=True, polymorphic_serialization=True)
    east = {'wh': 'EAST', 'no': 'P-17', 'pieces': '007', 'seal': 'SEAL'}
    assert dump['review'] == east
    assert dump['rows']['rows'][0]['pallet'] == east
    assert dump['rows']['rows'][1]['pallet'] == east
    assert dump['rows']['rows'][2]['pallet'] == {'wh': 'WEST', 'no': 'P-17', 'pieces': 2}


def test_missing_reference_body_fails() -> None:
    class ReferenceOnly(BaseModel):
        review: Reference[Pallet]
        rows: list[Row]

        @field_serializer('rows', mode='wrap')
        def group_rows(self, rows: list[Row], handler: Any) -> Any:
            return {'rows': [row for row in handler(rows) if row['kind'] != 'void']}

    east = EastPallet(wh='EAST', no='P-17', pieces=7, seal='SEAL')
    west = Pallet(wh='WEST', no='P-17', pieces=2)
    model = ReferenceOnly(review=east, rows=[Row(kind='west', pallet=west)])
    with pytest.raises(PydanticSerializationError, match='no serialized body'):
        model.model_dump(serialize_references=True)


def test_type_adapter_reference_export() -> None:
    from pydantic import TypeAdapter

    class Pallet(BaseModel):
        number: str

    class Item(BaseModel):
        pallet: Pallet

    class Model(BaseModel):
        items: list[Item]

    pallet = Pallet(number='P-17')
    model = Model(items=[Item(pallet=pallet), Item(pallet=pallet)])
    adapter = TypeAdapter(Model)
    assert adapter.dump_python(model, serialize_references=True) == {
        'items': [{'pallet': {'number': 'P-17'}}, {'pallet': {'$ref': 2}}]
    }
    assert adapter.dump_json(model, serialize_references=True) == (
        b'{"items":[{"pallet":{"number":"P-17"}},{"pallet":{"$ref":2}}]}'
    )


def test_reference_without_target_body() -> None:
    class Model(BaseModel):
        review: Reference[Pallet]

    east = EastPallet(wh='EAST', no='P-17', pieces=7, seal='SEAL')
    with pytest.raises(PydanticSerializationError, match='no serialized body'):
        Model(review=east).model_dump(serialize_references=True)
