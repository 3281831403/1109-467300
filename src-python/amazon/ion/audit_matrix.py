"""Type and presence matrices for annotated Ion receipt fields.

An audit receiver is given a list of field paths that it is allowed to inspect.  This
module walks an Ion stream for those paths only and reports, for every occurrence it
finds, the original Ion type, the original annotation sequence, the position in the
receipt, and whether the occurrence is absent, a typed null, an empty container, or a
value.

The reader is driven with events; requested paths are matched against a small trie and
containers that are not on a requested path are skipped with ``SKIP`` rather than being
materialized.  A named list or struct is also not expanded: only the presence, the
declared type, and (when it was walked) the number of direct children are kept.

Detection annotations
---------------------

Values whose annotations begin with ``audit::v2::`` belong to the new audit pass.  Because
``audit::v2::`` is written in Ion as two annotations, the rule is applied to the *ordered*
annotation sequence: the first two annotation texts must be exactly ``audit`` and ``v2``.
``v2::audit::`` therefore does not qualify.  Annotation order is never normalized, so the
original sequence remains inspectable on every entry.

Duplicates
----------

Structs are multimaps.  A receipt may contain the same field more than once, and those
occurrences must not be collapsed::

    {
      measures: audit::v2::null.list,
      measures: v2::audit::[],
      measures: audit::v2::[]
    }

produces one row for ``measures`` with three entries in source order.  The first
entry that qualifies for the new audit pass is the row's ``selected`` entry; every later
occurrence, including later qualifying ones and original-flow occurrences, remains in
``row.entries`` at its original position for the auditor.  No later occurrence overwrites
an earlier one.

Example
-------

>>> from amazon.ion.audit_matrix import audit_matrix
>>> data = '''{ header: {id: "A"}, measures: audit::v2::null.list,
...            measures: v2::audit::[], measures: audit::v2::[] }'''
>>> matrix = audit_matrix(data, ["header.id", "measures", "trailer"])
>>> matrix.row("measures").presence
<Presence.NULL: 'null'>
>>> len(matrix.row("measures").entries)
3

The matrix's rows follow the original struct order for fields that occur in the receipt.
Fields that never occur follow in the caller's declaration order.  Use
``audit_matrices`` for a stream containing more than one top-level struct.
"""

from __future__ import annotations

import io
import os
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from .core import IonEventType, IonType, Timestamp
from .exceptions import IonException
from .reader import NEXT_EVENT, SKIP_EVENT, blocking_reader
from .reader_binary import binary_reader
from .reader_managed import managed_reader
from .reader_text import text_reader
from .symbols import SymbolToken

__all__ = [
    "Presence",
    "AuditEntry",
    "AuditRow",
    "AuditMatrix",
    "audit_matrix",
    "audit_matrix_file",
    "audit_matrices",
    "matrix_for_value",
    "build_audit_matrix",
    "load_audit_matrix",
    "type_presence_matrix",
]

_IVM = b"\xe0\x01\x00\xea"


class Presence(Enum):
    """How a requested field or sub-field appears in a receipt."""

    ABSENT = "absent"
    """Nothing was reported for the path."""

    NULL = "null"
    """An explicit typed or untyped null was reported; ``ion_type`` carries the declaration."""

    EMPTY = "empty"
    """An empty list, s-expression, or struct was reported."""

    VALUE = "value"
    """A scalar or a non-empty container was reported."""


def _path_text(path: Sequence[str]) -> str:
    return ".".join(path)


def _normalise_path(field: Union[str, Sequence[str]]) -> Tuple[str, ...]:
    if isinstance(field, str):
        path = tuple(field.split("."))
        if not path or any(not segment for segment in path):
            raise ValueError("A field path must contain non-empty segments: %r" % (field,))
        return path
    if isinstance(field, (tuple, list)):
        path = tuple(field)
        if not path:
            raise ValueError("A field path must contain at least one segment.")
        if not all(isinstance(segment, str) for segment in path):
            raise TypeError("Field path segments must be strings: %r" % (field,))
        return path
    raise TypeError("Field paths must be strings or sequences of strings: %r" % (field,))


def _symbol_text(token: Any) -> Optional[str]:
    if token is None or isinstance(token, str):
        return token
    return getattr(token, "text", None)


def _is_audit_v2(annotation_texts: Sequence[Optional[str]]) -> bool:
    # The prompt's prefix is two annotations in exactly this order.  A single quoted
    # symbol whose text happens to contain "::" is intentionally not treated as the
    # prefix, because that would make the ordering check meaningless.
    return (
        len(annotation_texts) >= 2
        and annotation_texts[0] == "audit"
        and annotation_texts[1] == "v2"
    )


def _value_key(value: Any) -> Any:
    """A comparable, implementation-neutral key for a raw reader value."""
    if value is None:
        return None
    if isinstance(value, SymbolToken):
        return ("symbol", value.text)
    if isinstance(value, bytes):
        return ("bytes", value)
    if isinstance(value, Decimal):
        return ("decimal", str(value))
    if isinstance(value, Timestamp):
        return ("timestamp", repr(value))
    if isinstance(value, float):
        import math

        if math.isnan(value):
            return ("float", "nan")
    if isinstance(value, (bool, int, float, str)):
        return (type(value).__name__, value)
    return ("repr", repr(value))


@dataclass(frozen=True)
class AuditEntry:
    """One actual occurrence of a requested field path."""

    path: Tuple[str, ...]
    field_name: Optional[str]
    position: Tuple[int, ...]
    """Occurrence indices from the receipt root through the containing structs."""
    ion_type: Optional[IonType]
    presence: Presence
    annotations: Tuple[Optional[str], ...] = ()
    """Annotation texts in the order read.  ``None`` is an unresolved symbol text."""
    annotation_tokens: Tuple[Any, ...] = ()
    """The original annotation tokens, preserving symbol IDs and import locations."""
    is_audit_v2: bool = False
    value: Any = None
    """The raw reader value for scalars; ``None`` for nulls and containers."""
    value_type: Optional[str] = None
    has_children: Optional[bool] = None
    child_count: Optional[int] = None
    """Direct child count when known.  ``None`` when a non-empty container was skipped."""

    @property
    def path_text(self) -> str:
        return _path_text(self.path)

    @property
    def type(self) -> Optional[IonType]:
        """Alias for :attr:`ion_type`."""
        return self.ion_type

    @property
    def is_null(self) -> bool:
        return self.presence is Presence.NULL

    @property
    def is_empty(self) -> bool:
        return self.presence is Presence.EMPTY

    @property
    def has_value(self) -> bool:
        return self.presence is Presence.VALUE

    @property
    def source_order(self) -> Tuple[int, ...]:
        return self.position

    def to_dict(self, include_value: bool = False) -> Dict[str, Any]:
        result = {
            "path": list(self.path),
            "path_text": self.path_text,
            "field_name": self.field_name,
            "position": list(self.position),
            "ion_type": None if self.ion_type is None else self.ion_type.name,
            "presence": self.presence.value,
            "annotations": list(self.annotations),
            "is_audit_v2": self.is_audit_v2,
            "value_type": self.value_type,
            "has_children": self.has_children,
            "child_count": self.child_count,
        }
        if include_value:
            result["value"] = None if self.value is None else repr(self.value)
        return result


@dataclass(frozen=True)
class AuditRow:
    """All occurrences of one requested field path, in original source order."""

    path: Tuple[str, ...]
    entries: Tuple[AuditEntry, ...]
    selected: Optional[AuditEntry]
    """The first occurrence that qualifies for the new audit pass, if any."""
    implicit: bool = False
    """True when the row was added as context for a missing child of a null struct."""

    @property
    def path_text(self) -> str:
        return _path_text(self.path)

    @property
    def others(self) -> Tuple[AuditEntry, ...]:
        """Entries other than the selected one, still in original source order."""
        return tuple(entry for entry in self.entries if entry is not self.selected)

    @property
    def remaining(self) -> Tuple[AuditEntry, ...]:
        """Alias for :attr:`others`."""
        return self.others

    @property
    def occurrences(self) -> Tuple[AuditEntry, ...]:
        """Alias for :attr:`entries`."""
        return self.entries

    @property
    def selected_index(self) -> Optional[int]:
        for index, entry in enumerate(self.entries):
            if entry is self.selected:
                return index
        return None

    @property
    def values(self) -> Tuple[Any, ...]:
        return tuple(entry.value for entry in self.entries)

    @property
    def first(self) -> Optional[AuditEntry]:
        return self.entries[0] if self.entries else None

    @property
    def last(self) -> Optional[AuditEntry]:
        return self.entries[-1] if self.entries else None

    @property
    def audit_entries(self) -> Tuple[AuditEntry, ...]:
        return tuple(entry for entry in self.entries if entry.is_audit_v2)

    @property
    def presence(self) -> Presence:
        if self.selected is not None:
            return self.selected.presence
        if self.entries:
            return self.entries[0].presence
        return Presence.ABSENT

    @property
    def ion_types(self) -> Tuple[Optional[IonType], ...]:
        return tuple(entry.ion_type for entry in self.entries)

    @property
    def is_absent(self) -> bool:
        return not self.entries

    @property
    def is_null(self) -> bool:
        return self.presence is Presence.NULL

    @property
    def is_empty(self) -> bool:
        return self.presence is Presence.EMPTY

    @property
    def has_value(self) -> bool:
        return self.presence is Presence.VALUE

    def to_dict(self, include_value: bool = False) -> Dict[str, Any]:
        return {
            "path": list(self.path),
            "path_text": self.path_text,
            "presence": self.presence.value,
            "selected": None if self.selected is None else self.selected.to_dict(include_value),
            "entries": [entry.to_dict(include_value) for entry in self.entries],
        }

    def render(self) -> str:
        """A compact, human-readable line for this row."""
        occurrences = ", ".join(entry.presence.value for entry in self.entries)
        if not occurrences:
            occurrences = "none"
        types = ", ".join(
            entry.ion_type.name if entry.ion_type is not None else "untyped"
            for entry in self.entries
        )
        if not types:
            types = "-"
        return "%-24s %-7s %-18s %d [%s]" % (
            self.path_text,
            self.presence.value,
            types,
            len(self.entries),
            occurrences,
        )


@dataclass(frozen=True)
class AuditMatrix:
    """The type and presence matrix for one top-level receipt struct."""

    field_paths: Tuple[Tuple[str, ...], ...]
    rows: Tuple[AuditRow, ...]
    document_index: int = 0
    annotations: Tuple[Optional[str], ...] = ()
    annotation_tokens: Tuple[Any, ...] = ()

    @property
    def fields(self) -> Tuple[str, ...]:
        return tuple(_path_text(path) for path in self.field_paths)

    def row(self, field: Union[str, Sequence[str]]) -> AuditRow:
        path = _normalise_path(field)
        for row in self.rows:
            if row.path == path:
                return row
        raise KeyError(field)

    def get(self, field: Union[str, Sequence[str]], default: Any = None) -> Any:
        try:
            return self.row(field)
        except KeyError:
            return default

    def __iter__(self) -> Iterator[AuditRow]:
        return iter(self.rows)

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, item: Union[int, slice, str, Sequence[str]]) -> Any:
        if isinstance(item, (int, slice)):
            return self.rows[item]
        return self.row(item)

    def to_dict(self, include_value: bool = False) -> Dict[str, Any]:
        return {
            "document_index": self.document_index,
            "fields": list(self.fields),
            "annotations": list(self.annotations),
            "rows": [row.to_dict(include_value) for row in self.rows],
        }

    as_dict = to_dict

    def render(self) -> str:
        """Render the matrix as a fixed-width text report."""
        header = "%-24s %-7s %-18s %s" % ("field", "presence", "ion_type", "occurrences")
        return "\n".join([header] + [row.render() for row in self.rows])

    def comparison_key(self) -> Tuple[Any, ...]:
        """A key that treats text and semantically equal binary Ion the same way."""
        rows = []
        for row in self.rows:
            entries = []
            for entry in row.entries:
                entries.append(
                    (
                        entry.path,
                        entry.position,
                        None if entry.ion_type is None else entry.ion_type.name,
                        entry.presence.value,
                        entry.annotations,
                        entry.is_audit_v2,
                        entry.value_type,
                        entry.has_children,
                        entry.child_count,
                        _value_key(entry.value),
                    )
                )
            rows.append((row.path, tuple(entries)))
        return (self.annotations, tuple(rows))


class _Node:
    __slots__ = ("children", "path")

    def __init__(self, path: Tuple[str, ...]) -> None:
        self.children: Dict[Optional[str], "_Node"] = {}
        self.path = path


def _build_trie(paths: Sequence[Tuple[str, ...]]) -> _Node:
    root = _Node(())
    for path in paths:
        node = root
        for segment in path:
            node = node.children.setdefault(segment, _Node(node.path + (segment,)))
    return root


class _MatrixBuilder:
    def __init__(self, paths: Sequence[Tuple[str, ...]]) -> None:
        # Keep caller declaration order for absent rows and for the fields list.
        self.paths = tuple(dict.fromkeys(paths))
        self.requested = set(self.paths)
        self.root = _build_trie(self.paths)
        self.entries: Dict[Tuple[str, ...], List[AuditEntry]] = {
            path: [] for path in self.paths
        }
        self.container_positions: Dict[Tuple[str, ...], Tuple[int, ...]] = {}
        self.container_child_counts: Dict[Tuple[str, ...], int] = {}
        self.implicit_paths: List[Tuple[str, ...]] = []
        self.doc_annotations: Tuple[Optional[str], ...] = ()
        self.doc_annotation_tokens: Tuple[Any, ...] = ()

    def _record_implicit(self, path: Tuple[str, ...]) -> None:
        if path not in self.entries:
            self.entries[path] = []
            self.implicit_paths.append(path)
        return None

    def read_document(self, reader: Any, start_event: Any) -> None:
        if start_event.event_type is not IonEventType.CONTAINER_START:
            raise IonException(
                "An audit receipt must be a top-level struct, got %s."
                % (start_event.event_type,)
            )
        if start_event.ion_type is not IonType.STRUCT:
            raise IonException(
                "An audit receipt must be a top-level struct, got %s."
                % (start_event.ion_type,)
            )
        tokens = tuple(start_event.annotations or ())
        self.doc_annotation_tokens = tokens
        self.doc_annotations = tuple(_symbol_text(token) for token in tokens)
        self._walk_struct(reader, (), (), self.root)

    def _walk_struct(
        self,
        reader: Any,
        path: Tuple[str, ...],
        parent_position: Tuple[int, ...],
        node: _Node,
    ) -> int:
        count = 0
        event = reader.send(NEXT_EVENT)
        while event.event_type is not IonEventType.CONTAINER_END:
            if (
                event.event_type is not IonEventType.SCALAR
                and event.event_type is not IonEventType.CONTAINER_START
            ):
                raise IonException(
                    "Unexpected event while reading an audit struct: %r" % (event,)
                )

            field = _symbol_text(event.field_name)
            index = count
            count += 1
            child_path = path + (field,)
            child_position = parent_position + (index,)
            child_node = node.children.get(field)
            record = child_path in self.requested
            if child_node is not None and event.event_type is IonEventType.CONTAINER_START:
                # Remember where a parent container sat, so a requested child that
                # never appeared can still be placed near its parent in source order.
                self.container_positions[child_path] = child_position
            # A requested path may pass through a typed null struct.  A null.struct has
            # a declared type but no object, so record the parent before letting the
            # child path report ABSENT.
            explain_parent = (
                child_node is not None
                and bool(child_node.children)
                and event.ion_type is IonType.STRUCT
                and event.value is None
            )

            if event.event_type is IonEventType.SCALAR:
                if record or (explain_parent and event.value is None):
                    if explain_parent and not record and event.value is None:
                        self._record_implicit(child_path)
                    self._record_scalar(child_path, field, child_position, event)
                event = reader.send(NEXT_EVENT)
                continue

            descend = child_node is not None and bool(child_node.children)
            if event.ion_type is IonType.STRUCT and descend:
                child_count = self._walk_struct(
                    reader, child_path, child_position, child_node
                )
                has_children = child_count > 0
                self.container_child_counts[child_path] = child_count
            elif record or child_node is not None:
                child_count, has_children = self._scan_container(reader, event)
            else:
                reader.send(SKIP_EVENT)
                event = reader.send(NEXT_EVENT)
                continue

            if record:
                self._record_container(
                    child_path,
                    field,
                    child_position,
                    event,
                    child_count,
                    has_children,
                )
            event = reader.send(NEXT_EVENT)
        return count

    def _scan_container(self, reader: Any, start_event: Any) -> Tuple[Optional[int], bool]:
        """Consume a container while distinguishing empty from non-empty without expanding it.

        The first child is inspected.  If it is the container end, the container is empty.
        Otherwise the remaining children are skipped one open child container at a time
        until the original container's end event arrives.
        """
        depth = start_event.depth
        event = reader.send(NEXT_EVENT)
        if event.event_type is IonEventType.CONTAINER_END and event.depth == depth:
            return 0, False
        while not (
            event.event_type is IonEventType.CONTAINER_END and event.depth == depth
        ):
            event = reader.send(SKIP_EVENT)
        return None, True

    def _record_scalar(
        self,
        path: Tuple[str, ...],
        field: Optional[str],
        position: Tuple[int, ...],
        event: Any,
    ) -> None:
        tokens = tuple(event.annotations or ())
        texts = tuple(_symbol_text(token) for token in tokens)
        value = event.value
        if value is None:
            presence = Presence.NULL
            value_type = None
        else:
            presence = Presence.VALUE
            value_type = type(value).__name__
        self.entries[path].append(
            AuditEntry(
                path=path,
                field_name=field,
                position=position,
                ion_type=event.ion_type,
                presence=presence,
                annotations=texts,
                annotation_tokens=tokens,
                is_audit_v2=_is_audit_v2(texts),
                value=value,
                value_type=value_type,
            )
        )

    def _record_container(
        self,
        path: Tuple[str, ...],
        field: Optional[str],
        position: Tuple[int, ...],
        start_event: Any,
        child_count: Optional[int],
        has_children: bool,
    ) -> None:
        tokens = tuple(start_event.annotations or ())
        texts = tuple(_symbol_text(token) for token in tokens)
        self.entries[path].append(
            AuditEntry(
                path=path,
                field_name=field,
                position=position,
                ion_type=start_event.ion_type,
                presence=Presence.VALUE if has_children else Presence.EMPTY,
                annotations=texts,
                annotation_tokens=tokens,
                is_audit_v2=_is_audit_v2(texts),
                has_children=has_children,
                child_count=child_count,
            )
        )

    def build(self, document_index: int = 0) -> AuditMatrix:
        ordering: List[Tuple[Tuple[Any, ...], AuditRow]] = []
        order_of: Dict[Tuple[str, ...], int] = {
            path: order for order, path in enumerate(self.paths)
        }
        for path in self.implicit_paths:
            order_of.setdefault(path, len(order_of))
        for path, order in order_of.items():
            entries = tuple(self.entries[path])
            selected = next((entry for entry in entries if entry.is_audit_v2), None)
            row = AuditRow(
                path=path,
                entries=entries,
                selected=selected,
                implicit=path not in self.requested,
            )
            if entries:
                ordering.append(((0, entries[0].position, len(path), order), row))
            else:
                anchor = self._anchor_for(path)
                offset = self._absent_offset(path)
                if anchor is not None:
                    ordering.append(
                        ((0, anchor + (offset,), len(path), order), row)
                    )
                else:
                    ordering.append(((1, (), len(path), order), row))

        # Original struct order first.  A parent path sorts before its children because
        # its position tuple is shorter.  An absent child is anchored at the nearest
        # container that was actually walked.  Fields with no witness follow in caller
        # declaration order, so "not reported" remains visible.
        ordering.sort(key=lambda item: item[0])
        rows = [row for _, row in ordering]
        return AuditMatrix(
            field_paths=self.paths,
            rows=tuple(rows),
            document_index=document_index,
            annotations=self.doc_annotations,
            annotation_tokens=self.doc_annotation_tokens,
        )

    def _anchor_for(self, path: Tuple[str, ...]) -> Optional[Tuple[int, ...]]:
        for length in range(len(path) - 1, 0, -1):
            prefix = path[:length]
            position = self.container_positions.get(prefix)
            if position is not None:
                return position
        return None

    def _absent_offset(self, path: Tuple[str, ...]) -> int:
        """Where a missing child would have sat among its parent's actual children."""
        for length in range(len(path) - 1, 0, -1):
            parent = path[:length]
            count = self.container_child_counts.get(parent)
            if count is not None:
                return count
        return 0


def _looks_binary(data: bytes) -> bool:
    return data[:4] == _IVM


class _SourceReader:
    def __init__(self, source: Any, binary: Optional[bool], catalog: Any) -> None:
        self._owned = None
        self._catalog = catalog
        self._source = source
        self._binary = binary
        # "unicode" means a text reader over str data; "text" means a byte-oriented
        # text reader over bytes; "binary" means the binary reader.
        self._mode = "unicode"

        if isinstance(source, str):
            if binary is True:
                raise IonException("Text input cannot be read as binary Ion.")
            self._mode = "unicode"
        elif isinstance(source, bytes):
            if binary is None:
                self._mode = "binary" if _looks_binary(source) else "text"
            else:
                self._mode = "binary" if binary else "text"
        elif isinstance(source, os.PathLike):
            self._owned = open(source, "rb")
            head = self._owned.read(4)
            self._owned.seek(0)
            if binary is None:
                self._mode = "binary" if _looks_binary(head) else "text"
            else:
                self._mode = "binary" if binary else "text"
        elif hasattr(source, "read"):
            if binary is True:
                self._mode = "binary"
            elif binary is False:
                self._mode = "unicode" if isinstance(source, io.TextIOBase) else "text"
            else:
                if isinstance(source, io.TextIOBase):
                    self._mode = "unicode"
                else:
                    try:
                        position = source.tell()
                        head = source.read(4)
                        source.seek(position)
                    except (AttributeError, OSError, ValueError):
                        head = None
                    if isinstance(head, str):
                        self._mode = "unicode"
                    elif isinstance(head, (bytes, bytearray)):
                        self._mode = "binary" if _looks_binary(bytes(head)) else "text"
                    else:
                        self._mode = "unicode"
        else:
            raise TypeError(
                "Expected Ion text, bytes, a path, or a readable stream: %r" % (source,)
            )

    def __enter__(self) -> Any:
        if isinstance(self._source, str):
            fp = io.StringIO(self._source)
        elif isinstance(self._source, bytes):
            fp = io.BytesIO(self._source)
        elif self._owned is not None:
            fp = self._owned
        else:
            fp = self._source

        if self._mode == "unicode":
            raw = text_reader(is_unicode=True)
        elif self._mode == "binary":
            raw = binary_reader()
        else:
            # Byte-oriented text Ion.
            raw = text_reader()

        self._reader = blocking_reader(managed_reader(raw, self._catalog), fp)
        return self._reader

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._owned is not None:
            self._owned.close()


def _normalise_fields(fields: Iterable[Union[str, Sequence[str]]]) -> Tuple[Tuple[str, ...], ...]:
    if isinstance(fields, (str, bytes)) or not isinstance(fields, Iterable):
        raise TypeError("fields must be an iterable of field paths.")
    paths = tuple(_normalise_path(field) for field in fields)
    if not paths:
        raise ValueError("At least one field path is required.")
    return tuple(dict.fromkeys(paths))


def audit_matrix(
    source: Any,
    fields: Iterable[Union[str, Sequence[str]]],
    *,
    binary: Optional[bool] = None,
    catalog: Any = None,
) -> AuditMatrix:
    """Read one top-level struct and return its audit matrix.

    Args:
        source: Ion text (``str``), Ion bytes (``bytes``), a ``os.PathLike`` path, or a
            readable file-like object.  Text and binary are detected for bytes, paths,
            and binary streams; pass ``binary=True``/``False`` to force a reader.
        fields: Iterable of field paths.  A path is a string split on ``.`` or a tuple
            of literal segment names.  Use a tuple when a field name itself contains a
            dot.
        binary: Optional reader override.
        catalog: Optional symbol table catalog for ``managed_reader``.

    Returns:
        AuditMatrix: Rows for every requested path.  Rows that occur follow the original
        struct order; rows that never occur follow in declaration order.

    Raises:
        IonException: If the stream is empty, contains more than one top-level value,
            or the top-level value is not a struct.
    """
    paths = _normalise_fields(fields)
    builder = _MatrixBuilder(paths)
    with _SourceReader(source, binary, catalog) as reader:
        event = reader.send(NEXT_EVENT)
        if event.event_type is IonEventType.STREAM_END:
            raise IonException("The stream contained no audit receipt.")
        if (
            event.event_type is not IonEventType.CONTAINER_START
            or event.ion_type is not IonType.STRUCT
        ):
            raise IonException("An audit receipt must be a single top-level struct.")
        builder.read_document(reader, event)
        event = reader.send(NEXT_EVENT)
        if event.event_type is not IonEventType.STREAM_END:
            raise IonException(
                "The stream contained more than one top-level value; "
                "use audit_matrices for a stream of receipts."
            )
    return builder.build(0)


def audit_matrix_file(
    path: Union[str, os.PathLike],
    fields: Iterable[Union[str, Sequence[str]]],
    *,
    binary: Optional[bool] = None,
    catalog: Any = None,
) -> AuditMatrix:
    """Read an audit matrix from a path."""
    with open(path, "rb") as fp:
        return audit_matrix(fp, fields, binary=binary, catalog=catalog)


def audit_matrices(
    source: Any,
    fields: Iterable[Union[str, Sequence[str]]],
    *,
    binary: Optional[bool] = None,
    catalog: Any = None,
) -> List[AuditMatrix]:
    """Read every top-level struct in a stream as its own audit matrix."""
    paths = _normalise_fields(fields)
    result: List[AuditMatrix] = []
    with _SourceReader(source, binary, catalog) as reader:
        event = reader.send(NEXT_EVENT)
        index = 0
        while event.event_type is not IonEventType.STREAM_END:
            if (
                event.event_type is not IonEventType.CONTAINER_START
                or event.ion_type is not IonType.STRUCT
            ):
                raise IonException(
                    "Top-level value %d is not a struct; an audit receipt must be a struct."
                    % (index,)
                )
            builder = _MatrixBuilder(paths)
            builder.read_document(reader, event)
            result.append(builder.build(index))
            index += 1
            event = reader.send(NEXT_EVENT)
    return result


def matrix_for_value(
    value: Any,
    fields: Iterable[Union[str, Sequence[str]]],
) -> AuditMatrix:
    """Build a matrix from an already-loaded Ion value without re-reading a stream.

    This is a convenience for callers that already hold simpleion values.  It cannot
    distinguish a field that did not appear from a field that appeared with an implicit
    absent value beyond the loaded object, and it cannot recover the original position
    of an overwritten duplicate for plain Python dicts.  Use :func:`audit_matrix` when
    duplicates, annotation order, or exact source order matter.
    """
    paths = _normalise_fields(fields)
    entries: Dict[Tuple[str, ...], List[AuditEntry]] = {path: [] for path in paths}
    container_positions: Dict[Tuple[str, ...], Tuple[int, ...]] = {}
    container_child_counts: Dict[Tuple[str, ...], int] = {}

    def walk(node: Any, path: Tuple[str, ...], position: Tuple[int, ...]) -> None:
        if not _is_struct_like(node):
            return
        for index, (field, child) in enumerate(_iter_struct_items(node)):
            child_path = path + (field,)
            child_position = position + (index,)
            matched = [p for p in paths if p[: len(child_path)] == child_path]
            if any(p == child_path for p in paths):
                entries[child_path].append(
                    _entry_from_value(child_path, field, child_position, child)
                )
            if isinstance(child, (list, tuple, dict)) and not _is_null(child):
                container_positions[child_path] = child_position
                if isinstance(child, dict):
                    container_child_counts[child_path] = len(child)
            if matched and _is_struct_like(child):
                walk(child, child_path, child_position)

    walk(value, (), ())
    builder = _ValueBackedBuilder(paths, entries, container_positions, container_child_counts)
    return builder.build(0)


def _is_null(value: Any) -> bool:
    from .simple_types import is_null

    return is_null(value)


def _is_struct_like(value: Any) -> bool:
    return hasattr(value, "items") and not _is_null(value)


def _iter_struct_items(value: Any) -> Iterable[Tuple[str, Any]]:
    iterator = getattr(value, "iteritems", None)
    if callable(iterator):
        for key, item in iterator():
            yield key, item
    else:
        for key, item in value.items():
            yield key, item


def _entry_from_value(
    path: Tuple[str, ...], field: str, position: Tuple[int, ...], value: Any
) -> AuditEntry:
    ion_type = getattr(value, "ion_type", None)
    tokens = tuple(getattr(value, "ion_annotations", ()) or ())
    texts = tuple(_symbol_text(token) for token in tokens)
    if _is_null(value):
        presence = Presence.NULL
        value_type = None
        raw_value = None
    elif isinstance(value, (list, tuple, dict)) and len(value) == 0:
        presence = Presence.EMPTY
        value_type = type(value).__name__
        raw_value = None
    else:
        presence = Presence.VALUE
        value_type = type(value).__name__
        raw_value = value
    return AuditEntry(
        path=path,
        field_name=field,
        position=position,
        ion_type=ion_type,
        presence=presence,
        annotations=texts,
        annotation_tokens=tokens,
        is_audit_v2=_is_audit_v2(texts),
        value=raw_value,
        value_type=value_type,
        has_children=(len(value) > 0) if isinstance(value, (list, tuple, dict)) else None,
        child_count=len(value) if isinstance(value, (list, tuple, dict)) else None,
    )


class _ValueBackedBuilder(_MatrixBuilder):
    """A builder fed from an already-loaded value rather than reader events."""

    def __init__(
        self,
        paths: Sequence[Tuple[str, ...]],
        entries: Dict[Tuple[str, ...], List[AuditEntry]],
        container_positions: Dict[Tuple[str, ...], Tuple[int, ...]],
        container_child_counts: Dict[Tuple[str, ...], int],
    ) -> None:
        super().__init__(paths)
        self.entries = entries
        self.container_positions = container_positions
        self.container_child_counts = container_child_counts


def build_audit_matrix(
    source: Any,
    fields: Iterable[Union[str, Sequence[str]]],
    *,
    binary: Optional[bool] = None,
    catalog: Any = None,
) -> AuditMatrix:
    """Alias for :func:`audit_matrix`."""
    return audit_matrix(source, fields, binary=binary, catalog=catalog)


def load_audit_matrix(
    source: Any,
    fields: Iterable[Union[str, Sequence[str]]],
    *,
    binary: Optional[bool] = None,
    catalog: Any = None,
) -> AuditMatrix:
    """Alias for :func:`audit_matrix`, named after ``simpleion.load``."""
    return audit_matrix(source, fields, binary=binary, catalog=catalog)


# The matrix answers both "what type was reported" and "was it actually supplied".  The
# longer alias is available for callers that prefer the descriptive name.
type_presence_matrix = audit_matrix
