"""Lazy, resumable pagination for JSONPath queries.

The pagination API is intentionally built on top of the existing ``find()``
semantics.  The concatenation of all pages for one document version is the
same sequence -- including duplicate matches -- that ``find()`` returns for
that version.

A receipt is a small, JSON-serializable checkpoint.  It records the query,
the source version, and a cursor that can be restored in another process.
The cursor stores paths and integer positions rather than Python objects, so
restoring it rebuilds matches with their real parent contexts by walking only
the ancestors that are still needed.
"""

from __future__ import annotations

import hashlib
import json
import os
import typing as t

from jsonpath_ng import exceptions
from jsonpath_ng.jsonpath import AutoIdForDatum
from jsonpath_ng.jsonpath import Child
from jsonpath_ng.jsonpath import DatumInContext
from jsonpath_ng.jsonpath import Descendants
from jsonpath_ng.jsonpath import Fields
from jsonpath_ng.jsonpath import Index
from jsonpath_ng.jsonpath import JSONPath
from jsonpath_ng.jsonpath import Root
from jsonpath_ng.jsonpath import Slice
from jsonpath_ng.jsonpath import This
from jsonpath_ng.jsonpath import Wildcard
from jsonpath_ng.jsonpath import auto_id_field

PathSegment: t.TypeAlias = tuple[str, t.Any]
PathState: t.TypeAlias = tuple[PathSegment, ...]

_FORMAT = "jsonpath-ng.page-receipt"
_FORMAT_VERSION = 1


# ---------------------------------------------------------------------------
# Source handling
# ---------------------------------------------------------------------------


class VersionedSource:
    """A small archive-like source of named document versions.

    The source remembers a *current* version (the "normal path" that callers
    might use), but :meth:`open` can always open a pinned version instead.
    This is what lets a receipt created against ``G1`` continue to read
    ``G1`` even after the archive's current version has moved on to ``G2``.
    """

    def __init__(
        self,
        versions: t.Mapping[str, t.Any],
        current: str | None = None,
    ) -> None:
        self.versions = dict(versions)
        if current is None:
            try:
                current = next(reversed(self.versions))
            except StopIteration:
                current = None
        self.current = current

    @property
    def version(self) -> str | None:
        return self.current

    def open(self, version: str | None = None) -> t.Any:
        selected = self.current if version is None else version
        if selected is None:
            raise exceptions.SourceUnavailableError("No source version is available.")
        try:
            return self.versions[selected]
        except KeyError:
            raise exceptions.SourceUnavailableError(
                f"The source version {selected!r} is not available."
            ) from None

    load = open

    def __getitem__(self, version: str) -> t.Any:
        return self.open(version)


ArchiveSource = VersionedSource


class _SourceView:
    """The resolved data and source identity used for one page."""

    def __init__(
        self,
        data: t.Any,
        version: str | None = None,
        fingerprint: str | None = None,
    ) -> None:
        self.data = data
        self.version = version
        self.fingerprint = fingerprint


def _source_version(source: t.Any) -> str | None:
    for attribute in (
        "version",
        "version_id",
        "current",
        "current_version",
        "id",
        "generation",
        "revision",
    ):
        version = getattr(source, attribute, None)
        if version is not None and not callable(version):
            return str(version)
    return None


def _source_fingerprint(source: t.Any) -> str | None:
    fingerprint = getattr(source, "fingerprint", None)
    if fingerprint is None:
        fingerprint = getattr(source, "checksum", None)
    if fingerprint is None:
        fingerprint = getattr(source, "digest", None)
    if fingerprint is None:
        fingerprint = getattr(source, "hash", None)
    return None if fingerprint is None or callable(fingerprint) else str(fingerprint)


def _read_path(path: str | os.PathLike[str]) -> t.Any:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read()
    except OSError as exc:
        raise exceptions.SourceUnavailableError(
            f"The original JSON document could not be opened: {exc}"
        ) from exc


def _decode_document(text: str) -> t.Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise exceptions.SourceUnavailableError(
            f"The original JSON document is not valid JSON: {exc}"
        ) from exc


def _document_fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _data_fingerprint(data: t.Any) -> str:
    """Fingerprint in-memory JSON data so a reordered document is detectable."""

    try:
        text = json.dumps(
            data,
            sort_keys=False,
            ensure_ascii=False,
            separators=(",", ":"),
            default=repr,
        )
    except (TypeError, ValueError):
        text = repr(data)
    return _document_fingerprint(text)


def _normalize_source_data(data: t.Any) -> t.Any:
    """Accept raw data, JSON text, JSON bytes, or a file-like object."""

    if isinstance(data, DatumInContext):
        return data.value
    if isinstance(data, (str, bytes, bytearray)):
        try:
            return _decode_document(
                data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else data
            )
        except exceptions.SourceUnavailableError:
            return data
    reader = getattr(data, "read", None)
    if callable(reader):
        try:
            text = reader()
        except Exception as exc:
            raise exceptions.SourceUnavailableError(
                f"The original JSON document could not be opened: {exc}"
            ) from exc
        try:
            return _decode_document(text)
        except exceptions.SourceUnavailableError:
            return text
    return data


def _normalize_source_reference(data: t.Any) -> t.Any:
    """Follow a file handle or path returned by a versioned source."""

    if isinstance(data, DatumInContext):
        return data.value
    if isinstance(data, (str, os.PathLike)) and not isinstance(data, dict):
        if isinstance(data, str) and data.lstrip().startswith(("{", "[")):
            return _decode_document(data)
        return _open_source(data).data
    reader = getattr(data, "read", None)
    if callable(reader):
        return _normalize_source_data(data)
    return data


def _open_source(
    source: t.Any,
    *,
    version: str | None = None,
    fingerprint: str | None = None,
) -> _SourceView:
    """Resolve *source* to data, using *version* as a pinned version.

    Supported sources are raw JSON values, filesystem paths, versioned source
    objects (with ``open()``/``load()``/``read()``), source callables, and
    objects with a ``data`` attribute.

    Text read from a path is fingerprinted before it is decoded, so a receipt
    can detect a different document (or an in-place change to the same file)
    even when the two documents contain the same values in another order.
    """

    if isinstance(source, _SourceView):
        return source

    if isinstance(source, (str, os.PathLike)) and not isinstance(source, dict):
        if isinstance(source, str):
            stripped = source.lstrip()
            if stripped.startswith(("{", "[")) and not os.path.exists(source):
                return _SourceView(
                    _decode_document(source),
                    version=version,
                    fingerprint=(
                        fingerprint
                        if fingerprint is not None
                        else _document_fingerprint(source)
                    ),
                )
        text = _read_path(source)
        return _SourceView(
            _decode_document(text),
            version=version,
            fingerprint=fingerprint
            if fingerprint is not None
            else _document_fingerprint(text),
        )

    if version is not None and isinstance(source, t.Mapping) and version in source:
        data = _normalize_source_data(source[version])
        return _SourceView(
            data,
            version=version,
            fingerprint=(
                fingerprint if fingerprint is not None else _data_fingerprint(data)
            ),
        )

    reported_version = _source_version(source)
    reported_fingerprint = _source_fingerprint(source)
    if fingerprint is not None:
        reported_fingerprint = fingerprint

    opener = getattr(source, "open", None)
    if callable(opener):
        try:
            data = opener(version)
        except TypeError:
            try:
                data = opener()
            except Exception as exc:
                raise exceptions.SourceUnavailableError(
                    f"The original JSON document could not be opened: {exc}"
                ) from exc
        except Exception as exc:
            raise exceptions.SourceUnavailableError(
                f"The original JSON document could not be opened: {exc}"
            ) from exc
        if version is not None:
            reported_version = version
        return _SourceView(
            _normalize_source_reference(data), reported_version, reported_fingerprint
        )

    loader = getattr(source, "load", None)
    if callable(loader):
        try:
            data = loader(version)
        except TypeError:
            try:
                data = loader()
            except Exception as exc:
                raise exceptions.SourceUnavailableError(
                    f"The original JSON document could not be opened: {exc}"
                ) from exc
        except Exception as exc:
            raise exceptions.SourceUnavailableError(
                f"The original JSON document could not be opened: {exc}"
            ) from exc
        if version is not None:
            reported_version = version
        return _SourceView(
            _normalize_source_reference(data), reported_version, reported_fingerprint
        )

    reader = getattr(source, "read", None)
    if callable(reader) and not isinstance(source, t.Mapping):
        try:
            text = reader()
        except Exception as exc:
            raise exceptions.SourceUnavailableError(
                f"The original JSON document could not be opened: {exc}"
            ) from exc
        if isinstance(text, (bytes, bytearray)):
            text = text.decode("utf-8")
        return _SourceView(
            _decode_document(text),
            reported_version,
            reported_fingerprint
            if reported_fingerprint is not None
            else _document_fingerprint(text),
        )

    if callable(source):
        try:
            data = source(version)
        except TypeError:
            try:
                data = source()
            except Exception as exc:
                raise exceptions.SourceUnavailableError(
                    f"The original JSON document could not be opened: {exc}"
                ) from exc
        except Exception as exc:
            raise exceptions.SourceUnavailableError(
                f"The original JSON document could not be opened: {exc}"
            ) from exc
        return _SourceView(
            _normalize_source_reference(data),
            version or reported_version,
            reported_fingerprint,
        )

    if hasattr(source, "data"):
        return _SourceView(
            _normalize_source_data(source.data),
            reported_version,
            reported_fingerprint,
        )

    return _SourceView(
        _normalize_source_data(source),
        version or reported_version,
        reported_fingerprint,
    )


# ---------------------------------------------------------------------------
# Paths, witnesses, and source identity
# ---------------------------------------------------------------------------


def _segments_of(datum: DatumInContext) -> PathState:
    """Return the path from the root to *datum* as serializable segments."""

    segments: list[PathSegment] = []
    current = datum
    seen: set[int] = set()
    while current.context is not None:
        if id(current) in seen:  # pragma: no cover - defensive
            raise exceptions.CursorMismatchError("The cursor path contains a cycle.")
        seen.add(id(current))
        path = current.path
        if isinstance(path, Fields) and len(path.fields) == 1:
            segments.append(("field", path.fields[0]))
        elif isinstance(path, Index) and len(path.indices) == 1:
            segments.append(("index", path.indices[0]))
        else:
            raise exceptions.CursorMismatchError(
                "The query position cannot be represented by a stable path."
            )
        current = current.context
    segments.reverse()
    return tuple(segments)


def _path_to_state(path: PathState) -> list[list[t.Any]]:
    return [[kind, key] for kind, key in path]


def _path_from_state(state: t.Iterable[t.Iterable[t.Any]]) -> PathState:
    parts = []
    for item in state:
        values = list(item)
        parts.append((str(values[0]), values[1]))
    return tuple(parts)


def _resolve(root: t.Any, path: PathState) -> DatumInContext:
    """Rebuild the real parent context for a serialized path."""

    datum = DatumInContext(root, path=Root(), context=None)
    for kind, key in path:
        try:
            value = datum.value[key]
        except (KeyError, IndexError, TypeError) as exc:
            raise exceptions.CursorMismatchError(
                "The cursor no longer fits the original JSON document."
            ) from exc
        if kind == "field":
            segment_path: JSONPath = Fields._compliant_constructor(key)
        else:
            segment_path = Index(key)
        datum = DatumInContext(value, path=segment_path, context=datum)
    return datum


def _shallow_descriptor(value: t.Any) -> list[t.Any]:
    """Return a small descriptor that detects changes near a cursor.

    This deliberately avoids walking nested values.  A page boundary should
    not cause the whole document to be read just to decide whether a receipt
    is still usable.  Container descriptors record shape and member order,
    and include scalar member values; nested containers are summarized only
    by their type and size.
    """

    if value is None or isinstance(value, (bool, int, float, str)):
        return [type(value).__name__, value]
    if isinstance(value, (list, tuple)):
        return ["list", len(value)]
    if isinstance(value, dict):
        members: list[list[t.Any]] = []
        for key, member in value.items():
            key_repr = [type(key).__name__, key if isinstance(key, str) else repr(key)]
            if member is None or isinstance(member, (bool, int, float, str)):
                members.append([key_repr, type(member).__name__, member])
            elif isinstance(member, (list, tuple)):
                members.append([key_repr, "list", len(member)])
            elif isinstance(member, dict):
                members.append([key_repr, "dict", len(member)])
            else:
                members.append([key_repr, type(member).__name__, repr(member)[:100]])
        return ["dict", members]
    return [type(value).__name__, repr(value)[:100]]


def _witness(value: t.Any) -> str:
    return json.dumps(_shallow_descriptor(value), sort_keys=True, default=repr)


def _check_witness(value: t.Any, expected: str | None) -> None:
    if expected is not None and _witness(value) != expected:
        raise exceptions.CursorMismatchError(
            "The JSON document changed at the cursor position."
        )


# ---------------------------------------------------------------------------
# Cursor implementations
# ---------------------------------------------------------------------------


class _Cursor:
    def next(self) -> DatumInContext | None:
        raise NotImplementedError()

    def dump(self) -> dict[str, t.Any]:
        raise NotImplementedError()


class _RootCursor(_Cursor):
    def __init__(
        self,
        expr: JSONPath,
        root: t.Any,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.expr = expr
        self.root = root
        self.done = False if state is None else bool(state.get("done", False))

    def next(self) -> DatumInContext | None:
        if self.done:
            return None
        self.done = True
        return DatumInContext(self.root, path=Root(), context=None)

    def dump(self) -> dict[str, t.Any]:
        return {"kind": "root", "done": self.done}


class _ThisCursor(_Cursor):
    def __init__(
        self,
        expr: JSONPath,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.root = root
        self.base = base
        self.done = False if state is None else bool(state.get("done", False))
        self._base_datum: DatumInContext | None = None
        self._witness = None if state is None else state.get("witness")

    def _base(self) -> DatumInContext:
        if self._base_datum is None:
            self._base_datum = _resolve(self.root, self.base)
            _check_witness(self._base_datum.value, self._witness)
        return self._base_datum

    def next(self) -> DatumInContext | None:
        if self.done:
            return None
        self.done = True
        if not self.base:
            # `This.find()` returns a datum whose path is `This()` at the root.
            return DatumInContext(self.root, path=This(), context=None)
        return self._base()

    def dump(self) -> dict[str, t.Any]:
        return {
            "kind": "this",
            "base": _path_to_state(self.base),
            "done": self.done,
            "witness": self._witness
            if self._witness is not None
            else _witness(self._base().value),
        }


class _FieldsCursor(_Cursor):
    def __init__(
        self,
        expr: Fields,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.expr = expr
        self.root = root
        self.base = base
        self.pos = 0 if state is None else int(state.get("pos", 0))
        self._base_datum: DatumInContext | None = None
        self._witness = None if state is None else state.get("witness")
        self._fields: tuple[str, ...] | None = None

    def _base(self) -> DatumInContext:
        if self._base_datum is None:
            self._base_datum = _resolve(self.root, self.base)
            _check_witness(self._base_datum.value, self._witness)
        return self._base_datum

    def _get_fields(self, datum: DatumInContext) -> tuple[str, ...]:
        if self._fields is None:
            self._fields = self.expr.reified_fields(datum)
        return self._fields

    def next(self) -> DatumInContext | None:
        datum = self._base()
        if self.expr._deprecated_wildcard_use and isinstance(
            datum.value, (list, tuple)
        ):
            if self.pos >= len(datum.value):
                return None
            index = self.pos
            self.pos += 1
            return DatumInContext(datum.value[index], path=Index(index), context=datum)

        fields = self._get_fields(datum)
        while self.pos < len(fields):
            field = fields[self.pos]
            self.pos += 1
            match = self.expr.get_field_datum(datum, field, False)
            if match is not None:
                return match
        return None

    def dump(self) -> dict[str, t.Any]:
        datum = self._base()
        return {
            "kind": "fields",
            "base": _path_to_state(self.base),
            "pos": self.pos,
            "witness": self._witness
            if self._witness is not None
            else _witness(datum.value),
        }


class _IndexCursor(_Cursor):
    def __init__(
        self,
        expr: Index,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.expr = expr
        self.root = root
        self.base = base
        self.pos = 0 if state is None else int(state.get("pos", 0))
        self._base_datum: DatumInContext | None = None
        self._witness = None if state is None else state.get("witness")

    def _base(self) -> DatumInContext:
        if self._base_datum is None:
            self._base_datum = _resolve(self.root, self.base)
            _check_witness(self._base_datum.value, self._witness)
        return self._base_datum

    def next(self) -> DatumInContext | None:
        datum = self._base()
        if not isinstance(datum.value, (list, tuple)):
            return None
        while self.pos < len(self.expr.indices):
            index = self.expr.indices[self.pos]
            self.pos += 1
            if datum.value and -len(datum.value) <= index < len(datum.value):
                return DatumInContext(
                    datum.value[index], path=Index(index), context=datum
                )
        return None

    def dump(self) -> dict[str, t.Any]:
        datum = self._base()
        return {
            "kind": "index",
            "base": _path_to_state(self.base),
            "pos": self.pos,
            "witness": self._witness
            if self._witness is not None
            else _witness(datum.value),
        }


class _SliceCursor(_Cursor):
    def __init__(
        self,
        expr: Slice,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.expr = expr
        self.root = root
        self.base = base
        self.pos = 0 if state is None else int(state.get("pos", 0))
        self._base_datum: DatumInContext | None = None
        self._witness = None if state is None else state.get("witness")

    def _base(self) -> DatumInContext:
        if self._base_datum is None:
            self._base_datum = _resolve(self.root, self.base)
            _check_witness(self._base_datum.value, self._witness)
        return self._base_datum

    def next(self) -> DatumInContext | None:
        datum = self._base()
        if self.expr._deprecated_wildcard_use and isinstance(datum.value, dict):
            keys = list(datum.value.keys())
            if self.pos >= len(keys):
                return None
            key = keys[self.pos]
            self.pos += 1
            return DatumInContext(
                datum.value[key],
                path=Fields._compliant_constructor(key),
                context=datum,
            )
        if not isinstance(datum.value, (list, tuple)):
            return None
        if self.expr.step == 0:
            return None
        positions = range(0, len(datum.value))[
            self.expr.start : self.expr.end : self.expr.step
        ]
        if self.pos >= len(positions):
            return None
        index = positions[self.pos]
        self.pos += 1
        return DatumInContext(datum.value[index], path=Index(index), context=datum)

    def dump(self) -> dict[str, t.Any]:
        datum = self._base()
        return {
            "kind": "slice",
            "base": _path_to_state(self.base),
            "pos": self.pos,
            "witness": self._witness
            if self._witness is not None
            else _witness(datum.value),
        }


class _WildcardCursor(_Cursor):
    def __init__(
        self,
        expr: Wildcard,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.root = root
        self.base = base
        self.pos = 0 if state is None else int(state.get("pos", 0))
        self._base_datum: DatumInContext | None = None
        self._witness = None if state is None else state.get("witness")

    def _base(self) -> DatumInContext:
        if self._base_datum is None:
            self._base_datum = _resolve(self.root, self.base)
            _check_witness(self._base_datum.value, self._witness)
        return self._base_datum

    def next(self) -> DatumInContext | None:
        datum = self._base()
        if isinstance(datum.value, (list, tuple)):
            if self.pos >= len(datum.value):
                return None
            index = self.pos
            self.pos += 1
            return DatumInContext(datum.value[index], path=Index(index), context=datum)
        if not isinstance(datum.value, dict):
            return None
        keys = list(datum.value.keys())
        if auto_id_field is not None:
            keys = keys + [auto_id_field]
        while self.pos < len(keys):
            key = keys[self.pos]
            self.pos += 1
            match = Fields.get_field_datum(datum, key, False)
            if match is not None:
                return match
        return None

    def dump(self) -> dict[str, t.Any]:
        datum = self._base()
        return {
            "kind": "wildcard",
            "base": _path_to_state(self.base),
            "pos": self.pos,
            "witness": self._witness
            if self._witness is not None
            else _witness(datum.value),
        }


class _ChildCursor(_Cursor):
    def __init__(
        self,
        expr: Child,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.expr = expr
        self.root = root
        self.base = base
        self.phase = "left" if state is None else str(state.get("phase", "left"))
        left_state = None if state is None else state.get("left")
        self.left = _make_cursor(expr.left, root, base, left_state)
        self.right: _Cursor | None = None
        self.right_base: PathState | None = None
        if state is not None and state.get("right") is not None:
            self.right_base = _path_from_state(state["right_base"])
            self.right = _make_cursor(
                expr.right, root, self.right_base, state.get("right")
            )
            self.phase = "right"

    def next(self) -> DatumInContext | None:
        while True:
            if self.phase == "right" and self.right is not None:
                match = self.right.next()
                if match is not None:
                    return match
                self.right = None
                self.right_base = None
                self.phase = "left"
            if self.phase == "done":
                return None
            left_match = self.left.next()
            if left_match is None:
                self.phase = "done"
                return None
            if isinstance(left_match, AutoIdForDatum):
                # Extra special case: auto ids do not have children,
                # so cut it off right now rather than auto id the auto id.
                continue
            self.right_base = _segments_of(left_match)
            self.right = _make_cursor(self.expr.right, self.root, self.right_base)
            self.phase = "right"

    def dump(self) -> dict[str, t.Any]:
        return {
            "kind": "child",
            "base": _path_to_state(self.base),
            "phase": self.phase,
            "left": self.left.dump(),
            "right_base": (
                _path_to_state(self.right_base) if self.right_base is not None else None
            ),
            "right": self.right.dump() if self.right is not None else None,
        }


def _child_segment_at(value: t.Any, position: int) -> PathSegment | None:
    """Return the segment for the child at *position*, without reading it."""

    if isinstance(value, (list, tuple)):
        if position < len(value):
            return ("index", position)
        return None
    if isinstance(value, dict):
        for index, key in enumerate(value.keys()):
            if index == position:
                return ("field", key)
        return None
    return None


def _child_count(value: t.Any) -> int:
    if isinstance(value, (list, tuple, dict)):
        return len(value)
    return 0


class _DescendantsCursor(_Cursor):
    def __init__(
        self,
        expr: Descendants,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.expr = expr
        self.root = root
        self.base = base
        left_state = None if state is None else state.get("left")
        self.left = _make_cursor(expr.left, root, base, left_state)
        self.stack: list[dict[str, t.Any]] = []
        self.done = False if state is None else bool(state.get("done", False))
        if state is not None:
            for frame_state in state.get("stack", []):
                frame: dict[str, t.Any] = {
                    "path": _path_from_state(frame_state["path"]),
                    "child_pos": int(frame_state.get("child_pos", 0)),
                    "child_total": frame_state.get("child_total"),
                    "right": None,
                    "right_done": bool(frame_state.get("right_done", False)),
                    "witness": frame_state.get("witness"),
                }
                if frame["child_total"] is not None:
                    frame["child_total"] = int(frame["child_total"])
                if frame_state.get("right") is not None:
                    frame["right"] = _make_cursor(
                        expr.right,
                        root,
                        frame["path"],
                        frame_state["right"],
                    )
                self.stack.append(frame)

    def _new_frame(self, path: PathState) -> dict[str, t.Any]:
        return {
            "path": path,
            "child_pos": 0,
            "child_total": None,
            "right": None,
            "right_done": False,
            "witness": None,
        }

    def _frame_datum(self, frame: dict[str, t.Any]) -> DatumInContext:
        datum = _resolve(self.root, frame["path"])
        _check_witness(datum.value, frame["witness"])
        return datum

    def next(self) -> DatumInContext | None:
        while not self.done:
            if not self.stack:
                left_match = self.left.next()
                if left_match is None:
                    self.done = True
                    return None
                self.stack.append(self._new_frame(_segments_of(left_match)))
                continue

            frame = self.stack[-1]

            if not frame["right_done"]:
                if frame["right"] is None:
                    datum = self._frame_datum(frame)
                    frame["witness"] = _witness(datum.value)
                    frame["right"] = _make_cursor(
                        self.expr.right, self.root, frame["path"]
                    )
                match = t.cast(DatumInContext | None, frame["right"].next())
                if match is not None:
                    return match
                frame["right"] = None
                frame["right_done"] = True

            if (
                frame["child_total"] is not None
                and frame["child_pos"] >= frame["child_total"]
            ):
                self.stack.pop()
                continue

            datum = self._frame_datum(frame)
            if frame["child_total"] is None:
                frame["child_total"] = _child_count(datum.value)
            if frame["child_pos"] < frame["child_total"]:
                child_segment = _child_segment_at(datum.value, frame["child_pos"])
                assert child_segment is not None
                frame["child_pos"] += 1
                self.stack.append(self._new_frame(frame["path"] + (child_segment,)))
                continue

            self.stack.pop()
        return None

    def dump(self) -> dict[str, t.Any]:
        frames: list[dict[str, t.Any]] = []
        for frame in self.stack:
            child_total = frame["child_total"]
            witness = frame["witness"]
            if witness is None or child_total is None:
                datum = self._frame_datum(frame)
                if witness is None:
                    witness = _witness(datum.value)
                    frame["witness"] = witness
                if child_total is None:
                    child_total = _child_count(datum.value)
                    frame["child_total"] = child_total
            frames.append(
                {
                    "path": _path_to_state(frame["path"]),
                    "child_pos": frame["child_pos"],
                    "child_total": child_total,
                    "right_done": frame["right_done"],
                    "witness": witness,
                    "right": (
                        frame["right"].dump() if frame["right"] is not None else None
                    ),
                }
            )
        return {
            "kind": "descendants",
            "base": _path_to_state(self.base),
            "done": self.done,
            "left": self.left.dump(),
            "stack": frames,
        }


class _EagerCursor(_Cursor):
    """Fallback for query nodes that cannot be resumed lazily."""

    def __init__(
        self,
        expr: JSONPath,
        root: t.Any,
        base: PathState,
        state: dict[str, t.Any] | None = None,
    ) -> None:
        self.expr = expr
        self.root = root
        self.base = base
        self.offset = 0 if state is None else int(state.get("offset", 0))
        self._matches: list[DatumInContext] | None = None
        self._base_datum: DatumInContext | None = None
        self._witness = None if state is None else state.get("witness")
        self._done = False if state is None else bool(state.get("done", False))

    def _base(self) -> DatumInContext:
        if self._base_datum is None:
            self._base_datum = _resolve(self.root, self.base)
            _check_witness(self._base_datum.value, self._witness)
        return self._base_datum

    def _get_matches(self) -> list[DatumInContext]:
        if self._matches is not None:
            return self._matches
        found: t.Any = self.expr.find(self._base())
        if isinstance(found, list):
            self._matches = found
        else:
            self._matches = [found]
        return self._matches

    def next(self) -> DatumInContext | None:
        if self._done:
            return None
        matches = self._get_matches()
        if self.offset >= len(matches):
            self._done = True
            return None
        match = matches[self.offset]
        self.offset += 1
        return match

    def dump(self) -> dict[str, t.Any]:
        return {
            "kind": "eager",
            "base": _path_to_state(self.base),
            "offset": self.offset,
            "done": self._done,
            "witness": self._witness
            if self._witness is not None
            else _witness(self._base().value),
        }


_SUPPORTED_TYPES = (
    Root,
    This,
    Fields,
    Index,
    Slice,
    Wildcard,
    Child,
    Descendants,
)


def _make_cursor(
    expr: JSONPath,
    root: t.Any,
    base: PathState,
    state: dict[str, t.Any] | None = None,
) -> _Cursor:
    if isinstance(expr, Root):
        return _RootCursor(expr, root, state)
    if isinstance(expr, This):
        return _ThisCursor(expr, root, base, state)
    if isinstance(expr, Fields):
        return _FieldsCursor(expr, root, base, state)
    if isinstance(expr, Index):
        return _IndexCursor(expr, root, base, state)
    if isinstance(expr, Slice):
        return _SliceCursor(expr, root, base, state)
    if isinstance(expr, Wildcard):
        return _WildcardCursor(expr, root, base, state)
    if isinstance(expr, Child):
        return _ChildCursor(expr, root, base, state)
    if isinstance(expr, Descendants):
        return _DescendantsCursor(expr, root, base, state)
    return _EagerCursor(expr, root, base, state)


# ---------------------------------------------------------------------------
# Receipts and pages
# ---------------------------------------------------------------------------


def _as_expression(expression: JSONPath | str) -> JSONPath:
    if isinstance(expression, JSONPath):
        return expression
    from jsonpath_ng.parser import parse

    try:
        parsed: JSONPath = parse(expression)
        return parsed
    except Exception:
        from jsonpath_ng.ext.parser import parse as ext_parse

        parsed = ext_parse(expression)
        return parsed


def _expression_text(expression: JSONPath | str) -> str:
    """Return a stable, re-parseable spelling of the query."""

    if isinstance(expression, str):
        return expression
    return str(expression)


def _expression_matches(left: JSONPath, right: JSONPath) -> bool:
    return bool(left == right)


class PageReceipt(dict[str, t.Any]):
    """A JSON-serializable checkpoint for a paginated query."""

    def __init__(
        self,
        data: t.Mapping[str, t.Any] | None = None,
        *,
        expression: str | None = None,
        expression_repr: str | None = None,
        source_version: str | None = None,
        source_fingerprint: str | None = None,
        page_size: int | None = None,
        position: int = 0,
        done: bool = False,
        cursor: dict[str, t.Any] | None = None,
    ) -> None:
        super().__init__()
        if data:
            self.update(data)
        if expression is not None:
            self["expression"] = expression
        if expression_repr is not None:
            self["expression_repr"] = expression_repr
        if source_version is not None:
            self["source_version"] = source_version
        if source_fingerprint is not None:
            self["source_fingerprint"] = source_fingerprint
        if page_size is not None:
            self["page_size"] = page_size
        if cursor is not None or "cursor" not in self:
            self["cursor"] = cursor
        if position or "position" not in self:
            self["position"] = position
        if done or "done" not in self:
            self["done"] = done
        self.setdefault("format", _FORMAT)
        self.setdefault("format_version", _FORMAT_VERSION)

    @property
    def expression(self) -> str | None:
        return self.get("expression")

    @property
    def expression_repr(self) -> str | None:
        return self.get("expression_repr")

    @property
    def source_version(self) -> str | None:
        return self.get("source_version")

    @property
    def source_fingerprint(self) -> str | None:
        return self.get("source_fingerprint")

    @property
    def page_size(self) -> int | None:
        value = self.get("page_size")
        return None if value is None else int(value)

    @property
    def position(self) -> int:
        return int(self.get("position", 0))

    @property
    def done(self) -> bool:
        return bool(self.get("done", False))

    @property
    def cursor(self) -> dict[str, t.Any] | None:
        value = self.get("cursor")
        return value if isinstance(value, dict) else None

    @property
    def as_receipt(self) -> PageReceipt:
        return self

    @property
    def checkpoint(self) -> PageReceipt:
        return self

    @property
    def token(self) -> str:
        return self.to_json(sort_keys=True, separators=(",", ":"))

    @property
    def page_token(self) -> str:
        return self.token

    @classmethod
    def from_dict(cls, data: t.Mapping[str, t.Any]) -> PageReceipt:
        if not isinstance(data, t.Mapping):
            raise exceptions.InvalidReceiptError("The page receipt must be a mapping.")
        receipt = cls(data)
        if receipt.get("format") not in (None, _FORMAT):
            raise exceptions.InvalidReceiptError("Unknown page receipt format.")
        try:
            format_version = int(receipt.get("format_version", _FORMAT_VERSION))
        except (TypeError, ValueError) as exc:
            raise exceptions.InvalidReceiptError(
                "The page receipt has an invalid format version."
            ) from exc
        if format_version != _FORMAT_VERSION:
            raise exceptions.InvalidReceiptError(
                "The page receipt was written by an unsupported version."
            )
        if not isinstance(receipt.get("expression"), str):
            raise exceptions.InvalidReceiptError(
                "The page receipt does not contain a query expression."
            )
        if not receipt.done and not isinstance(receipt.cursor, dict):
            raise exceptions.InvalidReceiptError(
                "The page receipt does not contain a cursor."
            )
        return receipt

    @classmethod
    def from_json(cls, text: str | bytes) -> PageReceipt:
        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise exceptions.InvalidReceiptError(
                f"The page receipt is not valid JSON: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise exceptions.InvalidReceiptError(
                "The page receipt must be a JSON object."
            )
        return cls.from_dict(data)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> PageReceipt:
        try:
            with open(path, encoding="utf-8") as file:
                return cls.from_json(file.read())
        except exceptions.ReceiptError:
            raise
        except OSError as exc:
            raise exceptions.SourceUnavailableError(
                f"The page receipt could not be opened: {exc}"
            ) from exc

    @classmethod
    def read(cls, path: str | os.PathLike[str]) -> PageReceipt:
        return cls.load(path)

    def to_dict(self) -> dict[str, t.Any]:
        return dict(self)

    def to_json(self, **kwargs: t.Any) -> str:
        return json.dumps(self, **kwargs)

    def dumps(self, **kwargs: t.Any) -> str:
        return self.to_json(**kwargs)

    def save(self, path: str | os.PathLike[str], **kwargs: t.Any) -> None:
        try:
            with open(path, "w", encoding="utf-8") as file:
                file.write(self.to_json(**kwargs))
        except OSError as exc:
            raise exceptions.SourceUnavailableError(
                f"The page receipt could not be saved: {exc}"
            ) from exc

    def write(self, path: str | os.PathLike[str], **kwargs: t.Any) -> None:
        self.save(path, **kwargs)

    def resume(
        self,
        data: t.Any = None,
        expression: JSONPath | str | None = None,
        *,
        source: t.Any = None,
        page_size: int | None = None,
        version: str | None = None,
        **kwargs: t.Any,
    ) -> Page:
        selected_expression = expression if expression is not None else self.expression
        if selected_expression is None:
            raise exceptions.InvalidReceiptError("The receipt has no expression.")
        return find_page(
            selected_expression,
            data if source is None else source,
            page_size=page_size,
            receipt=self,
            version=version,
            **kwargs,
        )

    def __getattr__(self, name: str) -> t.Any:
        if name in self:
            return self[name]
        raise AttributeError(name)


class Page:
    """One batch of matches plus the receipt needed to continue."""

    def __init__(
        self,
        matches: list[DatumInContext],
        receipt: PageReceipt,
        *,
        expression: JSONPath | None = None,
    ) -> None:
        self.matches = matches
        self.receipt = receipt
        self.expression = expression

    @property
    def values(self) -> list[t.Any]:
        return [match.value for match in self.matches]

    @property
    def done(self) -> bool:
        return self.receipt.done

    @property
    def has_more(self) -> bool:
        return not self.done

    @property
    def next_receipt(self) -> PageReceipt:
        return self.receipt

    def resume(
        self,
        data: t.Any = None,
        expression: JSONPath | str | None = None,
        *,
        source: t.Any = None,
        page_size: int | None = None,
        **kwargs: t.Any,
    ) -> Page:
        return self.receipt.resume(
            data if source is None else source,
            expression,
            page_size=page_size,
            **kwargs,
        )

    def next_page(
        self,
        data: t.Any = None,
        expression: JSONPath | str | None = None,
        **kwargs: t.Any,
    ) -> Page:
        return self.resume(data, expression, **kwargs)

    @property
    def cursor(self) -> dict[str, t.Any] | None:
        return self.receipt.cursor

    @property
    def position(self) -> int:
        return self.receipt.position

    def __iter__(self) -> t.Iterator[DatumInContext]:
        return iter(self.matches)

    def __len__(self) -> int:
        return len(self.matches)

    def __getitem__(self, index: int) -> DatumInContext:
        return self.matches[index]

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(matches={self.matches!r}, "
            f"position={self.position}, done={self.done})"
        )


PageResult = Page


class Pager:
    """A stateful series of pages for one expression and source."""

    def __init__(
        self,
        expression: JSONPath | str,
        data: t.Any = None,
        page_size: int = 100,
        *,
        source: t.Any = None,
        version: str | None = None,
        fingerprint: str | None = None,
        page_size_alias: int | None = None,
    ) -> None:
        self.expression = _as_expression(expression)
        self.source = data if source is None else source
        if page_size_alias is not None:
            page_size = page_size_alias
        if int(page_size) < 1:
            raise ValueError("page_size must be a positive integer")
        self.page_size = int(page_size)
        self.version = version
        self.fingerprint = fingerprint
        self._receipt: PageReceipt | None = None

    def page(self) -> Page:
        if self._receipt is None:
            page = find_page(
                self.expression,
                self.source,
                page_size=self.page_size,
                version=self.version,
                fingerprint=self.fingerprint,
            )
        else:
            page = find_page(
                self.expression,
                self.source,
                page_size=self.page_size,
                receipt=self._receipt,
                version=self.version,
                fingerprint=self.fingerprint,
            )
        self._receipt = page.receipt
        return page

    next_page = page

    def __iter__(self) -> t.Iterator[Page]:
        while True:
            page = self.page()
            yield page
            if page.done:
                return

    def pages(self) -> t.Iterator[Page]:
        return iter(self)


PaginationCursor = Pager
Cursor = Pager


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _coerce_receipt(
    receipt: PageReceipt
    | t.Mapping[str, t.Any]
    | str
    | bytes
    | os.PathLike[str]
    | None,
) -> PageReceipt | None:
    if receipt is None:
        return None
    if isinstance(receipt, PageReceipt):
        return receipt
    if isinstance(receipt, (str, bytes)) and not isinstance(receipt, os.PathLike):
        return PageReceipt.from_json(receipt)
    if isinstance(receipt, os.PathLike):
        return PageReceipt.load(receipt)
    return PageReceipt.from_dict(receipt)


def _validate_receipt(
    receipt: PageReceipt,
    expression: JSONPath,
    view: _SourceView,
    version: str | None,
) -> None:
    receipt_expression = receipt.expression
    if receipt_expression is None:
        raise exceptions.InvalidReceiptError("The receipt has no expression.")
    try:
        receipt_path = _as_expression(receipt_expression)
    except Exception:
        receipt_path = None
    if receipt_path is not None:
        same_expression = _expression_matches(receipt_path, expression)
    else:
        same_expression = (
            receipt.expression_repr is not None
            and receipt.expression_repr == repr(expression)
        )
    if not same_expression:
        raise exceptions.QueryMismatchError(
            "The page receipt belongs to a different JSONPath expression."
        )

    receipt_version = receipt.source_version
    source_version = view.version if view.version is not None else version
    if version is not None and receipt_version is not None:
        if str(receipt_version) != str(version):
            raise exceptions.SourceMismatchError(
                "The page receipt belongs to a different source version."
            )
    if receipt_version is not None and source_version is not None:
        if str(receipt_version) != str(source_version):
            raise exceptions.SourceMismatchError(
                "The page receipt belongs to a different source version."
            )

    receipt_fingerprint = receipt.source_fingerprint
    source_fingerprint = view.fingerprint
    if receipt_fingerprint is not None and source_fingerprint is not None:
        if str(receipt_fingerprint) != str(source_fingerprint):
            raise exceptions.SourceMismatchError(
                "The page receipt belongs to a different source document."
            )


def _initial_cursor_state(expr: JSONPath, view: _SourceView) -> dict[str, t.Any]:
    root = view.data
    if isinstance(root, DatumInContext):
        root = root.value
    cursor = _make_cursor(expr, root, ())
    return cursor.dump()


def find_page(
    expression: JSONPath | str,
    data: t.Any = None,
    page_size: int | None = None,
    *,
    receipt: PageReceipt
    | t.Mapping[str, t.Any]
    | str
    | bytes
    | os.PathLike[str]
    | None = None,
    source: t.Any = None,
    version: str | None = None,
    fingerprint: str | None = None,
    limit: int | None = None,
    size: int | None = None,
    count: int | None = None,
    max_results: int | None = None,
    n: int | None = None,
    batch_size: int | None = None,
    offset: int | None = None,
    checkpoint: PageReceipt
    | t.Mapping[str, t.Any]
    | str
    | bytes
    | os.PathLike[str]
    | None = None,
    cursor: t.Any = None,
) -> Page:
    """Return one page of matches for *expression*.

    Pass a *receipt* returned by an earlier call (possibly loaded from disk in
    another process) to continue from that checkpoint.
    """

    if receipt is None:
        receipt = checkpoint
    if receipt is None and cursor is not None:
        candidate: t.Any
        if isinstance(cursor, (PageReceipt, dict, str, bytes, os.PathLike)):
            candidate = cursor
        else:
            candidate = getattr(cursor, "receipt", None)
        if (
            isinstance(candidate, dict)
            and "expression" not in candidate
            and "cursor" not in candidate
            and "kind" in candidate
        ):
            # A bare cursor document is only a position; the caller supplied
            # the expression and source explicitly.
            checked_cursor_state: dict[str, t.Any] = dict(candidate)
            bare_cursor = True
        else:
            checked_cursor_state = {}
            bare_cursor = False
            receipt = candidate
    else:
        checked_cursor_state = {}
        bare_cursor = False

    source_expression = expression
    expr = _as_expression(expression)
    checked_receipt = _coerce_receipt(receipt)

    if page_size is None:
        for alias in (limit, size, count, max_results, n, batch_size):
            if alias is not None:
                page_size = alias
                break
    if page_size is None:
        page_size = checked_receipt.page_size if checked_receipt is not None else 100
    if page_size is None or int(page_size) < 1:
        raise ValueError("page_size must be a positive integer")
    page_size = int(page_size)

    supplied_source = data if source is None else source
    pinned_version = version
    if checked_receipt is not None and checked_receipt.source_version is not None:
        pinned_version = checked_receipt.source_version

    if supplied_source is None:
        raise exceptions.SourceUnavailableError(
            "The original JSON document must be supplied."
        )
    view = _open_source(
        supplied_source,
        version=pinned_version,
        fingerprint=fingerprint,
    )

    if checked_receipt is not None:
        _validate_receipt(checked_receipt, expr, view, version)
        if checked_receipt.done:
            empty = PageReceipt(
                expression=checked_receipt.expression or str(expr),
                expression_repr=checked_receipt.expression_repr or repr(expr),
                source_version=(
                    checked_receipt.source_version
                    if checked_receipt.source_version is not None
                    else view.version
                ),
                source_fingerprint=(
                    checked_receipt.source_fingerprint
                    if checked_receipt.source_fingerprint is not None
                    else view.fingerprint
                ),
                page_size=page_size,
                position=checked_receipt.position,
                done=True,
                cursor=None,
            )
            return Page([], empty, expression=expr)
        state = checked_receipt.cursor
        position = checked_receipt.position
    elif bare_cursor:
        if not checked_cursor_state:
            raise exceptions.InvalidReceiptError(
                "The cursor does not contain a resumable position."
            )
        state = checked_cursor_state
        position = 0
    else:
        state = None
        position = 0

    cursor = _make_cursor(
        expr,
        view.data.value if isinstance(view.data, DatumInContext) else view.data,
        (),
        state,
    )

    matches: list[DatumInContext] = []
    if offset:
        for _ in range(int(offset)):
            if cursor.next() is None:
                break
        position += int(offset)

    done = False
    for _ in range(page_size):
        match = cursor.next()
        if match is None:
            done = True
            break
        matches.append(match)

    # Saving the cursor here, rather than probing for one more match, keeps a
    # full page from reading any of the following items.  A receipt that
    # happens to point just past the final match resumes as an empty, done
    # page without scanning the document again.
    cursor_state = cursor.dump()
    expression_text = (
        checked_receipt.expression
        if checked_receipt is not None and checked_receipt.expression is not None
        else _expression_text(source_expression)
    )
    source_version = view.version if view.version is not None else pinned_version
    new_receipt = PageReceipt(
        expression=expression_text,
        expression_repr=repr(expr),
        source_version=source_version,
        source_fingerprint=(
            view.fingerprint if view.fingerprint is not None else fingerprint
        ),
        page_size=page_size,
        position=position + len(matches),
        done=done,
        cursor=None if done else cursor_state,
    )
    return Page(matches, new_receipt, expression=expr)


def resume_page(
    receipt: PageReceipt | t.Mapping[str, t.Any] | str | bytes | os.PathLike[str],
    data: t.Any = None,
    expression: JSONPath | str | None = None,
    *,
    source: t.Any = None,
    page_size: int | None = None,
    version: str | None = None,
    **kwargs: t.Any,
) -> Page:
    checked = _coerce_receipt(receipt)
    if checked is None:
        raise exceptions.InvalidReceiptError("A page receipt is required.")
    if expression is None:
        expression = checked.expression
    if expression is None:
        raise exceptions.InvalidReceiptError("The receipt has no expression.")
    return find_page(
        expression,
        data if source is None else source,
        page_size=page_size,
        receipt=checked,
        version=version,
        **kwargs,
    )


def resume(
    receipt: PageReceipt | t.Mapping[str, t.Any] | str | bytes | os.PathLike[str],
    data: t.Any = None,
    expression: JSONPath | str | None = None,
    **kwargs: t.Any,
) -> Page:
    return resume_page(receipt, data, expression, **kwargs)


def find_pages(
    expression: JSONPath | str,
    data: t.Any = None,
    page_size: int = 100,
    *,
    source: t.Any = None,
    version: str | None = None,
    fingerprint: str | None = None,
    **kwargs: t.Any,
) -> Pager:
    return Pager(
        expression,
        data if source is None else source,
        page_size,
        version=version,
        fingerprint=fingerprint,
        **kwargs,
    )


def paginate(
    expression: JSONPath | str,
    data: t.Any = None,
    page_size: int = 100,
    **kwargs: t.Any,
) -> Pager:
    return find_pages(expression, data, page_size, **kwargs)


paged_find = find_pages
find_paginated = find_pages
open_receipt = PageReceipt.load
load_receipt = PageReceipt.load


# ---------------------------------------------------------------------------
# JSONPath methods
# ---------------------------------------------------------------------------


def _find_page_method(
    self: JSONPath,
    data: t.Any = None,
    page_size: int | None = None,
    **kwargs: t.Any,
) -> Page:
    return find_page(self, data, page_size, **kwargs)


def _find_pages_method(
    self: JSONPath,
    data: t.Any = None,
    page_size: int = 100,
    **kwargs: t.Any,
) -> Pager:
    return find_pages(self, data, page_size, **kwargs)


def _install_methods() -> None:
    for name in ("find_page", "page", "find_batch"):
        setattr(JSONPath, name, _find_page_method)
    for name in (
        "find_pages",
        "paginate",
        "paged_find",
        "find_paginated",
        "pages",
    ):
        setattr(JSONPath, name, _find_pages_method)


_install_methods()
