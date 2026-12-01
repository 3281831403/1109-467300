"""Batch recoding of inventory codes with a cleaning order.

This module implements the "precheck + apply" workflow for replacing a batch
of SQLite rows' inventory primary-key codes with approved final codes.

Key properties:

* Every candidate move is validated by SQLite itself inside a rolled-back
  savepoint on a throwaway copy of the database, so PRIMARY KEY / UNIQUE
  constraints (including the column's real collation, e.g. ``COLLATE NOCASE``),
  ``CHECK`` constraints, ``NOT NULL`` and foreign keys are all honoured without
  dropping or altering any existing constraint.
* The plan with the fewest key updates is found with iterative-deepening
  depth-first search over the row assignment state.  Equal-length plans are
  resolved deterministically by approval row order and then by the order of
  the granted temporary codes.
* Temporary codes only ever appear as intermediate steps of the planned
  transaction; the committed database contains only approved final codes.
* ``apply_order`` runs in one ``BEGIN IMMEDIATE`` transaction with
  ``PRAGMA foreign_keys=ON``.  Child tables follow their parent rows through
  the schema's own ``ON UPDATE CASCADE``; the module never issues UPDATEs
  against any table other than the requested native base table.
* A precheck report carries a content fingerprint.  Applying a saved report
  refuses to run if the database changed after the precheck (for example a new
  row now occupies a temporary code), so a stale arrangement can never be
  copied into a partial modification.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "RecodeError",
    "OrderError",
    "InfeasibleError",
    "PlanStaleError",
    "ApplyFailure",
    "Blocker",
    "CandidateAssessment",
    "Step",
    "Plan",
    "Snapshot",
    "PrecheckReport",
    "ApplyResult",
    "RecodeRow",
    "RecodeOrder",
    "Destination",
    "parse_order_spec",
    "load_report_file",
    "precheck",
    "apply_order",
    "apply_report",
    "render_precheck",
    "render_apply",
]

PLAN_FORMAT_VERSION = 1
SEARCH_NODE_BUDGET = 2_000_000


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class RecodeError(Exception):
    """Base class for recode workflow errors."""


class OrderError(RecodeError):
    """The cleaning order specification or the target schema is invalid."""


class InfeasibleError(RecodeError):
    """No legal minimum-update arrangement exists for the order."""

    def __init__(self, report: "PrecheckReport"):
        self.report = report
        super().__init__("清洗单无合法安排，详见预检报告")


class PlanStaleError(RecodeError):
    """A saved precheck no longer matches the current database state."""

    def __init__(self, message: str, added: list[list[Any]] | None = None,
                 removed: list[list[Any]] | None = None):
        self.added = added or []
        self.removed = removed or []
        super().__init__(message)


class ApplyFailure(RecodeError):
    """Executing a planned step failed; the transaction was rolled back."""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RecodeRow:
    index: int
    label: str | None
    final: Any
    temps: tuple[Any, ...]
    current_code: Any
    current_key: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "label": self.label,
            "final": self.final,
            "temps": list(self.temps),
            "current_code": self.current_code,
            "current_key": self.current_key,
        }


@dataclass(frozen=True)
class RecodeOrder:
    table: str
    code_column: str
    key_columns: tuple[str, ...]
    rows: tuple[RecodeRow, ...]
    spec: dict[str, Any]

    @property
    def n_rows(self) -> int:
        return len(self.rows)


@dataclass(frozen=True)
class Destination:
    """One value a row may be moved to, with its tie-break rank."""

    value: Any
    role: str  # "final" or "temp"
    temp_index: int | None
    rank: int


@dataclass
class Blocker:
    kind: str  # unique | check | notnull | fk | error
    message: str
    constraint: str | None = None
    definition: str | None = None
    detail: str | None = None
    occupants: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "message": self.message,
            "constraint": self.constraint,
            "definition": self.definition,
            "detail": self.detail,
            "occupants": self.occupants,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Blocker":
        return cls(
            kind=data.get("kind", "error"),
            message=data.get("message", ""),
            constraint=data.get("constraint"),
            definition=data.get("definition"),
            detail=data.get("detail"),
            occupants=data.get("occupants") or [],
        )


@dataclass
class CandidateAssessment:
    row_index: int
    label: str | None
    value: Any
    role: str
    temp_index: int | None
    legal_now: bool
    resolvable_by_order: bool
    blockers: list[Blocker] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_index": self.row_index,
            "label": self.label,
            "value": self.value,
            "role": self.role,
            "temp_index": self.temp_index,
            "legal_now": self.legal_now,
            "resolvable_by_order": self.resolvable_by_order,
            "blockers": [b.to_dict() for b in self.blockers],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CandidateAssessment":
        return cls(
            row_index=data["row_index"],
            label=data.get("label"),
            value=data.get("value"),
            role=data.get("role", "final"),
            temp_index=data.get("temp_index"),
            legal_now=bool(data.get("legal_now")),
            resolvable_by_order=bool(data.get("resolvable_by_order")),
            blockers=[Blocker.from_dict(b) for b in data.get("blockers", [])],
        )


@dataclass
class Step:
    seq: int
    row_index: int
    label: str | None
    column: str
    old: Any
    new: Any
    role: str
    temp_index: int | None
    key_before: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "row_index": self.row_index,
            "label": self.label,
            "column": self.column,
            "old": self.old,
            "new": self.new,
            "role": self.role,
            "temp_index": self.temp_index,
            "key_before": self.key_before,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Step":
        return cls(
            seq=data["seq"],
            row_index=data["row_index"],
            label=data.get("label"),
            column=data["column"],
            old=data.get("old"),
            new=data.get("new"),
            role=data.get("role", "final"),
            temp_index=data.get("temp_index"),
            key_before=data.get("key_before") or {},
        )


@dataclass
class Plan:
    feasible: bool
    steps: list[Step]
    minimum_updates: int | None
    reason: str | None = None
    tie_break: str = (
        "相同更新次数下，按 (审批行序, 候选顺序) 的字典序选择："
        "每行最终代码优先，其后按清洗单中暂号列出顺序"
    )
    candidates: list[CandidateAssessment] = field(default_factory=list)
    goal_conflicts: list[Blocker] = field(default_factory=list)
    explored: int = 0
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "feasible": self.feasible,
            "steps": [s.to_dict() for s in self.steps],
            "minimum_updates": self.minimum_updates,
            "reason": self.reason,
            "tie_break": self.tie_break,
            "candidates": [c.to_dict() for c in self.candidates],
            "goal_conflicts": [b.to_dict() for b in self.goal_conflicts],
            "explored": self.explored,
            "truncated": self.truncated,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Plan":
        return cls(
            feasible=bool(data.get("feasible")),
            steps=[Step.from_dict(s) for s in data.get("steps", [])],
            minimum_updates=data.get("minimum_updates"),
            reason=data.get("reason"),
            tie_break=data.get("tie_break", ""),
            candidates=[CandidateAssessment.from_dict(c) for c in data.get("candidates", [])],
            goal_conflicts=[Blocker.from_dict(b) for b in data.get("goal_conflicts", [])],
            explored=int(data.get("explored", 0)),
            truncated=bool(data.get("truncated")),
        )


@dataclass
class Snapshot:
    fingerprint: str
    schema_version: int
    columns: list[str]
    keys: list[list[Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "schema_version": self.schema_version,
            "columns": self.columns,
            "keys": self.keys,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Snapshot":
        return cls(
            fingerprint=data["fingerprint"],
            schema_version=int(data.get("schema_version", 0)),
            columns=list(data.get("columns", [])),
            keys=list(data.get("keys", [])),
        )


@dataclass
class PrecheckReport:
    db_path: str
    table: str
    code_column: str
    key_columns: list[str]
    collation: str | None
    order: dict[str, Any]
    rows: list[dict[str, Any]]
    snapshot: Snapshot
    plan: Plan
    created_at: str
    format_version: int = PLAN_FORMAT_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "format_version": self.format_version,
            "created_at": self.created_at,
            "db_path": self.db_path,
            "table": self.table,
            "code_column": self.code_column,
            "key_columns": self.key_columns,
            "collation": self.collation,
            "order": self.order,
            "rows": self.rows,
            "snapshot": self.snapshot.to_dict(),
            "plan": self.plan.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PrecheckReport":
        return cls(
            db_path=data.get("db_path", ""),
            table=data["table"],
            code_column=data["code_column"],
            key_columns=list(data.get("key_columns", [])),
            collation=data.get("collation"),
            order=data.get("order") or {},
            rows=list(data.get("rows", [])),
            snapshot=Snapshot.from_dict(data["snapshot"]),
            plan=Plan.from_dict(data["plan"]),
            created_at=data.get("created_at", ""),
            format_version=int(data.get("format_version", PLAN_FORMAT_VERSION)),
        )

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, default=_json_default)


@dataclass
class ApplyResult:
    db_path: str
    table: str
    applied_steps: int
    committed: bool
    final_rows: list[dict[str, Any]]
    report: PrecheckReport | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "db_path": self.db_path,
            "table": self.table,
            "applied_steps": self.applied_steps,
            "committed": self.committed,
            "final_rows": self.final_rows,
        }


# ---------------------------------------------------------------------------
# Small SQL / text helpers
# ---------------------------------------------------------------------------


def quote_ident(name: str) -> str:
    """Quote a SQL identifier (table/column/index/collation name)."""
    return '"' + str(name).replace('"', '""') + '"'


def _json_default(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes_b64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _json_safe(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes_b64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _canonical_tagged(value: Any) -> list[Any]:
    if value is None:
        return ["n"]
    if isinstance(value, bool):
        return ["b", int(value)]
    if isinstance(value, int):
        return ["i", value]
    if isinstance(value, float):
        return ["f", repr(value)]
    if isinstance(value, (bytes, bytearray)):
        return ["x", base64.b64encode(bytes(value)).decode("ascii")]
    return ["s", str(value)]


def _match_paren(text: str, open_index: int) -> int:
    """Return the index of the ')' matching the '(' at ``open_index``."""
    depth = 0
    quote: str | None = None
    i = open_index
    while i < len(text):
        ch = text[i]
        if quote is not None:
            if quote == "'":
                if ch == "'":
                    if i + 1 < len(text) and text[i + 1] == "'":
                        i += 2
                        continue
                    quote = None
            elif quote == '"':
                if ch == '"':
                    if i + 1 < len(text) and text[i + 1] == '"':
                        i += 2
                        continue
                    quote = None
            elif quote == "`" and ch == "`":
                quote = None
            elif quote == "[" and ch == "]":
                quote = None
        else:
            if ch in ("'", '"', "`", "["):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    raise OrderError("CREATE TABLE 语句括号不匹配，无法解析约束")


def _split_top_level(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    quote: str | None = None
    i = 0
    while i < len(body):
        ch = body[i]
        if quote is not None:
            if quote == "'":
                if ch == "'":
                    if i + 1 < len(body) and body[i + 1] == "'":
                        i += 2
                        continue
                    quote = None
            elif quote == '"':
                if ch == '"':
                    if i + 1 < len(body) and body[i + 1] == '"':
                        i += 2
                        continue
                    quote = None
            elif quote == "`" and ch == "`":
                quote = None
            elif quote == "[" and ch == "]":
                quote = None
        else:
            if ch in ("'", '"', "`", "["):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append(body[start:i])
                start = i + 1
        i += 1
    parts.append(body[start:])
    return [p.strip() for p in parts if p.strip()]


_IDENT_RE = re.compile(r'^\s*(?:"((?:[^"]|"")+)"|`((?:[^`]|``)+)`|\[([^\]]+)\]|([A-Za-z_][A-Za-z0-9_$]*))')


def _unquote_ident(token: str) -> str:
    match = _IDENT_RE.match(token)
    if not match:
        return token.strip()
    for group in match.groups():
        if group is not None:
            return group.replace('""', '"').replace("``", "`")
    return token.strip()


def _extract_checks(sql: str) -> list[tuple[str | None, str]]:
    """Return ``(constraint_name, expression)`` for every CHECK in a DDL."""
    checks: list[tuple[str | None, str]] = []
    for match in re.finditer(r"\bCHECK\s*\(", sql, flags=re.IGNORECASE):
        open_index = sql.index("(", match.start())
        close_index = _match_paren(sql, open_index)
        expression = sql[open_index + 1:close_index].strip()
        name = None
        prefix = sql[max(0, match.start() - 240):match.start()]
        name_match = re.search(
            r"CONSTRAINT\s+(?:"
            r'"((?:[^"]|"")+)"|'
            r"`((?:[^`]|``)+)`|"
            r"\[([^\]]+)\]|"
            r"([A-Za-z_][A-Za-z0-9_$]*))\s*$",
            prefix,
            flags=re.IGNORECASE,
        )
        if name_match:
            name = next(g for g in name_match.groups() if g is not None)
            name = name.replace('""', '"').replace("``", "`")
        checks.append((name, expression))
    return checks


def _column_collation(part: str) -> str | None:
    """Find the column-level COLLATE in a column definition (depth 0 only)."""
    depth = 0
    quote: str | None = None
    i = 0
    upper = part.upper()
    while i < len(part):
        ch = part[i]
        if quote is not None:
            if quote == "'":
                if ch == "'":
                    if i + 1 < len(part) and part[i + 1] == "'":
                        i += 2
                        continue
                    quote = None
            elif quote == '"':
                if ch == '"':
                    if i + 1 < len(part) and part[i + 1] == '"':
                        i += 2
                        continue
                    quote = None
            elif quote == "`" and ch == "`":
                quote = None
            elif quote == "[" and ch == "]":
                quote = None
        else:
            if ch in ("'", '"', "`", "["):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif depth == 0 and upper.startswith("COLLATE", i):
                after = part[i + 7:].lstrip()
                ident_match = _IDENT_RE.match(after)
                if ident_match:
                    return _unquote_ident(after[: ident_match.end()])
        i += 1
    return None


# ---------------------------------------------------------------------------
# Schema inspection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexColumn:
    name: str
    collation: str
    descending: bool


@dataclass(frozen=True)
class UniqueIndex:
    name: str
    origin: str  # pk | u | c
    columns: tuple[IndexColumn, ...]
    definition: str | None


@dataclass(frozen=True)
class CheckConstraint:
    name: str | None
    expression: str


@dataclass(frozen=True)
class ForeignKey:
    id: int
    table: str
    from_columns: tuple[str, ...]
    to_columns: tuple[str, ...]
    on_update: str
    on_delete: str


@dataclass
class SchemaInfo:
    table: str
    sql: str | None
    object_type: str
    columns: list[dict[str, Any]]
    pk_columns: list[str]
    collations: dict[str, str]
    unique_indexes: list[UniqueIndex]
    checks: list[CheckConstraint]
    foreign_keys: list[ForeignKey]


def code_collation(schema: SchemaInfo, code_column: str) -> str | None:
    """Effective collation of the recoded column on its primary-key index."""
    for index in schema.unique_indexes:
        if index.origin == "pk":
            for col in index.columns:
                if col.name == code_column:
                    return col.collation
    return schema.collations.get(code_column) or "BINARY"


def inspect_schema(conn: sqlite3.Connection, table: str) -> SchemaInfo:
    row = conn.execute(
        "SELECT type, sql FROM sqlite_master WHERE name = ?", (table,)
    ).fetchone()
    if row is None:
        raise OrderError(f"数据库中找不到表 {table!r}")
    object_type, table_sql = row[0], row[1]
    if object_type == "view":
        raise OrderError(f"{table!r} 是视图，不是原生 SQLite 基表；本功能只处理普通表")
    if table_sql and re.match(r"\s*CREATE\s+VIRTUAL\s+TABLE", table_sql, re.IGNORECASE):
        raise OrderError(f"{table!r} 是虚拟表，本功能只处理原生 SQLite 普通表")
    if object_type != "table":
        raise OrderError(f"{table!r} 的对象类型是 {object_type!r}，本功能只处理原生 SQLite 表")

    columns: list[dict[str, Any]] = []
    for info in conn.execute(f"PRAGMA table_xinfo({quote_ident(table)})").fetchall():
        # cid, name, type, notnull, dflt_value, pk, hidden
        columns.append(
            {
                "cid": info[0],
                "name": info[1],
                "type": info[2] or "",
                "notnull": bool(info[3]),
                "default": info[4],
                "pk": int(info[5] or 0),
                "hidden": int(info[6]) if len(info) > 6 else 0,
            }
        )
    pk_columns = [c["name"] for c in sorted(columns, key=lambda c: c["pk"]) if c["pk"] > 0]

    collations: dict[str, str] = {}
    if table_sql:
        open_match = re.search(r"\(", table_sql)
        if open_match:
            close_index = _match_paren(table_sql, open_match.start())
            body = table_sql[open_match.start() + 1:close_index]
            for part in _split_top_level(body):
                head = part.lstrip()
                if re.match(
                    r"^(CONSTRAINT|PRIMARY|UNIQUE|CHECK|FOREIGN)\b",
                    head,
                    re.IGNORECASE,
                ):
                    continue
                name_match = _IDENT_RE.match(part)
                if not name_match:
                    continue
                col_name = _unquote_ident(part[: name_match.end()])
                coll = _column_collation(part)
                if coll:
                    collations[col_name] = coll

    unique_indexes: list[UniqueIndex] = []
    for index_row in conn.execute(
        f"PRAGMA index_list({quote_ident(table)})"
    ).fetchall():
        index_name = index_row[1]
        is_unique = bool(index_row[2])
        origin = index_row[3] if len(index_row) > 3 else "c"
        if not is_unique:
            continue
        xinfo = conn.execute(
            f"PRAGMA index_xinfo({quote_ident(index_name)})"
        ).fetchall()
        key_columns = tuple(
            IndexColumn(
                name=xr[2],
                collation=xr[4] or "BINARY",
                descending=bool(xr[3]),
            )
            for xr in xinfo
            if len(xr) > 5 and xr[5] == 1 and xr[2] is not None
        )
        index_sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = ?", (index_name,)
        ).fetchone()
        unique_indexes.append(
            UniqueIndex(
                name=index_name,
                origin=origin or "c",
                columns=key_columns,
                definition=index_sql_row[0] if index_sql_row else None,
            )
        )

    checks = [CheckConstraint(name=n, expression=e) for n, e in _extract_checks(table_sql or "")]

    foreign_keys: list[ForeignKey] = []
    for fk in conn.execute(f"PRAGMA foreign_key_list({quote_ident(table)})").fetchall():
        # id, seq, table, from, to, on_update, on_delete, match
        foreign_keys.append(
            ForeignKey(
                id=int(fk[0]),
                table=fk[2],
                from_columns=(fk[3],),
                to_columns=(fk[4],) if fk[4] is not None else (),
                on_update=(fk[5] or "NO ACTION").upper(),
                on_delete=(fk[6] or "NO ACTION").upper(),
            )
        )
        # PRAGMA returns one row per column of a composite FK; collapse below.
    fk_groups: dict[int, ForeignKey] = {}
    for fk in foreign_keys:
        existing = fk_groups.get(fk.id)
        if existing is None:
            fk_groups[fk.id] = fk
        else:
            fk_groups[fk.id] = ForeignKey(
                id=fk.id,
                table=fk.table,
                from_columns=existing.from_columns + fk.from_columns,
                to_columns=existing.to_columns + fk.to_columns,
                on_update=fk.on_update,
                on_delete=fk.on_delete,
            )
    foreign_keys = sorted(fk_groups.values(), key=lambda f: f.id)

    return SchemaInfo(
        table=table,
        sql=table_sql,
        object_type=object_type,
        columns=columns,
        pk_columns=pk_columns,
        collations=collations,
        unique_indexes=unique_indexes,
        checks=checks,
        foreign_keys=foreign_keys,
    )


# ---------------------------------------------------------------------------
# Order parsing / resolution
# ---------------------------------------------------------------------------


def parse_order_spec(spec: str | dict[str, Any] | Path) -> dict[str, Any]:
    if isinstance(spec, dict):
        return spec
    if isinstance(spec, Path):
        spec = str(spec)
    if not isinstance(spec, str):
        raise OrderError("清洗单必须是 JSON 对象、JSON 字符串或文件路径")
    text: str | None = None
    candidate = spec.strip()
    path = Path(candidate).expanduser()
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise OrderError(f"无法读取清洗单文件 {path}: {exc}") from exc
    elif candidate.startswith("{"):
        text = candidate
    else:
        raise OrderError(
            f"清洗单参数 {spec!r} 既不是存在的 JSON 文件，也不是以 {{ 开头的 JSON 对象"
        )
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise OrderError(f"清洗单 JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列）: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise OrderError("清洗单顶层必须是 JSON 对象")
    return data


def _scalar(value: Any, what: str) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise OrderError(f"{what} 必须是标量（字符串/数字/布尔/null），实际为 {type(value).__name__}")


def resolve_order(conn: sqlite3.Connection, spec: dict[str, Any]) -> RecodeOrder:
    table = spec.get("table")
    if not isinstance(table, str) and not table:
        raise OrderError("清洗单缺少必填字段 table（目标 SQLite 表名）")
    raw_rows = spec.get("rows")
    if not isinstance(raw_rows, list) or not raw_rows:
        raise OrderError("清洗单缺少非空 rows 列表（按审批行序排列）")

    schema = inspect_schema(conn, table)
    key_columns = list(spec.get("key_columns") or schema.pk_columns)
    if not key_columns or not all(isinstance(c, str) for c in key_columns):
        raise OrderError(
            f"表 {table!r} 没有可识别的主键列；请在清洗单中显式提供 key_columns"
        )
    unknown = [c for c in key_columns if c not in {col["name"] for col in schema.columns}]
    if unknown:
        raise OrderError(f"key_columns 中的列在表 {table!r} 不存在: {unknown}")

    code_column = spec.get("code_column")
    if code_column is None:
        preferred = ("code", "inventory_code", "item_code", "sku", "material_code", "codigo")
        code_column = next((c for c in key_columns if c.lower() in preferred), None)
        if code_column is None and len(key_columns) == 1:
            code_column = key_columns[0]
        if code_column is None:
            raise OrderError(
                "复合主键且未指定 code_column：请在清洗单中用 code_column 指明被换的库存代码列"
            )
    if not isinstance(code_column, str) or code_column not in {c["name"] for c in schema.columns}:
        raise OrderError(f"code_column {code_column!r} 不是表 {table!r} 的列")
    if code_column not in key_columns:
        raise OrderError(
            f"code_column={code_column!r} 必须属于主键列 {key_columns}；"
            "本功能只更换作为库存主键的代码列"
        )

    rows: list[RecodeRow] = []
    seen_keys: set[str] = set()
    for index, raw in enumerate(raw_rows):
        if not isinstance(raw, dict):
            raise OrderError(f"第 {index + 1} 行清洗条目必须是 JSON 对象")
        label = raw.get("label")
        if label is not None and not isinstance(label, str):
            raise OrderError(f"第 {index + 1} 行的 label 必须是字符串")
        if "final" not in raw:
            raise OrderError(f"第 {index + 1} 行缺少必填字段 final（审批后的最终代码）")
        final = _scalar(raw["final"], f"第 {index + 1} 行的 final")

        temps_raw = raw.get("temps", [])
        if temps_raw is None:
            temps_raw = []
        if not isinstance(temps_raw, list):
            raise OrderError(f"第 {index + 1} 行的 temps 必须是代码数组")
        temps = tuple(_scalar(t, f"第 {index + 1} 行的暂号") for t in temps_raw)

        key = dict(raw.get("key") or {})
        if not isinstance(key, dict):
            raise OrderError(f"第 {index + 1} 行的 key 必须是主键值对象")
        current_code = raw.get("from", raw.get("current", raw.get("old")))
        if code_column in key:
            current_code = key[code_column]
        elif current_code is not None:
            key[code_column] = current_code
        missing = [c for c in key_columns if c not in key]
        if missing:
            raise OrderError(
                f"第 {index + 1} 行缺少当前主键列 {missing} 的值（可用 key 或 from）"
            )
        current_key = {c: _scalar(key[c], f"第 {index + 1} 行主键列 {c}") for c in key_columns}
        current_code_value = current_key[code_column]

        where = " AND ".join(f"{quote_ident(c)} = ?" for c in key_columns)
        exists = conn.execute(
            f"SELECT 1 FROM {quote_ident(table)} WHERE {where} LIMIT 1",
            [current_key[c] for c in key_columns],
        ).fetchone()
        if exists is None:
            raise OrderError(
                f"第 {index + 1} 行在表 {table!r} 中找不到当前主键 "
                + json.dumps(current_key, ensure_ascii=False, default=_json_default)
            )
        key_tuple = json.dumps(
            {c: current_key[c] for c in key_columns},
            ensure_ascii=False, sort_keys=True, default=_json_default,
        )
        if key_tuple in seen_keys:
            raise OrderError(f"清洗单第 {index + 1} 行与其他行指向同一个当前主键 {current_key}")
        seen_keys.add(key_tuple)

        rows.append(
            RecodeRow(
                index=index,
                label=label,
                final=final,
                temps=temps,
                current_code=current_code_value,
                current_key=current_key,
            )
        )

    return RecodeOrder(
        table=table,
        code_column=code_column,
        key_columns=tuple(key_columns),
        rows=tuple(rows),
        spec=spec,
    )


def order_from_report(report: PrecheckReport) -> RecodeOrder:
    rows: list[RecodeRow] = []
    for row_data in report.rows:
        rows.append(
            RecodeRow(
                index=int(row_data["index"]),
                label=row_data.get("label"),
                final=row_data["final"],
                temps=tuple(row_data.get("temps", [])),
                current_code=row_data["current_code"],
                current_key=dict(row_data["current_key"]),
            )
        )
    return RecodeOrder(
        table=report.table,
        code_column=report.code_column,
        key_columns=tuple(report.key_columns),
        rows=tuple(rows),
        spec=report.order,
    )


# ---------------------------------------------------------------------------
# Fingerprint / snapshot
# ---------------------------------------------------------------------------


def compute_snapshot(conn: sqlite3.Connection, table: str,
                     key_columns: Iterable[str]) -> Snapshot:
    key_columns = list(key_columns)
    schema_rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE tbl_name = ? AND type IN ('table', 'index', 'trigger') "
        "ORDER BY type, name",
        (table,),
    ).fetchall()
    schema_version = conn.execute("PRAGMA schema_version").fetchone()[0]

    digest = hashlib.sha256()
    digest.update(json.dumps(
        [(t, n, s) for t, n, s in schema_rows],
        ensure_ascii=False, sort_keys=True, default=_json_default,
    ).encode("utf-8"))
    digest.update(b"\x00schema_version=")
    digest.update(str(schema_version).encode("ascii"))

    column_names = [info[1] for info in conn.execute(
        f"PRAGMA table_info({quote_ident(table)})").fetchall()]
    order_by = ", ".join(quote_ident(c) for c in key_columns)
    data_rows = conn.execute(
        f"SELECT * FROM {quote_ident(table)} ORDER BY {order_by}"
    ).fetchall()
    for row in data_rows:
        tagged = [_canonical_tagged(value) for value in row]
        digest.update(json.dumps(tagged, ensure_ascii=False, separators=(",", ":"),
                                 default=_json_default).encode("utf-8"))
        digest.update(b"\n")

    key_rows = conn.execute(
        f"SELECT {', '.join(quote_ident(c) for c in key_columns)} "
        f"FROM {quote_ident(table)} ORDER BY {order_by}"
    ).fetchall()
    keys = [[_json_safe(v) for v in key_row] for key_row in key_rows]

    return Snapshot(
        fingerprint=digest.hexdigest(),
        schema_version=int(schema_version),
        columns=column_names,
        keys=keys,
    )


def _key_canonical(key: list[Any]) -> str:
    return json.dumps(key, ensure_ascii=False, sort_keys=True, default=_json_default)


def diff_keys(old_keys: list[list[Any]], new_keys: list[list[Any]]
              ) -> tuple[list[list[Any]], list[list[Any]]]:
    old_map = {_key_canonical(k): k for k in old_keys}
    new_map = {_key_canonical(k): k for k in new_keys}
    added = [new_map[k] for k in new_map.keys() - old_map.keys()]
    removed = [old_map[k] for k in old_map.keys() - new_map.keys()]
    return added, removed


# ---------------------------------------------------------------------------
# Constraint-aware candidate trials
# ---------------------------------------------------------------------------


def _row_as_dict(conn: sqlite3.Connection, table: str,
                 key_columns: list[str], key_values: dict[str, Any]) -> dict[str, Any]:
    columns = [info[1] for info in conn.execute(
        f"PRAGMA table_info({quote_ident(table)})").fetchall()]
    where = " AND ".join(f"{quote_ident(c)} = ?" for c in key_columns)
    row = conn.execute(
        f"SELECT * FROM {quote_ident(table)} WHERE {where} LIMIT 1",
        [key_values[c] for c in key_columns],
    ).fetchone()
    if row is None:
        return {}
    return dict(zip(columns, row))


def _evaluate_checks(conn: sqlite3.Connection, schema: SchemaInfo,
                      candidate_row: dict[str, Any]) -> list[CheckConstraint]:
    failing: list[CheckConstraint] = []
    for check in schema.checks:
        aliases = ", ".join(
            f"? AS {quote_ident(col)}" for col in candidate_row.keys()
        )
        try:
            result = conn.execute(
                f"SELECT ({check.expression}) FROM (SELECT {aliases})",
                list(candidate_row.values()),
            ).fetchone()[0]
        except sqlite3.Error:
            # If the expression cannot be evaluated standalone, the real
            # UPDATE trial remains the authoritative verdict.
            continue
        if result is False or result == 0:
            failing.append(check)
    return failing


def _find_unique_index(schema: SchemaInfo, failed_columns: list[str]) -> UniqueIndex | None:
    for index in schema.unique_indexes:
        if [c.name for c in index.columns] == failed_columns:
            return index
    for index in schema.unique_indexes:
        names = [c.name for c in index.columns]
        if all(col in names for col in failed_columns) and len(failed_columns) <= len(names):
            return index
    return None


def _parse_unique_message(message: str) -> list[str]:
    match = re.search(r"UNIQUE constraint failed:\s*(.+)$", message)
    if not match:
        return []
    columns = []
    for part in match.group(1).split(","):
        part = part.strip()
        if "." in part:
            part = part.rsplit(".", 1)[1]
        columns.append(_unquote_ident(part))
    return columns


def diagnose_failure(conn: sqlite3.Connection, schema: SchemaInfo,
                     order: RecodeOrder, row: RecodeRow, destination: Destination,
                     error: sqlite3.Error) -> list[Blocker]:
    message = str(error)
    blockers: list[Blocker] = []

    def owner_of(row_dict: dict[str, Any]) -> tuple[int | None, str | None]:
        for other in order.rows:
            if all(row_dict.get(c) == other.current_key[c] for c in order.key_columns):
                return other.index, other.label
        return None, None

    if isinstance(error, sqlite3.IntegrityError) and message.startswith("UNIQUE constraint failed"):
        failed_columns = _parse_unique_message(message)
        index = _find_unique_index(schema, failed_columns) if failed_columns else None
        if index is None and failed_columns:
            index = _find_unique_index(schema, [order.code_column])
        occupants: list[dict[str, Any]] = []
        if index is not None:
            clauses = []
            params: list[Any] = []
            for col in index.columns:
                value = destination.value if col.name == order.code_column else row.current_key.get(col.name)
                clauses.append(f"{quote_ident(col.name)} = ? COLLATE {quote_ident(col.collation)}")
                params.append(value)
            column_names = [info[1] for info in conn.execute(
                f"PRAGMA table_info({quote_ident(order.table)})").fetchall()]
            try:
                occupant_rows = conn.execute(
                    f"SELECT * FROM {quote_ident(order.table)} WHERE {' AND '.join(clauses)}",
                    params,
                ).fetchall()
            except sqlite3.Error:
                occupant_rows = []
            for raw in occupant_rows:
                row_dict = dict(zip(column_names, raw))
                owner_index, owner_label = owner_of(row_dict)
                key_view = {c: _json_safe(row_dict.get(c)) for c in order.key_columns}
                occupants.append({
                    "key": key_view,
                    "row_index": owner_index,
                    "label": owner_label,
                })
        blocker = Blocker(
            kind="unique",
            message=message,
            constraint=index.name if index else None,
            definition=index.definition if index else None,
            detail=(
                "冲突索引键: " + ", ".join(
                    f"{c.name}({c.collation})" for c in (index.columns if index else [])
                ) if index else None
            ),
            occupants=occupants,
        )
        blockers.append(blocker)
        return blockers

    if isinstance(error, sqlite3.IntegrityError) and "CHECK constraint failed" in message:
        candidate_row = _row_as_dict(conn, order.table, list(order.key_columns), row.current_key)
        candidate_row[order.code_column] = destination.value
        failing = _evaluate_checks(conn, schema, candidate_row)
        if not failing:
            blockers.append(Blocker(kind="check", message=message))
            return blockers
        for check in failing:
            evaluated = None
            try:
                aliases = ", ".join(f"? AS {quote_ident(c)}" for c in candidate_row)
                evaluated = conn.execute(
                    f"SELECT ({check.expression}) FROM (SELECT {aliases})",
                    list(candidate_row.values()),
                ).fetchone()[0]
            except sqlite3.Error:
                pass
            detail_parts = [
                f"代入候选值 {order.code_column}={json.dumps(destination.value, ensure_ascii=False, default=_json_default)}"
            ]
            for col_name, col_value in candidate_row.items():
                if col_name == order.code_column:
                    continue
                if re.search(rf"\b{re.escape(col_name)}\b", check.expression):
                    detail_parts.append(f"{col_name}={json.dumps(_json_safe(col_value), ensure_ascii=False, default=_json_default)}")
            if evaluated is not None:
                detail_parts.append(f"校验表达式求值结果={evaluated!r}（假值即拒绝）")
            blockers.append(Blocker(
                kind="check",
                message=message,
                constraint=check.name,
                definition=f"CHECK ({check.expression})",
                detail="；".join(detail_parts),
            ))
        return blockers

    if isinstance(error, sqlite3.IntegrityError) and "NOT NULL constraint failed" in message:
        col_match = re.search(r"NOT NULL constraint failed:\s*(?:\S+\.)?(.+)$", message)
        col_name = _unquote_ident(col_match.group(1)) if col_match else None
        col_info = next((c for c in schema.columns if c["name"] == col_name), None)
        blockers.append(Blocker(
            kind="notnull",
            message=message,
            constraint=col_name,
            definition=(
                f"{col_name} {col_info['type']} NOT NULL" if col_info else None
            ),
        ))
        return blockers

    if isinstance(error, sqlite3.IntegrityError) and "FOREIGN KEY constraint failed" in message:
        definitions = [
            f"FOREIGN KEY ({', '.join(fk.from_columns)}) REFERENCES {fk.table}"
            f"({', '.join(fk.to_columns)}) ON UPDATE {fk.on_update}"
            for fk in schema.foreign_keys
        ]
        blockers.append(Blocker(
            kind="fk",
            message=message,
            constraint=None,
            definition="; ".join(definitions) or None,
            detail="外键约束拒绝了该移动；本功能不会移除外键，靠 ON UPDATE CASCADE 跟随或换序规避",
        ))
        return blockers

    blockers.append(Blocker(kind="error", message=f"{type(error).__name__}: {message}"))
    return blockers


def trial_move(conn: sqlite3.Connection, order: RecodeOrder, row: RecodeRow,
               destination: Destination) -> tuple[bool, sqlite3.Error | None]:
    """Execute one move inside a savepoint and roll it back.

    Returns ``(ok, error)``.  Used for root-state candidate assessment.
    """
    sp = "recode_trial_sp"
    conn.execute(f"SAVEPOINT {sp}")
    try:
        cursor = conn.execute(
            f"UPDATE {quote_ident(order.table)} SET {quote_ident(order.code_column)} = ? "
            f"WHERE {' AND '.join(f'{quote_ident(c)} = ?' for c in order.key_columns)}",
            [destination.value] + [row.current_key[c] for c in order.key_columns],
        )
        ok = cursor.rowcount == 1
        conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
        conn.execute(f"RELEASE SAVEPOINT {sp}")
        return ok, None
    except sqlite3.Error as exc:
        conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
        conn.execute(f"RELEASE SAVEPOINT {sp}")
        return False, exc


def _value_key(value: Any) -> str:
    return json.dumps(_canonical_tagged(value), ensure_ascii=False, default=_json_default)


def destinations_for(row: RecodeRow) -> list[Destination]:
    result: list[Destination] = [Destination(value=row.final, role="final", temp_index=None, rank=0)]
    seen = {_value_key(row.final)}
    for temp_index, temp in enumerate(row.temps):
        if _value_key(temp) in seen:
            continue
        seen.add(_value_key(temp))
        result.append(Destination(
            value=temp, role="temp", temp_index=temp_index, rank=temp_index + 1,
        ))
    return result


# ---------------------------------------------------------------------------
# Final-state goal audit (collation-aware)
# ---------------------------------------------------------------------------


def audit_final_state(conn: sqlite3.Connection, schema: SchemaInfo,
                      order: RecodeOrder) -> list[Blocker]:
    """Check the hypothetical state where every row holds its approved final.

    Uses temporary probe tables whose key columns carry the real index
    collations, so two finals that compare equal under the column's actual
    collation (e.g. ``Foo``/``foo`` under ``NOCASE``) are reported even though
    their raw text differs.
    """
    blockers: list[Blocker] = []
    column_names = [info[1] for info in conn.execute(
        f"PRAGMA table_info({quote_ident(order.table)})").fetchall()]
    existing_rows = [dict(zip(column_names, r)) for r in conn.execute(
        f"SELECT * FROM {quote_ident(order.table)}").fetchall()]

    for index in schema.unique_indexes:
        key_names = [c.name for c in index.columns]
        if order.code_column not in key_names:
            continue
        tmp_name = f"_recode_goal_probe_{abs(hash(index.name)) & 0xffffff:x}"
        col_defs = ", ".join(
            f"{quote_ident(col.name)} TEXT COLLATE {quote_ident(col.collation)}"
            for col in index.columns
        ) + ", _recode_tag TEXT"
        try:
            conn.execute(f"CREATE TEMP TABLE {quote_ident(tmp_name)} ({col_defs})")
            for row_dict in existing_rows:
                owner = None
                for order_row in order.rows:
                    if all(row_dict.get(c) == order_row.current_key[c] for c in order.key_columns):
                        owner = order_row
                        break
                values = []
                for col in index.columns:
                    if owner is not None and col.name == order.code_column:
                        values.append(owner.final)
                    else:
                        values.append(row_dict.get(col.name))
                if owner is not None:
                    tag = (
                        f"审批行#{owner.index + 1}"
                        + (f"「{owner.label}」" if owner.label else "")
                        + f" 最终 {order.code_column}={owner.final!r}"
                    )
                else:
                    tag = "库内不参与清洗的现有行"
                placeholders = ", ".join("?" for _ in index.columns) + ", ?"
                conn.execute(
                    f"INSERT INTO {quote_ident(tmp_name)} "
                    f"({', '.join(quote_ident(c.name) for c in index.columns)}, _recode_tag) "
                    f"VALUES ({placeholders})",
                    values + [tag],
                )
            group_cols = ", ".join(quote_ident(c.name) for c in index.columns)
            dup_rows = conn.execute(
                f"SELECT {group_cols}, COUNT(*) AS n, "
                f"GROUP_CONCAT(_recode_tag, ' || ') AS tags "
                f"FROM {quote_ident(tmp_name)} GROUP BY {group_cols} HAVING COUNT(*) > 1"
            ).fetchall()
            for dup in dup_rows:
                key_view = {
                    c.name: _json_safe(dup[i]) for i, c in enumerate(index.columns)
                }
                blockers.append(Blocker(
                    kind="unique",
                    message=(
                        f"最终状态在唯一索引 {index.name} 上存在重复键 "
                        f"{json.dumps(key_view, ensure_ascii=False, default=_json_default)}"
                        f"（涉及: {dup[-1]}）"
                    ),
                    constraint=index.name,
                    definition=index.definition,
                    detail=(
                        "按索引实际排序规则 "
                        + ", ".join(f"{c.name}={c.collation}" for c in index.columns)
                        + " 比较；涉及: " + str(dup[-1])
                    ),
                    occupants=[{"key": key_view}],
                ))
        finally:
            conn.execute(f"DROP TABLE IF EXISTS {quote_ident(tmp_name)}")
    return blockers


# ---------------------------------------------------------------------------
# Minimum-update planner (iterative deepening DFS over real SQLite trials)
# ---------------------------------------------------------------------------


class SearchResult:
    def __init__(self, steps: tuple[Step, ...] | None, explored: int, truncated: bool):
        self.steps = steps
        self.explored = explored
        self.truncated = truncated


def _build_step(order: RecodeOrder, row: RecodeRow, seq: int,
                old_value: Any, destination: Destination) -> Step:
    key_before = dict(row.current_key)
    key_before[order.code_column] = old_value
    return Step(
        seq=seq,
        row_index=row.index,
        label=row.label,
        column=order.code_column,
        old=old_value,
        new=destination.value,
        role=destination.role,
        temp_index=destination.temp_index,
        key_before=key_before,
    )


def search_plan(conn: sqlite3.Connection, order: RecodeOrder) -> SearchResult:
    rows = list(order.rows)
    n = len(rows)
    initial = tuple(row.current_code for row in rows)
    goals = tuple(row.final for row in rows)
    all_destinations = [destinations_for(row) for row in rows]
    total_temps = sum(len(row.temps) for row in rows)
    lower_bound = sum(1 for i in range(n) if initial[i] != goals[i])
    # A shortest arrangement never needs more than each row's direct move plus
    # its granted temp detours, with slack for cycle ordering.
    max_depth = max(lower_bound, n + total_temps + n + 2)

    path: list[Step] = []
    explored = 0
    truncated = False
    sp_counter = 0

    def rollback_savepoint(sp: str) -> None:
        conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
        conn.execute(f"RELEASE SAVEPOINT {sp}")

    def dfs(depth: int, limit: int, assignment: tuple[Any, ...],
            seen: dict[tuple[Any, ...], int]) -> tuple[Step, ...] | None:
        nonlocal explored, truncated, sp_counter
        explored += 1
        if explored > SEARCH_NODE_BUDGET:
            truncated = True
            return None
        if assignment == goals:
            return tuple(path)
        if depth >= limit:
            return None
        remaining = sum(1 for i in range(n) if assignment[i] != goals[i])
        if depth + remaining > limit:
            return None
        previous = seen.get(assignment)
        if previous is not None and previous <= depth:
            return None
        seen[assignment] = depth

        for i in range(n):
            if assignment[i] == goals[i]:
                continue
            row = rows[i]
            for destination in all_destinations[i]:
                if destination.value == assignment[i]:
                    continue
                sp_counter += 1
                sp = f"recode_dfs_sp_{sp_counter}"
                conn.execute(f"SAVEPOINT {sp}")
                key_params = [
                    assignment[i] if c == order.code_column else row.current_key[c]
                    for c in order.key_columns
                ]
                try:
                    cursor = conn.execute(
                        f"UPDATE {quote_ident(order.table)} "
                        f"SET {quote_ident(order.code_column)} = ? "
                        f"WHERE {' AND '.join(f'{quote_ident(c)} = ?' for c in order.key_columns)}",
                        [destination.value] + key_params,
                    )
                    move_ok = cursor.rowcount == 1
                except sqlite3.Error:
                    move_ok = False
                if not move_ok:
                    rollback_savepoint(sp)
                    continue
                new_assignment = list(assignment)
                new_assignment[i] = destination.value
                new_assignment_tuple = tuple(new_assignment)
                step = _build_step(order, row, len(path) + 1, assignment[i], destination)
                path.append(step)
                result = dfs(depth + 1, limit, new_assignment_tuple, seen)
                path.pop()
                rollback_savepoint(sp)
                if result is not None:
                    return result
        return None

    for limit in range(lower_bound, max_depth + 1):
        seen: dict[tuple[Any, ...], int] = {}
        result = dfs(0, limit, initial, seen)
        if result is not None:
            return SearchResult(steps=result, explored=explored, truncated=False)
        if truncated:
            return SearchResult(steps=None, explored=explored, truncated=True)
    return SearchResult(steps=None, explored=explored, truncated=False)


# ---------------------------------------------------------------------------
# Report assembly / public precheck
# ---------------------------------------------------------------------------


def build_report(db_path: str, order: RecodeOrder, scratch: sqlite3.Connection,
                 snapshot: Snapshot) -> PrecheckReport:
    schema = inspect_schema(scratch, order.table)
    collation = code_collation(schema, order.code_column)

    candidates: list[CandidateAssessment] = []
    for row in order.rows:
        for destination in destinations_for(row):
            ok, error = trial_move(scratch, order, row, destination)
            if ok:
                candidates.append(CandidateAssessment(
                    row_index=row.index,
                    label=row.label,
                    value=destination.value,
                    role=destination.role,
                    temp_index=destination.temp_index,
                    legal_now=True,
                    resolvable_by_order=True,
                    blockers=[],
                ))
            else:
                assert error is not None
                blockers = diagnose_failure(scratch, schema, order, row, destination, error)
                hard = [
                    b for b in blockers
                    if b.kind in ("check", "notnull", "fk", "error")
                    or any(o.get("row_index") is None for o in b.occupants)
                ]
                candidates.append(CandidateAssessment(
                    row_index=row.index,
                    label=row.label,
                    value=destination.value,
                    role=destination.role,
                    temp_index=destination.temp_index,
                    legal_now=False,
                    resolvable_by_order=not hard,
                    blockers=blockers,
                ))

    goal_conflicts = audit_final_state(scratch, schema, order)

    plan: Plan
    if goal_conflicts:
        plan = Plan(
            feasible=False,
            steps=[],
            minimum_updates=None,
            reason="两行或多行的审批最终代码在该列实际排序规则下互相冲突，"
                   "或与库内不参与清洗的现有行冲突；任何顺序的计划都会撞上唯一约束",
            candidates=candidates,
            goal_conflicts=goal_conflicts,
        )
    else:
        search = search_plan(scratch, order)
        if search.steps is not None:
            steps = list(search.steps)
            for seq, step in enumerate(steps, start=1):
                step.seq = seq
            plan = Plan(
                feasible=True,
                steps=steps,
                minimum_updates=len(steps),
                reason=None,
                candidates=candidates,
                goal_conflicts=[],
                explored=search.explored,
                truncated=search.truncated,
            )
        else:
            reasons: list[str] = []
            hard_blockers = [
                c for c in candidates
                if not c.legal_now and not c.resolvable_by_order
            ]
            for candidate in hard_blockers:
                for blocker in candidate.blockers:
                    reasons.append(
                        f"行#{candidate.row_index + 1} {candidate.label or ''}的"
                        f"{'最终代码' if candidate.role == 'final' else f'暂号#{(candidate.temp_index or 0) + 1}'}"
                        f" {candidate.value!r} 被 {blocker.kind} 约束阻挡: {blocker.message}"
                    )
            if search.truncated:
                reasons.append("计划搜索节点数超过预算，无法在有限时间内确认安排")
            if not reasons:
                reasons.append("在每行获批的最终代码与暂号范围内，找不到满足全部现有约束的合法顺序")
            plan = Plan(
                feasible=False,
                steps=[],
                minimum_updates=None,
                reason="；".join(reasons),
                candidates=candidates,
                goal_conflicts=[],
                explored=search.explored,
                truncated=search.truncated,
            )

    return PrecheckReport(
        db_path=db_path,
        table=order.table,
        code_column=order.code_column,
        key_columns=list(order.key_columns),
        collation=collation,
        order=order.spec,
        rows=[row.to_dict() for row in order.rows],
        snapshot=snapshot,
        plan=plan,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def _open_readonly(db_path: str) -> sqlite3.Connection:
    if db_path == ":memory:":
        return sqlite3.connect(":memory:", isolation_level=None)
    uri = Path(db_path).expanduser().resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, isolation_level=None)


def precheck(db_path: str, order_spec: str | dict[str, Any] | Path) -> PrecheckReport:
    """Run the read-only precheck and return the full report with the plan."""
    spec = parse_order_spec(order_spec)
    source = _open_readonly(db_path)
    scratch = sqlite3.connect(":memory:", isolation_level=None)
    try:
        order = resolve_order(source, spec)
        snapshot = compute_snapshot(source, order.table, order.key_columns)
        source.backup(scratch)
        scratch.execute("PRAGMA foreign_keys=ON")
        return build_report(db_path, order, scratch, snapshot)
    finally:
        scratch.close()
        source.close()


def load_report_file(plan_path: str | Path) -> PrecheckReport:
    path = Path(plan_path).expanduser()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise OrderError(f"无法读取预检报告 {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise OrderError(f"预检报告 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict) or "plan" not in data or "snapshot" not in data:
        raise OrderError("预检报告格式不正确：缺少 plan/snapshot 字段")
    return PrecheckReport.from_dict(data)


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


def _execute_steps(conn: sqlite3.Connection, order: RecodeOrder,
                   steps: list[Step]) -> None:
    for step in steps:
        where = " AND ".join(f"{quote_ident(c)} = ?" for c in order.key_columns)
        params = [step.new] + [step.key_before[c] for c in order.key_columns]
        try:
            cursor = conn.execute(
                f"UPDATE {quote_ident(order.table)} "
                f"SET {quote_ident(order.code_column)} = ? WHERE {where}",
                params,
            )
        except sqlite3.Error as exc:
            schema = inspect_schema(conn, order.table)
            row = next((r for r in order.rows if r.index == step.row_index), None)
            destination = Destination(
                value=step.new, role=step.role,
                temp_index=step.temp_index, rank=0,
            )
            detail = ""
            if row is not None:
                blockers = diagnose_failure(conn, schema, order, row, destination, exc)
                detail = "；".join(b.message + (f"（{b.definition}）" if b.definition else "")
                                   for b in blockers)
            raise ApplyFailure(
                f"第 {step.seq} 步（行#{step.row_index + 1} "
                f"{step.old!r} → {step.new!r}）被数据库拒绝: {exc}"
                + (f"；约束解释: {detail}" if detail else "")
            ) from exc
        if cursor.rowcount != 1:
            raise ApplyFailure(
                f"第 {step.seq} 步（{step.old!r} → {step.new!r}）影响 {cursor.rowcount} 行，"
                "预期恰好 1 行；库状态可能已与预检不一致"
            )


def _verify_final_state(conn: sqlite3.Connection, order: RecodeOrder) -> list[dict[str, Any]]:
    final_rows: list[dict[str, Any]] = []
    for row in order.rows:
        final_key = dict(row.current_key)
        final_key[order.code_column] = row.final
        where = " AND ".join(f"{quote_ident(c)} = ?" for c in order.key_columns)
        columns = [info[1] for info in conn.execute(
            f"PRAGMA table_info({quote_ident(order.table)})").fetchall()]
        result = conn.execute(
            f"SELECT * FROM {quote_ident(order.table)} WHERE {where}",
            [final_key[c] for c in order.key_columns],
        ).fetchall()
        if len(result) != 1:
            raise ApplyFailure(
                f"提交前校验失败：行#{row.index + 1} 的最终主键 "
                f"{json.dumps(final_key, ensure_ascii=False, default=_json_default)} "
                f"匹配到 {len(result)} 行"
            )
        final_rows.append(dict(zip(columns, result[0])))
    fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_violations:
        raise ApplyFailure(
            f"提交前外键检查发现 {len(fk_violations)} 处违规: {fk_violations[:5]}"
        )
    return final_rows


def _stale_error(report: PrecheckReport, current_snapshot: Snapshot) -> PlanStaleError:
    added, removed = diff_keys(report.snapshot.keys, current_snapshot.keys)
    lines = ["预检快照之后数据库内容已变化，旧安排不能照抄执行（本次未做任何修改）"]
    if added:
        lines.append("新增主键: " + ", ".join(
            json.dumps(k, ensure_ascii=False, default=_json_default) for k in added))
    if removed:
        lines.append("消失主键: " + ", ".join(
            json.dumps(k, ensure_ascii=False, default=_json_default) for k in removed))
    lines.append("请重新运行 `sqlite-transform recode precheck` 生成新预检后再 apply")
    return PlanStaleError("；".join(lines), added=added, removed=removed)


def apply_order(db_path: str, order_spec: str | dict[str, Any] | Path | None = None,
                *, report: PrecheckReport | None = None) -> ApplyResult:
    """Apply a cleaning order atomically.

    If ``report`` is omitted a fresh read-only precheck is run first.  In both
    cases the write transaction re-reads the database and verifies the precheck
    content fingerprint before executing any step; a mismatch raises
    :class:`PlanStaleError` and rolls back, so a stale arrangement can never
    be copied into a partial modification.  All steps run in one
    ``BEGIN IMMEDIATE`` transaction with foreign keys enabled.
    """
    if report is None:
        if order_spec is None:
            raise OrderError("apply_order 需要 order_spec 或 report 之一")
        report = precheck(db_path, order_spec)

    if not report.plan.feasible:
        raise InfeasibleError(report)
    order = order_from_report(report)
    steps = report.plan.steps

    if db_path == ":memory:":
        raise OrderError("apply_order 只支持文件型 SQLite 数据库（预检与应用需共享同一库文件）")
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute("BEGIN IMMEDIATE")
        current_snapshot = compute_snapshot(conn, order.table, order.key_columns)
        if current_snapshot.fingerprint != report.snapshot.fingerprint:
            conn.execute("ROLLBACK")
            raise _stale_error(report, current_snapshot)

        _execute_steps(conn, order, steps)
        final_rows = _verify_final_state(conn, order)
        conn.execute("COMMIT")
        return ApplyResult(
            db_path=db_path,
            table=order.table,
            applied_steps=len(steps),
            committed=True,
            final_rows=[{k: _json_safe(v) for k, v in row.items()} for row in final_rows],
            report=report,
        )
    except RecodeError:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    except sqlite3.Error as exc:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise ApplyFailure(f"应用过程中发生 SQLite 错误，事务已回滚: {exc}") from exc
    finally:
        conn.close()


def apply_report(db_path: str, report: PrecheckReport) -> ApplyResult:
    """Apply a loaded :class:`PrecheckReport` with stale-snapshot protection."""
    return apply_order(db_path, report=report)


# ---------------------------------------------------------------------------
# Human-readable rendering
# ---------------------------------------------------------------------------


def _fmt_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def render_precheck(report: PrecheckReport) -> str:
    lines: list[str] = []
    lines.append("=" * 72)
    lines.append("sqlite-transform 换码预检（recode precheck）")
    lines.append("=" * 72)
    lines.append(f"数据库: {report.db_path}")
    coll = f"（代码列排序规则: {report.collation}）" if report.collation else ""
    lines.append(
        f"目标表: {report.table}  代码列: {report.code_column}  "
        f"主键列: {', '.join(report.key_columns)} {coll}"
    )
    temp_count = sum(len(r.get("temps", [])) for r in report.rows)
    lines.append(f"审批行: {len(report.rows)} 行；每行暂号候选合计: {temp_count} 个")

    lines.append("")
    if report.plan.feasible:
        lines.append(
            f"结论: 存在合法安排；最少更新次数 = {report.plan.minimum_updates} "
            f"（直接更新下界 = {sum(1 for r in report.rows if r['current_code'] != r['final'])}）"
        )
        lines.append("并列消解: " + report.plan.tie_break)
        lines.append("")
        lines.append("计划步骤（按执行顺序；子表经外键 ON UPDATE CASCADE 跟随原物料）:")
        for step in report.plan.steps:
            owner = f"行#{step.row_index + 1}" + (f"「{step.label}」" if step.label else "")
            if step.role == "temp":
                role_text = f"暂号 #{(step.temp_index or 0) + 1}"
            else:
                role_text = "审批最终代码"
            lines.append(
                f"  {step.seq:>2}. {owner}  {step.old!r} → {step.new!r}   [{role_text}]"
            )
        lines.append("")
        lines.append("说明: 暂号只在上述事务步骤中作为中间值出现；提交后每行都是审批最终代码，")
        lines.append("      未被选中/被约束拒绝的暂号（如 X）不会写入，被借用的暂号（如 Y）最终无人占用。")
    else:
        lines.append("结论: 不存在满足现有全部约束的合法安排，未生成可执行计划。")
        if report.plan.reason:
            lines.append("原因: " + report.plan.reason)
        for conflict in report.plan.goal_conflicts:
            lines.append("  - 最终键冲突: " + conflict.message)
            if conflict.definition:
                lines.append(f"      约束定义: {conflict.definition}")
            if conflict.detail:
                lines.append(f"      {conflict.detail}")

    lines.append("")
    lines.append("候选代码的现有约束核验（解释每个候选为何被挡）:")
    for candidate in report.plan.candidates:
        owner = f"行#{candidate.row_index + 1}" + (
            f"「{candidate.label}」" if candidate.label else "")
        role_text = "最终代码" if candidate.role == "final" else (
            f"暂号 #{(candidate.temp_index or 0) + 1}"
        )
        if candidate.legal_now:
            lines.append(f"  • {owner} {role_text} {_fmt_value(candidate.value)}: 通过现有约束，当前可执行")
            continue
        verdict = "顺序冲突（可经换序/暂号规避）" if candidate.resolvable_by_order else "硬性阻挡（任何顺序都不可用）"
        lines.append(f"  • {owner} {role_text} {_fmt_value(candidate.value)}: 被阻挡 —— {verdict}")
        for blocker in candidate.blockers:
            lines.append(f"      [{blocker.kind}] {blocker.message}")
            if blocker.constraint:
                lines.append(f"        约束/索引: {blocker.constraint}")
            if blocker.definition:
                lines.append(f"        定义: {blocker.definition}")
            if blocker.detail:
                lines.append(f"        说明: {blocker.detail}")
            for occupant in blocker.occupants:
                key_text = _fmt_value(occupant.get("key"))
                owner_text = (
                    f"审批单内 行#{(occupant.get('row_index') or 0) + 1}"
                    + (f"「{occupant.get('label')}」" if occupant.get("label") else "")
                    if occupant.get("row_index") is not None
                    else "库内不参与本次清洗的现有行"
                )
                lines.append(f"        占用者: {owner_text} 主键 {key_text}")

    lines.append("")
    lines.append(f"预检快照指纹: sha256:{report.snapshot.fingerprint}")
    lines.append("应用方式: sqlite-transform recode apply <db> <清洗单.json>")
    lines.append("          或先 `recode precheck --write-plan plan.json`，再 `recode apply --plan plan.json`")
    lines.append("=" * 72)
    return "\n".join(lines)


def render_apply(result: ApplyResult) -> str:
    lines = [
        "=" * 72,
        "sqlite-transform 换码应用完成（recode apply）",
        "=" * 72,
        f"数据库: {result.db_path}",
        f"目标表: {result.table}",
        f"已提交更新步骤: {result.applied_steps}（单事务，外键级联已随步骤生效）",
    ]
    if result.report is not None and result.report.plan.steps:
        lines.append("实际执行顺序:")
        for step in result.report.plan.steps:
            owner = f"行#{step.row_index + 1}" + (f"「{step.label}」" if step.label else "")
            role_text = "暂号" if step.role == "temp" else "最终代码"
            lines.append(
                f"  {step.seq:>2}. {owner}  {step.old!r} → {step.new!r}   [{role_text}]"
            )
    lines.append("最终各行代码:")
    for row in result.final_rows:
        key_parts = ", ".join(f"{k}={_fmt_value(v)}" for k, v in row.items())
        lines.append(f"  - {key_parts}")
    lines.append("=" * 72)
    return "\n".join(lines)
