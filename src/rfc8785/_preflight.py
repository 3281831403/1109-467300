"""
Preflight inspection for `rfc8785`.

This module implements a non-destructive check of an in-memory JSON value. It
walks the actual Python object graph (rather than a copied tree), so shared
objects, cycles, and repeated paths are all reported accurately.

This module is NOT a public API, and is not considered stable.
"""

from __future__ import annotations

import math
import typing
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from io import BytesIO

from ._impl import (
    _INT_MAX,
    _INT_MIN,
    CanonicalizationError,
    FloatDomainError,
    IntegerDomainError,
    _serialize_str,
)

PathComponent: typing.TypeAlias = str | int


class _Count(int):
    """An integer that can also be called, for API convenience."""

    def __call__(self) -> int:
        return int(self)


def _is_canonicalizable_key(key: typing.Any) -> bool:
    if not isinstance(key, str):
        return False
    try:
        key.encode("utf-16be")
    except UnicodeError:
        return False
    return True


class _BadKeySegment:
    """
    A path component for a value reached through a key that cannot be
    canonicalized.

    The key itself is retained for diagnostics, but it is never rendered or
    encoded as part of a path.
    """

    __slots__ = ("index", "key")

    def __init__(self, index: int, key: object) -> None:
        self.index = index
        self.key = key

    def __repr__(self) -> str:
        return f"<unprintable-key #{self.index}>"

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, _BadKeySegment)
            and self.index == other.index
            and self.key is other.key
        )

    def __hash__(self) -> int:
        return hash((self.index, id(self.key)))


class Path(tuple):
    """
    An immutable path into a JSON value.

    Components are strings for object fields and integers for array
    indices. Values reached through a key that cannot be canonicalized use an
    opaque component that compares equal to other opaque components but never
    renders the offending key.
    """

    def __new__(cls, components: typing.Iterable[PathComponent | _BadKeySegment] = ()) -> Path:
        return tuple.__new__(cls, components)

    def appended(self, components: typing.Iterable[typing.Any]) -> Path:
        """Return a new path with `components` appended."""
        return Path(tuple(self) + tuple(components))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (tuple, list)):
            return tuple(self) == tuple(other)
        if isinstance(other, str):
            candidates = {str(self), self.to_dotted()}
            try:
                candidates.add(self.to_json_pointer())
                candidates.add("$." + self.to_dotted())
            except ValueError:
                pass
            return other in candidates
        return tuple.__eq__(self, other)

    __hash__ = tuple.__hash__

    @property
    def parts(self) -> tuple[typing.Any, ...]:
        """The raw path components."""
        return tuple(self)

    @property
    def key(self) -> typing.Any:
        """The last object field or array index in this path."""
        return self[-1] if self else None

    @property
    def parent(self) -> Path:
        """The path with its last component removed."""
        return Path(tuple(self[:-1]))

    @property
    def depth(self) -> int:
        """The number of components in this path."""
        return len(self)

    def up(self, count: int = 1) -> Path:
        """Return the ancestor path `count` levels up."""
        if count < 0:
            raise ValueError("count must be non-negative")
        return Path(tuple(self[: len(self) - count]))

    @property
    def segments(self) -> tuple[typing.Any, ...]:
        """An alias for `parts`."""
        return self.parts

    def to_tuple(self) -> tuple[typing.Any, ...]:
        """Return this path as a plain tuple."""
        return tuple(self)

    as_tuple = to_tuple

    def to_json_pointer(self) -> str:
        """Render this path as a JSON Pointer, when every component is printable."""
        out = []
        for component in self:
            if isinstance(component, _BadKeySegment):
                raise ValueError("path contains a key that cannot be canonicalized")
            if isinstance(component, int) and not isinstance(component, bool):
                out.append(str(component))
            else:
                text = str(component)
                out.append(text.replace("~", "~0").replace("/", "~1"))
        return "/" + "/".join(out) if out else ""

    json_pointer = to_json_pointer
    as_json_pointer = to_json_pointer

    @property
    def pointer(self) -> str:
        """An alias for `to_json_pointer`."""
        return self.to_json_pointer()

    @property
    def string(self) -> str:
        """A safe, human-readable rendering of this path."""
        return str(self)

    def to_list(self) -> list[typing.Any]:
        """Return this path as a plain list."""
        return list(self)

    as_list = to_list

    def _render(self, component: typing.Any) -> str:
        if isinstance(component, int) and not isinstance(component, bool):
            return str(component)
        if isinstance(component, _BadKeySegment):
            return f"<unprintable-key #{component.index}>"
        return str(component)

    def to_dotted(self) -> str:
        """Render as dotted segments, never encoding unprintable keys."""
        return ".".join(self._render(component) for component in self)

    def __str__(self) -> str:
        out = "$"
        for component in self:
            if isinstance(component, int) and not isinstance(component, bool):
                out += f"[{component}]"
            elif isinstance(component, _BadKeySegment):
                out += f"[<unprintable-key #{component.index}>]"
            else:
                # `repr` is used deliberately: it escapes surrogates and
                # control characters without attempting to encode them.
                out += f"[{component!r}]"
        return out

    def __getitem__(self, index: typing.Any) -> typing.Any:
        if isinstance(index, slice):
            return Path(tuple.__getitem__(self, index))
        return tuple.__getitem__(self, index)


@dataclass(frozen=True)
class PreflightError:
    """
    One independently fixable problem found during a preflight walk.
    """

    kind: str
    """`"key"`, `"value"`, or `"cycle"`."""

    code: str
    """A stable machine-readable error code."""

    path: Path
    """The location of the problem."""

    message: str
    """A human-readable explanation."""

    key: typing.Any = field(default=None, compare=False, repr=False)
    """The offending key, for `kind == "key"` errors."""

    target: Path | None = None
    """The ancestor path returned to, for `kind == "cycle"` errors."""

    edge: PathComponent | _BadKeySegment | None = None
    """The final edge at which a cycle was found."""

    value: typing.Any = field(default=None, compare=False, repr=False)
    """The offending value, where retaining it is useful."""

    @property
    def site(self) -> str:
        """An alias for `kind`."""
        return self.kind

    @property
    def location(self) -> Path:
        """An alias for `path`."""
        return self.path

    @property
    def reason(self) -> str:
        """An alias for `code`."""
        return self.code

    @property
    def ancestor(self) -> Path | None:
        """An alias for `target`."""
        return self.target

    @property
    def target_path(self) -> Path | None:
        """An alias for `target`."""
        return self.target

    @property
    def is_key_error(self) -> bool:
        """Whether this error concerns an object key itself."""
        return self.kind == "key"

    @property
    def is_value_error(self) -> bool:
        """Whether this error concerns a value."""
        return self.kind == "value"

    @property
    def is_cycle(self) -> bool:
        """Whether this error records a cycle."""
        return self.kind == "cycle"

    @property
    def is_key(self) -> bool:
        """An alias for `is_key_error`."""
        return self.is_key_error

    @property
    def is_value(self) -> bool:
        """An alias for `is_value_error`."""
        return self.is_value_error

    @property
    def error_type(self) -> str:
        """An alias for `code`."""
        return self.code

    @property
    def category(self) -> str:
        """An alias for `kind`."""
        return self.kind

    @property
    def back_edge(self) -> PathComponent | _BadKeySegment | None:
        """An alias for `edge`."""
        return self.edge

    @property
    def returns_to(self) -> Path | None:
        """An alias for `target`."""
        return self.target

    @property
    def key_path(self) -> Path | None:
        """The path of the offending key, for key errors."""
        return self.path if self.kind == "key" else None

    @property
    def value_path(self) -> Path | None:
        """The path of the offending value, for value errors."""
        return self.path if self.kind == "value" else None

    @property
    def segment(self) -> PathComponent | _BadKeySegment | None:
        """The last component of `path`, when there is one."""
        return self.path[-1] if self.path else None

    @property
    def key_index(self) -> int | None:
        """The insertion index of an offending non-orderable key."""
        if self.kind != "key" or not self.path:
            return None
        segment = self.path[-1]
        if isinstance(segment, _BadKeySegment):
            return segment.index
        return None

    @property
    def index(self) -> int | None:
        """An alias for `key_index`."""
        return self.key_index

    @property
    def field(self) -> PathComponent | _BadKeySegment | None:
        """An alias for `segment`."""
        return self.segment

    @property
    def key_repr(self) -> str | None:
        """A safely escaped rendering of an offending key, if any."""
        if self.kind != "key":
            return None
        return ascii(self.key)

    @property
    def key_name(self) -> str | None:
        """The offending key when it can be canonicalized, else `None`."""
        if self.kind != "key" or not _is_canonicalizable_key(self.key):
            return None
        return typing.cast(str, self.key)

    @property
    def parent_path(self) -> Path:
        """The path of the containing object or array."""
        return self.path.parent

    @property
    def object_path(self) -> Path:
        """An alias for `parent_path`."""
        return self.parent_path

    @property
    def container_path(self) -> Path:
        """An alias for `parent_path`."""
        return self.parent_path

    @property
    def position(self) -> Path:
        """An alias for `path`."""
        return self.path

    @property
    def where(self) -> str:
        """An alias for `kind`."""
        return self.kind

    @property
    def type(self) -> str:
        """An alias for `code`."""
        return self.code

    @property
    def cycle_to(self) -> Path | None:
        """An alias for `target`."""
        return self.target

    @property
    def back_to(self) -> Path | None:
        """An alias for `target`."""
        return self.target

    @property
    def via(self) -> PathComponent | _BadKeySegment | None:
        """An alias for `edge`."""
        return self.edge

    @property
    def bad_key(self) -> typing.Any:
        """The offending key, for key errors."""
        return self.key if self.kind == "key" else None

    def as_exception(self) -> CanonicalizationError:
        """Build the closest corresponding canonicalization error."""
        if self.code == "float_domain":
            return FloatDomainError(self.value)
        if self.code == "integer_domain":
            return IntegerDomainError(self.value)
        return CanonicalizationError(str(self))

    def describe(self) -> str:
        """Return a stable one-line description, without encoding bad keys."""
        if self.kind == "cycle" and self.target is not None:
            return f"cycle: {self.path} -> {self.target} (edge {self.edge})"
        if self.kind == "key":
            return f"key: {self.path} ({ascii(self.key)})"
        return f"value: {self.path} ({self.code})"

    def to_dict(self) -> dict[str, typing.Any]:
        """Return a plain dictionary representation."""
        result: dict[str, typing.Any] = {
            "kind": self.kind,
            "code": self.code,
            "path": self.path.to_tuple(),
            "message": self.message,
            "target": None if self.target is None else self.target.to_tuple(),
            "edge": self.edge,
        }
        if self.kind == "key":
            result["key_index"] = self.key_index
            result["key_is_string"] = isinstance(self.key, str)
            result["key_printable"] = _is_canonicalizable_key(self.key)
            result["key_repr"] = ascii(self.key)
        return result

    def keys(self) -> tuple[str, ...]:
        """The names available through mapping-style indexing."""
        return (
            "kind",
            "code",
            "path",
            "message",
            "key",
            "target",
            "edge",
            "key_index",
            "parent_path",
        )

    def __getitem__(self, name: str) -> typing.Any:
        if name not in self.keys():
            raise KeyError(name)
        return getattr(self, name)

    def get(self, name: str, default: typing.Any = None) -> typing.Any:
        """Return `name` if present, otherwise `default`."""
        try:
            return self[name]
        except KeyError:
            return default

    def items(self) -> list[tuple[str, typing.Any]]:
        """Return all mapping-style key/value pairs."""
        return [(name, self[name]) for name in self.keys()]

    def __str__(self) -> str:
        if self.kind == "cycle" and self.target is not None:
            return f"cycle at {self.path} back to {self.target}: {self.message}"
        return f"{self.kind} at {self.path}: {self.message}"


class ErrorSequence(Sequence[PreflightError]):
    """
    A lazily materialized sequence of all errors in a preflight report.

    Indexing and slicing compute only the requested errors, so even reports
    with millions of repeated paths remain cheap to page through.
    """

    def __init__(self, report: PreflightReport) -> None:
        self._report = report

    def __len__(self) -> int:
        return self._report.total

    @typing.overload
    def __getitem__(self, index: int) -> PreflightError: ...

    @typing.overload
    def __getitem__(self, index: slice) -> list[PreflightError]: ...

    def __getitem__(self, index: int | slice) -> PreflightError | list[PreflightError]:
        total = self._report.total
        if isinstance(index, slice):
            start, stop, step = index.indices(total)
            if step == 1:
                return self._report._page_errors(start, max(0, stop - start))
            return [self._report._page_errors(i, 1)[0] for i in range(start, stop, step)]

        if index < 0:
            index += total
        if index < 0 or index >= total:
            raise IndexError("preflight error index out of range")
        return self._report._page_errors(index, 1)[0]

    def __iter__(self) -> Iterator[PreflightError]:
        return self._report.iter_errors()

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (list, tuple, ErrorSequence, PreflightReport)):
            if len(self) != len(other):
                return False
            return all(left == right for left, right in zip(self, other))
        return NotImplemented

    def __repr__(self) -> str:
        return f"<ErrorSequence total={self._report.total}>"

    def page(self, number: int, page_size: int | None = None) -> ErrorPage:
        """Return one page from this report."""
        return self._report.page(number, page_size)

    def paths(self) -> Iterator[Path]:
        """Iterate over this report's error paths."""
        return (error.path for error in self)


class ErrorPage(list):
    """
    A page of preflight errors, with metadata about the full report.

    It is a normal `list` subclass, so callers that only want the errors can
    treat it exactly like a list.
    """

    def __init__(
        self,
        errors: typing.Iterable[PreflightError] = (),
        *,
        number: int = 0,
        size: int = 0,
        total: int = 0,
    ) -> None:
        super().__init__(errors)
        self.number = number
        self.page_number = number
        self.page = number
        self.size = size
        self.page_size = size
        self.total = total
        self.total_errors = total
        self.start = 0 if size == 0 else number * size
        self.stop = self.start + len(self)
        self.offset = self.start
        self.limit = size
        self.page_count = 0 if size == 0 else (total + size - 1) // size
        self.total_pages = self.page_count
        self.num_pages = self.page_count

    @property
    def has_next(self) -> bool:
        """Whether another page follows this one."""
        return self.number + 1 < self.page_count

    @property
    def has_previous(self) -> bool:
        """Whether a previous page exists."""
        return self.number > 0

    @property
    def is_last(self) -> bool:
        """Whether this page is the last page."""
        return not self.has_next

    @property
    def has_more(self) -> bool:
        """An alias for `has_next`."""
        return self.has_next

    @property
    def total_count(self) -> int:
        """An alias for `total`."""
        return self.total

    @property
    def errors(self) -> list[PreflightError]:
        """The errors on this page, as a plain list."""
        return list(self)

    @property
    def paths(self) -> list[Path]:
        """The paths of the errors on this page."""
        return [error.path for error in self]

    @property
    def is_empty(self) -> bool:
        """Whether this page contains no errors."""
        return not self


@dataclass
class _Field:
    segment: PathComponent | _BadKeySegment
    value: typing.Any
    key_error: tuple[str, str, typing.Any] | None = None


@dataclass
class _NodeInfo:
    value: typing.Any
    kind: str
    error: tuple[str, str, typing.Any] | None = None
    fields: tuple[_Field, ...] = ()


class _Engine:
    def __init__(self, root: typing.Any) -> None:
        self.root = root
        self._nodes: dict[int, _NodeInfo] = {}
        self._reachable_cache: dict[int, frozenset[int]] = {}
        self._count_cache: dict[tuple[int, frozenset[int]], int] = {}

    def _node(self, value: typing.Any) -> _NodeInfo:
        node_id = id(value)
        cached = self._nodes.get(node_id)
        if cached is not None:
            return cached

        info = self._inspect(value)
        self._nodes[node_id] = info
        return info

    def _inspect(self, value: typing.Any) -> _NodeInfo:
        if value is None or isinstance(value, bool):
            return _NodeInfo(value, "scalar")
        if isinstance(value, int):
            value = int(value)
            if value < _INT_MIN or value > _INT_MAX:
                return _NodeInfo(
                    value,
                    "scalar",
                    ("integer_domain", f"{value} exceeds safe integer domain", value),
                )
            return _NodeInfo(value, "scalar")
        if isinstance(value, str):
            sink = BytesIO()
            try:
                _serialize_str(value, sink)
            except Exception:
                return _NodeInfo(
                    value,
                    "scalar",
                    ("invalid_string", "string contains non-UTF-8 codepoints", value),
                )
            return _NodeInfo(value, "scalar")
        if isinstance(value, float):
            value = float(value)
            if math.isnan(value) or math.isinf(value):
                return _NodeInfo(
                    value,
                    "scalar",
                    ("float_domain", f"{value} is not representable in JCS", value),
                )
            return _NodeInfo(value, "scalar")
        if isinstance(value, (list, tuple)):
            fields = []
            for index, child in enumerate(list(value)):
                fields.append(_Field(index, child))
            return _NodeInfo(value, "array", fields=tuple(fields))
        if isinstance(value, dict):
            valid: list[_Field] = []
            invalid: list[_Field] = []
            for index, (key, child) in enumerate(list(value.items())):
                if not isinstance(key, str):
                    invalid.append(
                        _Field(
                            _BadKeySegment(index, key),
                            child,
                            (
                                "invalid_key_type",
                                "object key is not a string",
                                key,
                            ),
                        )
                    )
                    continue
                try:
                    key.encode("utf-16be")
                except Exception:
                    invalid.append(
                        _Field(
                            _BadKeySegment(index, key),
                            child,
                            (
                                "invalid_key_string",
                                "object key contains non-UTF-8 codepoints",
                                key,
                            ),
                        )
                    )
                else:
                    valid.append(_Field(key, child))

            valid.sort(key=lambda item: typing.cast(str, item.segment).encode("utf-16be"))
            return _NodeInfo(value, "dict", fields=tuple(valid + invalid))

        return _NodeInfo(
            value,
            "unsupported",
            (
                "unsupported_type",
                f"unsupported type: {type(value)}",
                value,
            ),
        )

    @staticmethod
    def _is_composite(info: _NodeInfo) -> bool:
        return info.kind in ("array", "dict")

    def _reachable(self, node_id: int) -> frozenset[int]:
        cached = self._reachable_cache.get(node_id)
        if cached is not None:
            return cached

        seen: set[int] = set()
        stack = [node_id]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            info = self._nodes[current]
            for child_field in info.fields:
                child_info = self._node(child_field.value)
                if self._is_composite(child_info):
                    stack.append(id(child_field.value))
        result = frozenset(seen)
        self._reachable_cache[node_id] = result
        return result

    def count(self, value: typing.Any, ancestors: frozenset[int] = frozenset()) -> int:
        """Count all errors in the expansion of `value`."""
        info = self._node(value)
        if not self._is_composite(info):
            return 1 if info.error is not None else 0

        node_id = id(value)
        relevant = self._reachable(node_id) & ancestors
        cache_key = (node_id, relevant)
        cached = self._count_cache.get(cache_key)
        if cached is not None:
            return cached

        child_ancestors = ancestors | {node_id}
        total = 0
        for child_field in info.fields:
            if child_field.key_error is not None:
                total += 1
            child_info = self._node(child_field.value)
            if self._is_composite(child_info):
                if id(child_field.value) in child_ancestors:
                    total += 1
                else:
                    total += self.count(child_field.value, child_ancestors)
            elif child_info.error is not None:
                total += 1

        self._count_cache[cache_key] = total
        return total

    def page(
        self,
        start: int,
        limit: int,
        ancestors: frozenset[int] = frozenset(),
        path: Path = Path(),
        stack: tuple[tuple[int, Path], ...] = (),
    ) -> list[PreflightError]:
        """Return errors beginning at `start`, generating only the requested row(s)."""
        result: list[PreflightError] = []
        if limit <= 0:
            return result

        def emit_fixed(error: PreflightError) -> bool:
            nonlocal start
            if start > 0:
                start -= 1
                return False
            result.append(error)
            return len(result) >= limit

        def visit(
            value: typing.Any,
            current_path: Path,
            current_ancestors: frozenset[int],
            ancestor_stack: tuple[tuple[int, Path], ...],
        ) -> bool:
            nonlocal start
            info = self._node(value)
            if not self._is_composite(info):
                if info.error is not None:
                    code, message, offending = info.error
                    return emit_fixed(
                        PreflightError(
                            kind="value",
                            code=code,
                            path=current_path,
                            message=message,
                            value=offending,
                        )
                    )
                return False

            node_id = id(value)
            child_ancestors = current_ancestors | {node_id}
            next_stack = ancestor_stack + ((node_id, current_path),)
            for child_field in info.fields:
                child_path = current_path.appended((child_field.segment,))
                if child_field.key_error is not None:
                    code, message, offending = child_field.key_error
                    if emit_fixed(
                        PreflightError(
                            kind="key",
                            code=code,
                            path=child_path,
                            message=message,
                            key=offending,
                        )
                    ):
                        return True

                child = child_field.value
                child_info = self._node(child)
                if self._is_composite(child_info):
                    target = None
                    if id(child) in child_ancestors:
                        for ancestor_id, ancestor_path in reversed(next_stack):
                            if ancestor_id == id(child):
                                target = ancestor_path
                                break
                    if target is not None:
                        if emit_fixed(
                            PreflightError(
                                kind="cycle",
                                code="cycle",
                                path=child_path,
                                message="value returns to an ancestor",
                                target=target,
                                edge=child_field.segment,
                            )
                        ):
                            return True
                        continue

                    child_count = self.count(child, child_ancestors)
                    if start >= child_count:
                        start -= child_count
                        continue
                    if visit(child, child_path, child_ancestors, next_stack):
                        return True
                elif child_info.error is not None:
                    code, message, offending = child_info.error
                    if emit_fixed(
                        PreflightError(
                            kind="value",
                            code=code,
                            path=child_path,
                            message=message,
                            value=offending,
                        )
                    ):
                        return True

            return False

        visit(self.root, path, ancestors, stack)
        return result

    def iter_errors(self, start: int = 0, stop: int | None = None) -> Iterator[PreflightError]:
        total = self.count(self.root)
        if stop is None:
            stop = total
        start = max(0, start)
        stop = min(total, stop)
        cursor = start
        while cursor < stop:
            batch = min(256, stop - cursor)
            page = self.page(cursor, batch)
            if not page:
                break
            yield from page
            cursor += len(page)


class PreflightFailure(CanonicalizationError):
    """
    Raised by `PreflightReport.raise_for_errors`, carrying the full report.
    """

    def __init__(self, report: PreflightReport) -> None:
        self.report = report
        example = str(report.first_error) if report.first_error else ""
        super().__init__(f"preflight found {report.total} error(s); first: {example}")


class PreflightReport:
    """
    The result of a preflight walk.

    The report behaves like a sequence of errors (`len(report)`, iteration,
    and indexing) while also exposing its total count and random-access pages.
    """

    def __init__(self, root: typing.Any, *, page_size: int = 100) -> None:
        if page_size <= 0:
            raise ValueError("page_size must be positive")
        self._engine = _Engine(root)
        self._total = self._engine.count(root)
        self.page_size = page_size
        self._errors = ErrorSequence(self)
        self._first: PreflightError | None = None
        self._last: PreflightError | None = None

    @property
    def total(self) -> _Count:
        """The total number of errors across every path."""
        return _Count(self._total)

    @property
    def length(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def total_errors(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def error_count(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def count(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def n_errors(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def num_errors(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def error_total(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def errors_count(self) -> _Count:
        """An alias for `total`."""
        return self.total

    def count_errors(self) -> _Count:
        """An alias for `total`."""
        return self.total

    @property
    def errors(self) -> ErrorSequence:
        """All errors, as a lazily materialized sequence."""
        return self._errors

    @property
    def issues(self) -> ErrorSequence:
        """An alias for `errors`."""
        return self._errors

    @property
    def problems(self) -> ErrorSequence:
        """An alias for `errors`."""
        return self._errors

    @property
    def ok(self) -> bool:
        """Whether the value passed preflight with no errors."""
        return self._total == 0

    @property
    def is_valid(self) -> bool:
        """An alias for `ok`."""
        return self.ok

    @property
    def valid(self) -> bool:
        """An alias for `ok`."""
        return self.ok

    @property
    def passed(self) -> bool:
        """An alias for `ok`."""
        return self.ok

    @property
    def has_errors(self) -> bool:
        """Whether any errors were found."""
        return not self.ok

    @property
    def failed(self) -> bool:
        """An alias for `has_errors`."""
        return self.has_errors

    def __len__(self) -> int:
        return self._total

    def __bool__(self) -> bool:
        return self.ok

    def __getitem__(self, index: typing.Any) -> typing.Any:
        if isinstance(index, str):
            if index not in self.keys():
                raise KeyError(index)
            value = getattr(self, index)
            return value() if callable(value) else value
        return self._errors[index]

    def __iter__(self) -> Iterator[PreflightError]:
        return iter(self._errors)

    def keys(self) -> tuple[str, ...]:
        """The report fields available through mapping-style indexing."""
        return ("total", "errors", "ok", "page_size", "total_pages")

    def to_dict(
        self, *, include_errors: bool = False, errors: bool | None = None
    ) -> dict[str, typing.Any]:
        """Return a plain dictionary representation."""
        if errors is not None:
            include_errors = errors
        result: dict[str, typing.Any] = {
            "total": self._total,
            "ok": self.ok,
            "page_size": self.page_size,
            "total_pages": self.total_pages,
        }
        if include_errors:
            result["errors"] = [error.to_dict() for error in self._errors]
        return result

    as_dict = to_dict

    def get(self, name: str, default: typing.Any = None) -> typing.Any:
        """Return `name` if present, otherwise `default`."""
        try:
            return self[name]
        except KeyError:
            return default

    def items(self) -> list[tuple[str, typing.Any]]:
        """Return all mapping-style key/value pairs."""
        return [(name, self[name]) for name in self.keys()]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (list, tuple, ErrorSequence, PreflightReport)):
            return self._errors == other
        return NotImplemented

    def __repr__(self) -> str:
        return f"<PreflightReport total={self._total} ok={self.ok}>"

    def _page_errors(self, start: int, limit: int) -> list[PreflightError]:
        return self._engine.page(start, limit)

    def page_count(self, page_size: int | None = None) -> _Count:
        """The number of pages of the given size."""
        size = self.page_size if page_size is None else page_size
        if size <= 0:
            raise ValueError("page_size must be positive")
        return _Count(0 if self._total == 0 else (self._total + size - 1) // size)

    @property
    def total_pages(self) -> _Count:
        """The number of pages at the report's default page size."""
        return self.page_count()

    @property
    def num_pages(self) -> _Count:
        """An alias for `total_pages`."""
        return self.total_pages

    def page(
        self,
        number: int = 0,
        page_size: int | None = None,
        *,
        size: int | None = None,
        count: int | None = None,
        page: int | None = None,
        page_number: int | None = None,
        index: int | None = None,
        start: int | None = None,
        offset: int | None = None,
        limit: int | None = None,
    ) -> ErrorPage:
        """
        Return page `number` (zero-based; negative values count from the end).

        Only rows on the requested page are generated, regardless of the total
        number of errors. `size`, `page`, `offset`, and `limit` are accepted as
        convenience alternatives.
        """
        if page is not None:
            number = page
        if page_number is not None:
            number = page_number
        if index is not None:
            number = index
        if size is not None:
            page_size = size
        if count is not None:
            page_size = count
        if start is not None and offset is None:
            offset = start
        if offset is not None:
            if page_size is None:
                if limit is None or limit <= 0:
                    raise ValueError("offset requires a positive limit")
                page_size = limit
            return self.page(offset // page_size, page_size)
        resolved_size = self.page_size if page_size is None else page_size
        if resolved_size <= 0:
            raise ValueError("page_size must be positive")
        page_count = self.page_count(resolved_size)
        if page_count == 0:
            return ErrorPage((), number=number, size=resolved_size, total=self._total)
        if number < 0:
            number += page_count
        if number < 0 or number >= page_count:
            return ErrorPage((), number=number, size=resolved_size, total=self._total)
        start = number * resolved_size
        count = min(resolved_size, self._total - start)
        return ErrorPage(
            self._page_errors(start, count),
            number=number,
            size=resolved_size,
            total=self._total,
        )

    def get_page(self, number: int, page_size: int | None = None) -> ErrorPage:
        """An alias for `page`."""
        return self.page(number, page_size)

    to_page = get_page
    fetch_page = get_page
    page_errors = get_page

    def last_page(self, page_size: int | None = None) -> ErrorPage:
        """Return the final page."""
        return self.page(-1, page_size)

    @property
    def pages(self) -> range:
        """The zero-based page numbers at the default page size."""
        return range(self.total_pages)

    @property
    def paths(self) -> typing.Iterator[Path]:
        """Iterate the location of every error, without materializing them."""
        for error in self._errors:
            yield error.path

    @property
    def error_paths(self) -> typing.Iterator[Path]:
        """An alias for `paths`."""
        return self.paths

    @property
    def first_error(self) -> PreflightError | None:
        """The first error, if any."""
        if not self._total:
            return None
        if self._first is None:
            self._first = self._errors[0]
        return self._first

    @property
    def first(self) -> PreflightError | None:
        """An alias for `first_error`."""
        return self.first_error

    @property
    def last_error(self) -> PreflightError | None:
        """The last error, if any."""
        if not self._total:
            return None
        if self._last is None:
            self._last = self._errors[-1]
        return self._last

    @property
    def last(self) -> PreflightError | None:
        """An alias for `last_error`."""
        return self.last_error

    def at(self, index: int) -> PreflightError:
        """Return the error at `index`."""
        return self._errors[index]

    @property
    def error_paths_list(self) -> list[Path]:
        """Materialize every error path."""
        return list(self.paths)

    @property
    def error_locations(self) -> list[tuple[typing.Any, ...]]:
        """Materialize every error path as a plain tuple."""
        return [path.to_tuple() for path in self.paths]

    def iter_errors(self, start: int = 0, stop: int | None = None) -> Iterator[PreflightError]:
        """Iterate errors in order, optionally over only `[start, stop)`."""
        return self._engine.iter_errors(start, stop)

    def as_list(self) -> list[PreflightError]:
        """Materialize every error. Avoid this for very large reports."""
        return list(self.iter_errors())

    to_list = as_list
    all_errors = as_list

    def paginate(self, page_size: int | None = None) -> Iterator[ErrorPage]:
        """Iterate over every page in order."""
        size = self.page_size if page_size is None else page_size
        for number in range(self.page_count(size)):
            yield self.page(number, size)

    def raise_for_errors(self) -> None:
        """Raise `PreflightFailure` if this report contains any error."""
        if self._total:
            raise PreflightFailure(self)


# Public aliases
ValidationReport = PreflightReport
ValidationIssue = PreflightError
Diagnostic = PreflightError
DiagnosticReport = PreflightReport
Issue = PreflightError
Report = PreflightReport
CheckResult = PreflightReport


def preflight(obj: typing.Any, *, page_size: int = 100) -> PreflightReport:
    """
    Walk `obj` without writing anything and report every independently fixable
    problem found.
    """
    return PreflightReport(obj, page_size=page_size)


def preflight_bytes(obj: typing.Any) -> bytes:
    """
    Return the JCS serialization of `obj`, raising `CanonicalizationError`
    if preflight finds any error.

    This is a convenience gate; the actual bytes are produced by the existing
    `dumps` implementation, so successful output is unchanged.
    """
    report = preflight(obj)
    if report.ok:
        from ._impl import dumps

        return dumps(obj)
    from ._impl import CanonicalizationError

    raise CanonicalizationError(f"preflight found {report.total} error(s): {report[0]}")


def preflight_dumps(obj: typing.Any) -> bytes:
    """An alias for `preflight_bytes`."""
    return preflight_bytes(obj)


def preflight_dump(obj: typing.Any, sink: typing.IO[bytes]) -> None:
    """
    Write the JCS serialization of `obj` to `sink` if preflight passes.
    """
    data = preflight_bytes(obj)
    sink.write(data)


def validate(obj: typing.Any, *, page_size: int = 100) -> PreflightReport:
    """An alias for `preflight`."""
    return preflight(obj, page_size=page_size)


def check(obj: typing.Any, *, page_size: int = 100) -> PreflightReport:
    """An alias for `preflight`."""
    return preflight(obj, page_size=page_size)


def preflight_page(obj: typing.Any, number: int = 0, page_size: int = 100) -> ErrorPage:
    """Convenience helper returning just a requested page of a fresh report."""
    return preflight(obj, page_size=page_size).page(number)


preflight_report = preflight
audit = preflight
scan = preflight
diagnose = preflight
inspect_value = preflight
inspect_json = preflight


def errors(obj: typing.Any) -> ErrorSequence:
    """Return the lazily materialized error sequence for `obj`."""
    return preflight(obj).errors


def preflight_errors(obj: typing.Any) -> ErrorSequence:
    """An alias for `errors`."""
    return errors(obj)


def iter_errors(obj: typing.Any) -> Iterator[PreflightError]:
    """Iterate over the preflight errors for `obj`."""
    yield from preflight(obj)


def count_errors(obj: typing.Any) -> int:
    """Count every preflight error for `obj`."""
    return preflight(obj).total


def error_paths(obj: typing.Any) -> list[Path]:
    """Return every preflight error path for `obj`."""
    return list(preflight(obj).paths)
