from __future__ import annotations

import json
from pathlib import Path

import pytest

from v8serialize import dumps, loads
from v8serialize.constants import (
    JSErrorName,
    SerializationErrorTag,
    SerializationTag,
    kLatestVersion,
)
from v8serialize.convert import (
    NewReceiverV8SerializeError,
    convert_archive,
    convert_errors,
    read_error_field_orders,
    validate_new_error_order,
)
from v8serialize.jstypes import (
    JSArray,
    JSArrayBuffer,
    JSErrorData,
    JSPrimitiveObject,
    JSRegExp,
    JSUint8Array,
)

# --- helpers to build byte-level archives -----------------------------------


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        part = n & 0x7F
        n >>= 7
        if n:
            out.append(part | 0x80)
        else:
            out.append(part)
            return bytes(out)


def string(value: str) -> bytes:
    encoded = value.encode("utf-8")
    return bytes([SerializationTag.kUtf8String]) + varint(len(encoded)) + encoded


def ref(object_id: int) -> bytes:
    return bytes([SerializationTag.kObjectReference]) + varint(object_id)


def error_bytes(
    *,
    name: JSErrorName = JSErrorName.Error,
    message: str | None,
    stack: str | None,
    cause: bytes | None,
    legacy: bool,
) -> bytes:
    out = bytearray([SerializationTag.kError])
    tag = JSErrorName.for_error_name(name).error_tag
    if tag is not None:
        out += varint(tag)
    if message is not None:
        out += varint(SerializationErrorTag.Message) + string(message)
    if legacy:
        if cause is not None:
            out += varint(SerializationErrorTag.Cause) + cause
        if stack is not None:
            out += varint(SerializationErrorTag.Stack) + string(stack)
    else:
        if stack is not None:
            out += varint(SerializationErrorTag.Stack) + string(stack)
        if cause is not None:
            out += varint(SerializationErrorTag.Cause) + cause
    out += varint(SerializationErrorTag.End)
    return bytes(out)


def dense_array(parts: list[bytes], header: bytes) -> bytes:
    out = bytearray([SerializationTag.kBeginDenseJSArray])
    out += varint(len(parts))
    for part in parts:
        out += part
    out += bytes([SerializationTag.kEndDenseJSArray]) + varint(0) + varint(len(parts))
    return bytes(out)


def document(root: bytes) -> bytes:
    return bytes([SerializationTag.kVersion]) + varint(kLatestVersion) + root



# --- the acceptance sample ---------------------------------------------------


def make_sample() -> bytes:
    """Build the sample from the prompt with real V8 bytes.

    Root item layout::

        array[
          A,                  # compliant outer Error; cause is inline B
          [B],                # external reference to the same B
          [B],                # another external reference to B
          C,                  # independent Error with the same text as B
          D,                  # empty stack, no cause field
          E,                  # explicit cause=null, legacy stack position
        ]

    B is the legacy-order inner Error. Its cause refers back to A, making a
    cycle. A's own cause field is inline so B's object ID exists inside A.
    The two ``[B]`` items are separate roots that point at the already-defined
    B, so its serialization ID must not move or be duplicated.
    """
    b = error_bytes(
        name=JSErrorName.RangeError,
        message="B",
        stack="B-stack",
        cause=ref(1),
        legacy=True,
    )
    a = error_bytes(
        name=JSErrorName.Error,
        message="A",
        stack="A-stack",
        cause=b,
        legacy=False,
    )
    hold_b = dense_array([b""], b"")
    # Replace the empty leaf with a reference now that B's ID (2) is known.
    x = dense_array([ref(2)], b"")
    y = dense_array([ref(2)], b"")
    c = error_bytes(
        name=JSErrorName.TypeError,
        message="B",
        stack="B-stack",
        cause=None,
        legacy=False,
    )
    d = error_bytes(
        name=JSErrorName.Error, message="", stack="", cause=None, legacy=False
    )
    e = error_bytes(
        name=JSErrorName.Error,
        message="E",
        stack="E-stack",
        cause=bytes([SerializationTag.kNull]),
        legacy=True,
    )
    return document(dense_array([a, x, y, c, d, e], b""))


def test_sample_round_trips_with_lenient_reader() -> None:
    data = make_sample()
    result = loads(data)
    assert isinstance(result, JSArray)
    assert result[0].message == "A"
    assert result[0].cause.message == "B"
    assert result[0].cause.cause is result[0]
    assert result[1][0] is result[0].cause
    assert result[2][0] is result[0].cause
    assert result[3] is not result[0].cause
    assert result[4].stack == ""
    assert result[5].cause is None


def test_conversion_preserves_share_cycle_and_distinctions() -> None:
    data = make_sample()
    converted = convert_errors(data)
    assert converted.changed
    assert converted.data != data

    result = loads(converted.data)
    a, x, y, c, d, e = result[0], result[1][0], result[2][0], result[3], result[4], result[5]
    b = a.cause

    # Cycle and three entry points still point at one instance of B.
    assert b.cause is a
    assert x is b
    assert y is b
    # C has identical text but is a distinct Error object.
    assert c is not b
    assert c.message == b.message and c.stack == b.stack
    # Explicitly written empty stack and explicit cause=null remain distinct.
    assert d.stack == "" and d.cause is None
    assert e.cause is None and e.stack == "E-stack"


def test_conversion_report_uses_original_ids_and_positions() -> None:
    data = make_sample()
    converted = convert_errors(data)

    # Object IDs in the report are the original V8 object table IDs.
    assert [e.serialized_id for e in converted.errors] == [1, 2, 5, 6, 7]
    assert [e.status for e in converted.errors] == [
        "unchanged",
        "converted",
        "unchanged",
        "unchanged",
        "converted",
    ]

    orders = read_error_field_orders(data)
    assert orders == (
        (4, 1, ("message", "stack", "cause")),
        (20, 2, ("message", "cause", "stack")),
        (55, 5, ("message", "stack")),
        (72, 6, ("message", "stack")),
        (80, 7, ("message", "cause", "stack")),
    )

    # Every converted Error has a real changed byte range in the input.
    for edit in converted.edits:
        original = data[edit.original_position : edit.original_end]
        replacement = converted.data[edit.new_position : edit.new_end]
        assert original != replacement
        assert len(original) == len(replacement)
        assert edit.new_position == edit.original_position
        byte_diffs = [
            i for i, (before, after) in enumerate(zip(original, replacement))
            if before != after
        ]
        assert byte_diffs


def test_conversion_references_are_formal() -> None:
    converted = convert_errors(make_sample())
    refs = converted.references
    # B's cause -> A (cycle)
    assert any(
        r.source_id == 2 and r.relation == "error.cause" and r.target_id == 1
        for r in refs
    )
    # A's cause -> B (inline definition)
    assert any(
        r.source_id == 1 and r.relation == "error.cause" and r.target_id == 2
        for r in refs
    )
    # The two external entries -> B
    plain = [r for r in refs if r.relation == "reference"]
    assert len(plain) == 2
    assert {r.target_id for r in plain} == {2}
    assert {r.source_id for r in plain} == {3, 4}


def test_converted_errors_satisfy_new_receiver_order() -> None:
    data = make_sample()
    converted = convert_errors(data)
    validate_new_error_order(converted.data)
    with pytest.raises(NewReceiverV8SerializeError):
        validate_new_error_order(data)

    # The output's actual serialized field order is message, stack, cause.
    orders = read_error_field_orders(converted.data)
    for _position, _object_id, order in orders:
        if "stack" in order and "cause" in order:
            assert order.index("stack") < order.index("cause")


def test_reconversion_is_idempotent() -> None:
    data = make_sample()
    first = convert_errors(data)
    second = convert_errors(first.data)
    assert not second.changed
    assert second.data == first.data
    assert second.edits == ()


def test_lenient_reader_still_reads_original() -> None:
    # The original lenient fallback is untouched by conversion.
    data = make_sample()
    original = loads(data)
    assert original[0].cause.cause is original[0]


# --- repository legacy fixture ----------------------------------------------


def test_convert_repo_legacy_fixture() -> None:
    legacy = b'\xff\x0frEm"\x00cI\x00s"\x00.'
    converted = convert_archive(legacy)
    assert converted.changed
    assert loads(converted.data) == loads(legacy)
    edit = converted.edits[0]
    assert edit.original_error_id == 0
    assert edit.original_field_order == ("message", "cause", "stack")
    assert edit.new_field_order == ("message", "stack", "cause")


# --- pending / withholding --------------------------------------------------


def test_unresolvable_cause_withholds_only_dependent_root() -> None:
    # Root 0 is a broken Error whose cause points at an object that never
    # exists. Root 1 is an independent legacy Error with no such dependency.
    broken = error_bytes(
        name=JSErrorName.Error,
        message="broken",
        stack="broken-stack",
        cause=ref(999),
        legacy=True,
    )
    independent = error_bytes(
        name=JSErrorName.Error,
        message="fine",
        stack="fine-stack",
        cause=None,
        legacy=True,
    )
    data = document(broken + independent)
    converted = convert_archive(data)

    broken_record = converted.errors[0]
    assert broken_record.status == "pending"
    independent_record = converted.errors[1]
    assert independent_record.status == "unchanged"

    # The affected entry is left byte-for-byte unchanged.
    header_len = data.index(broken)
    assert converted.data[header_len : header_len + len(broken)] == broken
    # The independent root is also untouched; only the broken reply cannot be
    # decoded at all.
    header_len = data.index(broken)
    tail_in = data[header_len + len(broken) :]
    tail_out = converted.data[header_len + len(broken) :]
    assert tail_in == tail_out
    extracted = loads(document(tail_out))
    assert extracted.message == "fine"


def test_independent_entry_converts_while_sibling_is_withheld() -> None:
    broken = error_bytes(
        name=JSErrorName.Error,
        message="broken",
        stack="broken-stack",
        cause=ref(999),
        legacy=True,
    )
    good = error_bytes(
        name=JSErrorName.Error,
        message="good",
        stack="good-stack",
        cause=bytes([SerializationTag.kNull]),
        legacy=True,
    )
    data = document(dense_array([broken, good], b""))
    header_len = data.index(broken)
    converted = convert_archive(data)
    loaded_orders = read_error_field_orders(converted.data)
    assert converted.errors[0].status == "pending"
    assert converted.errors[1].status == "converted"
    # The sibling entry's bytes changed while the broken entry stayed verbatim.
    assert converted.data[header_len : header_len + len(broken)] == broken
    assert loaded_orders[1][2] == ("message", "stack", "cause")
    # The independent entry is still individually decodable when wrapped alone.
    converted_good = error_bytes(
        name=JSErrorName.Error,
        message="good",
        stack="good-stack",
        cause=bytes([SerializationTag.kNull]),
        legacy=False,
    )
    assert converted_good in converted.data
    assert loads(document(converted_good)).cause is None


def test_pending_propagates_through_cause_chain() -> None:
    # A -> B -> missing: all three origins of the dependency are withheld.
    missing = ref(999)
    b = error_bytes(
        name=JSErrorName.Error,
        message="B",
        stack="B-stack",
        cause=missing,
        legacy=True,
    )
    a = error_bytes(
        name=JSErrorName.Error,
        message="A",
        stack="A-stack",
        cause=b,
        legacy=True,
    )
    data = document(a)
    converted = convert_archive(data)
    assert all(e.status == "pending" for e in converted.errors)
    assert converted.data == data
    assert converted.changed_error_ids == ()


# --- null vs omitted ---------------------------------------------------------


def test_cause_null_is_kept_verbatim() -> None:
    data = document(
        error_bytes(
            name=JSErrorName.Error,
            message="E",
            stack="S",
            cause=bytes([SerializationTag.kNull]),
            legacy=True,
        )
    )
    converted = convert_archive(data)
    assert converted.errors[0].cause_is_null is True
    assert converted.errors[0].has_cause is True
    # The cause=null field is moved but not dropped or replaced.
    result = loads(converted.data)
    assert result.cause is None
    assert int(SerializationTag.kNull) in converted.data  # null tag still present


def test_empty_stack_is_kept_distinct_from_missing_stack() -> None:
    empty = error_bytes(
        name=JSErrorName.Error, message="", stack="", cause=None, legacy=False
    )
    missing = error_bytes(
        name=JSErrorName.Error, message="", stack=None, cause=None, legacy=False
    )
    data = document(empty + missing)
    converted = convert_archive(data)
    records = converted.errors
    assert records[0].has_stack and records[0].stack_is_empty
    assert not records[1].has_stack
    assert not converted.changed
    assert converted.data == data


# --- JSON report / CLI -------------------------------------------------------


def test_result_dict_contains_evidence() -> None:
    converted = convert_errors(make_sample())
    report = converted.to_dict()
    json.dumps(report)  # must be serializable
    assert report["changed"] is True
    assert "input_sha256" in report and "output_sha256" in report
    assert len(report["errors"]) == 5
    assert len(report["edits"]) == 2
    for edit in report["edits"]:
        assert edit["changed_original_ranges"]
        assert edit["changed_output_ranges"]


def test_cli_writes_output_and_report(tmp_path: Path) -> None:
    from v8serialize.convert import main

    inp = tmp_path / "in.v8"
    out = tmp_path / "out.v8"
    report = tmp_path / "report.json"
    inp.write_bytes(make_sample())
    assert main([str(inp), "-o", str(out), "--report", str(report)]) == 0
    assert loads(out.read_bytes()) is not None
    payload = json.loads(report.read_text())
    assert payload["changed"] is True
    assert payload["edits"][0]["original_position"] >= 2


def test_errors_inside_object_and_map_convert() -> None:
    legacy_a = error_bytes(
        name=JSErrorName.Error,
        message="A",
        stack="A-stack",
        cause=bytes([SerializationTag.kNull]),
        legacy=True,
    )
    legacy_b = error_bytes(
        name=JSErrorName.Error,
        message="B",
        stack="B-stack",
        cause=bytes([SerializationTag.kNull]),
        legacy=True,
    )
    # An Object with two Errors and a Map with one. IDs: object 0, A 1, B 2,
    # map 3, C 4.
    obj = (
        bytes([SerializationTag.kBeginJSObject])
        + string("a")
        + legacy_a
        + string("b")
        + legacy_b
        + bytes([SerializationTag.kEndJSObject])
        + varint(2)
    )
    jsmap = (
        bytes([SerializationTag.kBeginJSMap])
        + string("k")
        + convert_archive(document(legacy_b)).data[2:]
        + bytes([SerializationTag.kEndJSMap])
        + varint(1)
    )
    data = document(obj + jsmap)
    converted = convert_archive(data)
    errors = converted.errors
    assert [e.serialized_id for e in errors] == [1, 2, 4]
    assert [e.status for e in errors] == ["converted", "converted", "unchanged"]


def test_error_names_and_headers_are_preserved() -> None:
    data = document(
        error_bytes(
            name=JSErrorName.UriError,
            message="u",
            stack="u-stack",
            cause=bytes([SerializationTag.kNull]),
            legacy=True,
        )
    )
    converted = convert_archive(data)
    assert converted.errors[0].name == "UriError"
    result = loads(converted.data)
    assert result.name == JSErrorName.UriError


@pytest.mark.parametrize(
    "value",
    [
        JSErrorData(message="m", stack="s", cause=JSPrimitiveObject("x")),
        b"abc",
        JSArray([b"abc"]),
        JSErrorData(message="q", stack="s", cause=JSUint8Array(JSArrayBuffer(b"z"))),
        JSErrorData(message="r", stack="s", cause=JSRegExp("a")),
    ],
)
def test_object_ids_match_decoder(value: object) -> None:
    from v8serialize.convert import _parse
    from v8serialize.decode import DefaultDecodeContext

    data = dumps(value)
    parser = _parse(data)
    ctx = DefaultDecodeContext(data=data)
    ctx.stream.read_header()
    ctx.decode_object()
    assert parser.next_object_id == len(ctx.stream.objects._object_by_serialized_id)
