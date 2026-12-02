# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License").
# You may not use this file except in compliance with the License.
# A copy of the License is located at:
#
#    http://aws.amazon.com/apache2.0/
#
# or in the "license" file accompanying this file. This file is
# distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF
# ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the
# License.

from io import BytesIO, StringIO

import pytest

from amazon.ion import simpleion
from amazon.ion.audit_matrix import (
    AuditMatrix,
    Presence,
    audit_matrix,
    audit_matrix_file,
    audit_matrices,
)
from amazon.ion.core import IonType
from amazon.ion.exceptions import IonException


_DEFAULT_ANNOTATIONS = ("audit", "v2")


def _presence_names(entries):
    return [entry.presence for entry in entries]


def test_three_measures_occurrences_are_not_overwritten():
    source = """
    {
      measures: audit::v2::null.list,
      measures: v2::audit::[],
      measures: audit::v2::[]
    }
    """
    matrix = audit_matrix(source, ["measures"])
    row = matrix.row("measures")

    assert row.presence is Presence.NULL
    assert row.selected is row.entries[0]
    assert row.ion_types == (IonType.LIST, IonType.LIST, IonType.LIST)
    assert [entry.annotations for entry in row.entries] == [
        _DEFAULT_ANNOTATIONS,
        ("v2", "audit"),
        _DEFAULT_ANNOTATIONS,
    ]
    assert [entry.is_audit_v2 for entry in row.entries] == [True, False, True]
    assert _presence_names(row.entries) == [Presence.NULL, Presence.EMPTY, Presence.EMPTY]
    assert row.entries[0].ion_type is IonType.LIST
    assert row.entries[0].value is None
    assert row.entries[1].child_count == 0
    assert row.entries[2].child_count == 0
    # The selected value is the first qualifying occurrence, not the final empty list.
    assert row.selected.presence is Presence.NULL
    assert row.others == row.entries[1:]


def test_annotation_prefix_is_order_sensitive():
    source = """
    {
      a: audit::v2::1,
      b: v2::audit::1,
      c: audit::1,
      d: other::audit::v2::1,
      e: audit::v2::extra::1
    }
    """
    matrix = audit_matrix(source, ["a", "b", "c", "d", "e"])
    assert [matrix.row(name).selected is not None for name in "abcde"] == [
        True,
        False,
        False,
        False,
        True,
    ]
    assert matrix.row("a").entries[0].annotations == ("audit", "v2")
    assert matrix.row("b").entries[0].annotations == ("v2", "audit")
    assert matrix.row("d").entries[0].annotations == ("other", "audit", "v2")
    assert matrix.row("e").entries[0].annotations == ("audit", "v2", "extra")


def test_empty_struct_child_is_absent_and_null_struct_parent_is_recorded():
    source = """
    {
      blank: audit::v2::{},
      missing: audit::v2::null.struct,
      present: {name: "kept"}
    }
    """
    matrix = audit_matrix(
        source,
        ["blank.child", "missing.child", "present.name", "present.other"],
    )

    blank = matrix.row("blank.child")
    assert blank.is_absent
    assert blank.entries == ()

    missing = matrix.row("missing")
    assert missing.presence is Presence.NULL
    assert missing.selected.ion_type is IonType.STRUCT
    assert missing.selected.annotations == _DEFAULT_ANNOTATIONS
    assert missing.selected.is_audit_v2

    missing_child = matrix.row("missing.child")
    assert missing_child.is_absent

    assert matrix.row("present.name").presence is Presence.VALUE
    assert matrix.row("present.other").is_absent
    # The null-struct parent is context for the missing child, not a named field.
    assert "missing" not in matrix.fields
    assert matrix.row("missing").implicit


def test_empty_list_and_empty_struct_are_distinct_from_typed_nulls():
    source = """
    {
      empty_list: [],
      empty_struct: {},
      null_list: null.list,
      null_struct: null.struct,
      null_value: null
    }
    """
    matrix = audit_matrix(
        source,
        ["empty_list", "empty_struct", "null_list", "null_struct", "null_value"],
    )
    assert matrix.row("empty_list").presence is Presence.EMPTY
    assert matrix.row("empty_struct").presence is Presence.EMPTY
    assert matrix.row("null_list").presence is Presence.NULL
    assert matrix.row("null_list").entries[0].ion_type is IonType.LIST
    assert matrix.row("null_struct").presence is Presence.NULL
    assert matrix.row("null_struct").entries[0].ion_type is IonType.STRUCT
    assert matrix.row("null_value").presence is Presence.NULL
    assert matrix.row("null_value").entries[0].ion_type is IonType.NULL


def test_rows_follow_original_struct_order_and_unmentioned_values_are_untouched():
    source = """
    {
      zed: 1,
      huge: [ {inner: 1}, {inner: 2}, {inner: 3} ],
      alpha: {beta: 2},
      trailing: "x"
    }
    """
    matrix = audit_matrix(source, ["trailing", "alpha.beta", "zed", "never"])
    assert [row.path_text for row in matrix if not row.is_absent] == [
        "zed",
        "alpha.beta",
        "trailing",
    ]
    assert matrix.row("never").is_absent
    assert matrix.fields == ("trailing", "alpha.beta", "zed", "never")
    # An unmentioned array is skipped, so its inner fields never enter the matrix.
    assert matrix.get("huge.inner") is None


def test_text_and_binary_receipts_have_the_same_decision():
    source = """
    {
      id: "R-1",
      measures: audit::v2::null.list,
      measures: v2::audit::[],
      measures: audit::v2::[],
      extra: audit::v2::7,
      big: [1, 2, 3, 4, 5]
    }
    """
    fields = ["id", "measures", "extra", "big", "absent"]
    text_matrix = audit_matrix(source, fields)
    binary_data = simpleion.dumps(simpleion.loads(source), binary=True)
    binary_matrix = audit_matrix(binary_data, fields)

    assert text_matrix.comparison_key() == binary_matrix.comparison_key()
    for text_row, binary_row in zip(text_matrix, binary_matrix):
        assert text_row.path == binary_row.path
        assert text_row.presence is binary_row.presence
        assert [entry.ion_type for entry in text_row.entries] == [
            entry.ion_type for entry in binary_row.entries
        ]
        assert [entry.annotations for entry in text_row.entries] == [
            entry.annotations for entry in binary_row.entries
        ]


def test_original_value_types_and_annotation_order_are_inspectable():
    source = """
    {
      string_value: audit::v2::"text",
      symbol_value: audit::v2::symbol,
      annotated_symbol: audit::v2::second::symbol,
      decimal_value: audit::v2::1.25,
      bool_value: audit::v2::true
    }
    """
    matrix = audit_matrix(
        source,
        ["string_value", "symbol_value", "annotated_symbol", "decimal_value", "bool_value"],
    )
    assert matrix.row("string_value").selected.ion_type is IonType.STRING
    assert matrix.row("symbol_value").selected.ion_type is IonType.SYMBOL
    assert matrix.row("annotated_symbol").selected.annotations == (
        "audit",
        "v2",
        "second",
    )
    assert matrix.row("decimal_value").selected.ion_type is IonType.DECIMAL
    assert matrix.row("bool_value").selected.ion_type is IonType.BOOL


def test_duplicate_scalars_keep_each_original_value():
    matrix = audit_matrix("{dup: 1, dup: 2, dup: 3}", ["dup"])
    row = matrix.row("dup")
    assert len(row.entries) == 3
    assert [entry.value for entry in row.entries] == [1, 2, 3]
    assert [entry.position for entry in row.entries] == [(0,), (1,), (2,)]


def test_multiple_top_level_receipts_are_separate_matrices():
    source = '{a: 1} {a: audit::v2::2} {b: 3}'
    matrices = audit_matrices(source, ["a", "b"])
    assert len(matrices) == 3
    assert [matrix.document_index for matrix in matrices] == [0, 1, 2]
    assert matrices[0].row("a").presence is Presence.VALUE
    assert matrices[0].row("b").is_absent
    assert matrices[1].row("a").selected.annotations == _DEFAULT_ANNOTATIONS
    assert matrices[2].row("a").is_absent
    assert matrices[2].row("b").presence is Presence.VALUE


def test_invalid_top_level_values_are_rejected():
    with pytest.raises(IonException):
        audit_matrix("[]", ["a"])
    with pytest.raises(IonException):
        audit_matrix("{a: 1} {a: 2}", ["a"])
    with pytest.raises(IonException):
        audit_matrix("", ["a"])


def test_reads_from_streams_and_files(tmp_path):
    source = '{a: 1, b: audit::v2::[]}'
    fields = ["a", "b"]
    from_text_stream = audit_matrix(StringIO(source), fields)
    from_bytes_stream = audit_matrix(
        BytesIO(source.encode("utf-8")), fields, binary=False
    )
    from_path = tmp_path / "receipt.ion"
    from_path.write_text(source, encoding="utf-8")
    from_file = audit_matrix_file(from_path, fields)
    assert (
        from_text_stream.comparison_key()
        == from_bytes_stream.comparison_key()
        == from_file.comparison_key()
    )


def test_matrix_to_dict_exposes_presence_and_entries():
    matrix = audit_matrix("{a: 1, b: audit::v2::null.list}", ["a", "b", "c"])
    as_dict = matrix.to_dict()
    assert as_dict["fields"] == ["a", "b", "c"]
    assert [row["path_text"] for row in as_dict["rows"]] == ["a", "b", "c"]
    present = [row for row in as_dict["rows"] if row["presence"] != "absent"]
    assert [row["path_text"] for row in present] == ["a", "b"]
    assert matrix.row("c").is_absent
    assert isinstance(matrix, AuditMatrix)


def test_absent_children_are_placed_next_to_their_parent():
    source = "{x: {a: 1}, y: 2}"
    matrix = audit_matrix(source, ["x.a", "x.missing", "y", "gone"])
    assert [row.path_text for row in matrix] == ["x.a", "x.missing", "y", "gone"]
    assert matrix.row("x.missing").is_absent
    assert matrix.row("gone").is_absent


def test_render_and_aliases():
    from amazon.ion.audit_matrix import (
        build_audit_matrix,
        load_audit_matrix,
        type_presence_matrix,
    )

    matrix = build_audit_matrix("{a: 1, b: audit::v2::[]}", ["a", "b"])
    assert load_audit_matrix("{a: 1}", ["a"]).row("a").presence is Presence.VALUE
    assert type_presence_matrix("{a: 1}", ["a"]).row("a").presence is Presence.VALUE
    text = matrix.render()
    assert "field" in text and "presence" in text
    assert "a" in text and "b" in text


def test_value_backed_matrix_preserves_multimap_duplicates():
    from amazon.ion.audit_matrix import matrix_for_value

    value = simpleion.loads(
        "{measures: audit::v2::null.list, measures: v2::audit::[], measures: audit::v2::[]}"
    )
    matrix = matrix_for_value(value, ["measures"])
    row = matrix.row("measures")
    assert len(row.entries) == 3
    assert row.presence is Presence.NULL
    assert [entry.annotations for entry in row.entries] == [
        ("audit", "v2"),
        ("v2", "audit"),
        ("audit", "v2"),
    ]

