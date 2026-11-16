"""
Key-range based reconciliation between two SQLite tables.

The checklists produced here compare the two sides on the *actual overlapping
key interval* within a declared primary-key range, never on fixed row offsets:
a single row inserted at the beginning of one side shifts every later row, so
hashing every thousandth row by position would report every later segment as
different even when the data is otherwise identical.

A :class:`KeyRangeChecklist` is subdivisible - each uncertain interval can be
split into smaller intervals - and intervals whose hashes match are never
re-read, so business values are only fetched for intervals that differ or
where the evidence is insufficient.

Every summary is bound to the read it was generated from via
:attr:`KeyRangeSummary.snapshot_id`. Summaries produced under different
snapshots are refused rather than mixed, because a snapshot swap can change
the rows underneath an otherwise identical range.
"""

from __future__ import annotations

import base64
import collections
import dataclasses
import hashlib
import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .db import Table, quote_identifier

#: SQLite storage classes, as reported by ``typeof()`` - note that NULL and
#: BLOB are first-class categories rather than being collapsed into str/None.
SQLITE_TYPES = ("null", "integer", "real", "text", "blob")


@dataclass(frozen=True)
class TypedValue:
    """
    A value paired with its SQLite storage class.

    ``None`` cannot distinguish SQL ``NULL`` from a missing value, and a
    ``bytes`` payload alone does not say whether it was stored as a BLOB, so
    the type tag is kept explicitly. Python booleans are stored by SQLite as
    integers and therefore read back as ``int``.
    """

    type: str
    value: Any

    def to_json(self) -> dict[str, Any]:
        if self.type == "blob":
            return {"type": self.type, "value": _b64encode(self.value)}
        return {"type": self.type, "value": self.value}

    @classmethod
    def from_json(cls, doc: dict[str, Any]) -> "TypedValue":
        if doc["type"] == "blob":
            return cls(doc["type"], base64.b64decode(doc["value"]))
        return cls(doc["type"], doc["value"])


def _b64encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _json_default(value: Any) -> Any:
    if isinstance(value, TypedValue):
        return value.to_json()
    if isinstance(value, bytes):
        return {"type": "blob", "value": _b64encode(value)}
    return repr(value)


@dataclass(frozen=True)
class KeyRange:
    """
    A half-open key interval ``[lower, upper)`` ordered by the declared
    composite primary key. Either bound may be ``None`` to mean unbounded.

    Key tuples follow primary-key declaration order. For a single-column
    primary key the key is still represented as a one-element tuple.
    """

    lower: tuple[Any, ...] | None = None
    upper: tuple[Any, ...] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "lower": None if self.lower is None else [_encode_key_part(v) for v in self.lower],
            "upper": None if self.upper is None else [_encode_key_part(v) for v in self.upper],
        }

    @classmethod
    def from_json(cls, doc: dict[str, Any]) -> "KeyRange":
        return cls(
            lower=None
            if doc["lower"] is None
            else tuple(_decode_key_part(part) for part in doc["lower"]),
            upper=None
            if doc["upper"] is None
            else tuple(_decode_key_part(part) for part in doc["upper"]),
        )


def _encode_key_part(value: Any) -> Any:
    if isinstance(value, TypedValue):
        return value.to_json()
    if isinstance(value, bytes):
        return TypedValue("blob", value).to_json()
    if value is None:
        return TypedValue("null", None).to_json()
    return value


def _decode_key_part(part: Any) -> Any:
    if isinstance(part, dict) and "type" in part:
        return TypedValue.from_json(part).value
    return part


def _decode_key_tuple(value: Any) -> tuple[Any, ...] | None:
    if value is None:
        return None
    return tuple(_decode_key_part(part) for part in value)


@dataclass(frozen=True)
class KeyRangeSummary:
    """
    A compact summary of every row observed inside one :class:`KeyRange`.

    :param range: the interval that was read
    :param count: number of rows whose keys fall inside the interval
    :param first_key: smallest key actually observed, or ``None`` when empty
    :param last_key: largest key actually observed, or ``None`` when empty
    :param row_hash: aggregate hash of ordered keys, storage types and values
    :param snapshot_id: identity of the read snapshot this summary came from
    :param observed_lower: smallest key observed on this side, if any
    :param observed_upper: largest key observed on this side, if any
    """

    range: KeyRange
    count: int
    first_key: tuple[Any, ...] | None
    last_key: tuple[Any, ...] | None
    row_hash: str
    snapshot_id: str
    observed_lower: tuple[Any, ...] | None = None
    observed_upper: tuple[Any, ...] | None = None

    def to_json(self) -> dict[str, Any]:
        doc = dataclasses.asdict(self)
        doc["range"] = self.range.to_json()
        for name in ("first_key", "last_key", "observed_lower", "observed_upper"):
            value = getattr(self, name)
            doc[name] = None if value is None else [_encode_key_part(v) for v in value]
        return doc

    @classmethod
    def from_json(cls, doc: dict[str, Any]) -> "KeyRangeSummary":
        return cls(
            range=KeyRange.from_json(doc["range"]),
            count=doc["count"],
            first_key=_decode_key_tuple(doc["first_key"]),
            last_key=_decode_key_tuple(doc["last_key"]),
            row_hash=doc["row_hash"],
            snapshot_id=doc["snapshot_id"],
            observed_lower=_decode_key_tuple(doc["observed_lower"]),
            observed_upper=_decode_key_tuple(doc["observed_upper"]),
        )


@dataclass(frozen=True)
class RangeChecklistItem:
    """
    One entry of a :class:`KeyRangeChecklist`.

    :param status: ``equal``, ``different`` or ``uncertain``
    :param range: the interval this verdict applies to, clipped to the keys
      observed on both sides
    :param left_summary: summary from the left side, when one was produced
    :param right_summary: summary from the right side, when one was produced
    :param detail: human-readable reason, including the snapshot mismatch
      rule and any schema incompatibility
    """

    status: str
    range: KeyRange
    left_summary: KeyRangeSummary | None = None
    right_summary: KeyRangeSummary | None = None
    detail: str = ""

    @property
    def can_subdivide(self) -> bool:
        "Whether :meth:`KeyRangeChecklist.subdivide` can narrow this item."
        if self.status != "uncertain":
            return False
        counts = [
            summary.count
            for summary in (self.left_summary, self.right_summary)
            if summary is not None
        ]
        return bool(counts) and max(counts) > 1

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "range": self.range.to_json(),
            "left_summary": None if self.left_summary is None else self.left_summary.to_json(),
            "right_summary": None
            if self.right_summary is None
            else self.right_summary.to_json(),
            "detail": self.detail,
            "can_subdivide": self.can_subdivide,
        }


@dataclass
class KeyRangeChecklist:
    """
    Subdivisable reconciliation checklist for one table pair.

    Build one with :func:`reconcile_table_ranges`. Items marked ``equal`` need
    no further work; ``uncertain`` items can be passed back to
    :meth:`subdivide` for finer-grained summaries, and any item can be
    resolved with :func:`diff_key_range`.
    """

    table: str
    key_columns: tuple[str, ...]
    left_snapshot_id: str
    right_snapshot_id: str
    items: list[RangeChecklistItem] = field(default_factory=list)
    #: Declared-schema differences (for example column type affinity drift)
    #: that do not prevent a cell-by-cell comparison but explain why values
    #: that look equal in Python may be stored with different storage classes.
    schema_warnings: list[str] = field(default_factory=list)
    #: Tables used to build this checklist, retained so subdivide() can re-read
    #: without the caller passing them again. Checklists rebuilt from JSON leave
    #: these as None and must pass tables explicitly to subdivide().
    left_table: Table | None = field(default=None, compare=False)
    right_table: Table | None = field(default=None, compare=False)

    def to_json(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "key_columns": list(self.key_columns),
            "left_snapshot_id": self.left_snapshot_id,
            "right_snapshot_id": self.right_snapshot_id,
            "schema_warnings": list(self.schema_warnings),
            "items": [item.to_json() for item in self.items],
        }

    @classmethod
    def from_json(cls, doc: dict[str, Any]) -> "KeyRangeChecklist":
        return cls(
            table=doc["table"],
            key_columns=tuple(doc["key_columns"]),
            left_snapshot_id=doc["left_snapshot_id"],
            right_snapshot_id=doc["right_snapshot_id"],
            schema_warnings=list(doc.get("schema_warnings", [])),
            items=[
                RangeChecklistItem(
                    status=item["status"],
                    range=KeyRange.from_json(item["range"]),
                    left_summary=(
                        None
                        if item["left_summary"] is None
                        else KeyRangeSummary.from_json(item["left_summary"])
                    ),
                    right_summary=(
                        None
                        if item["right_summary"] is None
                        else KeyRangeSummary.from_json(item["right_summary"])
                    ),
                    detail=item["detail"],
                )
                for item in doc["items"]
            ],
        )

    def subdivide(
        self,
        item: RangeChecklistItem,
        pieces: int = 2,
        target_row_count: int | None = None,
        left: Table | None = None,
        right: Table | None = None,
    ) -> list[RangeChecklistItem]:
        """
        Re-run the comparison for smaller key intervals inside ``item``.

        :param pieces: maximum number of child intervals
        :param target_row_count: alternative way to choose the split size -
          children aim for at most this many rows on the larger side
        :param left: left table, required when this checklist was rebuilt
          from JSON
        :param right: right table, required when this checklist was rebuilt
          from JSON
        """
        if item.status != "uncertain":
            raise ValueError("Only uncertain checklist items can be subdivided")
        left = self.left_table if left is None else left
        right = self.right_table if right is None else right
        if left is None or right is None:
            raise ValueError(
                "subdivide() needs left and right tables: this checklist was "
                "not built from live Table objects"
            )
        if target_row_count is not None:
            if target_row_count < 1:
                raise ValueError("target_row_count must be at least 1")
        elif pieces < 2:
            raise ValueError("pieces must be at least 2")
        child_ranges = _partition_ranges(
            left,
            right,
            self.key_columns,
            item.range,
            pieces=pieces,
            target_row_count=target_row_count,
        )
        return compare_ranges(
            left,
            right,
            child_ranges,
            left_snapshot_id=self.left_snapshot_id,
            right_snapshot_id=self.right_snapshot_id,
        )

    def refine(self, max_row_count: int) -> list[RangeChecklistItem]:
        """
        Repeatedly subdivide uncertain items until each covers at most
        ``max_row_count`` rows on the larger side, returning the resulting
        flat list of items. Equal and different items are kept untouched.
        """
        if max_row_count < 1:
            raise ValueError("max_row_count must be at least 1")
        work: "collections.deque[RangeChecklistItem]" = collections.deque(self.items)
        final: list[RangeChecklistItem] = []
        while work:
            item = work.popleft()
            counts = [
                summary.count
                for summary in (item.left_summary, item.right_summary)
                if summary is not None
            ]
            if (
                item.status == "uncertain"
                and item.can_subdivide
                and counts
                and max(counts) > max_row_count
            ):
                work.extendleft(
                    reversed(
                        self.subdivide(item, target_row_count=max_row_count)
                    )
                )
            else:
                final.append(item)
        return final


@dataclass(frozen=True)
class RowDifference:
    """
    A single-row difference inside a key interval.

    :param kind: ``added`` (right only), ``removed`` (left only) or
      ``changed`` (same key, different values or storage types)
    :param key: full composite key in declaration order
    :param left: left row as ``{column: TypedValue}``, or ``None``
    :param right: right row as ``{column: TypedValue}``, or ``None``
    """

    kind: str
    key: tuple[Any, ...]
    left: dict[str, "TypedValue"] | None
    right: dict[str, "TypedValue"] | None

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "key": [_encode_key_part(value) for value in self.key],
            "left": None if self.left is None else _typed_row_to_json(self.left),
            "right": None if self.right is None else _typed_row_to_json(self.right),
        }


def _typed_row_to_json(row: dict[str, "TypedValue"]) -> dict[str, Any]:
    return {column: typed.to_json() for column, typed in row.items()}


@dataclass(frozen=True)
class KeyRangeDiff:
    """
    Exact row-level differences for one key interval, plus the key span that
    was actually read from each side.
    """

    range: KeyRange
    differences: tuple[RowDifference, ...]
    left_first_key: tuple[Any, ...] | None
    left_last_key: tuple[Any, ...] | None
    right_first_key: tuple[Any, ...] | None
    right_last_key: tuple[Any, ...] | None
    left_count: int
    right_count: int
    left_snapshot_id: str
    right_snapshot_id: str

    def to_json(self) -> dict[str, Any]:
        return {
            "range": self.range.to_json(),
            "differences": [difference.to_json() for difference in self.differences],
            "left_first_key": _key_to_json(self.left_first_key),
            "left_last_key": _key_to_json(self.left_last_key),
            "right_first_key": _key_to_json(self.right_first_key),
            "right_last_key": _key_to_json(self.right_last_key),
            "left_count": self.left_count,
            "right_count": self.right_count,
            "left_snapshot_id": self.left_snapshot_id,
            "right_snapshot_id": self.right_snapshot_id,
        }


def _key_to_json(key: tuple[Any, ...] | None) -> Any:
    if key is None:
        return None
    return [_encode_key_part(value) for value in key]


# Internal container for one ordered, typed row read from a table.
@dataclass(frozen=True)
class _TypedRow:
    key: tuple[Any, ...]
    values: dict[str, TypedValue]


class SnapshotMismatchError(RuntimeError):
    """Raised when summaries or rows from different read snapshots are mixed."""


def _value_sort_key(value: Any) -> tuple[int, Any]:
    # Mirror SQLite ordering: NULL < INTEGER/REAL < TEXT < BLOB
    if value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (1, int(value))
    if isinstance(value, (int, float)):
        return (1, value)
    if isinstance(value, str):
        return (2, value)
    if isinstance(value, bytes):
        return (3, value)
    return (4, repr(value))


def _key_sort_key(key: tuple[Any, ...]) -> tuple[tuple[int, Any], ...]:
    return tuple(_value_sort_key(value) for value in key)


def snapshot_id(table: Table) -> str:
    """
    Stable identity for the data currently readable from ``table``.

    The value combines the database file identity (or in-memory connection
    id), file modification metadata for file databases, SQLite's schema
    version counters and the row count, so a committed data change - or
    reopening a different file under the same path - produces a different id.
    Callers that manage their own read snapshots (for example a long-running
    ``BEGIN``) can treat the returned string as an opaque label and persist it
    alongside summaries.
    """
    conn = table.db.conn
    if table.db.memory:
        source = f"memory:{id(conn)}"
        stat_parts: list[str] = []
    else:
        path = conn.execute("PRAGMA database_list").fetchone()[2]
        source = str(path)
        try:
            stat = os.stat(path)
            stat_parts = [str(stat.st_mtime_ns), str(stat.st_size)]
        except OSError:
            stat_parts = []
    counters = []
    for pragma in ("schema_version", "user_version", "application_id"):
        counters.append(str(conn.execute(f"PRAGMA {pragma}").fetchone()[0]))
    counters.append(str(table.count_where()))
    fingerprint = hashlib.sha256(
        "\u0000".join([source, *stat_parts, table.name, *counters]).encode("utf-8")
    ).hexdigest()
    return fingerprint[:16]


def _key_columns(table: Table) -> list[str]:
    return list(table.pks)


def _ordered_columns(table: Table) -> list[str]:
    return [column.name for column in table.columns]


def _range_where(
    key_columns: Sequence[str], key_range: KeyRange
) -> tuple[str | None, dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if key_range.lower is not None:
        fragment, fragment_params = _bound_comparison(
            key_columns, key_range.lower, inclusive=True, prefix="lo"
        )
        clauses.append(fragment)
        params.update(fragment_params)
    if key_range.upper is not None:
        fragment, fragment_params = _bound_comparison(
            key_columns, key_range.upper, inclusive=False, prefix="hi"
        )
        clauses.append(fragment)
        params.update(fragment_params)
    return (" and ".join(clauses) if clauses else None), params


def _bound_comparison(
    key_columns: Sequence[str], bound: tuple[Any, ...], inclusive: bool, prefix: str
) -> tuple[str, dict[str, Any]]:
    """
    Build null-safe SQL for ``key >= bound`` (inclusive) or ``key < bound``
    (exclusive), following SQLite ordering where NULL sorts first.

    Plain row-value comparisons such as ``(k1, k2) >= (?, ?)`` drop rows
    whenever a bound value is NULL, because every comparison against NULL is
    unknown. The nested expression below handles NULL explicitly instead.
    Named parameters let each bound value be referenced more than once
    regardless of where its column sits in the nesting.
    """
    params: dict[str, Any] = {}

    def name(index: int) -> str:
        param = f"{prefix}_v{index}"
        params[param] = bound[index]
        return f":{param}"

    if inclusive:
        def order_expression(index: int, column: str) -> str:
            # column > bound under SQLite ordering: a non-NULL column beats a
            # NULL bound, otherwise a normal greater-than comparison
            param = name(index)
            return (
                f"({_key_sql(column)} IS NOT NULL AND "
                f"({param} IS NULL OR {_key_sql(column)} > {param}))"
            )

        tail = "1"
    else:
        def order_expression(index: int, column: str) -> str:
            # column < bound under SQLite ordering: a NULL column loses to a
            # non-NULL bound, otherwise a normal less-than comparison
            param = name(index)
            return (
                f"({param} IS NOT NULL AND ({_key_sql(column)} IS NULL OR "
                f"{_key_sql(column)} < {param}))"
            )

        tail = "0"

    def is_expression(index: int, column: str) -> str:
        return f"{_key_sql(column)} IS {name(index)}"

    for index in reversed(range(len(key_columns))):
        column = key_columns[index]
        tail = (
            f"({order_expression(index, column)} OR "
            f"({is_expression(index, column)} AND {tail}))"
        )
    return tail, params


def _key_sql(column: str) -> str:
    # rowid is not a real column and must stay unquoted - a double-quoted
    # "rowid" would resolve to the string literal 'rowid' if it is missing.
    return "rowid" if column == "rowid" else quote_identifier(column)


def _order_by(key_columns: Sequence[str]) -> str:
    return ", ".join(_key_sql(column) for column in key_columns)


def _read_keys(
    table: Table, key_columns: Sequence[str], key_range: KeyRange
) -> list[tuple[Any, ...]]:
    where, params = _range_where(key_columns, key_range)
    sql = "select {keys} from {table}".format(
        keys=_order_by(key_columns), table=quote_identifier(table.name)
    )
    if where:
        sql += " where " + where
    sql += " order by " + _order_by(key_columns)
    cursor = table.db.execute(sql, params)
    return [tuple(record) for record in cursor]


def _read_typed_rows(
    table: Table, key_columns: Sequence[str], key_range: KeyRange
) -> list[_TypedRow]:
    columns = _ordered_columns(table)
    # Position-based layout keeps the typeof() columns collision-free even
    # if a real column happens to share an alias name: n types, then n
    # values, then rowid when it is the key.
    select_parts = [
        "typeof({0})".format(quote_identifier(column)) for column in columns
    ]
    select_parts.extend(quote_identifier(column) for column in columns)
    rowid_is_key = "rowid" in key_columns
    if rowid_is_key:
        select_parts.append("rowid")
    where, params = _range_where(key_columns, key_range)
    sql = "select {select} from {table}".format(
        select=", ".join(select_parts), table=quote_identifier(table.name)
    )
    if where:
        sql += " where " + where
    sql += " order by " + _order_by(key_columns)
    cursor = table.db.execute(sql, params)
    width = len(columns)
    rows: list[_TypedRow] = []
    for record in cursor:
        typed: dict[str, TypedValue] = {}
        for index, column in enumerate(columns):
            typed[column] = TypedValue(record[index], record[width + index])
        if rowid_is_key:
            rowid_value = record[2 * width]
            key = tuple(
                rowid_value if column == "rowid" else typed[column].value
                for column in key_columns
            )
        else:
            key = tuple(typed[column].value for column in key_columns)
        rows.append(_TypedRow(key=key, values=typed))
    return rows


def _hash_typed_rows(rows: Iterable[_TypedRow], columns: Sequence[str]) -> str:
    digest = hashlib.sha256()
    for row in rows:
        payload = [list(row.key)]
        for column in columns:
            typed = row.values[column]
            payload.append([column, typed.type, typed.value])
        digest.update(
            json.dumps(
                payload,
                separators=(",", ":"),
                default=_json_default,
                ensure_ascii=False,
            ).encode("utf-8")
        )
        digest.update(b"\n")
    return digest.hexdigest()


def summarize_key_range(
    table: Table, key_range: KeyRange, expected_snapshot_id: str | None = None
) -> KeyRangeSummary:
    """
    Read one key interval from ``table`` and return its compact summary.

    :param expected_snapshot_id: when given, must match the table's current
      :func:`snapshot_id`; otherwise :class:`SnapshotMismatchError` is raised
      instead of producing a summary that could be mixed with older evidence.
    """
    current = snapshot_id(table)
    if expected_snapshot_id is not None and expected_snapshot_id != current:
        raise SnapshotMismatchError(
            "table has changed since snapshot id "
            f"{expected_snapshot_id} was recorded (now {current}); old "
            "summaries cannot be mixed with a new read snapshot"
        )
    key_columns = _key_columns(table)
    columns = _ordered_columns(table)
    rows = _read_typed_rows(table, key_columns, key_range)
    first_key = rows[0].key if rows else None
    last_key = rows[-1].key if rows else None
    return KeyRangeSummary(
        range=key_range,
        count=len(rows),
        first_key=first_key,
        last_key=last_key,
        row_hash=_hash_typed_rows(rows, columns),
        snapshot_id=current,
        observed_lower=first_key,
        observed_upper=last_key,
    )


def _check_schema_compatible(left: Table, right: Table) -> str | None:
    error, _ = _schema_report(left, right)
    return error


def _schema_report(left: Table, right: Table) -> tuple[str | None, list[str]]:
    if _key_columns(left) != _key_columns(right):
        return (
            "primary key columns differ: {} vs {}".format(
                _key_columns(left), _key_columns(right)
            ),
            [],
        )
    left_columns = _ordered_columns(left)
    right_columns = _ordered_columns(right)
    if left_columns != right_columns:
        return f"column lists differ: {left_columns} vs {right_columns}", []
    warnings: list[str] = []
    left_types = {column.name: column.type for column in left.columns}
    right_types = {column.name: column.type for column in right.columns}
    for name in left_columns:
        if left_types[name] != right_types[name]:
            warnings.append(
                f"column {name!r} declared type differs: "
                f"{left_types[name]!r} on the left vs {right_types[name]!r} on "
                "the right; storage classes are compared cell by cell"
            )
    return None, warnings


def reconcile_table_ranges(
    left: Table,
    right: Table,
    ranges: Iterable[KeyRange] | None = None,
    *,
    chunk_size: int = 1000,
) -> KeyRangeChecklist:
    """
    Build a :class:`KeyRangeChecklist` comparing ``left`` and ``right``.

    With ``ranges=None`` the whole key space is walked in ordered chunks of
    up to ``chunk_size`` keys taken from the union of both sides' actual
    keys; boundaries are never fixed row offsets, so an inserted or deleted
    row cannot misalign later chunks. Explicit intervals are useful when
    resuming a previous run.

    Both tables must share their primary-key columns and column list.
    """
    schema_problem, schema_warnings = _schema_report(left, right)
    key_columns = tuple(_key_columns(left))
    left_snapshot = snapshot_id(left)
    right_snapshot = snapshot_id(right)
    checklist = KeyRangeChecklist(
        table=left.name,
        key_columns=key_columns,
        left_snapshot_id=left_snapshot,
        right_snapshot_id=right_snapshot,
        left_table=left,
        right_table=right,
        schema_warnings=schema_warnings,
    )
    if schema_problem is not None:
        checklist.items.append(
            RangeChecklistItem(
                status="uncertain",
                range=KeyRange(),
                detail="cannot reconcile: " + schema_problem,
            )
        )
        return checklist
    if ranges is None:
        ranges = _initial_ranges(left, right, key_columns, chunk_size)
    checklist.items = compare_ranges(
        left,
        right,
        ranges,
        left_snapshot_id=left_snapshot,
        right_snapshot_id=right_snapshot,
    )
    return checklist


def compare_ranges(
    left: Table,
    right: Table,
    ranges: Iterable[KeyRange],
    *,
    left_snapshot_id: str | None = None,
    right_snapshot_id: str | None = None,
) -> list[RangeChecklistItem]:
    """
    Summarize each interval on both sides and verdict it ``equal``,
    ``different`` or ``uncertain``.

    Empty overlap, count mismatches and hash mismatches are distinguished.
    Snapshot ids default to fresh reads of each side; passing ids from an
    earlier checklist run is accepted only while the tables still read
    identically - otherwise :class:`SnapshotMismatchError` is raised.
    """
    return [
        _compare_one(left, right, key_range, left_snapshot_id, right_snapshot_id)
        for key_range in ranges
    ]


def _compare_one(
    left: Table,
    right: Table,
    key_range: KeyRange,
    left_snapshot: str | None,
    right_snapshot: str | None,
) -> RangeChecklistItem:
    left_summary = summarize_key_range(left, key_range, left_snapshot)
    right_summary = summarize_key_range(right, key_range, right_snapshot)
    if left_summary.count == 0 and right_summary.count == 0:
        return RangeChecklistItem(
            status="equal",
            range=key_range,
            left_summary=left_summary,
            right_summary=right_summary,
            detail="empty interval on both sides",
        )
    if left_summary.count == 0 or right_summary.count == 0:
        only_side = "left" if right_summary.count == 0 else "right"
        return RangeChecklistItem(
            status="different",
            range=key_range,
            left_summary=left_summary,
            right_summary=right_summary,
            detail=f"rows present only on the {only_side} side",
        )
    if left_summary.count != right_summary.count:
        return RangeChecklistItem(
            status="uncertain",
            range=key_range,
            left_summary=left_summary,
            right_summary=right_summary,
            detail=(
                f"row counts differ ({left_summary.count} vs "
                f"{right_summary.count}); subdivide to isolate the changed keys"
            ),
        )
    if left_summary.row_hash == right_summary.row_hash:
        return RangeChecklistItem(
            status="equal",
            range=key_range,
            left_summary=left_summary,
            right_summary=right_summary,
            detail="matching row count and content hash",
        )
    return RangeChecklistItem(
        status="uncertain",
        range=key_range,
        left_summary=left_summary,
        right_summary=right_summary,
        detail="content hashes differ; subdivide or call diff_key_range()",
    )


def split_range(
    key_range: KeyRange,
    pieces: int,
    *,
    left_summary: KeyRangeSummary | None = None,
    right_summary: KeyRangeSummary | None = None,
) -> list[KeyRange]:
    """
    Split an interval into adjacent half-open intervals using the boundary
    keys observed in the supplied summaries.

    With no observed keys the interval is returned unchanged. When there are
    fewer distinct boundary keys than ``pieces`` the observed keys are used
    directly, so each child covers a comparable slice of both sides even
    where one side is missing rows.
    """
    if pieces < 2:
        raise ValueError("pieces must be at least 2")
    observed: set[tuple[Any, ...]] = set()
    for summary in (left_summary, right_summary):
        if summary is not None and summary.first_key is not None:
            observed.add(summary.first_key)
            observed.add(summary.last_key)  # type: ignore[arg-type]
    if not observed:
        return [key_range]
    lower = (
        key_range.lower
        if key_range.lower is not None
        else min(observed, key=_key_sort_key)
    )
    upper = (
        key_range.upper
        if key_range.upper is not None
        else max(observed, key=_key_sort_key)
    )
    if lower == upper:
        return [KeyRange(lower=lower, upper=upper)]
    points = sorted({lower, upper, *observed}, key=_key_sort_key)
    if len(points) - 1 > pieces:
        last_index = len(points) - 1
        chosen = {
            points[round(index * last_index / pieces)] for index in range(pieces + 1)
        }
        points = sorted(chosen | {lower, upper}, key=_key_sort_key)
    return [
        KeyRange(lower=points[index], upper=points[index + 1])
        for index in range(len(points) - 1)
        if points[index] != points[index + 1]
    ]


def _partition_ranges(
    left: Table,
    right: Table,
    key_columns: Sequence[str],
    key_range: KeyRange,
    *,
    pieces: int,
    target_row_count: int | None,
) -> list[KeyRange]:
    "Split an interval on the union of the keys actually present on both sides."
    all_keys = sorted(
        set(_read_keys(left, key_columns, key_range))
        | set(_read_keys(right, key_columns, key_range)),
        key=_key_sort_key,
    )
    if not all_keys:
        return [key_range]
    if len(all_keys) == 1:
        return [KeyRange(lower=all_keys[0], upper=key_range.upper)]
    if target_row_count is not None:
        pieces = max(2, -(-len(all_keys) // target_row_count))
    if pieces >= len(all_keys):
        cuts = all_keys
    else:
        last_index = len(all_keys) - 1
        cuts = [
            all_keys[round(index * last_index / pieces)] for index in range(pieces)
        ]
        cuts = sorted(set(cuts), key=_key_sort_key)
    ranges: list[KeyRange] = []
    for index, start in enumerate(cuts):
        end = cuts[index + 1] if index + 1 < len(cuts) else key_range.upper
        if start != end:
            ranges.append(KeyRange(lower=start, upper=end))
    return ranges


def _initial_ranges(
    left: Table,
    right: Table,
    key_columns: Sequence[str],
    chunk_size: int,
) -> list[KeyRange]:
    "Walk both sides in ordered chunks keyed by the union of actual keys."
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")
    all_keys = sorted(
        set(_read_keys(left, key_columns, KeyRange()))
        | set(_read_keys(right, key_columns, KeyRange())),
        key=_key_sort_key,
    )
    if not all_keys:
        return [KeyRange()]
    ranges: list[KeyRange] = []
    for index in range(0, len(all_keys), chunk_size):
        start = all_keys[index]
        end = all_keys[index + chunk_size] if index + chunk_size < len(all_keys) else None
        ranges.append(KeyRange(lower=start, upper=end))
    return ranges


def diff_key_range(
    left: Table,
    right: Table,
    key_range: KeyRange,
    *,
    left_snapshot_id: str | None = None,
    right_snapshot_id: str | None = None,
) -> KeyRangeDiff:
    """
    Read the raw rows of one interval from both sides and produce the exact
    list of added, removed and changed rows.

    Storage types are compared alongside values, so a row whose ``1`` became
    ``'1'`` or whose TEXT became a BLOB is reported as changed. The snapshot
    ids default to fresh reads of each side; passing ids from an earlier
    checklist run is accepted only when the table still reads identically.
    """
    schema_problem = _check_schema_compatible(left, right)
    if schema_problem is not None:
        raise ValueError("cannot diff: " + schema_problem)
    current_left = snapshot_id(left)
    current_right = snapshot_id(right)
    if left_snapshot_id is not None and left_snapshot_id != current_left:
        raise SnapshotMismatchError(
            "left table changed since the supplied snapshot id was generated"
        )
    if right_snapshot_id is not None and right_snapshot_id != current_right:
        raise SnapshotMismatchError(
            "right table changed since the supplied snapshot id was generated"
        )
    key_columns = _key_columns(left)
    columns = _ordered_columns(left)
    left_rows = _read_typed_rows(left, key_columns, key_range)
    right_rows = _read_typed_rows(right, key_columns, key_range)
    left_by_key = {row.key: row for row in left_rows}
    right_by_key = {row.key: row for row in right_rows}
    differences: list[RowDifference] = []
    for key in sorted(set(left_by_key) | set(right_by_key), key=_key_sort_key):
        left_row = left_by_key.get(key)
        right_row = right_by_key.get(key)
        if left_row is None:
            differences.append(
                RowDifference(
                    kind="added",
                    key=key,
                    left=None,
                    right=right_row.values,  # type: ignore[union-attr]
                )
            )
        elif right_row is None:
            differences.append(
                RowDifference(kind="removed", key=key, left=left_row.values, right=None)
            )
        elif not _rows_equal(left_row.values, right_row.values, columns):
            differences.append(
                RowDifference(
                    kind="changed",
                    key=key,
                    left=left_row.values,
                    right=right_row.values,
                )
            )
    return KeyRangeDiff(
        range=key_range,
        differences=tuple(differences),
        left_first_key=left_rows[0].key if left_rows else None,
        left_last_key=left_rows[-1].key if left_rows else None,
        right_first_key=right_rows[0].key if right_rows else None,
        right_last_key=right_rows[-1].key if right_rows else None,
        left_count=len(left_rows),
        right_count=len(right_rows),
        left_snapshot_id=current_left,
        right_snapshot_id=current_right,
    )


def _rows_equal(
    left: dict[str, TypedValue], right: dict[str, TypedValue], columns: Sequence[str]
) -> bool:
    for column in columns:
        left_typed = left[column]
        right_typed = right[column]
        if left_typed.type != right_typed.type:
            return False
        if left_typed.value != right_typed.value:
            return False
    return True
