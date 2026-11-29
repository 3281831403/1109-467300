# -*- coding: utf-8 -*-
"""Tests for fidelity-preserving flow-sequence edits (yaml.fidelity).

The fixture is a UTF-16LE, BOM-prefixed, multi-document volume whose first
document contains a flow sequence spanning several lines: quoted scalars that
themselves contain commas and '#', a nested flow mapping, same-line trailing
comments and standalone hand-written note lines.
"""

import pytest
import yaml

from yaml.fidelity import (
    Edit,
    EditResult,
    FidelityEditConflict,
    FidelityEditError,
    FlowSequenceView,
    edit_flow_sequences,
    locate_flow_sequence,
)


DOCUMENT = (
    "archive:\n"
    "  source: [\"甲, #1\",\n"
    "    # B 的手写说明\n"
    "    \"B-item\",\n"
    "    {n: 2}, # 尾注 C\n"
    "    \"D项\"]   \x20\x20\n"
    "  target: [\"P\", \"Q\", \"R\"]\n"
    "---\n"
    "next: [9, 10] # 第二份文档\n"
)


def make_volume():
    return ("﻿" + DOCUMENT).encode("utf-16-le")


def decode(raw):
    return raw.decode("utf-16-le")


def assert_unauthorized_identical(original, result):
    """Every character outside the reported spans is byte-for-byte equal."""
    new = result.text
    original_cursor = new_cursor = 0
    for start, end, info in sorted(result.changes):
        out_start, out_end = info["output_span"]
        assert original[original_cursor:start] == new[new_cursor:out_start]
        original_cursor, new_cursor = end, out_end
    assert original[original_cursor:] == new[new_cursor:]


def apply_standard_batch(raw):
    edits = [
        Edit("move", (0, "archive", "source"), 1,
             target=(0, "archive", "target"), target_index=1,
             note_lines=[3], op_id="move-b"),
        Edit("remove", (0, "archive", "target"), 2, op_id="remove-r"),
        Edit("insert", (0, "archive", "target"),
             target_index=3, value='"Z-末"', op_id="insert-z"),
    ]
    return edit_flow_sequences(raw, edits)


def test_preserves_encoding_and_bom():
    raw = make_volume()
    result = apply_standard_batch(raw)
    assert isinstance(result, EditResult)
    assert result.encoding == "utf-16-le"
    assert result.has_bom is True
    encoded = result.encode()
    assert encoded[:2] == b"\xff\xfe"
    # The untouched second document is byte identical, BOM and all.
    separator = "---".encode("utf-16-le")
    assert encoded.split(separator, 1)[1] == \
        raw.split(separator, 1)[1]


def test_safeloader_roundtrip_has_expected_sequences():
    result = apply_standard_batch(make_volume())
    documents = list(yaml.safe_load_all(result.text))
    assert len(documents) == 2

    archive = documents[0]["archive"]
    # The moved member left the source list; its neighbours and the nested
    # flow mapping survived intact.
    assert archive["source"] == ["甲, #1", {"n": 2}, "D项"]
    # B-item moved in, R removed, Z appended.
    assert archive["target"] == ["P", "B-item", "Q", "Z-末"]

    # The second document is untouched.
    assert documents[1] == {"next": [9, 10]}


def test_unauthorized_regions_are_byte_identical():
    raw = make_volume()
    result = apply_standard_batch(raw)
    assert_unauthorized_identical(decode(raw), result)
    # Trailing whitespace on an untouched line is preserved verbatim.
    assert '"D项"]     \n' in result.text


def test_carried_note_still_belongs_to_moved_member():
    result = apply_standard_batch(make_volume())
    target_block = result.text.split("target:")[1]
    note_pos = target_block.index("# B 的手写说明")
    member_pos = target_block.index('"B-item"')
    # The standalone note is directly attached above its member.
    assert note_pos < member_pos
    assert target_block[note_pos:member_pos].count("\n") == 1
    # It is no longer present in the source list region.
    source_block = result.text.split("source:")[1].split("target:")[0]
    assert "# B 的手写说明" not in source_block


def test_same_line_comment_after_comma_belongs_to_predecessor():
    # A comment following a member's comma travels with that member.
    result = edit_flow_sequences(
        "a: [one, two, # hand-note for two\n three]\nb: [x, y]\n",
        [Edit("move", (0, "a"), 1,
              target=(0, "b"), target_index=1, op_id="m")])
    assert "# hand-note for two" not in result.text.split("b:")[0]
    assert "# hand-note for two" in result.text
    assert yaml.safe_load(result.text) == {
        "a": ["one", "three"],
        "b": ["x", "two", "y"],
    }

    # Removing the member removes its own trailing comment as well, while a
    # comment belonging to the surviving predecessor is kept.
    removed = edit_flow_sequences(
        "a: [one, # note-for-one\n two, three]\n",
        [Edit("remove", (0, "a"), 1, op_id="r")])
    assert "# note-for-one" in removed.text
    assert yaml.safe_load(removed.text) == {"a": ["one", "three"]}


def test_locations_point_at_original_and_new_member():
    result = apply_standard_batch(make_volume())
    move = result.locations["move-b"]
    assert move["op"] == "move"
    # Original position in the source list.
    assert move["source"].path == (0, "archive", "source")
    assert move["source"].index == 1
    # New position in the target list.
    assert move["destination"].path == (0, "archive", "target")
    assert move["destination"].index == 1
    # The destination mark lands on the member itself, not a note line.
    line = result.text.splitlines()[move["destination"].line - 1]
    assert '"B-item"' in line

    insert = result.locations["insert-z"]
    assert insert["destination"].index == 3
    assert '"Z-末"' in result.text.splitlines()[
        insert["destination"].line - 1]

    removed = result.locations["remove-r"]
    assert removed["source"].path == (0, "archive", "target")
    assert removed["source"].index == 2


def test_conflicting_operations_are_named_and_produce_no_result():
    raw = make_volume()
    with pytest.raises(FidelityEditConflict) as exc:
        edit_flow_sequences(raw, [
            Edit("move", (0, "archive", "source"), 1,
                 target=(0, "archive", "target"), target_index=0,
                 op_id="op-alpha"),
            Edit("remove", (0, "archive", "source"), 1, op_id="op-beta"),
        ])
    conflict = exc.value.conflicts[0]
    assert conflict["edit_ids"] == ["op-alpha", "op-beta"]
    assert conflict["location"].path == (0, "archive", "source")
    assert conflict["location"].index == 1
    assert conflict["location"].line is not None

    # A second, separate batch targeting the same physical member likewise
    # cannot silently overwrite it.
    with pytest.raises(FidelityEditConflict):
        edit_flow_sequences(raw, [
            Edit("remove", (0, "archive", "source"), 1, op_id="r1"),
            Edit("remove", (0, "archive", "source"), 1, op_id="r2"),
        ])


def test_locate_flow_sequence_readonly_view():
    view = locate_flow_sequence(decode(make_volume()),
                                (0, "archive", "source"))
    assert isinstance(view, FlowSequenceView)
    assert len(view) == 4
    assert view[0].value() == "甲, #1"
    assert view[2].value() == {"n": 2}
    assert view[1].text == '"B-item"'
    # Marks are 1-based human coordinates into the original text.
    assert view[1].line == 4


def test_move_into_empty_and_append_keep_valid_yaml():
    into_empty = edit_flow_sequences(
        "a: [one, two]\nb: []\n",
        [Edit("move", (0, "a"), 1,
              target=(0, "b"), target_index=0, op_id="m")])
    assert yaml.safe_load(into_empty.text) == {
        "a": ["one"], "b": ["two"]}

    appended = edit_flow_sequences(
        "a: [one]\n",
        [Edit("insert", (0, "a"), target_index=1,
              value='"z"', op_id="i")])
    assert yaml.safe_load(appended.text) == {"a": ["one", "z"]}


def test_rejects_non_standalone_note_line():
    with pytest.raises(FidelityEditError):
        edit_flow_sequences(
            "a: [one,\n two]\nb: [x]\n",
            [Edit("move", (0, "a"), 1, target=(0, "b"),
                  target_index=0, note_lines=[1], op_id="m")])


def test_rejects_index_out_of_range():
    with pytest.raises(FidelityEditError):
        edit_flow_sequences(
            "a: [one]\nb: [x]\n",
            [Edit("move", (0, "a"), 0, target=(0, "b"),
                  target_index=9, op_id="m")])


def test_block_sequence_path_is_rejected():
    with pytest.raises(FidelityEditError):
        edit_flow_sequences(
            "a:\n- one\n- two\n",
            [Edit("remove", (0, "a"), 0, op_id="r")])


def test_empty_batch_is_rejected():
    with pytest.raises(FidelityEditError):
        edit_flow_sequences("a: [one]\n", [])


def test_anchor_and_nested_flow_members_keep_their_marks():
    source = "a: [&anchor [10, 20, 30], &scalar \"v\"]\nb: []\n"
    outer = locate_flow_sequence(source, (0, "a"))
    # The outer member text includes the anchor and nested brackets.
    assert outer[0].text == "&anchor [10, 20, 30]"
    assert outer[1].text == '&scalar "v"'
    # The nested sequence's own members start at their scalars, without the
    # outer anchor leaking into the first member.
    inner = locate_flow_sequence(source, (0, "a", 0))
    assert [member.text for member in inner] == ["10", "20", "30"]

    result = edit_flow_sequences(
        source,
        [Edit("move", (0, "a", 0), 1,
              target=(0, "b"), target_index=0, op_id="m")])
    # Only the nested member '20' moves; both outer members remain.
    assert yaml.safe_load(result.text) == {
        "a": [[10, 30], "v"], "b": [20]}
    # The untouched anchor line retains its text byte for byte.
    assert "&anchor" in result.text


def test_second_document_is_independently_addressable():
    source = "x: [1, 2]\n---\ny: [3, 4]\nz: []\n"
    result = edit_flow_sequences(
        source,
        [Edit("move", (1, "y"), 0,
              target=(1, "z"), target_index=0, op_id="m")])
    documents = list(yaml.safe_load_all(result.text))
    assert documents == [{"x": [1, 2]}, {"y": [4], "z": [3]}]
    assert result.text.split("---", 1)[0] == source.split("---", 1)[0]


def test_utf8_bom_and_plain_unicode_round_trip():
    raw = ("﻿a: [\"café\", \"naïve\"]\nb: []\n").encode("utf-8")
    result = edit_flow_sequences(
        raw,
        [Edit("move", (0, "a"), 0,
              target=(0, "b"), target_index=0, op_id="m")])
    assert result.encoding == "utf-8"
    assert result.has_bom is True
    assert result.encode()[:3] == b"\xef\xbb\xbf"
    assert yaml.safe_load(result.text) == {
        "a": ["naïve"], "b": ["café"]}
