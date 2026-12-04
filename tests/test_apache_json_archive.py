"""Tests for streaming reads of concatenated Apache JSON archive messages.

The archive is just messages concatenated with whitespace and no length
header. These tests drive :class:`TApacheJSONProtocol` through transports
that hand back fixed blocks (short reads allowed) and check message
boundaries, raw byte ranges, split escape sequences / UTF-8 characters and
truncation reporting.
"""

import json

import pytest

from thriftpy2.protocol.apache_json import (
    DEFAULT_READ_SIZE,
    JSONArchiveReader,
    TApacheJSONProtocol,
)
from thriftpy2.protocol.exc import TMessageTruncatedException
from thriftpy2.thrift import TMessageType, TPayload, TType
from thriftpy2.transport import TMemoryBuffer
from thriftpy2.transport.base import TTransportBase, TTransportException


class Struct(TPayload):
    thrift_spec = {1: (TType.STRING, "a", False)}
    default_spec = [("a", None)]


def make_message(name, seqid, mtype=TMessageType.CALL, value=None):
    fields = {"1": {"str": value}} if value is not None else {}
    doc = [1, name, mtype, seqid, fields]
    # ensure_ascii=False keeps multi-byte UTF-8 characters raw, like an
    # archive produced by a non-Python writer.
    return json.dumps(doc, separators=(",", ":"),
                      ensure_ascii=False).encode("utf8")


def read_one(raw):
    """Read a single standalone message the reference way."""
    proto = TApacheJSONProtocol(TMemoryBuffer(raw))
    name, mtype, seqid = proto.read_message_begin()
    obj = Struct()
    proto.read_struct(obj)
    proto.read_message_end()
    return name, mtype, seqid, obj.a


class BlockTransport(TTransportBase):
    """Transport that serves a pre-recorded stream as fixed byte blocks.

    ``read`` always returns the next block as-is, so it is usually shorter
    than the requested size. With ``exact=True`` an exhausted stream raises
    the END_OF_FILE exception used by readall-based transports instead of
    returning an empty chunk.
    """

    def __init__(self, blocks, exact=False):
        self._blocks = list(blocks)
        self.exact = exact
        self.read_count = 0
        self.requested_sizes = []

    def is_open(self):
        return True

    def open(self):
        pass

    def close(self):
        pass

    def read(self, sz):
        self.read_count += 1
        self.requested_sizes.append(sz)
        if not self._blocks:
            if self.exact:
                raise TTransportException(
                    TTransportException.END_OF_FILE, "end of file")
            return b""
        return self._blocks.pop(0)

    def write(self, buf):
        pass

    def flush(self):
        pass


class ChunkTransport(TTransportBase):
    """Uniform block transport used to count underlying read calls."""

    def __init__(self, data, chunk_size):
        self._chunks = [data[i:i + chunk_size]
                        for i in range(0, len(data), chunk_size)]
        self.read_count = 0
        self.requested_sizes = []

    def is_open(self):
        return True

    def open(self):
        pass

    def close(self):
        pass

    def read(self, sz):
        self.read_count += 1
        self.requested_sizes.append(sz)
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def write(self, buf):
        pass

    def flush(self):
        pass


def begin_and_read(proto):
    name, mtype, seqid = proto.read_message_begin()
    obj = Struct()
    proto.read_struct(obj)
    proto.read_message_end()
    return name, mtype, seqid, obj.a


def test_split_escape_then_split_utf8_second_message():
    # First message ends a string with an escaped backslash; the first block
    # cuts right after the escape, so the closing quote lands in block two.
    msg1 = make_message("first", 11, value="ab\\")
    msg2 = make_message("second", 22, value="中文")
    msg3 = make_message("third", 33, value="tail")
    stream = msg1 + b"   " + msg2 + b" " + msg3

    escape_pos = stream.index(b"\\\\")
    cut1 = escape_pos + 2  # after the two backslash bytes, before the quote
    # Split the three-byte UTF-8 sequence of "中" across the next boundary.
    char_pos = stream.index("中".encode("utf8"))
    cut2 = char_pos + 1
    assert cut1 < len(msg1) < cut2 < len(stream)

    trans = BlockTransport([stream[:cut1], stream[cut1:cut2],
                            stream[cut2:]])
    proto = TApacheJSONProtocol(trans)

    first = begin_and_read(proto)
    assert first == ("first", TMessageType.CALL, 11, "ab\\")
    assert proto.get_message_range() == (0, len(msg1))
    assert stream[slice(*proto.get_message_range())] == msg1
    # Two blocks were needed to finish the first message.
    assert trans.read_count == 2

    second = begin_and_read(proto)
    third = begin_and_read(proto)

    assert second == read_one(msg2)
    assert third == read_one(msg3)
    assert second == ("second", TMessageType.CALL, 22, "中文")

    msg2_start = len(msg1) + 3
    assert proto.get_message_range() == (
        msg2_start + len(msg2) + 1,
        msg2_start + len(msg2) + 1 + len(msg3))
    # All bytes were already fetched, so the last message needed no new read.
    assert trans.read_count == 3


def test_second_message_continues_on_same_reader():
    msg1 = make_message("one", 1, value="a")
    msg2 = make_message("two", 2, TMessageType.REPLY, value="b")
    stream = msg1 + b"\n\t " + msg2

    trans = BlockTransport([stream[:5], stream[5:20], stream[20:]])
    proto = TApacheJSONProtocol(trans)

    assert begin_and_read(proto) == read_one(msg1)
    first_range = proto.get_message_range()
    assert stream[slice(*first_range)] == msg1

    assert begin_and_read(proto) == read_one(msg2)
    second_range = proto.get_message_range()
    assert second_range[0] == len(msg1) + 3
    assert stream[slice(*second_range)] == msg2


def test_brackets_inside_strings_are_not_message_boundaries():
    value = 'x]y],[z'
    msg1 = make_message("bracketed", 1, value=value)
    msg2 = make_message("after", 2, value="ok")
    stream = msg1 + b" " + msg2

    trans = ChunkTransport(stream, 7)
    proto = TApacheJSONProtocol(trans)

    assert begin_and_read(proto) == (
        "bracketed", TMessageType.CALL, 1, value)
    assert proto.get_message_range() == (0, len(msg1))
    assert begin_and_read(proto) == ("after", TMessageType.CALL, 2, "ok")


def test_complete_third_message_in_same_block_needs_no_new_read():
    msg1 = make_message("one", 1, value="a")
    msg2 = make_message("two", 2, value="b")
    msg3 = make_message("three", 3, value="c")
    stream = msg1 + b" " + msg2 + b" " + msg3

    # The second block already contains the tail of msg1 and all of msg2/3.
    trans = BlockTransport([stream[:3], stream[3:]])
    proto = TApacheJSONProtocol(trans)

    begin_and_read(proto)
    assert trans.read_count == 2
    begin_and_read(proto)
    reads_after_second = trans.read_count
    begin_and_read(proto)
    assert trans.read_count == reads_after_second


def test_trailing_whitespace_is_clean_eof():
    msg1 = make_message("one", 1, value="a")
    trans = ChunkTransport(msg1 + b"\n\t \r\n", 4)
    reader = JSONArchiveReader(trans)

    message = reader.read_message()
    assert message is not None
    assert message.data == msg1
    assert reader.read_message() is None


def test_truncated_final_message_reports_its_start():
    msg1 = make_message("one", 1, value="good")
    msg2 = make_message("two", 2, value="cut")
    stream = msg1 + b" " + msg2[:12]  # ends in the middle of msg2

    trans = ChunkTransport(stream, 5)
    proto = TApacheJSONProtocol(trans)

    first = begin_and_read(proto)
    assert first == ("one", TMessageType.CALL, 1, "good")
    first_range = proto.get_message_range()

    with pytest.raises(TMessageTruncatedException) as exc_info:
        proto.read_message_begin()
    assert exc_info.value.start == len(msg1) + 1
    # The fully read message and its range stay valid.
    assert stream[slice(*first_range)] == msg1


def test_truncation_via_exact_read_transport():
    msg1 = make_message("one", 1, value="good")
    partial = b'[1,"two",1,2,{"1":{"str":"cu'
    stream = msg1 + b" " + partial

    trans = BlockTransport([stream[:6], stream[6:]], exact=True)
    reader = JSONArchiveReader(trans)

    assert reader.read_message().data == msg1
    with pytest.raises(TMessageTruncatedException) as exc_info:
        reader.read_message()
    assert exc_info.value.start == len(msg1) + 1


def test_underlying_reads_scale_with_blocks_not_bytes():
    messages = [make_message(f"msg{i}", i, value="x" * 40)
                for i in range(10)]
    stream = b" ".join(messages)
    block_size = 16
    expected_blocks = (len(stream) + block_size - 1) // block_size

    trans = ChunkTransport(stream, block_size)
    reader = JSONArchiveReader(trans, read_size=DEFAULT_READ_SIZE)

    seen = 0
    while reader.read_message() is not None:
        seen += 1

    assert seen == len(messages)
    # One underlying read per archived block, plus at most one empty read to
    # discover clean EOF -- never one read per byte.
    assert trans.read_count <= expected_blocks + 1
    assert trans.read_count < len(stream)
    assert all(size == DEFAULT_READ_SIZE for size in trans.requested_sizes)


def test_message_ranges_slice_back_to_raw_bytes():
    msg1 = make_message("one", 1, value="a")
    msg2 = make_message("two", 2, value="b")
    gap = b"   "
    stream = msg1 + gap + msg2

    trans = ChunkTransport(stream, 9)
    proto = TApacheJSONProtocol(trans)

    begin_and_read(proto)
    range1 = proto.get_message_range()
    begin_and_read(proto)
    range2 = proto.get_message_range()

    assert stream[slice(*range1)] == msg1
    assert stream[slice(*range2)] == msg2
    assert range2[0] == len(msg1) + len(gap)


def test_single_message_streaming_matches_memory_buffer():
    msg = make_message("solo", 7, TMessageType.REPLY, value="payload")
    streamed = TApacheJSONProtocol(ChunkTransport(msg, 4))
    buffered = TApacheJSONProtocol(TMemoryBuffer(msg))

    assert begin_and_read(streamed) == begin_and_read(buffered)
    assert streamed.get_message_range() == (0, len(msg))


def test_empty_stream_is_clean_eof():
    reader = JSONArchiveReader(ChunkTransport(b"", 8))
    assert reader.read_message() is None

    proto = TApacheJSONProtocol(ChunkTransport(b"   ", 4))
    with pytest.raises(TTransportException) as exc_info:
        proto.read_message_begin()
    assert exc_info.value.type == TTransportException.END_OF_FILE


class CountingFileObjectTransport(TTransportBase):
    """TFileObjectTransport-like wrapper that counts underlying reads."""

    def __init__(self, stream):
        self._stream = stream
        self.read_count = 0

    def is_open(self):
        return True

    def open(self):
        pass

    def close(self):
        pass

    def read(self, sz):
        self.read_count += 1
        return self._stream.read(sz)

    def write(self, buf):
        self._stream.write(buf)

    def flush(self):
        pass


def test_file_object_transport_reads_in_blocks_not_per_byte():
    from io import BytesIO

    messages = [make_message(f"msg{i}", i, value="y" * 100)
                for i in range(5)]
    stream = b" ".join(messages)

    trans = CountingFileObjectTransport(BytesIO(stream))
    proto = TApacheJSONProtocol(trans)

    for index, raw in enumerate(messages):
        name, _, seqid, _ = begin_and_read(proto)
        assert (name, seqid) == (f"msg{index}", index)
        start, end = proto.get_message_range()
        assert stream[start:end] == raw

    # A handful of block reads plus one empty EOF read, nowhere near the
    # hundreds of calls a byte-by-byte scanner would make.
    assert trans.read_count <= (
        len(stream) + DEFAULT_READ_SIZE - 1) // DEFAULT_READ_SIZE + 1
    assert trans.read_count < len(stream)
