"""Cadastral batch withdrawal (批量撤件) on top of an Rtree catalog.

The legacy cadastral catalog uses the public parcel number (公开宗地号) as
the Rtree entry ``id``.  Several registered physical records (原记录号, for
example ``R101``/``R102``/``R103``) may share the same public id and the
exact same border; the distinguishing physical record number is only readable
from the object saved with the index entry.  Plain ``Index.delete(id,
coordinates)`` cannot tell such twins apart (libspatialindex removes one
matching entry, chosen by the index traversal), so this module implements the
approved withdrawal-order entry point with:

* strict three-factor matching -- original record number read from the saved
  object, public id (the Rtree entry id) and an exact border;
* one spatial candidate traversal per hit ``(public id, exact border)`` group
  and group-scoped writes only;
* copy-on-write staging of the next catalog version and an atomic publish, so
  cross-process readers never observe a border group with surviving records
  temporarily emptied;
* a result listing the record numbers actually withdrawn and the lines that
  could not be verified (未核收), with reasons.

The legacy direct call ``Index.delete(public_id, border)`` is untouched and
remains usable on the same catalog files.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import fcntl  # POSIX advisory file locking
except ImportError:  # pragma: no cover - Windows has no fcntl
    fcntl = None  # type: ignore[assignment]

from .index import Index

__all__ = [
    "BatchResult",
    "BatchTransaction",
    "CadastralCatalog",
    "CadastralWithdrawal",
    "CatalogPaths",
    "LineOutcome",
    "UnconfirmedItem",
    "WithdrawalError",
    "WithdrawalOrder",
    "WithdrawalItem",
    "assign_record_number",
    "batch_withdraw",
    "apply_withdrawal_order",
    "withdraw_order",
    "withdraw_records",
    "batch_withdraw_records",
    "inspect_catalog",
    "load_order",
    "main",
    "normalize_border",
    "object_matches_record_no",
    "open_read_view",
    "read_record_no",
    "withdraw_batch",
]

RECORD_NO_KEYS: tuple[str, ...] = (
    "record_no",
    "record_number",
    "original_record_no",
    "original_record_number",
    "physical_record_no",
    "physical_record_number",
    "registration_no",
    "registration_number",
    "registry_no",
    "original_id",
    "record_id",
    "record_code",
    "原记录号",
    "原登记号",
    "登记号",
    "记录号",
    "物理记录号",
    "宗地记录号",
)

PUBLIC_NO_KEYS: tuple[str, ...] = (
    "public_no",
    "public_number",
    "public_id",
    "public_parcel_no",
    "parcel_no",
    "parcel_number",
    "parcel_id",
    "land_parcel_no",
    "宗地号",
    "公开号",
    "公开宗地号",
    "公开编号",
    "编号",
)

BORDER_KEYS: tuple[str, ...] = (
    "border",
    "bbox",
    "bounds",
    "box",
    "coordinates",
    "coords",
    "geom",
    "geometry",
    "envelope",
    "边框",
    "边界",
    "范围",
    "坐标",
    "四至",
)

_STATUS_WITHDRAWN = "withdrawn"
_STATUS_ALREADY = "already_withdrawn"
_STATUS_UNCONFIRMED = "unconfirmed"

_REASON_ORDER_NO_RECORD = "order_line_missing_record_no"
_REASON_GROUP_NOT_FOUND = "exact_border_group_not_found"
_REASON_NOT_REGISTERED = "target_record_number_unregistered"
_REASON_MISMATCH = "record_number_mismatch"
_REASON_AMBIGUOUS = "ambiguous_record_no"
_REASON_BAD_BORDER = "invalid_border"


class WithdrawalError(RuntimeError):
    """Base class for cadastral withdrawal failures."""


class CatalogMissingError(WithdrawalError):
    """The Rtree catalog files do not exist."""


class OrderValidationError(WithdrawalError):
    """The withdrawal order or one of its lines is invalid."""


class CommitVerificationError(WithdrawalError):
    """The staged or published catalog failed post-write verification."""


# ---------------------------------------------------------------------------
# Order model and normalization
# ---------------------------------------------------------------------------


def normalize_border(border: Any) -> tuple[float, float, float, float]:
    """Normalize a border to interleaved ``(xmin, ymin, xmax, ymax)`` floats.

    Accepted forms: a 4-number sequence in Rtree's default interleaved order,
    a mapping with min/max keys, or a GeoJSON-like Polygon geometry whose
    envelope is used.
    """
    if border is None:
        raise OrderValidationError("border is required")

    if isinstance(border, Mapping):
        return _border_from_mapping(border)

    if isinstance(border, (str, bytes)):
        raise OrderValidationError(
            f"border must be a sequence of 4 numbers, got {border!r}"
        )

    try:
        values = list(border)
    except TypeError as exc:
        raise OrderValidationError(
            f"border must be a sequence of 4 numbers, got {border!r}"
        ) from exc

    if len(values) == 1 and isinstance(values[0], Mapping):
        return _border_from_mapping(values[0])

    if len(values) != 4:
        geom = _border_from_geometry(values)
        if geom is not None:
            return geom
        raise OrderValidationError(
            f"border must contain exactly 4 coordinates, got {len(values)}"
        )

    try:
        nums: tuple[float, float, float, float] = (
            float(values[0]),
            float(values[1]),
            float(values[2]),
            float(values[3]),
        )
    except (TypeError, ValueError, IndexError) as exc:
        raise OrderValidationError(
            f"border coordinates must be numeric, got {border!r}"
        ) from exc

    xmin, ymin, xmax, ymax = nums
    if xmin > xmax or ymin > ymax:
        raise OrderValidationError(f"border has min greater than max: {nums}")
    return nums


def _border_from_mapping(
    mapping: Mapping[Any, Any],
) -> tuple[float, float, float, float]:
    for key in BORDER_KEYS:
        if (
            key in mapping
            and isinstance(mapping[key], (Sequence, Mapping))
            and not isinstance(mapping[key], (str, bytes))
        ):
            try:
                return normalize_border(mapping[key])
            except OrderValidationError:
                pass

    def _pick(keys: tuple[str, ...]) -> float | None:
        for key in keys:
            if key in mapping and mapping[key] is not None:
                try:
                    return float(mapping[key])
                except (TypeError, ValueError) as exc:
                    raise OrderValidationError(
                        f"border coordinate {key!r} not numeric"
                    ) from exc
        return None

    xmin = _pick(("xmin", "minx", "min_x", "west", "左"))
    ymin = _pick(("ymin", "miny", "min_y", "south", "下"))
    xmax = _pick(("xmax", "maxx", "max_x", "east", "右"))
    ymax = _pick(("ymax", "maxy", "max_y", "north", "上"))
    if xmin is not None and ymin is not None and xmax is not None and ymax is not None:
        if xmin > xmax or ymin > ymax:
            raise OrderValidationError(
                f"border has min greater than max: {xmin, ymin, xmax, ymax}"
            )
        return xmin, ymin, xmax, ymax

    geom = mapping.get("geometry")
    if isinstance(geom, Mapping):
        envelope = _border_from_geometry(geom.get("coordinates"))
        if envelope is not None:
            return envelope

    raise OrderValidationError(f"cannot interpret border mapping: {dict(mapping)}")


def _border_from_geometry(coordinates: Any) -> tuple[float, float, float, float] | None:
    """Envelope of a GeoJSON-style coordinate array (Polygon rings / points)."""
    scalars: list[float] = []

    def walk(node: Any) -> None:
        if isinstance(node, (int, float)) and not isinstance(node, bool):
            scalars.append(float(node))
        elif isinstance(node, (str, bytes)):
            return
        elif isinstance(node, Sequence):
            for child in node:
                walk(child)
        elif isinstance(node, Mapping):
            for value in node.values():
                walk(value)

    walk(coordinates)
    if len(scalars) >= 4 and len(scalars) % 2 == 0:
        xs = scalars[0::2]
        ys = scalars[1::2]
        if len(xs) == len(ys) and xs and ys:
            return min(xs), min(ys), max(xs), max(ys)
    return None


def normalize_public_no(value: Any) -> tuple[Any, int | None]:
    """Return ``(display value, integer rtree id)`` for a public number."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise OrderValidationError("public_no is required")
    if isinstance(value, bool):
        raise OrderValidationError(f"public_no must be numeric, got {value!r}")
    if isinstance(value, int):
        return value, value
    if isinstance(value, float) and value.is_integer():
        return value, int(value)
    text = str(value).strip()
    try:
        return text, int(text)
    except ValueError:
        try:
            number = float(text)
            if number.is_integer():
                return text, int(number)
        except ValueError:
            pass
        return text, None


def _borders_equal(
    left: Sequence[float], right: Sequence[float], tolerance: float = 0.0
) -> bool:
    if len(left) != 4 or len(right) != 4:
        return False
    return all(abs(float(a) - float(b)) <= tolerance for a, b in zip(left, right))


def read_record_no(obj: Any, keys: Sequence[str] = RECORD_NO_KEYS) -> str | None:
    """Read the registered physical record number from a saved index object."""
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        for key in keys:
            if key in obj:
                value = obj[key]
                if value is not None and str(value).strip():
                    return str(value).strip()
        return None
    if isinstance(obj, (str, int, float)) and not isinstance(obj, bool):
        return str(obj).strip()
    for key in keys:
        if hasattr(obj, key):
            value = getattr(obj, key)
            if value is not None and str(value).strip():
                return str(value).strip()
    return None


def _contains_scalar_equal(node: Any, target: str) -> bool:
    if isinstance(node, Mapping):
        return any(_contains_scalar_equal(value, target) for value in node.values())
    if isinstance(node, (list, tuple, set)):
        return any(_contains_scalar_equal(value, target) for value in node)
    if isinstance(node, (str, int, float)) and not isinstance(node, bool):
        return str(node).strip() == target
    return False


def object_matches_record_no(
    obj: Any, record_no: Any, keys: Sequence[str] = RECORD_NO_KEYS
) -> bool:
    """Strictly test whether a saved object carries the requested record no.

    Known schema keys/attributes are tried first; as a fallback the exact
    value is sought anywhere in a nested JSON-like object so catalogs using
    different field names still verify by the physical record number.
    """
    if record_no is None or (isinstance(record_no, str) and not record_no.strip()):
        return False
    target = str(record_no).strip()
    observed = read_record_no(obj, keys)
    if observed is not None:
        return observed == target
    return _contains_scalar_equal(obj, target)


@dataclass
class WithdrawalItem:
    """One approved line of a withdrawal order."""

    record_no: str | None
    public_no: Any
    border: tuple[float, float, float, float]
    line_id: str | None = None
    summary: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], line_index: int = 0) -> WithdrawalItem:
        if not isinstance(data, Mapping):
            raise OrderValidationError(
                f"order line {line_index} must be an object, got {type(data)!r}"
            )

        record_no = _first_value(data, RECORD_NO_KEYS)
        if record_no is not None:
            record_no = str(record_no).strip()
            if not record_no:
                record_no = None

        public_no = _first_value(data, PUBLIC_NO_KEYS)
        border_value = _first_value(data, BORDER_KEYS)
        if border_value is None:
            border_value = data.get("border")
        border = normalize_border(border_value)

        line_id = data.get("line_id") or data.get("id") or data.get("序号")
        summary = _first_value(
            data, ("summary", "display", "label", "摘要", "显示摘要", "备注")
        )

        return cls(
            record_no=record_no,
            public_no=public_no,
            border=border,
            line_id=str(line_id) if line_id is not None else None,
            summary=str(summary) if summary is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "record_no": self.record_no,
            "public_no": self.public_no,
            "border": list(self.border),
        }
        if self.line_id is not None:
            result["line_id"] = self.line_id
        if self.summary is not None:
            result["summary"] = self.summary
        return result


def _first_value(data: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


@dataclass
class WithdrawalOrder:
    """An approved withdrawal receipt (撤件单)."""

    items: list[WithdrawalItem]
    order_id: str | None = None
    receipt_no: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    source_sha256: str | None = None

    @classmethod
    def from_dict(cls, data: Any) -> WithdrawalOrder:
        if isinstance(data, WithdrawalOrder):
            return data
        lines: Any
        if isinstance(data, Sequence) and not isinstance(data, (str, bytes, Mapping)):
            lines = data
            raw: dict[str, Any] = {"items": list(lines)}
        elif isinstance(data, Mapping):
            raw = dict(data)
            lines = (
                raw.get("items")
                or raw.get("lines")
                or raw.get("withdrawals")
                or raw.get("撤件明细")
            )
            if lines is None:
                raise OrderValidationError(
                    "order document must contain an 'items' list"
                )
        else:
            raise OrderValidationError(f"unsupported order document: {type(data)!r}")

        if not isinstance(lines, Sequence) or isinstance(lines, (str, bytes)):
            raise OrderValidationError("order 'items' must be a list")

        items = [
            line
            if isinstance(line, WithdrawalItem)
            else WithdrawalItem.from_dict(line, index)
            for index, line in enumerate(lines)
        ]
        if not items:
            raise OrderValidationError("withdrawal order has no items")

        order_id = (
            raw.get("order_id")
            or raw.get("order_no")
            or raw.get("receipt_id")
            or raw.get("撤件单号")
        )
        receipt_no = raw.get("receipt_no") or raw.get("receipt") or raw.get("收件单号")
        metadata = {
            key: value
            for key, value in raw.items()
            if key
            not in {
                "items",
                "lines",
                "withdrawals",
                "撤件明细",
                "order_id",
                "order_no",
                "receipt_id",
                "撤件单号",
                "receipt_no",
                "receipt",
                "收件单号",
            }
        }
        return cls(
            items=items,
            order_id=str(order_id) if order_id is not None else None,
            receipt_no=str(receipt_no) if receipt_no is not None else None,
            metadata=metadata,
        )

    def canonical_json(self) -> str:
        payload = {
            "order_id": self.order_id,
            "items": [item.to_dict() for item in self.items],
        }
        return json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )

    def stable_order_id(self) -> str:
        if self.order_id:
            return self.order_id
        digest = hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()[:16]
        return f"order-{digest}"

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "order_id": self.stable_order_id(),
            "receipt_no": self.receipt_no,
            "items": [item.to_dict() for item in self.items],
        }
        result.update(self.metadata)
        return result

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path


def load_order(
    source: str | Path | Mapping[str, Any] | Sequence[Any] | WithdrawalOrder,
) -> WithdrawalOrder:
    """Load an order from a JSON path, a JSON string, a mapping/list, or an order."""
    if isinstance(source, WithdrawalOrder):
        return source
    if isinstance(source, (str, Path)):
        path = Path(source)
        try:
            is_file = path.is_file()
        except OSError:
            is_file = False
        if is_file:
            text = path.read_text(encoding="utf-8")
            order = WithdrawalOrder.from_dict(json.loads(text))
            order.source_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
            return order
        data = json.loads(os.fspath(source))
        return WithdrawalOrder.from_dict(data)
    return WithdrawalOrder.from_dict(source)


# ---------------------------------------------------------------------------
# Result model
# ---------------------------------------------------------------------------


class UnconfirmedItem(str):
    """A line that could not be verified, carrying the requested record number.

    It is a ``str`` subclass equal to the original record number so reports
    and assertions such as ``"R105" in result.unconfirmed`` keep working.
    """

    record_no: str | None
    reason: str
    public_no: Any
    border: tuple[float, ...] | None
    detail: str | None
    line_index: int

    def __new__(
        cls,
        record_no: Any,
        reason: str,
        *,
        public_no: Any = None,
        border: Sequence[float] | None = None,
        detail: str | None = None,
        line_index: int = -1,
    ) -> UnconfirmedItem:
        text = "" if record_no is None else str(record_no)
        instance = str.__new__(cls, text)
        instance.record_no = None if record_no is None else str(record_no)
        instance.reason = reason
        instance.public_no = public_no
        instance.border = tuple(border) if border is not None else None
        instance.detail = detail
        instance.line_index = line_index
        return instance

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_index": self.line_index,
            "record_no": self.record_no,
            "public_no": self.public_no,
            "border": list(self.border) if self.border is not None else None,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass
class LineOutcome:
    line_index: int
    record_no: str | None
    public_no: Any
    border: tuple[float, float, float, float]
    status: str
    reason: str | None = None
    detail: str | None = None
    matched_record_no: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_index": self.line_index,
            "record_no": self.record_no,
            "public_no": self.public_no,
            "border": list(self.border),
            "status": self.status,
            "reason": self.reason,
            "detail": self.detail,
            "matched_record_no": self.matched_record_no,
        }


@dataclass
class BatchResult:
    """Outcome of one batch withdrawal run."""

    catalog: str
    order_id: str
    committed: bool
    withdrawn: list[str] = field(default_factory=list)
    unconfirmed: list[UnconfirmedItem] = field(default_factory=list)
    already_withdrawn: list[str] = field(default_factory=list)
    lines: list[LineOutcome] = field(default_factory=list)
    generation: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def withdrawn_record_numbers(self) -> list[str]:
        return list(self.withdrawn)

    @property
    def unconfirmed_record_numbers(self) -> list[str]:
        return [item.record_no or str(item) for item in self.unconfirmed]

    @property
    def ok(self) -> bool:
        return not self.unconfirmed

    def to_dict(self) -> dict[str, Any]:
        return {
            "catalog": self.catalog,
            "order_id": self.order_id,
            "committed": self.committed,
            "generation": self.generation,
            "withdrawn": list(self.withdrawn),
            "already_withdrawn": list(self.already_withdrawn),
            "unconfirmed": [item.to_dict() for item in self.unconfirmed],
            "lines": [line.to_dict() for line in self.lines],
            "warnings": list(self.warnings),
        }

    def write_report(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path

    def summary(self) -> str:
        parts = [
            f"order={self.order_id} catalog={self.catalog} committed={self.committed}",
            f"withdrawn={self.withdrawn or []}",
            f"already_withdrawn={self.already_withdrawn or []}",
            f"unconfirmed={[item.to_dict() for item in self.unconfirmed] or []}",
        ]
        if self.warnings:
            parts.append(f"warnings={self.warnings}")
        return "; ".join(parts)


# ---------------------------------------------------------------------------
# Catalog paths and small readers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CatalogPaths:
    base: Path
    directory: Path
    prefix: str
    index_file: Path
    data_file: Path
    sidecar: Path
    lock_file: Path
    ledger_file: Path
    state_file: Path
    orders_dir: Path
    versions_dir: Path
    staging_dir: Path
    backup_dir: Path


def resolve_catalog(catalog: str | Path) -> CatalogPaths:
    """Resolve an Rtree index basename (the same argument ``Index`` takes)."""
    raw = Path(os.fspath(catalog))
    if raw.suffix in (".idx", ".dat"):
        base = raw.with_suffix("")
    else:
        base = raw

    directory = base.parent if str(base.parent) not in ("", ".") else Path(".")
    prefix = base.name
    sidecar = directory / f".{prefix}.cadastral"
    return CatalogPaths(
        base=base,
        directory=directory,
        prefix=prefix,
        index_file=Path(str(base) + ".idx"),
        data_file=Path(str(base) + ".dat"),
        sidecar=sidecar,
        lock_file=sidecar / "batch.lock",
        ledger_file=sidecar / "ledger.jsonl",
        state_file=sidecar / "state.json",
        orders_dir=sidecar / "orders",
        versions_dir=sidecar / "versions",
        staging_dir=sidecar / "staging",
        backup_dir=sidecar / "backup",
    )


@contextmanager
def open_read_view(
    catalog: str | Path, *, index_class: type[Index] = Index
) -> Iterator[Index]:
    """Open an intersection read view pinned to the catalog files at open time.

    On POSIX, an already-open ``Index`` keeps reading the old generation after
    a batch publishes a new one via rename; a newly opened view sees the
    committed generation.
    """
    paths = resolve_catalog(catalog)
    if not paths.index_file.exists():
        raise CatalogMissingError(f"no Rtree index at {paths.index_file}")
    index = index_class(str(paths.base))
    try:
        yield index
    finally:
        index.close()


def inspect_catalog(
    catalog: str | Path,
    window: Sequence[float] | None = None,
    *,
    exact_border: Sequence[float] | None = None,
    record_no: Any = None,
    keys: Sequence[str] = RECORD_NO_KEYS,
    index_class: type[Index] = Index,
) -> list[dict[str, Any]]:
    """Return the entries visible through ``intersection(objects=True)``."""
    with open_read_view(catalog, index_class=index_class) as index:
        if window is not None:
            query = normalize_border(window)
        else:
            bounds = index.bounds
            query = tuple(bounds) if bounds is not None else (0.0, 0.0, 0.0, 0.0)
        hits: list[dict[str, Any]] = []
        for item in index.intersection(query, objects=True):
            border = tuple(float(v) for v in item.bbox)
            if exact_border is not None and not _borders_equal(
                border, normalize_border(exact_border)
            ):
                continue
            obj = item.object
            if record_no is not None and not object_matches_record_no(
                obj, record_no, keys
            ):
                continue
            hits.append(
                {
                    "id": int(item.id),
                    "border": list(border),
                    "record_no": read_record_no(obj, keys),
                    "object": obj,
                }
            )
        return hits


# ---------------------------------------------------------------------------
# Planning and group-scoped rewrite
# ---------------------------------------------------------------------------


@dataclass
class MemberSnapshot:
    """Plain-Python copy of one index entry (safe after the query handle dies)."""

    entry_id: int
    border: tuple[float, float, float, float]
    obj: Any


@dataclass
class GroupPlan:
    public_no: Any
    public_id: int | None
    border: tuple[float, float, float, float]
    members: list[MemberSnapshot]
    line_indexes: list[int]
    target_member_positions: set[int] = field(default_factory=set)

    @property
    def key(self) -> tuple[Any, tuple[float, ...]]:
        return (
            self.public_id if self.public_id is not None else self.public_no,
            self.border,
        )


@dataclass
class _Plan:
    order: WithdrawalOrder
    order_id: str
    groups: list[GroupPlan]
    outcomes: list[LineOutcome]
    action_groups: list[GroupPlan]


def _snapshot_members(
    index: Index,
    border: tuple[float, float, float, float],
    public_no: Any,
    public_id: int | None,
    tolerance: float,
    keys: Sequence[str],
) -> list[MemberSnapshot]:
    members: list[MemberSnapshot] = []
    for item in index.intersection(border, objects=True):
        item_border = normalize_border(item.bbox)
        if not _borders_equal(item_border, border, tolerance):
            continue
        if public_id is not None:
            if int(item.id) != public_id:
                continue
        elif str(item.id) != str(public_no).strip():
            continue
        members.append(
            MemberSnapshot(entry_id=int(item.id), border=item_border, obj=item.object)
        )
    return members


def _plan_order(
    catalog: str | Path,
    order: WithdrawalOrder,
    *,
    keys: Sequence[str],
    tolerance: float,
    index_class: type[Index],
    committed_records: Mapping[str, set[str]],
) -> _Plan:
    paths = resolve_catalog(catalog)
    if not paths.index_file.exists():
        raise CatalogMissingError(f"no Rtree index at {paths.index_file}")

    order_id = order.stable_order_id()
    previously = committed_records.get(order_id, set())

    groups: dict[tuple[Any, tuple[float, ...]], GroupPlan] = {}
    line_group: list[GroupPlan | None] = [None] * len(order.items)

    reader = index_class(str(paths.base))
    try:
        for line_index, item in enumerate(order.items):
            public_display, public_id = normalize_public_no(item.public_no)
            group_key = (
                public_id if public_id is not None else public_display,
                item.border,
            )
            group = groups.get(group_key)
            if group is None:
                members = _snapshot_members(
                    reader, item.border, public_display, public_id, tolerance, keys
                )
                group = GroupPlan(
                    public_no=public_display,
                    public_id=public_id,
                    border=item.border,
                    members=members,
                    line_indexes=[],
                )
                groups[group_key] = group
            group.line_indexes.append(line_index)
            line_group[line_index] = group
    finally:
        reader.close()

    outcomes: list[LineOutcome] = []
    for line_index, item in enumerate(order.items):
        group = line_group[line_index]
        assert group is not None
        base_outcome = LineOutcome(
            line_index=line_index,
            record_no=item.record_no,
            public_no=item.public_no,
            border=item.border,
            status=_STATUS_UNCONFIRMED,
        )

        if not item.record_no:
            base_outcome.reason = _REASON_ORDER_NO_RECORD
            base_outcome.detail = "撤件单该行缺少原记录号，无法按物理记录核收"
            outcomes.append(base_outcome)
            continue

        target_positions = [
            pos
            for pos, member in enumerate(group.members)
            if object_matches_record_no(member.obj, item.record_no, keys)
        ]

        if len(target_positions) == 1:
            position = target_positions[0]
            group.target_member_positions.add(position)
            matched = (
                read_record_no(group.members[position].obj, keys) or item.record_no
            )
            base_outcome.status = _STATUS_WITHDRAWN
            base_outcome.matched_record_no = matched
            outcomes.append(base_outcome)
            continue

        if len(target_positions) > 1:
            base_outcome.reason = _REASON_AMBIGUOUS
            base_outcome.detail = (
                f"同组内有 {len(target_positions)} 条对象都携带原记录号 "
                f"{item.record_no!r}，拒绝猜测"
            )
            outcomes.append(base_outcome)
            continue

        requested = str(item.record_no)
        if requested in previously:
            base_outcome.status = _STATUS_ALREADY
            base_outcome.reason = "already_committed"
            base_outcome.detail = (
                "同一撤件单此前已正式提交撤下该原条号，当前目录已无此记录"
            )
            outcomes.append(base_outcome)
            continue

        observed = [read_record_no(member.obj, keys) for member in group.members]
        registered = [identity for identity in observed if identity is not None]
        unregistered_count = len(observed) - len(registered)
        if not group.members:
            base_outcome.reason = _REASON_GROUP_NOT_FOUND
            base_outcome.detail = (
                f"窗口 {list(item.border)} 内没有公开号 {item.public_no!r} "
                "且边框完全相同的记录组"
            )
        elif unregistered_count > 0:
            base_outcome.reason = _REASON_NOT_REGISTERED
            base_outcome.detail = (
                f"同公开号同边框组内有 {unregistered_count} 条旧项，"
                "其保存对象中没有可读取的原登记号；"
                f"撤单要求的 {requested!r} 尚无法核收，"
                "给该旧项补到可核原号后可用同一撤件单重跑，"
                "组内其他记录保持不动"
            )
        else:
            base_outcome.reason = _REASON_MISMATCH
            base_outcome.detail = (
                f"同组现有原条号 {registered}，均不等于撤单要求的 {requested!r}；"
                "同边框其他记录保持不动"
            )
        outcomes.append(base_outcome)

    action_groups = [
        group for group in groups.values() if group.target_member_positions
    ]
    return _Plan(
        order=order,
        order_id=order_id,
        groups=list(groups.values()),
        outcomes=outcomes,
        action_groups=action_groups,
    )


def _clear_and_rewrite_group(stage_index: Index, group: GroupPlan) -> None:
    """Rewrite one exact ``(public id, border)`` logical group on a stage index.

    Stock ``Index.delete(id, coords)`` cannot select between entries that share
    id and border (libspatialindex removes one traversal match).  The group is
    therefore cleared through the spatial index (one delete per member key)
    and every member except the verified targets is re-inserted with its
    original id, exact border and saved object.  The write is confined to the
    hit group; all other groups (including adjacent borders) are untouched.
    """
    public_id = (
        group.public_id if group.public_id is not None else int(str(group.public_no))
    )
    border = group.border
    for _ in group.members:
        stage_index.delete(public_id, border)

    target_positions = group.target_member_positions
    for position, member in enumerate(group.members):
        if position in target_positions:
            continue
        stage_index.insert(member.entry_id, member.border, member.obj)


def _verify_group_on_index(
    index: Index, group: GroupPlan, keys: Sequence[str]
) -> list[str]:
    problems: list[str] = []
    current = _snapshot_members(
        index, group.border, group.public_no, group.public_id, 0.0, keys
    )
    current_identities = [read_record_no(member.obj, keys) for member in current]
    for position in group.target_member_positions:
        target_no = read_record_no(group.members[position].obj, keys)
        if target_no is None:
            target_no = "?"
        if any(
            object_matches_record_no(member.obj, target_no, keys) for member in current
        ):
            problems.append(f"target record {target_no} still present after rewrite")
    survivor_count = len(group.members) - len(group.target_member_positions)
    if len(current) != survivor_count:
        problems.append(
            f"group {group.key}: expected {survivor_count} survivors, "
            f"found {len(current)} (identities={current_identities})"
        )
    return problems


# ---------------------------------------------------------------------------
# Transaction: prepare next version, then atomically publish
# ---------------------------------------------------------------------------


class BatchTransaction:
    """Phase-controlled batch withdrawal transaction.

    Typical use::

        tx = BatchTransaction(catalog, order)
        with tx:
            plan = tx.plan()
            tx.stage()
            for group in plan.action_groups:
                tx.apply_group(group)
            tx.verify_stage(plan)
            result = tx.commit(plan)

    Abandoning the transaction before ``commit`` (or killing the process)
    leaves the live catalog untouched; a later run with the same order starts
    from the still-current generation.
    """

    def __init__(
        self,
        catalog: str | Path,
        order: str | Path | Mapping[str, Any] | Sequence[Any] | WithdrawalOrder,
        *,
        record_keys: Sequence[str] = RECORD_NO_KEYS,
        border_tolerance: float = 0.0,
        index_class: type[Index] = Index,
        lock_timeout: float = 30.0,
        use_lock: bool = True,
        progress: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.paths = resolve_catalog(catalog)
        self.order = load_order(order)
        self.record_keys = tuple(record_keys)
        self.border_tolerance = float(border_tolerance)
        self.index_class = index_class
        self.lock_timeout = lock_timeout
        self.use_lock = use_lock
        self.progress = progress

        self._lock_handle: Any = None
        self._stage_run_dir: Path | None = None
        self._stage_base: Path | None = None
        self._stage_index: Index | None = None
        self._backup_dir: Path | None = None
        self._closed = False
        self.committed = False
        self.result: BatchResult | None = None

    # -- locking -----------------------------------------------------------

    def acquire(self) -> BatchTransaction:
        self.paths.sidecar.mkdir(parents=True, exist_ok=True)
        self.paths.staging_dir.mkdir(parents=True, exist_ok=True)
        self.paths.orders_dir.mkdir(parents=True, exist_ok=True)
        self.paths.versions_dir.mkdir(parents=True, exist_ok=True)

        if self.use_lock and fcntl is not None:
            self._lock_handle = open(self.paths.lock_file, "a+", encoding="utf-8")
            deadline = time.monotonic() + self.lock_timeout
            while True:
                try:
                    fcntl.flock(
                        self._lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                    )
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self._lock_handle.close()
                        self._lock_handle = None
                        raise WithdrawalError(
                            f"catalog {self.paths.base} is locked by another batch"
                        )
                    time.sleep(0.05)

        self._sweep_stale_staging()
        return self

    def _sweep_stale_staging(self) -> None:
        if not self.paths.staging_dir.exists():
            return
        for child in self.paths.staging_dir.glob("run-*"):
            shutil.rmtree(child, ignore_errors=True)

    def __enter__(self) -> BatchTransaction:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None and not self.committed:
            self.abort()
        else:
            self.close()

    # -- planning ----------------------------------------------------------

    def read_committed(self) -> dict[str, set[str]]:
        committed: dict[str, set[str]] = {}
        ledger = self.paths.ledger_file
        if not ledger.exists():
            return committed
        for line in ledger.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            order_id = event.get("order_id")
            if order_id is None:
                continue
            bucket = committed.setdefault(str(order_id), set())
            for record_no in event.get("withdrawn", []):
                bucket.add(str(record_no))
        return committed

    def plan(self) -> _Plan:
        return _plan_order(
            self.paths.base,
            self.order,
            keys=self.record_keys,
            tolerance=self.border_tolerance,
            index_class=self.index_class,
            committed_records=self.read_committed(),
        )

    # -- staging -----------------------------------------------------------

    def stage(self) -> Path:
        """Copy the current catalog to a private next-version stage."""
        if not self.paths.index_file.exists():
            raise CatalogMissingError(f"no Rtree index at {self.paths.index_file}")
        run_id = f"run-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        run_dir = self.paths.staging_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        stage_base = run_dir / self.paths.prefix
        shutil.copyfile(self.paths.index_file, Path(str(stage_base) + ".idx"))
        shutil.copyfile(self.paths.data_file, Path(str(stage_base) + ".dat"))
        self._stage_run_dir = run_dir
        self._stage_base = stage_base
        return stage_base

    def open_stage(self) -> Index:
        if self._stage_base is None:
            self.stage()
        assert self._stage_base is not None
        self._stage_index = self.index_class(str(self._stage_base))
        return self._stage_index

    def apply_group(self, group: GroupPlan) -> None:
        stage_index = self._stage_index or self.open_stage()
        _clear_and_rewrite_group(stage_index, group)
        if self.progress is not None:
            self.progress(
                "group_applied",
                {
                    "group": group.key,
                    "members": len(group.members),
                    "removed": sorted(
                        {
                            (
                                read_record_no(group.members[pos].obj, self.record_keys)
                                or "?"
                            )
                            for pos in group.target_member_positions
                        }
                    ),
                },
            )

    def verify_stage(self, plan: _Plan) -> None:
        if self._stage_index is not None:
            self._stage_index.close()
            self._stage_index = None
        assert self._stage_base is not None
        verify_index = self.index_class(str(self._stage_base))
        try:
            problems: list[str] = []
            for group in plan.action_groups:
                problems.extend(
                    _verify_group_on_index(verify_index, group, self.record_keys)
                )
        finally:
            verify_index.close()
        if problems:
            raise CommitVerificationError("; ".join(problems))

    # -- commit / abort ----------------------------------------------------

    def commit(
        self, plan: _Plan, *, report_path: str | Path | None = None
    ) -> BatchResult:
        assert self._stage_base is not None and self._stage_run_dir is not None
        warnings: list[str] = []

        generation = self._next_generation()
        backup_dir = self.paths.backup_dir / f"pre-{uuid.uuid4().hex[:8]}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.paths.index_file, backup_dir / self.paths.index_file.name)
        shutil.copyfile(self.paths.data_file, backup_dir / self.paths.data_file.name)
        self._backup_dir = backup_dir

        stage_idx = Path(str(self._stage_base) + ".idx")
        stage_dat = Path(str(self._stage_base) + ".dat")
        try:
            os.replace(stage_idx, self.paths.index_file)
            os.replace(stage_dat, self.paths.data_file)
            _fsync_directory(self.paths.directory)
        except OSError as exc:
            self._restore_backup(backup_dir)
            raise WithdrawalError(
                f"publish failed and previous catalog restored: {exc}"
            ) from exc

        try:
            live_index = self.index_class(str(self.paths.base))
            try:
                problems: list[str] = []
                for group in plan.action_groups:
                    problems.extend(
                        _verify_group_on_index(live_index, group, self.record_keys)
                    )
            finally:
                live_index.close()
            if problems:
                raise CommitVerificationError("; ".join(problems))
        except CommitVerificationError:
            self._restore_backup(backup_dir)
            raise
        except (
            Exception
        ) as exc:  # verification tooling failure must not leave mixed state
            self._restore_backup(backup_dir)
            raise WithdrawalError(f"post-commit verification failed: {exc}") from exc

        withdrawn = [
            outcome.matched_record_no or outcome.record_no or ""
            for outcome in plan.outcomes
            if outcome.status == _STATUS_WITHDRAWN
        ]
        already = [
            outcome.record_no or ""
            for outcome in plan.outcomes
            if outcome.status == _STATUS_ALREADY and outcome.record_no
        ]
        unconfirmed = [
            UnconfirmedItem(
                line.record_no,
                line.reason or "unconfirmed",
                public_no=line.public_no,
                border=line.border,
                detail=line.detail,
                line_index=line.line_index,
            )
            for line in plan.outcomes
            if line.status == _STATUS_UNCONFIRMED
        ]

        result = BatchResult(
            catalog=str(self.paths.base),
            order_id=plan.order_id,
            committed=True,
            withdrawn=[number for number in withdrawn if number],
            unconfirmed=unconfirmed,
            already_withdrawn=[number for number in already if number],
            lines=list(plan.outcomes),
            generation=generation,
            warnings=warnings,
        )

        self._record_commit(plan, result, generation, warnings)
        shutil.rmtree(backup_dir, ignore_errors=True)
        shutil.rmtree(self._stage_run_dir, ignore_errors=True)
        self._backup_dir = None
        self._stage_run_dir = None
        self.committed = True
        self.result = result

        if report_path is not None:
            result.write_report(report_path)
        return result

    def _next_generation(self) -> int:
        state = self._read_state()
        return int(state.get("generation", 0)) + 1

    def _read_state(self) -> dict[str, Any]:
        if self.paths.state_file.exists():
            try:
                return json.loads(self.paths.state_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return {}
        return {}

    def _record_commit(
        self, plan: _Plan, result: BatchResult, generation: int, warnings: list[str]
    ) -> None:
        try:
            event = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "order_id": plan.order_id,
                "order_sha256": self.order.source_sha256,
                "receipt_no": self.order.receipt_no,
                "generation": generation,
                "withdrawn": list(result.withdrawn),
                "already_withdrawn": list(result.already_withdrawn),
                "unconfirmed": [item.to_dict() for item in result.unconfirmed],
            }
            with open(self.paths.ledger_file, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

            archive = self.paths.orders_dir / f"{_safe_name(plan.order_id)}.json"
            archive.write_text(
                json.dumps(self.order.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            version_dir = (
                self.paths.versions_dir / f"v{generation:06d}" / self.paths.prefix
            )
            version_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.paths.index_file, Path(str(version_dir) + ".idx"))
            shutil.copyfile(self.paths.data_file, Path(str(version_dir) + ".dat"))

            state = {
                "generation": generation,
                "last_order_id": plan.order_id,
                "updated_at": event["ts"],
                "withdrawn": list(result.withdrawn),
            }
            self.paths.state_file.write_text(
                json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            warnings.append(f"audit/version metadata could not be written: {exc}")

    def _restore_backup(self, backup_dir: Path) -> None:
        try:
            shutil.copyfile(
                backup_dir / self.paths.index_file.name, self.paths.index_file
            )
            shutil.copyfile(
                backup_dir / self.paths.data_file.name, self.paths.data_file
            )
            _fsync_directory(self.paths.directory)
        except OSError:
            pass

    def abort(self) -> None:
        """Discard the staged next version without touching the live catalog."""
        if self._stage_index is not None:
            try:
                self._stage_index.close()
            except Exception:
                pass
            self._stage_index = None
        if self._stage_run_dir is not None:
            shutil.rmtree(self._stage_run_dir, ignore_errors=True)
            self._stage_run_dir = None
        self._release_lock()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._stage_index is not None:
            try:
                self._stage_index.close()
            except Exception:
                pass
            self._stage_index = None
        if self._stage_run_dir is not None and not self.committed:
            shutil.rmtree(self._stage_run_dir, ignore_errors=True)
            self._stage_run_dir = None
        self._release_lock()

    def _release_lock(self) -> None:
        if self._lock_handle is not None:
            if fcntl is not None:
                try:
                    fcntl.flock(self._lock_handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                self._lock_handle.close()
            except OSError:
                pass
            self._lock_handle = None


def _fsync_directory(directory: Path) -> None:
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _safe_name(value: str) -> str:
    return (
        "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in value)[
            :120
        ]
        or "order"
    )


# ---------------------------------------------------------------------------
# High-level entry point
# ---------------------------------------------------------------------------


def withdraw_batch(
    catalog: str | Path,
    order: str | Path | Mapping[str, Any] | Sequence[Any] | WithdrawalOrder,
    *,
    record_keys: Sequence[str] = RECORD_NO_KEYS,
    border_tolerance: float = 0.0,
    index_class: type[Index] = Index,
    lock_timeout: float = 30.0,
    report_path: str | Path | None = None,
    progress: Callable[[str, dict[str, Any]], None] | None = None,
) -> BatchResult:
    """Apply an approved withdrawal order to a local Rtree cadastral catalog.

    ``catalog`` is the Rtree index basename, exactly as passed to
    :class:`rtree.index.Index` (the ``.idx``/``.dat`` files are derived).
    ``order`` is a :class:`WithdrawalOrder`, a JSON path/string, or a mapping
    with an ``items`` list where each line has ``record_no``, ``public_no``
    and ``border``.

    Returns a :class:`BatchResult` whose ``withdrawn`` lists the original
    record numbers actually removed and whose ``unconfirmed`` lists the lines
    that could not be verified with reasons.  Confirmed lines are published as
    one new catalog generation; the live files are only replaced after the
    whole staged batch is verified.
    """
    transaction = BatchTransaction(
        catalog,
        order,
        record_keys=record_keys,
        border_tolerance=border_tolerance,
        index_class=index_class,
        lock_timeout=lock_timeout,
        progress=progress,
    )
    transaction.acquire()
    try:
        plan = transaction.plan()
        if not plan.action_groups:
            result = BatchResult(
                catalog=str(transaction.paths.base),
                order_id=plan.order_id,
                committed=False,
                withdrawn=[],
                unconfirmed=[
                    UnconfirmedItem(
                        line.record_no,
                        line.reason or _STATUS_UNCONFIRMED,
                        public_no=line.public_no,
                        border=line.border,
                        detail=line.detail,
                        line_index=line.line_index,
                    )
                    for line in plan.outcomes
                    if line.status == _STATUS_UNCONFIRMED
                ],
                already_withdrawn=[
                    line.record_no or ""
                    for line in plan.outcomes
                    if line.status == _STATUS_ALREADY and line.record_no
                ],
                lines=list(plan.outcomes),
            )
            if report_path is not None:
                result.write_report(report_path)
            transaction.committed = True
            transaction.result = result
            return result

        transaction.stage()
        for group in plan.action_groups:
            transaction.apply_group(group)
        transaction.verify_stage(plan)
        return transaction.commit(plan, report_path=report_path)
    finally:
        transaction.close()


# Descriptive aliases for callers that prefer the domain verb.
batch_withdraw = withdraw_batch
apply_withdrawal_order = withdraw_batch
withdraw_order = withdraw_batch
withdraw_records = withdraw_batch
batch_withdraw_records = withdraw_batch


# ---------------------------------------------------------------------------
# Supplementary registration of a missing original record number
# ---------------------------------------------------------------------------


def assign_record_number(
    catalog: str | Path,
    public_no: Any,
    border: Sequence[float],
    record_no: Any,
    *,
    record_key: str = "record_no",
    record_keys: Sequence[str] = RECORD_NO_KEYS,
    index_class: type[Index] = Index,
    lock_timeout: float = 30.0,
) -> BatchResult:
    """Give the unregistered twin in a hit group a verifiable original number.

    Finds the exact ``(public_no, border)`` group, selects the member whose
    saved object has no readable original record number (the group must
    contain exactly one such member), and rewrites the group with that
    member's object carrying ``record_key=record_no``.  The same
    copy-on-write/publish protocol as :func:`withdraw_batch` is used, so the
    fix is atomic and readers keep snapshot semantics.
    """
    normalized_border = normalize_border(border)
    order = WithdrawalOrder(
        items=[
            WithdrawalItem(
                record_no=None, public_no=public_no, border=normalized_border
            )
        ],
        order_id=f"assign-{_safe_name(str(public_no))}-{_safe_name(str(record_no))}",
    )
    transaction = BatchTransaction(
        catalog,
        order,
        record_keys=record_keys,
        index_class=index_class,
        lock_timeout=lock_timeout,
    )
    transaction.acquire()
    try:
        plan = transaction.plan()
        if not plan.groups or not plan.groups[0].members:
            raise WithdrawalError(
                f"no exact group for public_no={public_no!r} "
                f"border={list(normalized_border)}"
            )
        group = plan.groups[0]
        unregistered_positions = [
            position
            for position, member in enumerate(group.members)
            if read_record_no(member.obj, record_keys) is None
        ]
        if len(unregistered_positions) != 1:
            raise WithdrawalError(
                "expected exactly one member without an original record number "
                f"in group {group.key}, found {len(unregistered_positions)}"
            )
        target_position = unregistered_positions[0]
        target_member = group.members[target_position]

        if isinstance(target_member.obj, Mapping):
            supplemented_object = dict(target_member.obj)
            supplemented_object[record_key] = record_no
        else:
            supplemented_object = {record_key: record_no, "value": target_member.obj}

        transaction.stage()
        stage_index = transaction.open_stage()
        try:
            public_id = (
                group.public_id
                if group.public_id is not None
                else int(str(group.public_no))
            )
            for _ in group.members:
                stage_index.delete(public_id, group.border)
            for position, member in enumerate(group.members):
                if position == target_position:
                    stage_index.insert(
                        member.entry_id, member.border, supplemented_object
                    )
                else:
                    stage_index.insert(member.entry_id, member.border, member.obj)
        finally:
            stage_index.close()
            transaction._stage_index = None

        verify_index = index_class(str(transaction._stage_base))
        try:
            current = _snapshot_members(
                verify_index,
                group.border,
                group.public_no,
                group.public_id,
                0.0,
                record_keys,
            )
        finally:
            verify_index.close()
        if len(current) != len(group.members):
            raise CommitVerificationError(
                "supplement rewrite changed group size: "
                f"expected {len(group.members)}, found {len(current)}"
            )
        if not any(
            object_matches_record_no(member.obj, record_no, record_keys)
            for member in current
        ):
            raise CommitVerificationError(
                "supplemented record number not readable after rewrite"
            )

        outcome = LineOutcome(
            line_index=0,
            record_no=str(record_no),
            public_no=public_no,
            border=group.border,
            status=_STATUS_WITHDRAWN,
            matched_record_no=str(record_no),
        )
        commit_plan = _Plan(
            order=order,
            order_id=order.stable_order_id(),
            groups=[group],
            outcomes=[outcome],
            action_groups=[group],
        )
        return transaction.commit(commit_plan)
    finally:
        transaction.close()


# ---------------------------------------------------------------------------
# Catalog handle convenience wrapper
# ---------------------------------------------------------------------------


class CadastralCatalog:
    """A cadastral catalog bound to an Rtree index basename.

    Provides the batch entry plus read/inspect and supplementary-registration
    helpers without repeating the catalog path.
    """

    def __init__(
        self,
        catalog: str | Path,
        *,
        record_keys: Sequence[str] = RECORD_NO_KEYS,
        border_tolerance: float = 0.0,
        index_class: type[Index] = Index,
        lock_timeout: float = 30.0,
    ) -> None:
        self.catalog = str(catalog)
        self.paths = resolve_catalog(catalog)
        self.record_keys = tuple(record_keys)
        self.border_tolerance = float(border_tolerance)
        self.index_class = index_class
        self.lock_timeout = lock_timeout

    def withdraw(
        self,
        order: str | Path | Mapping[str, Any] | Sequence[Any] | WithdrawalOrder,
        *,
        report_path: str | Path | None = None,
        progress: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> BatchResult:
        return withdraw_batch(
            self.catalog,
            order,
            record_keys=self.record_keys,
            border_tolerance=self.border_tolerance,
            index_class=self.index_class,
            lock_timeout=self.lock_timeout,
            report_path=report_path,
            progress=progress,
        )

    def read_view(self) -> AbstractContextManager[Index]:
        return open_read_view(self.catalog, index_class=self.index_class)

    def inspect(
        self,
        window: Sequence[float] | None = None,
        *,
        exact_border: Sequence[float] | None = None,
        record_no: Any = None,
    ) -> list[dict[str, Any]]:
        return inspect_catalog(
            self.catalog,
            window=window,
            exact_border=exact_border,
            record_no=record_no,
            keys=self.record_keys,
            index_class=self.index_class,
        )

    def assign_record_number(
        self,
        public_no: Any,
        border: Sequence[float],
        record_no: Any,
        *,
        record_key: str = "record_no",
    ) -> BatchResult:
        return assign_record_number(
            self.catalog,
            public_no,
            border,
            record_no,
            record_key=record_key,
            record_keys=self.record_keys,
            index_class=self.index_class,
            lock_timeout=self.lock_timeout,
        )


CadastralWithdrawal = CadastralCatalog


# ---------------------------------------------------------------------------
# Command line entry point
# ---------------------------------------------------------------------------


def _build_parser() -> Any:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m rtree.cadastral",
        description="本机 Rtree 旧目录批量撤件入口 (cadastral batch withdrawal)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    withdraw = sub.add_parser("withdraw", help="按撤件单批量撤下原地块记录")
    withdraw.add_argument(
        "-c", "--catalog", required=True, help="Rtree 索引基名 (同 Index 参数)"
    )
    withdraw.add_argument("-o", "--order", required=True, help="撤件单 JSON 路径")
    withdraw.add_argument("-r", "--report", help="结果报告 JSON 输出路径")
    withdraw.add_argument("--lock-timeout", type=float, default=30.0)
    withdraw.add_argument(
        "--tolerance", type=float, default=0.0, help="边框坐标容差 (默认严格相等)"
    )
    withdraw.add_argument(
        "--record-key",
        action="append",
        default=None,
        help="对象内原记录号字段名 (可多次)",
    )
    withdraw.add_argument(
        "--strict", action="store_true", help="存在未核收行时以退出码 3 结束"
    )

    inspect = sub.add_parser(
        "inspect", help="用 intersection(objects=True) 核验目录内物件"
    )
    inspect.add_argument("-c", "--catalog", required=True)
    inspect.add_argument("--window", help="查询窗口 xmin,ymin,xmax,ymax")
    inspect.add_argument("--exact-border", help="只保留边框完全相等的条目")
    inspect.add_argument("--record-no", help="只保留携带该原记录号的条目")
    inspect.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "inspect":
        window = None
        if args.window:
            window = normalize_border([float(part) for part in args.window.split(",")])
        exact = None
        if args.exact_border:
            exact = normalize_border(
                [float(part) for part in args.exact_border.split(",")]
            )
        hits = inspect_catalog(
            args.catalog, window=window, exact_border=exact, record_no=args.record_no
        )
        if args.json:
            print(json.dumps(hits, ensure_ascii=False, indent=2, default=str))
        else:
            for hit in hits:
                print(
                    f"id={hit['id']} record_no={hit['record_no']} "
                    f"border={hit['border']} object={hit['object']!r}"
                )
            print(f"共 {len(hits)} 条")
        return 0

    if args.command == "withdraw":
        keys = tuple(args.record_key) if args.record_key else RECORD_NO_KEYS
        order = load_order(args.order)
        result = withdraw_batch(
            args.catalog,
            order,
            record_keys=keys,
            border_tolerance=args.tolerance,
            lock_timeout=args.lock_timeout,
            report_path=args.report,
        )
        print(f"撤件单 {result.order_id} -> {args.catalog}")
        print(f"实际撤下原条号: {result.withdrawn}")
        print(f"此前已撤: {result.already_withdrawn}")
        if result.unconfirmed:
            for item in result.unconfirmed:
                detail = item.detail or ""
                print(f"未核收原条号: {item.record_no} [{item.reason}] {detail}")
        else:
            print("未核收原条号: []")
        print(f"提交版本: generation={result.generation} committed={result.committed}")
        if args.report:
            print(f"结果报告: {args.report}")
        if args.strict and result.unconfirmed:
            return 3
        return 0

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
