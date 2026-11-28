from typing import ClassVar

import pytest
from pydantic_core import ValidationError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PydanticUserError,
    RootModel,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic._internal._model_patch import _PatchMarker


conversions: list = []
factory_runs: list = []


class Box(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    pieces: int = Field(alias='carton_qty')
    supplier: str
    note: str | None = None

    @field_validator('pieces', mode='before')
    @classmethod
    def cartons_to_pieces(cls, value):
        conversions.append(value)
        return int(value) * 10


class PackingList(BaseModel):
    boxes: list[Box]
    total_pieces: int
    remark: str | None = None
    label: str = Field(default_factory=lambda: factory_runs.append(None) or 'AUTO')

    @model_validator(mode='after')
    def totals_match(self):
        if self.total_pieces != sum(box.pieces for box in self.boxes):
            raise ValueError(
                f'total {self.total_pieces} != {sum(box.pieces for box in self.boxes)}'
            )
        return self


@pytest.fixture
def packing_list():
    conversions.clear()
    factory_runs.clear()
    order = PackingList(
        boxes=[
            Box(carton_qty='2', supplier='alpha'),
            Box(carton_qty='3', supplier='beta'),
        ],
        total_pieces=50,
    )
    conversions.clear()
    factory_runs.clear()
    return order


def test_model_patch_validates_only_supplied_fields(packing_list):
    shared_box = packing_list.boxes[1]
    patched = packing_list.model_patch(
        {
            'boxes': [{'carton_qty': '4', 'supplier': 'alpha'}, shared_box],
            'total_pieces': 70,
            'remark': None,
        }
    )

    assert patched.boxes[0].pieces == 40
    assert patched.total_pieces == 70
    assert patched.remark is None
    # Only the newly supplied first box went through the non-idempotent conversion.
    assert conversions == ['4']
    # No default factory was invoked for an untouched, defaulted field.
    assert factory_runs == []
    # The untouched second box keeps both its converted reading and its identity.
    assert patched.boxes[1] is shared_box
    assert patched.boxes[1].pieces == 30


def test_model_patch_preserves_explicit_field_state(packing_list):
    assert packing_list.model_fields_set == {'boxes', 'total_pieces'}

    patched = packing_list.model_patch(
        {
            'boxes': [{'carton_qty': '4', 'supplier': 'alpha'}, packing_list.boxes[1]],
            'total_pieces': 70,
            'remark': None,
        }
    )
    assert patched.model_fields_set == {'boxes', 'total_pieces', 'remark'}
    # `label` was only ever produced by its default factory: it stays unset.
    assert 'label' not in patched.model_fields_set
    assert patched.label == 'AUTO'

    omitted = packing_list.model_patch({'total_pieces': 50})
    assert 'remark' not in omitted.model_fields_set
    explicit_none = packing_list.model_patch({'total_pieces': 50, 'remark': None})
    assert 'remark' in explicit_none.model_fields_set

    assert set(omitted.model_dump(exclude_unset=True)) == {'boxes', 'total_pieces'}
    assert set(explicit_none.model_dump(exclude_unset=True)) == {
        'boxes',
        'total_pieces',
        'remark',
    }


def test_model_patch_accepts_validation_aliases(packing_list):
    patched = packing_list.model_patch({'total_pieces': 50, 'remark': 'note'})
    assert patched.remark == 'note'

    aliased = packing_list.model_patch(
        {
            'boxes': [{'carton_qty': '4', 'supplier': 'alpha'}, packing_list.boxes[1]],
            'total_pieces': 70,
        }
    )
    assert aliased.boxes[0].pieces == 40
    assert conversions == ['4']


def test_model_patch_does_not_mutate_source_or_payload(packing_list):
    raw_patch = {
        'boxes': [{'carton_qty': '4', 'supplier': 'alpha'}, packing_list.boxes[1]],
        'total_pieces': 70,
    }
    patched = packing_list.model_patch(raw_patch)

    assert len(raw_patch['boxes']) == 2
    assert raw_patch['boxes'][0] == {'carton_qty': '4', 'supplier': 'alpha'}
    assert packing_list.total_pieces == 50
    assert packing_list.boxes[0].pieces == 20
    assert patched is not packing_list


def test_model_patch_copies_payload_before_mutating_validator(packing_list):
    class MutatingList(PackingList):
        @field_validator('boxes', mode='before')
        @classmethod
        def append_box(cls, value):
            value.append({'carton_qty': '9', 'supplier': 'gamma'})
            return value

    values = {
        name: value
        for name, value in packing_list.__dict__.items()
        if name in MutatingList.__pydantic_fields__
    }
    base = MutatingList.model_construct(
        _fields_set=set(packing_list.model_fields_set), **values
    )
    raw_patch = {
        'boxes': [{'carton_qty': '4', 'supplier': 'alpha'}, packing_list.boxes[1]],
        # Kept consistent with the appended box (40 + 30 + 90 = 160) so validation succeeds.
        'total_pieces': 160,
    }

    patched = base.model_patch(raw_patch)

    # Validation succeeded, but the validator only mutated an internal copy.
    assert len(raw_patch['boxes']) == 2
    assert len(patched.boxes) == 3
    assert packing_list.boxes[0].pieces == 20


def test_model_patch_failure_leaves_everything_intact(packing_list):
    class MutatingList(PackingList):
        @field_validator('boxes', mode='before')
        @classmethod
        def append_box(cls, value):
            value.append({'carton_qty': '9', 'supplier': 'gamma'})
            return value

    values = {
        name: value
        for name, value in packing_list.__dict__.items()
        if name in MutatingList.__pydantic_fields__
    }
    base = MutatingList.model_construct(
        _fields_set=set(packing_list.model_fields_set), **values
    )
    shared_box = packing_list.boxes[1]
    raw_patch = {
        'boxes': [{'carton_qty': '4', 'supplier': 'alpha'}, shared_box],
        'total_pieces': 99,
    }

    with pytest.raises(ValidationError) as exc_info:
        base.model_patch(raw_patch)

    assert exc_info.value.error_count() == 1
    assert exc_info.value.errors()[0]['loc'] == ()
    # The mutating validator only ever saw a copy of the caller's list.
    assert len(raw_patch['boxes']) == 2
    assert packing_list.total_pieces == 50
    assert shared_box.pieces == 30
    assert '3' not in conversions

    # The same source model still supports a correct patch afterwards.
    retry = packing_list.model_patch(
        {
            'boxes': [{'carton_qty': '4', 'supplier': 'alpha'}, shared_box],
            'total_pieces': 70,
            'remark': None,
        }
    )
    assert retry.total_pieces == 70
    assert retry.boxes[0].pieces == 40
    assert retry.boxes[1] is shared_box


def test_model_patch_runs_cross_field_rules_on_merged_data(packing_list):
    class StrictList(PackingList):
        seen: ClassVar[dict | None] = None

        @model_validator(mode='before')
        @classmethod
        def record_input(cls, data):
            cls.seen = dict(data)
            return data

    values = {
        name: value
        for name, value in packing_list.__dict__.items()
        if name in StrictList.__pydantic_fields__
    }
    base = StrictList.model_construct(
        _fields_set=set(packing_list.model_fields_set), **values
    )
    base.model_patch({'total_pieces': 50, 'remark': None})

    # The model-level validator observed real values for every field, never markers.
    assert StrictList.seen['total_pieces'] == 50
    assert StrictList.seen['remark'] is None
    assert StrictList.seen['boxes'] == packing_list.boxes
    assert all(not isinstance(value, _PatchMarker) for value in StrictList.seen.values())


def test_model_patch_field_validation_error_locations(packing_list):
    with pytest.raises(ValidationError) as exc_info:
        packing_list.model_patch({'total_pieces': 'not-an-int'})
    assert exc_info.value.errors()[0]['loc'] == ('total_pieces',)

    with pytest.raises(ValidationError) as exc_info:
        packing_list.model_patch(
            {'boxes': [{'carton_qty': 'oops', 'supplier': 'alpha'}], 'total_pieces': 0}
        )
    # The error location follows the alias actually used in the input.
    assert exc_info.value.errors()[0]['loc'] == ('boxes', 0, 'carton_qty')


def test_model_patch_requires_a_known_field(packing_list):
    with pytest.raises(PydanticUserError) as exc_info:
        packing_list.model_patch({'unknown': 1})
    assert exc_info.value.code == 'model-patch-no-fields'


def test_model_patch_requires_mapping(packing_list):
    with pytest.raises(TypeError):
        packing_list.model_patch([('total_pieces', 50)])


def test_model_patch_alias_flags(packing_list):
    class Aliased(BaseModel):
        model_config = ConfigDict(populate_by_name=True)
        x: int = Field(alias='X')

    model = Aliased(X=1)
    assert model.model_patch({'X': 2}).x == 2
    assert model.model_patch({'X': 3}, by_name=False).x == 3
    assert model.model_patch({'x': 4}, by_alias=False, by_name=True).x == 4

    with pytest.raises(PydanticUserError) as exc_info:
        model.model_patch({'x': 5}, by_name=False)
    assert exc_info.value.code == 'model-patch-no-fields'

    with pytest.raises(PydanticUserError) as exc_info:
        model.model_patch({'X': 6}, by_alias=False, by_name=False)
    assert exc_info.value.code == 'validate-by-alias-and-name-false'


def test_model_patch_preserves_extras():
    class ExtraModel(BaseModel):
        model_config = ConfigDict(extra='allow')
        a: int

    model = ExtraModel(a=1, z=99)
    patched = model.model_patch({'a': 2})
    assert patched.a == 2
    assert patched.__pydantic_extra__ == {'z': 99}

    extended = model.model_patch({'a': 3, 'w': 7})
    assert extended.__pydantic_extra__ == {'z': 99, 'w': 7}


def test_model_patch_keeps_custom_serializers():
    class Serialized(BaseModel):
        a: int
        b: int

        @field_serializer('b')
        def serialize_b(self, value):
            return f'B{value}'

    model = Serialized(a=1, b=2)
    patched = model.model_patch({'a': 10})
    assert patched.model_dump() == {'a': 10, 'b': 'B2'}


def test_model_patch_forwards_context():
    class Contextual(BaseModel):
        value: int

        @field_validator('value')
        @classmethod
        def multiply(cls, value, info):
            if info.context:
                return value * info.context['factor']
            return value

    model = Contextual(value=2)
    assert model.model_patch({'value': 3}, context={'factor': 10}).value == 30


def test_model_patch_respects_revalidate_instances_never():
    class StrictBox(Box):
        model_config = ConfigDict(populate_by_name=True, revalidate_instances='always')

    class StrictOrder(BaseModel):
        model_config = ConfigDict(revalidate_instances='always')
        boxes: list[StrictBox]
        total_pieces: int

        @model_validator(mode='after')
        def check(self):
            if self.total_pieces != sum(box.pieces for box in self.boxes):
                raise ValueError('mismatch')
            return self

    box = StrictBox.model_construct(
        pieces=20, supplier='alpha', note=None, _fields_set={'pieces', 'supplier'}
    )
    order = StrictOrder.model_construct(
        boxes=[box], total_pieces=20, _fields_set={'boxes', 'total_pieces'}
    )

    patched = order.model_patch({'total_pieces': 20})
    assert patched.boxes[0] is box
    assert conversions == []


def test_model_patch_recursive_model():
    class Node(BaseModel):
        label: str
        children: list['Node'] = []

    Node.model_rebuild()
    root = Node(label='root', children=[Node(label='child')])

    patched = root.model_patch({'label': 'ROOT'})
    assert patched.label == 'ROOT'
    assert patched.children[0].label == 'child'
    assert patched.children[0] is root.children[0]


def test_model_patch_root_model():
    class IntRoot(RootModel[int]):
        pass

    model = IntRoot(5)
    patched = model.model_patch({'root': 8})
    assert patched.root == 8
    assert patched.model_fields_set == {'root'}

    with pytest.raises(PydanticUserError) as exc_info:
        model.model_patch({'other': 1})
    assert exc_info.value.code == 'model-patch-no-fields'


def test_model_patch_root_model_keeps_nested_instances(packing_list):
    class BoxRoot(RootModel[list[Box]]):
        pass

    model = BoxRoot([Box(carton_qty='2', supplier='alpha')])
    conversions.clear()

    patched = model.model_patch({'root': [model.root[0]]})
    assert patched.root[0] is model.root[0]
    assert conversions == []


def test_model_patch_frozen_model():
    class Frozen(BaseModel):
        model_config = ConfigDict(frozen=True)
        a: int

    model = Frozen(a=1)
    patched = model.model_patch({'a': 2})
    assert patched.a == 2
    with pytest.raises(ValidationError):
        patched.a = 3


def test_model_patch_does_not_run_validate_default():
    calls = []

    class Defaulted(BaseModel):
        a: int
        b: int = Field(default=5, validate_default=True)

        @field_validator('b')
        @classmethod
        def track(cls, value):
            calls.append(value)
            return value

    model = Defaulted(a=1)
    calls.clear()
    patched = model.model_patch({'a': 2})
    assert patched.a == 2
    assert patched.b == 5
    assert calls == []


def test_model_patch_construct_without_default_field():
    class Partial(BaseModel):
        a: int
        b: int = 5

    model = Partial.model_construct(a=1, _fields_set={'a'})
    # Simulate an instance that never received the defaulted field.
    del model.__dict__['b']

    patched = model.model_patch({'a': 2})
    assert 'b' not in patched.__dict__
    assert patched.model_fields_set == {'a'}
    assert patched.a == 2
