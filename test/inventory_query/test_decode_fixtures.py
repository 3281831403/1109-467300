"""The committed Node V8 fixtures must decode to the exact scenario facts."""

from __future__ import annotations

from inventory_query.core import CellStatus, decode_v8_array
from v8serialize.jstypes import JSHole, JSUndefined
from v8serialize.jstypes._normalise_property_key import normalise_property_key

from .conftest import FIXTURES_DIR


def test_node_original_snapshot_has_real_holes_and_values() -> None:
    decoded = decode_v8_array(FIXTURES_DIR / "original.node.v8.bin")

    assert decoded.length == 6
    assert sorted(decoded.entries) == [1, 4, 5]
    assert decoded.entries[1].status is CellStatus.STOCK
    assert decoded.entries[1].value == "item-A1"
    assert decoded.entries[4].value == "item-B4"
    assert decoded.entries[5].value == "item-C5"

    raw = decoded.raw_values
    assert raw[1] == "item-A1"
    assert not any(index in decoded.entries for index in (0, 2, 3))


def test_node_increment_distinguishes_hole_null_undefined_and_01() -> None:
    decoded = decode_v8_array(FIXTURES_DIR / "increment-store-01.node.v8.bin")

    assert decoded.length == 6
    assert sorted(decoded.entries) == [4, 5]

    # Shelf 1 is a genuine hole: absent from element indexes and readable as
    # the library JSHole marker via the raw sparse sequence.
    assert 1 not in decoded.entries
    from v8serialize import loads
    from v8serialize.jstypes import JSArray

    raw_array = loads((FIXTURES_DIR / "increment-store-01.node.v8.bin").read_bytes())
    assert isinstance(raw_array, JSArray)
    assert raw_array.array[1] is JSHole

    # Explicit null -> checked empty; explicit undefined -> revoked.
    assert decoded.entries[4].status is CellStatus.CHECKED_EMPTY
    assert decoded.raw_values[4] is None
    assert decoded.entries[5].status is CellStatus.REVOKED
    assert decoded.raw_values[5] is JSUndefined

    # "01" is a normal string property, not canonical array index 1.
    assert normalise_property_key("01") == "01"
    assert decoded.named_properties == {"01": "named-property-01"}
    assert 1 not in decoded.named_properties


def test_python_encoder_fixtures_match_node_semantics() -> None:
    node_original = decode_v8_array(FIXTURES_DIR / "original.node.v8.bin")
    py_original = decode_v8_array(FIXTURES_DIR / "original.py.v8.bin")
    node_increment = decode_v8_array(FIXTURES_DIR / "increment-store-01.node.v8.bin")
    py_increment = decode_v8_array(FIXTURES_DIR / "increment-store-01.py.v8.bin")

    assert py_original.length == node_original.length == 6
    assert {i: state.outcome_key() for i, state in py_original.entries.items()} == {
        i: state.outcome_key() for i, state in node_original.entries.items()
    }

    assert py_increment.length == node_increment.length == 6
    assert sorted(py_increment.entries) == [4, 5]
    assert py_increment.entries[4].status is CellStatus.CHECKED_EMPTY
    assert py_increment.entries[5].status is CellStatus.REVOKED
    assert (
        py_increment.named_properties
        == node_increment.named_properties
        == {"01": "named-property-01"}
    )


def test_decode_rejects_non_array_payload(tmp_path) -> None:
    from v8serialize import dumps
    from v8serialize.jstypes import JSObject

    payload = tmp_path / "object.v8.bin"
    payload.write_bytes(dumps(JSObject({"a": 1})))
    try:
        decode_v8_array(payload)
    except TypeError as exc:
        assert "JSArray" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected TypeError for non-array V8 payload")
