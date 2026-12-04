"""Convert legacy V8-serialized Errors to the current field order.

V8 has always used format version 15 for the modern Error encoding, but the
order of fields inside Error records changed in V8 12.1. Older V8 versions
wrote ``stack`` after ``cause``. Newer V8 versions write ``stack`` before
``cause`` and cannot read the older layout.

This module converts the serialized bytes directly. It moves the existing
``stack`` field bytes in front of the existing ``cause`` field bytes, without
decoding the values and without changing object reference IDs. As a result:

* errors shared by several references remain a single serialized instance;
* cyclic cause chains remain cyclic;
* independent errors that merely contain equal text are not merged;
* an actually written ``cause = null`` remains distinct from an omitted cause;
* an actually written empty ``stack`` remains distinct from an omitted stack.

The existing lenient reader in :mod:`v8serialize.decode` is not changed. The
converter is purely a data migration step.

Examples
--------
>>> from v8serialize.convert import convert_errors
    >>> legacy = bytes.fromhex("ff0f72456d22006349007322002e")
>>> result = convert_errors(legacy)
>>> result.changed
True
>>> result.edits[0].original_error_id
0

The command line entry point is also available:

.. code-block:: shell

    python -m v8serialize.convert input.v8 -o fixed.v8 --report report.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, TypeAlias, cast

from v8serialize._errors import DecodeV8SerializeError, V8SerializeError
from v8serialize._pycompat.typing import Buffer, ReadableBinary, get_buffer
from v8serialize.constants import (
    JS_ARRAY_BUFFER_TAGS,
    JS_OBJECT_KEY_TAGS,
    JS_PRIMITIVE_OBJECT_TAGS,
    JS_STRING_TAGS,
    JSErrorName,
    SerializationErrorTag,
    SerializationTag,
    kLatestVersion,
)


FieldName: TypeAlias = Literal["message", "stack", "cause"]

#: The field order required by the new receiver and by current V8 versions.
RECEIVER_FIELD_ORDER: Final[tuple[FieldName, ...]] = ("message", "stack", "cause")

_ERROR_NAME_BY_TAG: Final[Mapping[SerializationErrorTag, JSErrorName]] = {
    name.error_tag: name for name in JSErrorName if name.error_tag is not None
}
_ERROR_TAG_BY_NAME: Final[Mapping[FieldName, SerializationErrorTag]] = {
    "message": SerializationErrorTag.Message,
    "stack": SerializationErrorTag.Stack,
    "cause": SerializationErrorTag.Cause,
}
_ERROR_TAG_NAME_BY_TAG: Final[Mapping[SerializationErrorTag, FieldName]] = {
    tag: name for name, tag in _ERROR_TAG_BY_NAME.items()
}

_TAG = SerializationTag
_STRING_TAGS: Final = JS_STRING_TAGS.allowed_tags
_PLAIN_STRING_TAGS: Final = {
    _TAG.kUtf8String,
    _TAG.kOneByteString,
    _TAG.kTwoByteString,
}
_OBJECT_KEY_TAGS: Final = JS_OBJECT_KEY_TAGS.allowed_tags
_ARRAY_BUFFER_TAGS: Final = JS_ARRAY_BUFFER_TAGS.allowed_tags
_PRIMITIVE_OBJECT_TAGS: Final = JS_PRIMITIVE_OBJECT_TAGS.allowed_tags


class ConvertV8SerializeError(V8SerializeError):
    """Base class for errors raised while converting V8-serialized data."""


class ConversionV8SerializeError(ConvertV8SerializeError, DecodeV8SerializeError):
    """The input data is malformed and cannot be converted."""


class NewReceiverV8SerializeError(ConvertV8SerializeError):
    """The data has an Error field order the new receiver would reject."""


@dataclass(frozen=True)
class FieldSlice:
    """The original location of one serialized Error field."""

    name: FieldName
    tag: SerializationErrorTag
    offset: int
    end: int
    value_offset: int
    value_end: int

    @property
    def length(self) -> int:
        return self.end - self.offset

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "tag": self.tag.name,
            "tag_char": chr(int(self.tag)),
            "offset": self.offset,
            "end": self.end,
            "length": self.length,
            "value_offset": self.value_offset,
            "value_end": self.value_end,
        }


@dataclass(frozen=True)
class ReferenceRecord:
    """A formal reference edge in the original archive.

    ``source_id`` / ``target_id`` are V8 serialization object IDs. ``source_position``
    is an byte offset in the original input. ``target_position`` is the byte
    offset of the target object's definition, when the target was defined in
    this document. ``relation`` is ``error.cause`` for an Error's cause field or
    ``reference`` for any other object reference.
    """

    source_id: int | None
    source_error_id: int | None
    source_position: int
    relation: str
    target_id: int
    target_error_id: int | None
    target_position: int | None
    explicit: bool
    resolved: bool
    source_is_error: bool = False
    source_root_index: int | None = None
    """The parser's physical top-level document index."""
    target_root_index: int | None = None
    """The parser's physical top-level document index of the target."""

    def to_dict(self) -> dict[str, object]:
        return {
            "source_id": self.source_id,
            "source_error_id": self.source_error_id,
            "source_position": self.source_position,
            "relation": self.relation,
            "target_id": self.target_id,
            "target_error_id": self.target_error_id,
            "target_position": self.target_position,
            "explicit": self.explicit,
            "resolved": self.resolved,
            "source_is_error": self.source_is_error,
            "source_root_index": self.source_root_index,
            "target_root_index": self.target_root_index,
        }


@dataclass(frozen=True)
class ErrorRecord:
    """A serialized Error and the evidence needed to review its conversion."""

    serialized_id: int
    """The original V8 serialization object ID (the '原错误号')."""
    position: int
    end: int
    name: str
    message: str | None
    fields: tuple[FieldSlice, ...]
    field_order: tuple[str, ...]
    has_message: bool
    has_stack: bool
    has_cause: bool
    cause_is_null: bool
    stack_is_empty: bool
    cause_target_id: int | None
    status: Literal["converted", "unchanged", "pending"]
    reason: str | None = None
    root_indexes: tuple[int, ...] = ()
    """Indexes of the dependent top-level entries containing this Error."""
    original_field_order: tuple[str, ...] = ()
    new_field_order: tuple[str, ...] = ()

    @property
    def original_error_id(self) -> int:
        return self.serialized_id

    @property
    def changed(self) -> bool:
        return self.status == "converted"

    def field(self, name: str) -> FieldSlice | None:
        return next((f for f in self.fields if f.name == name), None)

    def to_dict(self) -> dict[str, object]:
        return {
            "serialized_id": self.serialized_id,
            "original_error_id": self.original_error_id,
            "position": self.position,
            "end": self.end,
            "name": self.name,
            "message": self.message,
            "field_order": list(self.field_order),
            "original_field_order": list(self.original_field_order or self.field_order),
            "new_field_order": list(self.new_field_order or self.field_order),
            "has_message": self.has_message,
            "has_stack": self.has_stack,
            "has_cause": self.has_cause,
            "cause_is_null": self.cause_is_null,
            "stack_is_empty": self.stack_is_empty,
            "cause_target_id": self.cause_target_id,
            "status": self.status,
            "changed": self.changed,
            "reason": self.reason,
            "root_indexes": list(self.root_indexes),
            "fields": [f.to_dict() for f in self.fields],
        }


@dataclass(frozen=True)
class ErrorEdit:
    """An actual byte-range change made for one original Error."""

    original_error_id: int
    original_position: int
    original_end: int
    new_position: int
    new_end: int
    original_field_order: tuple[str, ...]
    new_field_order: tuple[str, ...]
    fields: tuple[FieldSlice, ...]
    new_fields: tuple[FieldSlice, ...]

    @property
    def original_length(self) -> int:
        return self.original_end - self.original_position

    @property
    def new_length(self) -> int:
        return self.new_end - self.new_position

    def to_dict(self) -> dict[str, object]:
        return {
            "original_error_id": self.original_error_id,
            "original_position": self.original_position,
            "original_end": self.original_end,
            "new_position": self.new_position,
            "new_end": self.new_end,
            "original_length": self.original_length,
            "new_length": self.new_length,
            "original_field_order": list(self.original_field_order),
            "new_field_order": list(self.new_field_order),
            "original_fields": [f.to_dict() for f in self.fields],
            "new_fields": [f.to_dict() for f in self.new_fields],
            "changed_original_ranges": [[self.original_position, self.original_end]],
            "changed_output_ranges": [[self.new_position, self.new_end]],
        }


@dataclass(frozen=True)
class RootRecord:
    """A top-level archive item and its conversion disposition."""

    index: int
    position: int
    end: int
    kind: str
    error_ids: tuple[int, ...]
    status: Literal["converted", "unchanged", "pending"]
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "position": self.position,
            "end": self.end,
            "kind": self.kind,
            "error_ids": list(self.error_ids),
            "status": self.status,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ConversionResult:
    """The converted archive and a review report of what changed."""

    data: bytes
    input_data: bytes
    errors: tuple[ErrorRecord, ...]
    references: tuple[ReferenceRecord, ...]
    edits: tuple[ErrorEdit, ...]
    roots: tuple[RootRecord, ...]
    version: int
    pending_error_ids: tuple[int, ...]
    changed_error_ids: tuple[int, ...]

    @property
    def output(self) -> bytes:
        """The converted archive bytes (alias for :attr:`data`)."""
        return self.data

    @property
    def changed(self) -> bool:
        return bool(self.edits)

    def error_by_id(self, serialized_id: int) -> ErrorRecord | None:
        return next((e for e in self.errors if e.serialized_id == serialized_id), None)

    def to_dict(self, *, include_data: bool = False) -> dict[str, object]:
        result: dict[str, object] = {
            "format_version": self.version,
            "changed": self.changed,
            "input_length": len(self.input_data),
            "output_length": len(self.data),
            "input_sha256": hashlib.sha256(self.input_data).hexdigest(),
            "output_sha256": hashlib.sha256(self.data).hexdigest(),
            "errors": [e.to_dict() for e in self.errors],
            "references": [r.to_dict() for r in self.references],
            "edits": [e.to_dict() for e in self.edits],
            "roots": [r.to_dict() for r in self.roots],
            "pending_error_ids": list(self.pending_error_ids),
            "changed_error_ids": list(self.changed_error_ids),
        }
        if include_data:
            import base64

            result["data_base64"] = base64.b64encode(self.data).decode("ascii")
        return result


__all__ = [
    "ConversionResult",
    "ConversionV8SerializeError",
    "ConvertV8SerializeError",
    "ErrorEdit",
    "ErrorRecord",
    "FieldSlice",
    "NewReceiverV8SerializeError",
    "RECEIVER_FIELD_ORDER",
    "ReferenceRecord",
    "RootRecord",
    "convert_archive",
    "convert_errors",
    "convert_legacy_errors",
    "find_legacy_errors",
    "read_error_field_orders",
    "validate_new_error_order",
]


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        part = value & 0x7F
        value >>= 7
        if value:
            out.append(part | 0x80)
        else:
            out.append(part)
            return bytes(out)


def _read_varint_at(data: ReadableBinary, pos: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        b = int(data[pos])
        pos += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, pos
        shift += 7


# ---------------------------------------------------------------------------
# Syntax tree
# ---------------------------------------------------------------------------


class _Node:
    start: int
    end: int
    entry_index: int = -1
    out_start: int = -1
    out_end: int = -1

    def write(self, writer: _Writer, reorder: bool) -> None:
        raise NotImplementedError


class _Raw(_Node):
    def __init__(self, start: int, end: int) -> None:
        self.start = start
        self.end = end

    def write(self, writer: _Writer, reorder: bool) -> None:
        self.out_start = writer.pos
        writer.write_bytes(writer.parser.data[self.start : self.end])
        self.out_end = writer.pos


class _Seq(_Node):
    def __init__(
        self,
        start: int,
        end: int,
        parts: list[bytes | _Node],
        *,
        kind: SerializationTag | None = None,
        items: list[_Node] | None = None,
    ) -> None:
        self.start = start
        self.end = end
        self.parts = parts
        self.kind = kind
        self.items = items or []

    def write(self, writer: _Writer, reorder: bool) -> None:
        self.out_start = writer.pos
        for part in self.parts:
            if isinstance(part, _Node):
                part.write(writer, reorder)
            else:
                writer.write_bytes(part)
        self.out_end = writer.pos


@dataclass
class _ErrorField:
    name: FieldName
    tag: SerializationErrorTag
    start: int
    value_start: int
    value_end: int
    value: _Node
    semantic: object | None
    cause_is_null: bool
    prefix: bytes
    out_start: int = -1
    out_value_start: int = -1
    out_value_end: int = -1


class _ErrorNode(_Node):
    def __init__(
        self,
        *,
        start: int,
        header: bytes,
        fields: list[_ErrorField],
        end: int,
        root_index: int,
    ) -> None:
        self.start = start
        self.header = header
        self.fields = fields
        self.end = end
        self.root_index = root_index
        self.object_id: int | None = None
        self.name: JSErrorName = JSErrorName.Error
        self.out_start = -1
        self.out_end = -1

    @property
    def field_order(self) -> tuple[FieldName, ...]:
        return tuple(f.name for f in self.fields)

    @property
    def needs_conversion(self) -> bool:
        order = self.field_order
        if "stack" not in order or "cause" not in order:
            return False
        return order.index("stack") > order.index("cause")

    def field(self, name: FieldName) -> _ErrorField | None:
        return next((f for f in self.fields if f.name == name), None)

    def ordered_fields(self) -> list[_ErrorField]:
        ordered = list(self.fields)
        if self.needs_conversion:
            stack = self.field("stack")
            cause = self.field("cause")
            assert stack is not None and cause is not None
            stack_index = ordered.index(stack)
            cause_index = ordered.index(cause)
            ordered[stack_index], ordered[cause_index] = (
                ordered[cause_index],
                ordered[stack_index],
            )
        return ordered

    def write(self, writer: _Writer, reorder: bool) -> None:
        self.out_start = writer.pos
        if self.entry_index in writer.pending_entries:
            writer.write_bytes(writer.parser.data[self.start : self.end])
            self.out_end = writer.pos
            return
        writer.write_bytes(self.header)
        if reorder and self.needs_conversion:
            fields = self.ordered_fields()
        else:
            fields = self.fields
        for field in fields:
            field.out_start = writer.pos
            writer.write_bytes(field.prefix)
            field.out_value_start = writer.pos
            field.value.write(writer, reorder)
            field.out_value_end = writer.pos
        writer.write_bytes(b".")
        self.out_end = writer.pos


class _Writer:
    def __init__(self, parser: "_Parser", pending_entries: set[int]) -> None:
        self.parser = parser
        self.pending_entries = pending_entries
        self.out = bytearray()

    @property
    def pos(self) -> int:
        return len(self.out)

    def write_bytes(self, data: bytes) -> None:
        self.out.extend(data)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


@dataclass
class _RefDraft:
    source_id: int | None
    source_error_id: int | None
    source_position: int
    relation: str
    target_id: int
    source_is_error: bool
    source_root_index: int


class _Parser:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.version = kLatestVersion
        self.next_object_id = 0

        self.roots: list[_Node] = []
        self.entries: list[_Node] = []
        self.errors: dict[int, _ErrorNode] = {}
        self.references: list[_RefDraft] = []
        self._object_id_by_start: dict[int, int] = {}
        self._root_by_object_id: dict[int, int] = {}
        self._root_index = 0
        self._object_id: int | None = None
        self._error_object_id: int | None = None
        self._error_node: _ErrorNode | None = None
        self._error_tag_start = 0
        self._last_tag_start = 0
        self._suppress_generic_reference = False

    # -- primitive readers ----------------------------------------------------

    def throw(self, message: str) -> None:
        raise ConversionV8SerializeError(message, position=self.pos, data=self.data)

    def _ensure(self, n: int) -> None:
        if self.pos + n > len(self.data):
            self.throw(
                f"Data truncated: expected {n} bytes at position {self.pos}, "
                f"only {len(self.data) - self.pos} remain"
            )

    def byte(self) -> int:
        self._ensure(1)
        b = int(self.data[self.pos])
        self.pos += 1
        return b

    def peek(self) -> int | None:
        return None if self.pos >= len(self.data) else int(self.data[self.pos])

    def varint(self) -> int:
        value = 0
        shift = 0
        while True:
            b = self.byte()
            value |= (b & 0x7F) << shift
            if not b & 0x80:
                return value
            shift += 7
            if shift > 500:
                self.throw("Varint too long")

    def zigzag(self) -> int:
        n = self.varint()
        return -((n + 1) // 2) if n % 2 else n // 2

    def skip(self, n: int) -> None:
        self._ensure(n)
        self.pos += n

    def tag(self, allowed: set[SerializationTag] | None = None) -> SerializationTag:
        self._last_tag_start = self.pos
        while self.peek() == int(_TAG.kPadding):
            self.pos += 1
        raw = self.byte()
        try:
            tag = SerializationTag(raw)
        except ValueError:
            self.throw(f"Unknown serialization tag {raw:#04x}")
        if allowed is not None and tag not in allowed:
            self.throw(
                f"Expected one of {sorted(t.name for t in allowed)}, found {tag.name}"
            )
        return tag

    def string(self, tag: SerializationTag) -> str:
        length = self.varint()
        start = self.pos
        self.skip(length)
        raw = self.data[start : self.pos]
        if tag is _TAG.kUtf8String:
            return raw.decode("utf-8")
        if tag is _TAG.kOneByteString:
            return raw.decode("latin1")
        if tag is _TAG.kTwoByteString:
            return raw.decode("utf-16-le")
        self.throw(f"Tag {tag.name} is not a string tag")

    def new_object(self, start: int) -> int:
        object_id = self.next_object_id
        self.next_object_id += 1
        self._object_id_by_start[start] = object_id
        self._root_by_object_id[object_id] = self._root_index
        return object_id

    def ref(
        self,
        *,
        target_id: int,
        source_position: int,
        relation: str,
        source_id: int | None = None,
        source_error_id: int | None = None,
        source_is_error: bool | None = None,
    ) -> None:
        source_id = self._object_id if source_id is None else source_id
        source_error_id = (
            self._error_object_id if source_error_id is None else source_error_id
        )
        if source_is_error is None:
            source_is_error = source_error_id is not None
        self.references.append(
            _RefDraft(
                source_id=source_id,
                source_error_id=source_error_id,
                source_position=source_position,
                relation=relation,
                target_id=target_id,
                source_is_error=source_is_error,
                source_root_index=self._root_index,
            )
        )

    # -- document -------------------------------------------------------------

    def parse(self) -> None:
        self.tag(allowed={_TAG.kVersion})
        header_start = self._last_tag_start
        self.version = self.varint()
        self.header_end = self.pos
        root_index = 0
        while self.pos < len(self.data):
            if self.peek() == int(_TAG.kPadding):
                self.pos += 1
                continue
            self._root_index = root_index
            node = self.value()
            self.roots.append(node)
            root_index += 1

    def value(self) -> _Node:
        tag = self.tag()
        return self.dispatch(tag, start=self._last_tag_start)

    def dispatch(self, tag: SerializationTag, *, start: int) -> _Node:
        if tag in (
            _TAG.kTheHole,
            _TAG.kUndefined,
            _TAG.kNull,
            _TAG.kTrue,
            _TAG.kFalse,
        ):
            return _Raw(start, self.pos)
        if tag is _TAG.kInt32:
            self.zigzag()
            return _Raw(start, self.pos)
        if tag is _TAG.kUint32:
            self.varint()
            return _Raw(start, self.pos)
        if tag is _TAG.kDouble:
            self.skip(8)
            return _Raw(start, self.pos)
        if tag is _TAG.kBigInt:
            bitfield = self.varint()
            self.skip((bitfield >> 1) & 0x3FFFFFFF)
            return _Raw(start, self.pos)
        if tag in _PLAIN_STRING_TAGS:
            self.string(tag)
            return _Raw(start, self.pos)
        if tag is _TAG.kObjectReference:
            target_id = self.varint()
            if not self._suppress_generic_reference:
                self.ref(
                    target_id=target_id, source_position=start, relation="reference"
                )
            if self.peek() == int(_TAG.kArrayBufferView):
                view_start = self.pos
                self.new_object(view_start)
                self.pos += 1  # consume the kArrayBufferView tag
                self.array_buffer_view_body()
                return _Seq(
                    start, self.pos, [_Raw(start, view_start), _Raw(view_start, self.pos)]
                )
            return _Raw(start, self.pos)
        if tag is _TAG.kDate:
            self.new_object(start)
            self.skip(8)
            return _Raw(start, self.pos)
        if tag is _TAG.kRegExp:
            self.string(self.tag(allowed=_STRING_TAGS))
            self.new_object(start)
            self.varint()
            return _Raw(start, self.pos)
        if tag in (
            _TAG.kBeginJSObject,
            _TAG.kBeginDenseJSArray,
            _TAG.kBeginSparseJSArray,
        ):
            return self.object_node(tag, start=start)
        if tag in (_TAG.kBeginJSMap, _TAG.kBeginJSSet):
            return self.map_or_set(tag, start=start)
        if tag in _ARRAY_BUFFER_TAGS:
            return self.array_buffer(tag, start=start)
        if tag is _TAG.kArrayBufferView:
            # Orphan views are invalid; the decoder rejects them too.
            self.throw("Found an orphaned ArrayBufferView")
        if tag is _TAG.kError:
            return self.error_node(start=start)
        if tag in _PRIMITIVE_OBJECT_TAGS:
            return self.primitive_object(tag, start=start)
        if tag is _TAG.kHostObject:
            self.varint()
            self.skip(self.varint())
            return _Raw(start, self.pos)
        if tag is _TAG.kSharedObject:
            self.new_object(start)
            self.varint()
            return _Raw(start, self.pos)
        if tag in (_TAG.kSharedArrayBuffer, _TAG.kArrayBufferTransfer):
            self.new_object(start)
            self.varint()
            return _Raw(start, self.pos)
        if tag is _TAG.kVerifyObjectCount:
            self.varint()
            return _Raw(start, self.pos)
        self.throw(f"Unsupported serialization tag {tag.name}")

    def object_node(self, kind: SerializationTag, *, start: int) -> _Node:
        object_id = self.new_object(start)
        previous = self._object_id
        self._object_id = object_id
        try:
            if kind is _TAG.kBeginDenseJSArray:
                header_end_after_len = self._varint_end(self.pos)
                length, self.pos = _read_varint_at(self.data, self.pos)
                parts: list[bytes | _Node] = [self.data[start:header_end_after_len]]
                item_nodes: list[_Node] = []
                for _ in range(length):
                    child = self.value()
                    item_nodes.append(child)
                    parts.append(child)
                parts.extend(self._properties(_TAG.kEndDenseJSArray))
                tail_start = self.pos
                self.varint()
                self.varint()
                parts.append(self.data[tail_start : self.pos])
                return _Seq(start, self.pos, parts, kind=kind, items=item_nodes)
            if kind is _TAG.kBeginSparseJSArray:
                length_end = self._varint_end(self.pos)
                length, self.pos = _read_varint_at(self.data, self.pos)
                parts = [self.data[start:length_end]]
                parts.extend(self._properties(_TAG.kEndSparseJSArray))
                tail_start = self.pos
                self.varint()
                self.varint()
                parts.append(self.data[tail_start : self.pos])
                return _Seq(start, self.pos, parts)
            props = self._properties(_TAG.kEndJSObject)
            tail_start = self.pos
            self.varint()
            return _Seq(
                start,
                self.pos,
                [
                    self.data[start : start + 1],
                    *props,
                    self.data[tail_start : self.pos],
                ],
                kind=kind,
            )
        finally:
            self._object_id = previous

    def _properties(self, end_tag: SerializationTag) -> list[bytes | _Node]:
        parts: list[bytes | _Node] = []
        while True:
            tag = self.tag()
            if tag is end_tag:
                parts.append(bytes([int(end_tag)]))
                return parts
            if tag not in _OBJECT_KEY_TAGS:
                self.throw(f"Object key has tag {tag.name}; expected string or number")
            key_start = self._last_tag_start
            if tag in _PLAIN_STRING_TAGS:
                self.string(tag)
            elif tag is _TAG.kStringObject:
                self.string(self.tag(allowed=_PLAIN_STRING_TAGS))
                self.new_object(key_start)
            elif tag in (_TAG.kInt32, _TAG.kUint32):
                self.varint()
            elif tag in (_TAG.kDouble, _TAG.kNumberObject):
                if tag is _TAG.kNumberObject:
                    self.new_object(key_start)
                self.skip(8)
            else:
                self.throw(f"Unsupported object key tag {tag.name}")
            parts.append(_Raw(key_start, self.pos))
            parts.append(self.value())

    def map_or_set(self, kind: SerializationTag, *, start: int) -> _Node:
        object_id = self.new_object(start)
        previous = self._object_id
        self._object_id = object_id
        end_tag = _TAG.kEndJSMap if kind is _TAG.kBeginJSMap else _TAG.kEndJSSet
        parts: list[bytes | _Node] = [bytes([int(kind)])]
        try:
            while True:
                tag = self.tag()
                if tag is end_tag:
                    parts.append(bytes([int(end_tag)]))
                    break
                parts.append(self.dispatch(tag, start=self._last_tag_start))
                if kind is _TAG.kBeginJSMap:
                    parts.append(self.value())
            count_start = self._last_tag_start
            self.varint()
            parts.append(self.data[count_start : self.pos])
        finally:
            self._object_id = previous
        return _Seq(start, self.pos, parts)

    def array_buffer(self, tag: SerializationTag, *, start: int) -> _Node:
        object_id = self.new_object(start)
        if tag is _TAG.kArrayBuffer:
            self.skip(self.varint())
        elif tag is _TAG.kResizableArrayBuffer:
            self.skip(self.varint())
            self.varint()
        elif tag in (_TAG.kSharedArrayBuffer, _TAG.kArrayBufferTransfer):
            self.varint()
            return _Raw(start, self.pos)
        else:
            self.throw(f"Unexpected array buffer tag {tag.name}")
        parts: list[bytes | _Node] = [self.data[start : self.pos]]
        if self.peek() == int(_TAG.kArrayBufferView):
            # Buffer views allocate their own reference ID.
            view_start = self.pos
            self.new_object(view_start)
            self.pos += 1  # consume the kArrayBufferView tag
            self.array_buffer_view_body()
            parts.append(_Raw(view_start, self.pos))
        return _Seq(start, self.pos, parts)

    def array_buffer_view_body(self) -> None:
        self.varint()  # view type
        self.varint()  # byte offset
        self.varint()  # byte length
        if self.version >= 14:
            self.varint()  # flags

    def primitive_object(self, tag: SerializationTag, *, start: int) -> _Node:
        if tag in (_TAG.kTrueObject, _TAG.kFalseObject):
            self.new_object(start)
            return _Raw(start, self.pos)
        if tag is _TAG.kNumberObject:
            self.new_object(start)
            self.skip(8)
            return _Raw(start, self.pos)
        if tag is _TAG.kBigIntObject:
            self.new_object(start)
            bitfield = self.varint()
            self.skip((bitfield >> 1) & 0x3FFFFFFF)
            return _Raw(start, self.pos)
        if tag is _TAG.kStringObject:
            self.string(self.tag(allowed=_PLAIN_STRING_TAGS))
            self.new_object(start)
            return _Raw(start, self.pos)
        self.throw(f"Unknown primitive object tag {tag.name}")

    def _varint_end(self, pos: int) -> int:
        _, end = _read_varint_at(self.data, pos)
        return end

    # -- errors ---------------------------------------------------------------

    def error_tag(self) -> SerializationErrorTag:
        self._error_tag_start = self.pos
        raw = self.varint()
        try:
            return SerializationErrorTag(raw)
        except ValueError:
            self.throw(f"Unknown error tag {raw}")

    def error_node(self, *, start: int) -> _ErrorNode:
        name = JSErrorName.Error
        etag = self.error_tag()
        if etag not in _ERROR_TAG_NAME_BY_TAG and etag is not SerializationErrorTag.End:
            error_name = _ERROR_NAME_BY_TAG.get(etag)
            if error_name is None:
                self.throw(f"Invalid Error name tag {etag.name}")
            name = error_name
            etag = self.error_tag()
        header = self.data[start : self._error_tag_start]

        # Object IDs are allocated after message and stack, immediately before
        # the cause -- matching decode.ReaderTagStream.read_js_error.
        node = _ErrorNode(
            start=start,
            header=header,
            fields=[],
            end=-1,
            root_index=self._root_index,
        )
        previous_node = self._error_node
        previous_object = self._object_id
        previous_error_object = self._error_object_id
        self._error_node = node
        self._object_id = None
        self._error_object_id = None
        fields: list[_ErrorField] = []
        try:
            while etag is not SerializationErrorTag.End:
                field_name = _ERROR_TAG_NAME_BY_TAG.get(etag)
                if field_name is None:
                    self.throw(f"Invalid Error field tag {etag.name}")
                tag_start = self._error_tag_start
                value_start = self.pos
                cause_is_null = False
                value_node: _Node
                semantic: object | None
                if field_name == "cause":
                    if self._error_object_id is None:
                        self._error_object_id = self.new_object(start)
                        node.object_id = self._error_object_id
                        self._object_id = self._error_object_id
                    if self.peek() == int(_TAG.kNull):
                        null_start = self.pos
                        self.pos += 1
                        value_node = _Raw(null_start, self.pos)
                        semantic = None
                        cause_is_null = True
                    else:
                        self._suppress_generic_reference = True
                        try:
                            value_node = self.value()
                        finally:
                            self._suppress_generic_reference = False
                        semantic = getattr(value_node, "target_id", None)
                        if isinstance(value_node, _Raw) and _starts_with_byte(
                            self.data, value_node, _TAG.kObjectReference
                        ):
                            target_id = _reference_target(self.data, value_node)
                            self.ref(
                                target_id=target_id,
                                source_position=value_node.start,
                                relation="error.cause",
                                source_id=self._error_object_id,
                                source_error_id=self._error_object_id,
                                source_is_error=True,
                            )
                            semantic = target_id
                        else:
                            target_id = self._object_id_by_start.get(value_node.start)
                            if target_id is not None:
                                self.ref(
                                    target_id=target_id,
                                    source_position=value_node.start,
                                    relation="error.cause",
                                    source_id=self._error_object_id,
                                    source_error_id=self._error_object_id,
                                    source_is_error=True,
                                )
                                semantic = target_id
                else:
                    value_node = self.value()
                    semantic = _text_of(self.data, value_node)

                fields.append(
                    _ErrorField(
                        name=field_name,
                        tag=etag,
                        start=tag_start,
                        value_start=value_start,
                        value_end=self.pos,
                        value=value_node,
                        semantic=semantic,
                        cause_is_null=cause_is_null,
                        prefix=self.data[tag_start:value_start],
                    )
                )
                etag = self.error_tag()
        finally:
            self._error_node = previous_node
            self._object_id = previous_object
            self._error_object_id = previous_error_object

        if etag is not SerializationErrorTag.End:
            self.throw(f"Expected End error tag, found {etag.name}")

        if node.object_id is None:
            # No cause field: the decoder records the Error after stack.
            node.object_id = self.new_object(start)
        node.fields = fields
        node.end = self.pos
        node.name = name
        self.errors[node.object_id] = node
        return node


def _assign_entries(parser: _Parser) -> None:
    entries: list[_Node] = []
    next_entry = 0
    for root in parser.roots:
        if isinstance(root, _Seq) and root.kind in (
            _TAG.kBeginDenseJSArray,
            _TAG.kBeginSparseJSArray,
        ):
            # Top-level arrays are archive transports: each element is its own
            # dependent item in the prompt's sense.
            for item in root.items:
                _mark_entry(item, next_entry)
                entries.append(item)
                next_entry += 1
        else:
            _mark_entry(root, next_entry)
            entries.append(root)
            next_entry += 1
    parser.entries = entries


def _mark_entry(node: _Node, entry_index: int) -> None:
    node.entry_index = entry_index
    if isinstance(node, _Seq):
        for part in node.parts:
            if isinstance(part, _Node):
                _mark_entry(part, entry_index)
    elif isinstance(node, _ErrorNode):
        for field in node.fields:
            _mark_entry(field.value, entry_index)


def _starts_with_byte(data: ReadableBinary, node: _Node, tag: SerializationTag) -> bool:
    return node.start < len(data) and int(data[node.start]) == int(tag)


def _reference_target(data: ReadableBinary, node: _Node) -> int:
    value, _ = _read_varint_at(data, node.start + 1)
    return value


def _text_of(data: bytes, node: _Node) -> str | None:
    if not isinstance(node, _Raw):
        return None
    raw = data[node.start : node.end]
    if not raw or raw[0] not in _PLAIN_STRING_TAGS:
        return None
    length, pos = _read_varint_at(raw, 1)
    body = raw[pos : pos + length]
    try:
        if raw[0] == _TAG.kUtf8String:
            return body.decode("utf-8")
        if raw[0] == _TAG.kOneByteString:
            return body.decode("latin1")
        if raw[0] == _TAG.kTwoByteString:
            return body.decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    return None


def _parse(raw: bytes) -> _Parser:
    parser = _Parser(raw)
    parser.parse()
    _assign_entries(parser)
    return parser


def _build_references(parser: _Parser) -> tuple[ReferenceRecord, ...]:
    records: list[ReferenceRecord] = []
    for draft in parser.references:
        target_error = (
            parser.errors.get(draft.target_id)
            if draft.target_id in parser.errors
            else None
        )
        records.append(
            ReferenceRecord(
                source_id=draft.source_id,
                source_error_id=draft.source_error_id,
                source_position=draft.source_position,
                relation=draft.relation,
                target_id=draft.target_id,
                target_error_id=target_error.object_id if target_error else None,
                target_position=target_error.start if target_error else None,
                explicit=True,
                resolved=draft.target_id < parser.next_object_id,
                source_is_error=draft.source_is_error,
                source_root_index=draft.source_root_index,
                target_root_index=parser._root_by_object_id.get(draft.target_id),
            )
        )
    return tuple(records)


def _pending_error_ids(
    errors: Mapping[int, _ErrorNode], references: Sequence[ReferenceRecord]
) -> set[int]:
    deps: dict[int, set[int]] = {object_id: set() for object_id in errors}
    unresolved: set[int] = set()
    for ref in references:
        if ref.relation != "error.cause" or ref.source_error_id is None:
            continue
        if ref.target_error_id is not None:
            deps.setdefault(ref.source_error_id, set()).add(ref.target_error_id)
        elif not ref.resolved:
            # A cause reference to an ID that was never allocated cannot prove
            # any legal target.
            unresolved.add(ref.source_error_id)

    reverse: dict[int, set[int]] = {}
    for source, targets in deps.items():
        for target in targets:
            reverse.setdefault(target, set()).add(source)

    pending: set[int] = set()
    queue = list(unresolved)
    while queue:
        error_id = queue.pop()
        if error_id in pending:
            continue
        pending.add(error_id)
        queue.extend(reverse.get(error_id, ()))

    changed = True
    while changed:
        changed = False
        for source, targets in deps.items():
            if source not in pending and targets & pending:
                pending.add(source)
                changed = True
    return pending


def _field_slices(node: _ErrorNode) -> tuple[FieldSlice, ...]:
    return tuple(
        FieldSlice(
            name=field.name,
            tag=field.tag,
            offset=field.start,
            end=field.value_end,
            value_offset=field.value_start,
            value_end=field.value_end,
        )
        for field in node.fields
    )


def _error_record(
    node: _ErrorNode,
    *,
    status: Literal["converted", "unchanged", "pending"],
    reason: str | None,
) -> ErrorRecord:
    fields = _field_slices(node)
    if status == "converted":
        stack = next((f for f in fields if f.name == "stack"), None)
        cause = next((f for f in fields if f.name == "cause"), None)
        if stack is not None and cause is not None:
            ordered = list(fields)
            si, ci = ordered.index(stack), ordered.index(cause)
            ordered[si], ordered[ci] = ordered[ci], ordered[si]
            new_fields = tuple(ordered)
        else:
            new_fields = fields
    else:
        new_fields = fields

    return ErrorRecord(
        serialized_id=node.object_id if node.object_id is not None else -1,
        position=node.start,
        end=node.end,
        name=str(node.name),
        message=_message_of(node),
        fields=fields,
        field_order=node.field_order,
        has_message="message" in node.field_order,
        has_stack="stack" in node.field_order,
        has_cause="cause" in node.field_order,
        cause_is_null=node.field("cause").cause_is_null if node.field("cause") else False,
        stack_is_empty=(
            isinstance(node.field("stack").semantic, str) and node.field("stack").semantic == ""
            if node.field("stack")
            else False
        ),
        cause_target_id=(
            node.field("cause").semantic
            if node.field("cause") and isinstance(node.field("cause").semantic, int)
            else None
        ),
        status=status,
        reason=reason,
        root_indexes=(node.entry_index,) if node.entry_index >= 0 else (node.root_index,),
        original_field_order=node.field_order,
        new_field_order=tuple(f.name for f in new_fields),
    )


def _message_of(node: _ErrorNode) -> str | None:
    field = node.field("message")
    if field is None or not isinstance(field.semantic, str):
        return None
    return field.semantic


def convert_archive(data: ReadableBinary | Buffer, /) -> ConversionResult:
    """Convert legacy-order Error records to the current field order.

    Parameters
    ----------
    data
        One complete V8-serialized document (for example the output of
        ``v8.serialize()`` or :func:`v8serialize.dumps`).

    Returns
    -------
    :
        The converted document and a report of each original Error, its
        original field order, its formal reference edges, and the actual byte
        ranges changed.
    """
    raw = bytes(data if isinstance(data, bytes) else get_buffer(data))
    parser = _parse(raw)
    references = _build_references(parser)
    pending = _pending_error_ids(parser.errors, references)

    # A converted Error's entry is only withheld when the unresolved evidence is
    # in its own dependent component. Determine which top-level entries contain
    # pending errors via the Error nodes and cause dependencies.
    pending_entries = {
        parser.errors[oid].entry_index
        for oid in pending
        if oid in parser.errors and parser.errors[oid].entry_index >= 0
    }

    errors: list[ErrorRecord] = []
    for object_id in sorted(parser.errors):
        node = parser.errors[object_id]
        if node.entry_index in pending_entries:
            errors.append(
                _error_record(
                    node,
                    status="pending",
                    reason=(
                        "cannot prove a cause reference; this dependent entry is "
                        "withheld"
                    ),
                )
            )
        elif node.needs_conversion:
            errors.append(
                _error_record(
                    node,
                    status="converted",
                    reason="stack occurred after cause; moved stack before cause",
                )
            )
        else:
            errors.append(_error_record(node, status="unchanged", reason=None))

    writer = _Writer(parser, pending_entries)
    writer.write_bytes(raw[: parser.header_end])
    # Root records are per top-level archive entry, not necessarily per
    # top-level document value: a top-level array is the archive transport.
    for node in parser.roots:
        node.write(writer, reorder=True)

    root_reports: list[RootRecord] = []
    for entry in parser.entries:
        entry_errors = [
            e
            for e in errors
            if e.position >= entry.start and e.end <= entry.end
        ]
        statuses = {e.status for e in entry_errors}
        if "pending" in statuses:
            root_status: Literal["converted", "unchanged", "pending"] = "pending"
        elif "converted" in statuses:
            root_status = "converted"
        else:
            root_status = "unchanged"
        root_reports.append(
            RootRecord(
                index=entry.entry_index,
                position=entry.out_start,
                end=entry.out_end,
                kind="entry",
                error_ids=tuple(e.serialized_id for e in entry_errors),
                status=root_status,
                reason=(
                    "dependent entry contains an unprovable cause reference"
                    if root_status == "pending"
                    else None
                ),
            )
        )

    edits = _edits_from_writer(parser, errors, writer)
    return ConversionResult(
        data=bytes(writer.out),
        input_data=raw,
        errors=tuple(errors),
        references=references,
        edits=edits,
        roots=tuple(root_reports),
        version=parser.version,
        pending_error_ids=tuple(
            e.serialized_id for e in errors if e.status == "pending"
        ),
        changed_error_ids=tuple(
            e.serialized_id for e in errors if e.status == "converted"
        ),
    )


def _edits_from_writer(
    parser: _Parser, errors: Sequence[ErrorRecord], writer: _Writer
) -> tuple[ErrorEdit, ...]:
    edits: list[ErrorEdit] = []
    for error in errors:
        if error.status != "converted":
            continue
        node = parser.errors[error.serialized_id]
        if node.out_start < 0 or node.out_end < 0:
            continue
        new_fields = tuple(
            FieldSlice(
                name=field.name,
                tag=field.tag,
                offset=field.out_start,
                end=field.out_value_end,
                value_offset=field.out_value_start,
                value_end=field.out_value_end,
            )
            for field in node.ordered_fields()
        )
        edits.append(
            ErrorEdit(
                original_error_id=error.serialized_id,
                original_position=node.start,
                original_end=node.end,
                new_position=node.out_start,
                new_end=node.out_end,
                original_field_order=node.field_order,
                new_field_order=tuple(f.name for f in new_fields),
                fields=error.fields,
                new_fields=new_fields,
            )
        )
    return tuple(edits)


def convert_errors(data: ReadableBinary | Buffer, /) -> ConversionResult:
    """Alias for :func:`convert_archive`."""
    return convert_archive(data)


def migrate_errors(data: ReadableBinary | Buffer, /) -> ConversionResult:
    """Alias for :func:`convert_archive`."""
    return convert_archive(data)


def convert_legacy_errors(data: ReadableBinary | Buffer, /) -> ConversionResult:
    """Alias for :func:`convert_archive`."""
    return convert_archive(data)


def find_legacy_errors(data: ReadableBinary | Buffer, /) -> tuple[ErrorRecord, ...]:
    """Return Errors with ``stack`` after ``cause`` in the input."""
    return tuple(e for e in convert_archive(data).errors if e.status == "converted")


def read_error_field_orders(
    data: ReadableBinary | Buffer, /
) -> tuple[tuple[int, int, tuple[str, ...]], ...]:
    """Read each Error's original byte position, object ID and field order.

    This is the byte-level evidence used by the conversion report. It does not
    modify the data and accepts both field orders.
    """
    raw = bytes(data if isinstance(data, bytes) else get_buffer(data))
    parser = _parse(raw)
    return tuple(
        (
            node.start,
            node.object_id if node.object_id is not None else -1,
            node.field_order,
        )
        for node in sorted(parser.errors.values(), key=lambda n: n.start)
    )


def validate_new_error_order(data: ReadableBinary | Buffer, /) -> None:
    """Check that every Error satisfies the new receiver's field order."""
    result = convert_archive(data)
    for error in result.errors:
        if error.status == "converted":
            raise NewReceiverV8SerializeError(
                f"Error {error.serialized_id} at position {error.position} has "
                f"stack after cause: {error.original_field_order}"
            )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m v8serialize.convert",
        description="Convert legacy V8-serialized Error field order.",
    )
    parser.add_argument("input", type=Path, help="Input V8-serialized archive")
    parser.add_argument("-o", "--output", type=Path, help="Converted archive path")
    parser.add_argument("--report", type=Path, help="JSON conversion report path")
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Check the new field order without writing converted data",
    )
    args = parser.parse_args(argv)

    data = args.input.read_bytes()
    try:
        result = convert_archive(data)
    except ConvertV8SerializeError as e:
        print(str(e), file=sys.stderr)
        return 2

    if args.validate_only:
        if result.pending_error_ids or result.changed_error_ids:
            print(
                f"pending={list(result.pending_error_ids)} "
                f"legacy={list(result.changed_error_ids)}",
                file=sys.stderr,
            )
            return 1
        return 0

    if args.output:
        args.output.write_bytes(result.data)
    else:
        sys.stdout.buffer.write(result.data)

    if args.report:
        args.report.write_text(
            json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
