"""Regression tests for reusing a shared TypeDescription template.

A single ``array<struct<value:int>>`` template can be attached to several
fields of one root and to several roots.  Every occurrence must get its own
ORC column ids and its own attribute mapping, so ids/attributes captured from
one root are not overwritten when another root is built or when one occurrence
is annotated.
"""

import io

import pytest

from pyorc import Reader, Writer
from pyorc.typedescription import Array, BigInt, Int, Struct, TypeDescription

UNIT_MAPPING = {"unit": "mm"}


def _unit_template() -> Array:
    template = Array(Struct(value=Int()))
    template.type["value"].set_attributes(dict(UNIT_MAPPING))
    return template


def test_shared_template_gets_occurrence_column_ids_and_attributes() -> None:
    template = _unit_template()

    schema_a = Struct(left=template, right=template)

    left = schema_a["left"]
    right = schema_a["right"]
    left_value = left.type["value"]
    right_value = right.type["value"]

    # The shared template is materialized as independent occurrences in A.
    assert left is not right
    assert left is not template
    assert right is not template
    assert left_value is not right_value

    # Root A: 0=root, 1=left array, 2=left struct, 3=left value,
    # 4=right array, 5=right struct, 6=right value.
    assert left_value.column_id == 3
    assert right_value.column_id == 6
    assert schema_a.find_column_id("left.value") == 3
    assert schema_a.find_column_id("right.value") == 6
    assert schema_a.find_column_id("left._elem.value") == 3
    assert schema_a.find_column_id("right._elem.value") == 6

    # Capture the ids held from A and initialize its Writer before B exists.
    held_left_id = left_value.column_id
    held_right_id = right_value.column_id
    buf_a = io.BytesIO()
    writer_a = Writer(buf_a, schema_a)

    # Root B prepends one long field: the template occurrences shift by one.
    schema_b = Struct(extra=BigInt(), left=template, right=template)
    assert schema_b["extra"].column_id == 1
    assert schema_b.find_column_id("left.value") == 4
    assert schema_b.find_column_id("right.value") == 7

    # Both sides of B inherit the template's unit mapping...
    b_left_value = schema_b["left"].type["value"]
    b_right_value = schema_b["right"].type["value"]
    assert b_left_value.attributes == UNIT_MAPPING
    assert b_right_value.attributes == UNIT_MAPPING

    # ...and only the right occurrence overrides its unit.
    right_attributes = dict(b_right_value.attributes)
    right_attributes["unit"] = "kPa"
    b_right_value.set_attributes(right_attributes)

    # The references and ids previously held from A are untouched, as are the
    # shared template and B's non-overridden side.
    assert held_left_id == 3
    assert held_right_id == 6
    assert left_value.column_id == 3
    assert right_value.column_id == 6
    assert left_value.attributes == UNIT_MAPPING
    assert right_value.attributes == UNIT_MAPPING
    assert template.type["value"].attributes == UNIT_MAPPING
    assert b_left_value.attributes == UNIT_MAPPING
    assert b_right_value.attributes == {"unit": "kPa"}

    # Re-querying both roots through their paths still reports the ids that
    # each occurrence has in its own tree.
    assert schema_a.find_column_id("left.value") == 3
    assert schema_a.find_column_id("right.value") == 6
    assert schema_b.find_column_id("left.value") == 4
    assert schema_b.find_column_id("right.value") == 7

    # Preserve the required ordering: root obtained, Writer initialized,
    # second structure created, and only now the rows are written.
    writer_a.writerows([([(2,)], [(9,)])])
    writer_a.close()
    buf_a.seek(0)

    buf_b = io.BytesIO()
    writer_b = Writer(buf_b, schema_b)
    writer_b.writerows([(7, [(4,)], [(12,)])])
    writer_b.close()
    buf_b.seek(0)

    # A: held ids, freshly queried ids and the ids read back from the ORC
    # file all agree; statistics follow the physical leaf columns 3 and 6.
    reader_a = Reader(buf_a)
    reopened_a = reader_a.schema
    assert reopened_a["left"].type["value"].column_id == 3
    assert reopened_a["right"].type["value"].column_id == 6
    assert reopened_a["left"].type["value"].attributes == UNIT_MAPPING
    assert reopened_a["right"].type["value"].attributes == UNIT_MAPPING
    assert reader_a[3].statistics["minimum"] == 2
    assert reader_a[3].statistics["maximum"] == 2
    assert reader_a[6].statistics["minimum"] == 9
    assert reader_a[6].statistics["maximum"] == 9
    assert list(reader_a) == [([(2,)], [(9,)])]

    # B without projection: physical leaf 4 is left.value (mm, value 4) and
    # physical leaf 7 is right.value (kPa, value 12).
    buf_b.seek(0)
    reader_b = Reader(buf_b)
    reopened_b = reader_b.schema
    assert reopened_b["left"].type["value"].column_id == 4
    assert reopened_b["left"].type["value"].attributes == UNIT_MAPPING
    assert reopened_b["right"].type["value"].column_id == 7
    assert reopened_b["right"].type["value"].attributes == {"unit": "kPa"}
    assert reader_b[4].statistics["maximum"] == 4
    assert reader_b[7].statistics["maximum"] == 12
    assert list(reader_b) == [(7, [(4,)], [(12,)])]

    # Project only B's top-level field "right".  The selected schema is
    # renumbered as a standalone tree (its value leaf is ordinal 3), but the
    # reopened statistics must still be addressed by B's physical ORC leaf
    # id 7 rather than by the projection ordinal.
    buf_b.seek(0)
    projected_b = Reader(buf_b, column_names=["right"])
    assert list(projected_b) == [([(12,)],)]
    selected_b = projected_b.selected_schema
    assert selected_b["right"].type["value"].column_id == 3
    assert projected_b[7].statistics["minimum"] == 12
    assert projected_b[7].statistics["maximum"] == 12
    assert selected_b["right"].type["value"].attributes == {"unit": "kPa"}

    # The inherited mapping is also usable for the sub-schema taken from A's
    # projection and for a third root built from the same template.
    buf_a.seek(0)
    projected_a = Reader(buf_a, column_names=["left"])
    selected_a = projected_a.selected_schema
    projected_a_leaf = selected_a["left"].type["value"]
    assert projected_a_leaf.attributes == UNIT_MAPPING
    assert projected_a[3].statistics["maximum"] == 2
    assert list(projected_a) == [([(2,)],)]

    schema_c = Struct(first=BigInt(), left=template, right=template)
    assert schema_c.find_column_id("left.value") == 4
    assert schema_c.find_column_id("right.value") == 7
    assert schema_c["left"].type["value"].attributes == UNIT_MAPPING
    assert schema_c["right"].type["value"].attributes == UNIT_MAPPING

    # Building the third root must not change the paths, held subtree
    # references or fresh queries of A and B.
    assert left_value.column_id == 3
    assert right_value.column_id == 6
    assert schema_a.find_column_id("left.value") == 3
    assert schema_a.find_column_id("right.value") == 6
    assert b_left_value.column_id == 4
    assert b_right_value.column_id == 7
    assert b_left_value.attributes == UNIT_MAPPING
    assert b_right_value.attributes == {"unit": "kPa"}
    assert schema_b.find_column_id("left.value") == 4
    assert schema_b.find_column_id("right.value") == 7
    assert template.type["value"].attributes == UNIT_MAPPING


def test_string_schema_and_single_construction_keep_working() -> None:
    schema = TypeDescription.from_string(
        "struct<left:array<struct<value:int>>,"
        "right:array<struct<value:int>>>"
    )
    assert schema.find_column_id("left.value") == 3
    assert schema.find_column_id("right.value") == 6

    single = Struct(value=Int())
    assert single["value"].column_id == 1
    assert single.find_column_id("value") == 1

    data = io.BytesIO()
    with Writer(data, "struct<value:int>") as writer:
        writer.writerows([(1,), (2,)])
    data.seek(0)
    reader = Reader(data)
    assert list(reader) == [(1,), (2,)]
    assert reader.schema["value"].column_id == 1
    assert reader[1].statistics["sum"] == 3


def test_shared_template_path_errors_are_key_errors() -> None:
    schema = Struct(left=Array(Struct(value=Int())))
    with pytest.raises(KeyError):
        schema.find_column_id("left.missing")
    with pytest.raises(KeyError):
        schema.find_column_id("missing.value")
    with pytest.raises(TypeError):
        schema.find_column_id(True)  # type: ignore[arg-type]
