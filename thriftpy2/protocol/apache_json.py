"""
Transport for json protocol that apache thrift files will understand
unfortunately, thriftpy2's TJSONProtocol is not compatible with apache's
"""

import json
import base64
from typing import Any, NamedTuple

from thriftpy2.protocol import TProtocolBase
from thriftpy2.protocol.exc import TMessageTruncatedException
from thriftpy2.thrift import TType
from thriftpy2.transport.base import TTransportException


CTYPES = {
    TType.BOOL: 'tf',
    TType.BYTE: 'i8',
    TType.I16: 'i16',
    TType.I32: 'i32',
    TType.I64: 'i64',
    TType.DOUBLE: 'dbl',
    TType.STRING: 'str',
    TType.BINARY: 'str',  # apache sends binary data as base64 encoded
    TType.STRUCT: 'rec',
    TType.LIST: 'lst',
    TType.SET: 'set',
    TType.MAP: 'map',
}

JTYPES = {v: k for k, v in CTYPES.items()}

VERSION = 1

# Bytes with structural meaning outside JSON strings.
_QUOTE = ord('"')
_BACKSLASH = ord('\\')
_OPEN_BRACKET = ord('[')
_CLOSE_BRACKET = ord(']')
_WHITESPACE = frozenset((ord(' '), ord('\t'), ord('\n'), ord('\r')))

# Default block size pulled from the transport on each read.
DEFAULT_READ_SIZE = 4096


class Message(NamedTuple):
    """One fully read Apache JSON message.

    ``start``/``end`` are absolute byte offsets in the transport stream
    (``end`` exclusive, not counting leading whitespace) and ``data`` holds
    the raw JSON bytes of the message.
    """
    start: int
    end: int
    data: bytes


def _spec_ttype(spec):
    """
    Return the TType of a thrift spec entry.

    A spec entry is one of: a bare TType int, a struct class, or a tuple
    ``(ttype, sub_spec)`` describing a container or a struct.
    """
    if isinstance(spec, tuple):
        return spec[0]
    if hasattr(spec, 'thrift_spec'):
        return TType.STRUCT
    return spec


def _ensure_b64_encode(val):
    """
    Ensure that the variable is something that we can encode with b64encode
    python3 needs bytes, python2 needs string
    """
    if isinstance(val, str):
        return val.encode()
    return val


class JSONArchiveReader:
    """Splits a stream of concatenated Apache JSON messages into records.

    The archive has no length prefix: messages are top-level JSON arrays,
    separated by arbitrary whitespace. The reader pulls blocks from a
    transport whose ``read`` may return fewer bytes than requested, keeps the
    unused tail of each block in memory, and hands back one message at a time
    together with its raw byte range. A multi-byte UTF-8 character or an
    escape sequence may be split across block reads: scanning is purely
    byte-wise and structural bytes are only recognised outside strings, so
    partial sequences are simply completed by the next block.
    """

    def __init__(self, trans, read_size=DEFAULT_READ_SIZE):
        self._trans = trans
        self._read_size = read_size
        self._pending = b''
        # Absolute stream offset of the first byte currently in ``_pending``.
        self._pending_start = 0

    def _pull_block(self):
        try:
            block = self._trans.read(self._read_size)
        except TTransportException as exc:
            # Exact-read transports (e.g. readall-based ones) signal EOF with
            # an exception instead of an empty chunk. Anything already held in
            # ``_pending`` is untouched and can still be scanned.
            if exc.type != TTransportException.END_OF_FILE:
                raise
            block = b''
        if block:
            self._pending += block
        return block

    def _discard(self, count):
        self._pending = self._pending[count:]
        self._pending_start += count

    def _skip_whitespace(self):
        """Drop whitespace, pulling blocks as needed. False means clean EOF."""
        while True:
            pending = self._pending
            for index, byte in enumerate(pending):
                if byte not in _WHITESPACE:
                    self._discard(index)
                    return True
            self._discard(len(pending))
            if not self._pull_block():
                return False

    def read_message(self):
        """Return the next :class:`Message`, or ``None`` at clean EOF.

        Raises :class:`TMessageTruncatedException` if the stream ends in the
        middle of a message. The exception's ``start`` attribute is the
        absolute offset of the truncated message; earlier messages stay
        valid.
        """
        if not self._skip_whitespace():
            return None

        start = self._pending_start
        depth = 0
        in_string = False
        escaped = False
        scanned = 0

        while True:
            pending = self._pending
            complete = False
            while scanned < len(pending):
                byte = pending[scanned]
                scanned += 1

                if in_string:
                    if escaped:
                        escaped = False
                    elif byte == _BACKSLASH:
                        escaped = True
                    elif byte == _QUOTE:
                        in_string = False
                    continue

                if byte == _QUOTE:
                    in_string = True
                elif byte == _OPEN_BRACKET:
                    depth += 1
                elif byte == _CLOSE_BRACKET:
                    depth -= 1
                    if depth == 0:
                        complete = True
                        break

            if complete:
                end = self._pending_start + scanned
                data = self._pending[:scanned]
                self._discard(scanned)
                return Message(start, end, data)

            # The closing bracket is not in the bytes seen so far. Reuse the
            # bytes already buffered (they may even hold whole extra messages)
            # and only go back to the transport when more input is needed.
            if not self._pull_block():
                raise TMessageTruncatedException(start)


class TApacheJSONProtocolFactory:
    def get_protocol(self, trans):
        return TApacheJSONProtocol(trans)


class TApacheJSONProtocol(TProtocolBase):
    """
    Protocol that implements the Apache JSON Protocol
    """

    def __init__(self, trans):
        TProtocolBase.__init__(self, trans)
        self._req: Any = None
        self._archive: JSONArchiveReader | None = None
        self._message_range: tuple[int, int] | None = None
        self._getvalue_failed = False

    def get_message_range(self):
        """Return ``(start, end)`` raw byte offsets of the current message.

        The range covers exactly the JSON bytes of the message, excluding
        leading whitespace, and stays available after ``read_message_end``
        until the next message is loaded.
        """
        return self._message_range

    def _load_data(self):
        # Fast path: transports that buffer the whole message expose getvalue()
        getvalue = None if self._getvalue_failed \
            else getattr(self.trans, 'getvalue', None)
        if getvalue is not None:
            try:
                data = getvalue()
                parsed = json.loads(data.decode('utf8')) if data else None
            except Exception:
                # Concatenated messages make getvalue() invalid JSON; use the
                # streaming archive reader for this and every later message.
                self._getvalue_failed = True
            else:
                self._req = parsed
                self._message_range = (0, len(data)) if data else None
                return

        # Streaming path: read blocks rather than one byte at a time, keep
        # unused bytes between messages and tolerate split escape sequences
        # and split multi-byte UTF-8 characters.
        if self._archive is None:
            self._archive = JSONArchiveReader(self.trans)

        message = self._archive.read_message()
        if message is None:
            self._req = None
            self._message_range = None
            return

        self._message_range = (message.start, message.end)
        self._req = json.loads(message.data.decode('utf8'))

    def read_message_begin(self):
        self._load_data()
        if self._req is None:
            raise TTransportException(
                TTransportException.END_OF_FILE,
                "End of file reading Apache JSON message")
        return self._req[1:4]

    def read_message_end(self):
        self._req = None

    def skip(self, ttype):
        pass

    def write_message_end(self):
        pass

    def write_message_begin(self, name, ttype, seqid):
        self.api = name
        self.ttype = ttype
        self.seqid = seqid

    def write_struct(self, obj):
        """
        Write json to self.trans following apache style jsonification of `obj`

        :param obj: A thriftpy2 object
        :return:
        """
        doc = [VERSION, self.api, self.ttype, self.seqid, self._thrift_to_dict(obj)]
        json_str = json.dumps(doc, separators=(',', ':'))
        self.trans.write(json_str.encode("utf8"))

    def _thrift_to_dict(self, thrift_obj: Any, item_type: Any = None) -> Any:
        """
        Convert a thriftpy2 into an apache conformant dict, eg:

        >>> {0: {'rec': {1: {'str': "304"}, 14: {'rec': {1: {'lst': ["rec", 0]}}}}}}

        >>> {"0":{"rec":{"1":{"str":"284"},"14":{"rec":{"1":{"lst":
        >>>  ["rec",2,{"1":{"i32":12345.0},"2":{"i32":2.0},"3":{"str":"Testing notifications"},"4":{"tf":1}},
              {"1":{"i32":567809.0},"2":{"i32":2.0},"3":{"str":"Other test"},"4":{"tf":0}}]}}}}}}

        :param thrift_obj: the thing we want to make into a dict
        :param item_type: spec describing the type of ``thrift_obj``, in the
            same shape as the element specs found in ``thrift_spec``
        :return:
        """
        if hasattr(thrift_obj, 'thrift_spec'):
            result = {}
            for field_idx, thrift_spec in thrift_obj.thrift_spec.items():
                ttype, field_name, raw_spec = thrift_spec[:3]
                val = getattr(thrift_obj, field_name)
                if val is None:
                    continue
                if ttype in (TType.LIST, TType.SET, TType.MAP, TType.STRUCT):
                    spec: Any = (ttype, raw_spec)
                else:
                    spec = ttype
                result[field_idx] = {CTYPES[ttype]: self._thrift_to_dict(val, spec)}
            return result

        if item_type is None:
            if isinstance(thrift_obj, bool):
                return int(thrift_obj)
            return thrift_obj

        ttype = _spec_ttype(item_type)
        sub_spec: Any = item_type[1] if isinstance(item_type, tuple) and len(item_type) > 1 else None
        if ttype in (TType.LIST, TType.SET):
            # format is [item_type, length, items...]
            return [CTYPES[_spec_ttype(sub_spec)], len(thrift_obj)] + [
                self._thrift_to_dict(v, sub_spec) for v in thrift_obj
            ]
        if ttype == TType.MAP:
            key_spec, val_spec = sub_spec
            # format is [key_type, value_type, length, dict]
            return [CTYPES[_spec_ttype(key_spec)], CTYPES[_spec_ttype(val_spec)], len(thrift_obj), {
                self._thrift_to_dict(k, key_spec): self._thrift_to_dict(v, val_spec)
                for k, v in thrift_obj.items()
            }]
        if ttype == TType.BINARY and TType.BINARY != TType.STRING:
            return base64.b64encode(_ensure_b64_encode(thrift_obj)).decode('ascii')
        if ttype == TType.BOOL:
            return int(thrift_obj)
        return thrift_obj

    def _dict_to_thrift(self, data: Any, base_type: Any) -> Any:
        """
        Convert an apache thrift dict (where key is the type, value is the data)

        :param data: the dict data
        :param base_type: the type we are going to convert data to
        :return:
        """
        # if the result is a python type, return it:
        if data is None:
            return None
        if isinstance(data, (str, int, float, bool)):
            if base_type in (TType.I08, TType.I16, TType.I32, TType.I64):
                return int(data)
            if base_type == TType.BINARY and TType.BINARY != TType.STRING:
                assert isinstance(data, str)
                return base64.b64decode(data)
            if base_type == TType.BOOL:
                return {
                    'true': True,
                    'false': False,
                    '1': True,
                    '0': False
                }[str(data).lower()]
            if isinstance(data, bool):
                return int(data)
            return data

        if isinstance(base_type, tuple):
            assert len(base_type) >= 2
            container_type = base_type[0]
            item_type = base_type[1]
            if container_type == TType.STRUCT:
                return self._dict_to_thrift(data, item_type)
            elif container_type in (TType.LIST, TType.SET):
                return [self._dict_to_thrift(v, item_type) for v in data[2:]]
            elif container_type == TType.MAP:
                assert isinstance(item_type, tuple) and len(item_type) >= 2
                return {
                    self._dict_to_thrift(k, item_type[0]):
                        self._dict_to_thrift(v, item_type[1]) for k, v in data[3].items()
                }
            raise ValueError(f"Unsupported container type: {container_type}")
        result = {}
        base_spec = base_type.thrift_spec
        for field_idx, val in data.items():
            thrift_spec = base_spec[int(field_idx)]
            # spec has field type, field name, (sub spec), False
            field_name = thrift_spec[1]
            for ftype, value in val.items():
                ttype = JTYPES[ftype]
                if thrift_spec[0] == TType.BINARY and TType.BINARY != TType.STRING:
                    bin_data = val.get('str', '')
                    m = len(bin_data) % 4
                    if m != 0:
                        bin_data += '=' * (4-m)
                    result[field_name] = base64.b64decode(bin_data)

                elif ttype == TType.STRUCT:
                    result[field_name] = self._dict_to_thrift(value, thrift_spec[2])
                elif ttype in (TType.LIST, TType.SET):
                    result[field_name] = [self._dict_to_thrift(v, thrift_spec[2]) for v in value[2:]]
                elif ttype == TType.MAP:
                    key_spec = thrift_spec[2][0]
                    val_spec = thrift_spec[2][1]
                    result[field_name] = {
                        self._dict_to_thrift(k, key_spec): self._dict_to_thrift(v, val_spec)
                        for k, v in value[3].items()
                    }
                else:
                    result[field_name] = {
                        'tf': bool,
                        'i8': int,
                        'i16': int,
                        'i32': int,
                        'i64': int,
                        'dbl': float,
                        'str': str,
                    }[ftype](value)
        if callable(base_type):
            return base_type(**result)
        else:
            for k, v in result.items():
                setattr(base_type, k, v)
            return base_type

    def read_struct(self, obj):
        """
        Read the next struct into obj, usually the argument from an incoming request
        Only really used to read the arguments off a request into whatever we want
        see thriftpy2.thrift.TProcessor.process_in for how this class will be used

        Will turn the contents of self.req[4] into the args of obj,
        ie. self.req[4]["1"] must be rendered into obj.thrift_spec

        :param obj:
        :return:
        """
        return self._dict_to_thrift(self._req[4], obj)
