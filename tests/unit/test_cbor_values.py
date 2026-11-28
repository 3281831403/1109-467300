"""Unit tests for the CBOR null/undefined sentinel."""

import copy
import pickle

from botocore.cbor import CBOR_UNDEFINED, UNDEFINED, is_undefined
from botocore.parsers import (
    EventStreamCBORParser,
    PreservingEventStreamCBORParser,
    RpcV2CBORParser,
)

# {"foo": null, "bar": undefined}
NULL_AND_UNDEFINED = bytes.fromhex('a263666f6ff663626172f7')

# {"foo": {"bar": null, "baz": undefined}}
NESTED = bytes.fromhex('a163666f6fa263626172f66362617af7')


def _parse(parser, payload):
    stream = parser.get_peekable_stream_from_bytes(payload)
    return parser.parse_data_item(stream)


def test_undefined_sentinel_is_a_singleton():
    assert is_undefined(CBOR_UNDEFINED)
    assert is_undefined(UNDEFINED)
    assert not is_undefined(None)
    assert copy.copy(CBOR_UNDEFINED) is CBOR_UNDEFINED
    assert copy.deepcopy(CBOR_UNDEFINED) is CBOR_UNDEFINED
    assert pickle.loads(pickle.dumps(CBOR_UNDEFINED)) is CBOR_UNDEFINED


def test_modeled_parser_drops_null_and_undefined():
    parsed = _parse(RpcV2CBORParser(), NULL_AND_UNDEFINED)
    assert parsed == {}


def test_preserving_parser_keeps_null_and_undefined():
    parsed = _parse(PreservingEventStreamCBORParser(), NULL_AND_UNDEFINED)
    assert parsed['foo'] is None
    assert is_undefined(parsed['bar'])


def test_preservation_is_opt_in():
    assert not EventStreamCBORParser.preserve_simple_values
    assert PreservingEventStreamCBORParser.preserve_simple_values


def test_preserving_parser_handles_nested_indefinite_maps():
    payload = bytes.fromhex('bf63666f6fbf63626172f66362617af7ffff')
    parsed = _parse(PreservingEventStreamCBORParser(), payload)
    assert parsed['foo']['bar'] is None
    assert is_undefined(parsed['foo']['baz'])
