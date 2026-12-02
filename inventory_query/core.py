"""Decoding V8 payloads into shelf states and sparse-range compression."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from v8serialize import loads
from v8serialize.jstypes import JSArray, JSHole, JSUndefined


class CellStatus(str, Enum):
    """Ledger state of one physical shelf."""

    STOCK = "stock"
    """A decoded inventory value is present on the shelf."""

    CHECKED_EMPTY = "checked_empty"
    """Explicit ``null``: the shelf was inspected and has no stock."""

    REVOKED = "revoked"
    """Explicit ``undefined``: a previous entry was revoked."""

    ABSENT = "absent"
    """A real array hole / unwritten shelf / shelf removed by truncation."""


STATUS_LABEL_ZH: dict[CellStatus, str] = {
    CellStatus.STOCK: "有库存",
    CellStatus.CHECKED_EMPTY: "已查空(null)",
    CellStatus.REVOKED: "已撤回(undefined)",
    CellStatus.ABSENT: "无值(洞/移去)",
}


@dataclass(frozen=True, slots=True)
class CellState:
    """The ledger state observed at one shelf index."""

    status: CellStatus
    value: Any = None
    source: str | None = None

    def outcome_key(self) -> tuple[str, Any]:
        """Equality key used to merge identical outcomes across orders."""
        return (self.status.value, _stable_value_key(self.value))

    def label_zh(self) -> str:
        if self.status is CellStatus.STOCK:
            return f"有库存 {_display_value(self.value)}"
        return STATUS_LABEL_ZH[self.status]


ABSENT_STATE = CellState(CellStatus.ABSENT)


def _stable_value_key(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


def _display_value(value: Any) -> str:
    if isinstance(value, str):
        return repr(value)
    return str(value)


def jsonable_value(value: Any) -> Any:
    """Convert a decoded V8 value into a JSON-serializable representation."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if value is JSUndefined:
        return {"$v8": "undefined"}
    if value is JSHole:
        return {"$v8": "hole"}
    if isinstance(value, bytes):
        return {"$bytes_b64": _b64(value)}
    return {"$repr": repr(value)}


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode("ascii")


def state_to_dict(state: CellState | None) -> dict[str, Any]:
    """Serialise a :class:`CellState` for JSON reports."""
    if state is None:
        state = ABSENT_STATE
    result: dict[str, Any] = {
        "status": state.status.value,
        "label_zh": state.label_zh(),
        "source": state.source,
    }
    if state.status is CellStatus.STOCK:
        result["value"] = jsonable_value(state.value)
    return result


def cell_state_from_decoded(value: Any, *, source: str | None = None) -> CellState:
    """Map one decoded JSArray element to the inventory ledger semantics.

    The caller must only pass values returned for explicit element indexes
    (``JSArray.array.element_indexes()``), never ``JSHole`` reads, because a
    hole index is simply absent from the element mapping.
    """
    if value is None:
        return CellState(CellStatus.CHECKED_EMPTY, source=source)
    if value is JSUndefined:
        return CellState(CellStatus.REVOKED, source=source)
    if value is JSHole:
        return CellState(CellStatus.ABSENT, source=source)
    return CellState(CellStatus.STOCK, value=value, source=source)


@dataclass(frozen=True, slots=True)
class DecodedArray:
    """A decoded V8-serialized ``JSArray`` with holes resolved by v8serialize."""

    source: str
    sha256: str
    length: int
    entries: dict[int, CellState]
    raw_values: dict[int, Any]
    named_properties: dict[str, Any]

    def shelf_table(self) -> list[dict[str, Any]]:
        """Return one row per explicit shelf entry (holes omitted)."""
        return [
            {
                "index": index,
                **state_to_dict(self.entries[index]),
                "raw_repr": repr(self.raw_values[index]),
            }
            for index in sorted(self.entries)
        ]

    def property_table(self) -> list[dict[str, Any]]:
        return [
            {"key": key, "value": jsonable_value(value), "raw_repr": repr(value)}
            for key, value in self.named_properties.items()
        ]


def decode_v8_array(
    data: bytes | str | Path, *, source: str | None = None
) -> DecodedArray:
    """Decode a V8 serialization payload that contains a top-level JSArray.

    Real holes are recovered from ``JSArray.array``: only indexes reported by
    ``element_indexes()`` were actually written; reading any other index yields
    the library's ``JSHole`` marker.  String keys that are not canonical array
    indexes (such as ``"01"``) stay in ``JSArray.properties`` and never become
    shelf indexes.
    """
    if isinstance(data, (str, Path)):
        path = Path(data)
        blob = path.read_bytes()
        source_name = source or str(path)
    else:
        blob = bytes(data)
        source_name = source or "<bytes>"

    decoded = loads(blob)
    if not isinstance(decoded, JSArray):
        raise TypeError(
            f"expected a V8-serialized JSArray at {source_name}, "
            f"got {type(decoded).__name__}"
        )

    array_properties = decoded.array
    entries: dict[int, CellState] = {}
    raw_values: dict[int, Any] = {}
    for index in array_properties.element_indexes():
        value = array_properties[index]
        raw_values[index] = value
        entries[index] = cell_state_from_decoded(value)

    named_properties = {key: value for key, value in decoded.properties.items()}

    return DecodedArray(
        source=source_name,
        sha256=hashlib.sha256(blob).hexdigest(),
        length=len(array_properties),
        entries=entries,
        raw_values=raw_values,
        named_properties=named_properties,
    )


@dataclass(frozen=True, slots=True)
class Span:
    """A half-open index interval ``[start, end)``."""

    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start

    def range_label(self) -> str:
        if self.end - self.start == 1:
            return f"格{self.start}"
        return f"格{self.start}..{self.end - 1}"


@dataclass(frozen=True, slots=True)
class Region:
    """A compressed run of shelves sharing one ledger outcome."""

    start: int
    end: int
    state: CellState

    @property
    def length(self) -> int:
        return self.end - self.start

    def range_label(self) -> str:
        if self.end - self.start == 1:
            return f"格{self.start}"
        return f"格{self.start}..{self.end - 1}"


def compressed_regions(length: int, cells: dict[int, CellState]) -> list[Region]:
    """Compress a sparse ledger into maximal adjacent equal-state regions.

    Only the explicitly touched indexes are inspected; a long stretch of empty
    shelves is returned as one :class:`Region` instead of one entry per shelf.
    """
    if length < 0:
        raise ValueError("length must be non-negative")

    boundaries = {0, length}
    for index in cells:
        if 0 <= index < length:
            boundaries.add(index)
            boundaries.add(index + 1)
    points = sorted(boundaries)

    regions: list[Region] = []
    for left, right in zip(points, points[1:], strict=False):
        if right <= left:
            continue
        if right - left == 1 and left in cells:
            state = cells[left]
        else:
            # The segment contains no explicit cell (or spans several); every
            # shelf in it is an absent hole.
            state = ABSENT_STATE
        if regions and regions[-1].state.outcome_key() == state.outcome_key():
            previous = regions[-1]
            regions[-1] = Region(previous.start, right, previous.state)
        else:
            regions.append(Region(left, right, state))
    return regions


def hole_spans(length: int, used_indexes: list[int] | set[int]) -> list[Span]:
    """Return the maximal empty spans inside ``[0, length)``."""
    used = sorted(index for index in used_indexes if 0 <= index < length)
    spans: list[Span] = []
    cursor = 0
    for index in used:
        if index > cursor:
            spans.append(Span(cursor, index))
        cursor = index + 1
    if cursor < length:
        spans.append(Span(cursor, length))
    return spans
