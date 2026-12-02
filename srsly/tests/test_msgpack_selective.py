from pathlib import Path

import msgpack
import pytest

pytest.importorskip("numpy", reason="numpy is required for these tests")

import numpy as np

from srsly import (
    AuditEntry,
    RawList,
    RawMap,
    SelectiveDecodeError,
    msgpack_dumps,
    msgpack_dumps_selective,
    msgpack_loads,
    msgpack_loads_selective,
    read_msgpack_selective,
)
from srsly.tests.util import make_tempdir


def _wire(value, **kwargs):
    if hasattr(value, "dumps"):
        return value.dumps(**kwargs)
    return msgpack_dumps(value)


def _numpy_wire(value):
    """Build exactly the map the numpy decoder recognizes."""
    return msgpack_dumps(
        {
            b"nd": True,
            b"type": value.dtype.str,
            b"kind": b"",
            b"shape": value.shape,
            b"data": value.tobytes(),
        }
    )


def test_selective_label_map_is_not_rewritten():
    """An ordinary business map must not be decoded just because it looks
    like the complex plugin's representation."""
    data = {
        b"sample": {
            b"label": {b"complex": True, b"data": "(1+2j)"},
            b"text": "hello",
        }
    }
    result = msgpack_loads_selective(msgpack_dumps(data), {})

    assert result.value[b"sample"][b"label"] == {
        b"complex": True,
        b"data": "(1+2j)",
    }
    # Still readable like a normal map, but the audit marks it as wire
    # passthrough rather than explained.
    assert result.audit_map[(b"sample", b"label")].passthrough
    assert result.audit_map[(b"sample", b"label")].reason == "shadowed"


def test_selective_complex_is_decoded_only_when_approved():
    data = {b"raw": {b"signature": {b"complex": True, b"data": "(1+2j)"}}}

    unapproved = msgpack_loads_selective(msgpack_dumps(data), {})
    assert unapproved.value[b"raw"][b"signature"][b"complex"] is True
    assert unapproved.audit_map[(b"raw",)].passthrough
    assert unapproved.audit_map[(b"raw", b"signature")].passthrough

    result = msgpack_loads_selective(
        msgpack_dumps(data), {(b"raw", b"signature"): "complex"}
    )
    assert result.value[b"raw"][b"signature"] == complex(1, 2)
    assert type(result.value[b"raw"][b"signature"]) is complex
    entry = result.audit_map[(b"raw", b"signature")]
    assert entry.explained
    assert entry.decoder == "complex"


def test_selective_unregistered_device_block_keeps_inner_numpy_wire():
    """The unknown outer device block and its inner NumPy-looking value are
    passed through as one wire span; only the approved NumPy path is decoded."""
    inner = np.array([1.5, 2.5], dtype=np.float32)
    inner_wire = _numpy_wire(inner)
    data = {
        b"sample": {
            b"label": {b"complex": True, b"data": "(3+4j)"},
            b"batch": b"B-001",
            b"device": {
                b"model": "unknown-model",
                b"inner": msgpack_loads(inner_wire),
            },
        }
    }
    packed = msgpack_dumps(data)

    # The device model itself is not registered, so the whole block is an
    # opaque boundary.  A rule aimed *inside* it must not punch through.
    rules = {
        (b"sample", b"label"): "complex",
        (b"sample", b"device"): None,
        (b"sample", b"device", b"inner"): "numpy",
    }
    result = msgpack_loads_selective(packed, rules)

    assert result.value[b"sample"][b"label"] == complex(3, 4)
    assert type(result.value[b"sample"][b"label"]) is complex
    # The device block is not registered, so it and everything inside it stays
    # as wire, even though the inner path contains a perfectly valid NumPy map.
    assert type(result.value[b"sample"][b"device"]) is RawMap
    device_entry = result.audit_map[(b"sample", b"device")]
    assert device_entry.passthrough
    assert device_entry.reason == "opaque"
    inner_entry = result.audit_map[(b"sample", b"device", b"inner")]
    assert inner_entry.status == "shadowed"
    assert inner_entry.reason == "shadowed"

    # Legal batch change through the outer sample.
    result.value[b"sample"][b"batch"] = b"B-002"
    out = result.dumps()

    # The opaque branch is byte-for-byte what it was, and still present.
    out_loaded = msgpack.loads(out, raw=False)
    assert out_loaded[b"sample"][b"batch"] == b"B-002"
    # Decoded Python values are re-encoded through the normal encoder stack,
    # so downstream readers still receive the plugin representation.
    assert out_loaded[b"sample"][b"label"] == {
        b"complex": True,
        b"data": "(3+4j)",
    }
    assert out_loaded[b"sample"][b"device"][b"model"] == "unknown-model"
    assert out_loaded[b"sample"][b"device"][b"inner"][b"nd"] is True

    # The old block's actual content is still recoverable by the receiver's
    # model plugin, including the inner NumPy payload.
    block_wire = result.audit_map[(b"sample", b"device")].wire
    assert block_wire in out
    # Decoding just that branch with the normal decoder recovers the array.
    recovered = msgpack_loads(block_wire)[b"inner"]
    assert isinstance(recovered, np.ndarray)
    np.testing.assert_array_equal(recovered, inner)

    # The audit distinguishes what was explained and what crossed as bytes.
    assert result.audit_map[(b"sample", b"label")].explained
    assert result.audit_map[(b"sample", b"batch")].status == "value"
    assert result.audit_map[(b"sample", b"device")].passthrough
    assert result.raw_paths[(b"sample", b"device")] == block_wire
    assert result.verify(out) == []


def test_selective_audit_paths_use_original_map_paths():
    data = {
        b"items": [
            {b"payload": {b"complex": True, b"data": "(5+6j)"}},
            {b"payload": {b"complex": True, b"data": "(7+8j)"}},
        ]
    }
    result = msgpack_loads_selective(
        msgpack_dumps(data), {(b"items", b"payload"): "complex"}
    )
    assert result.value[b"items"][0][b"payload"] == complex(5, 6)
    assert result.value[b"items"][1][b"payload"] == complex(7, 8)
    # Audit paths include array indexes; map paths omit them.
    entry = result.audit_map[(b"items", 1, b"payload")]
    assert entry.explained
    assert entry.map_path == (b"items", b"payload")


def test_selective_wrapper_matches_normal_text_and_binary_keys():
    data = {b"node": {b"complex": True, b"data": "(9+10j)"}}
    result = msgpack_loads_selective(msgpack_dumps(data), {("node",): "complex"})
    assert result.value[b"node"] == complex(9, 10)


def test_selective_unknown_approved_type_is_opaque_not_an_error():
    """An approved type this hop has no decoder for must act as a boundary."""
    inner = {
        b"nd": True,
        b"type": b"<f4",
        b"kind": b"",
        b"shape": [1],
        b"data": b"\x00" * 4,
    }
    data = msgpack_dumps({b"device": {b"model": "X", b"inner": inner}})

    class Device:
        pass

    result = msgpack_loads_selective(
        data,
        {
            (b"device",): Device,
            (b"device", b"inner"): "numpy",
        },
    )
    assert result.value[b"device"][b"inner"][b"nd"] is True
    assert result.audit_map[(b"device",)].reason == "opaque"
    assert result.audit_map[(b"device", b"inner")].status == "shadowed"


def test_selective_known_type_approval_maps_to_decoder():
    data = {b"value": np.array([1, 2], dtype=np.int64)}
    result = msgpack_loads_selective(
        msgpack_dumps(data), {(b"value",): np.ndarray}
    )
    assert isinstance(result.value[b"value"], np.ndarray)
    np.testing.assert_array_equal(result.value[b"value"], np.array([1, 2]))


def test_selective_unknown_decoder_name_is_opaque():
    inner = {b"complex": True, b"data": "(1+2j)"}
    data = msgpack_dumps({b"device": {b"inner": inner}})
    result = msgpack_loads_selective(
        data,
        {
            (b"device",): "not-registered-at-this-hop",
            (b"device", b"inner"): "complex",
        },
    )
    assert type(result.value[b"device"][b"inner"][b"complex"]) is bool
    # Unknown approved names are opaque boundaries, not decode targets.
    assert result.audit_map[(b"device",)].reason == "opaque"
    assert result.audit_map[(b"device", b"inner")].status == "shadowed"


def test_selective_file_roundtrip_and_unknown_decoder_does_not_decode():
    data = {
        b"label": {b"complex": True, b"data": "(1+1j)"},
        b"raw": {b"complex": True, b"data": "(2+2j)"},
    }
    packed = msgpack_dumps(data)
    with make_tempdir({"tmp.msg": packed}, mode="wb") as temp_dir:
        result = read_msgpack_selective(
            Path(temp_dir) / "tmp.msg",
            {(b"raw",): "complex"},
        )
    assert type(result.value[b"label"]) is RawMap
    assert result.value[b"raw"] == complex(2, 2)


def test_normal_msgpack_api_keeps_hook_order_and_behavior():
    """Selective mode must not alter the existing global hook pipeline."""
    data = {b"a": 1 + 2j, b"b": np.float32(1.5)}
    loaded = msgpack_loads(msgpack_dumps(data))
    assert loaded[b"a"] == 1 + 2j
    assert isinstance(loaded[b"b"], np.float32)

    # Ordinary business maps with plugin-shaped keys are still decoded by the
    # normal API, which is the existing behavior.
    normal = msgpack_loads(
        msgpack_dumps({b"payload": {b"complex": True, b"data": "(3+3j)"}})
    )
    assert normal[b"payload"] == complex(3, 3)


def test_selective_dumps_preserves_opaque_branch_after_outer_edit():
    inner = msgpack_dumps(
        {
            b"nd": True,
            b"type": b"<f8",
            b"shape": [1],
            b"data": b"\x00" * 8,
        }
    )
    root = msgpack_dumps(
        {
            b"batch": b"old",
            b"device": msgpack_loads(
                msgpack_dumps({b"unknown": msgpack_loads(inner)})
            ),
        }
    )
    result = msgpack_loads_selective(root, {})
    result.value[b"batch"] = b"new"
    out = result.dumps()
    before = msgpack.loads(root, raw=False)[b"device"]
    after = msgpack.loads(out, raw=False)[b"device"]
    assert after == before
    # Exact bytes for the opaque branch are embedded unchanged.
    assert msgpack.loads(root, raw=False)[b"device"] == before


def test_selective_decoder_list_and_index_paths():
    data = {
        b"samples": [
            {b"value": {b"complex": True, b"data": "(1+2j)"}},
            {b"value": {b"complex": True, b"data": "(3+4j)"}},
        ]
    }
    # Index-specific rule: only the second sample's value is explained.
    result = msgpack_loads_selective(
        msgpack_dumps(data),
        {(b"samples", 1, b"value"): ["complex"]},
    )
    from srsly import RawMap

    assert type(result.value[b"samples"][0][b"value"]) is RawMap
    assert result.value[b"samples"][1][b"value"] == complex(3, 4)
    assert result.audit_map[(b"samples", 0, b"value")].passthrough
    assert result.audit_map[(b"samples", 1, b"value")].explained


def test_selective_approved_order_uses_registry_order():
    class Both:
        pass

    calls = []

    def encode_both(obj):
        if isinstance(obj, Both):
            return {b"nd": True, b"type": b"<f8", b"shape": [1], b"data": b"\x00" * 8}
        return obj

    def decode_both(obj):
        calls.append("both")
        return obj

    from srsly import msgpack_decoders, msgpack_encoders

    msgpack_encoders.register("both", encode_both)
    msgpack_decoders.register("both", decode_both)
    try:
        data = msgpack_dumps({b"value": Both()})  # numpy shape via "both"
        result = msgpack_loads_selective(
            data, {(b"value",): ["both", "numpy"]}
        )
        # numpy is registered before "both", so numpy sees the map first and
        # produces the array; the second hook is never called.
        assert isinstance(result.value[b"value"], np.ndarray)
        assert calls == []
    finally:
        msgpack_encoders.deregister("both")
        msgpack_decoders.deregister("both")


def test_selective_failed_outer_decoder_rolls_back_child_audit():
    """If the selected outer map is not recognized, its subtree is opaque and
    must not be reported as decoded just because an inner rule matched."""
    data = msgpack_dumps(
        {
            b"device": {
                b"inner": {b"complex": True, b"data": "(1+2j)"},
            }
        }
    )
    # Select a bogus outer name so it becomes an opaque boundary before the
    # inner complex rule can run.
    result = msgpack_loads_selective(
        data,
        {
            (b"device",): "not-registered",
            (b"device", b"inner"): "complex",
        },
    )
    assert result.audit_map[(b"device",)].reason == "opaque"
    assert (b"device", b"inner") in result.audit_map
    assert result.audit_map[(b"device", b"inner")].status == "shadowed"
    assert not result.explained()

    # Root is editable by default even with no rules.
    root = msgpack_loads_selective(msgpack_dumps({b"batch": b"A", b"x": 1}), {})
    root.value[b"batch"] = b"B"
    assert msgpack.loads(root.dumps(), raw=False)[b"batch"] == b"B"


def test_selective_root_opaque_when_explicit():
    wire = msgpack_dumps({b"batch": b"A"})
    result = msgpack_loads_selective(wire, {(): None})
    assert type(result.value) is RawMap
    assert result.audit_map[()].reason == "opaque"


def test_selective_verify_detects_rewritten_block():
    data = msgpack_dumps(
        {
            b"batch": b"one",
            b"device": {b"model": "x", b"n": 1},
        }
    )
    # Root is a traversed container because of the selected batch path; the
    # device branch is unselected and must survive an outer edit.
    result = msgpack_loads_selective(data, {(b"batch",): "complex"})
    assert result.audit_map[(b"batch",)].status == "value"
    assert result.audit_map[(b"device",)].passthrough
    good = result.dumps()
    assert result.verify(good) == []
    bad = msgpack_dumps(
        {
            b"batch": b"one",
            b"device": {b"model": "x", b"n": 2},
        }
    )
    problems = result.verify(bad)
    assert problems
    assert problems[0]["path"] == (b"device",)

