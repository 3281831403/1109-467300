"""Audit sampling: pick a quota-limited, foreign-key-complete set of orders.

The module turns a prioritised list of candidate orders into a SQLite sample
that is safe to hand to an auditor:

* every selected order is copied together with every row reachable through
  declared foreign keys (transitively, cycles de-duplicated);
* a non-null foreign key whose referenced row does not exist makes the order
  ineligible, while nullable foreign keys are allowed to stay NULL;
* per-table row quotas are shared across all merchants;
* orders of one merchant are evaluated together (a group of at most eight),
  then groups are combined with a dynamic program over the global resource
  vector, so merchants are never enumerated against each other;
* a "forced order" reruns the same program with one merchant group restricted
  to subsets containing that order and reports an exact infeasibility reason
  or the swap manifest versus the baseline batch.
"""

from dataclasses import dataclass, field
import json
from typing import Dict, List, Optional, Tuple

from sqlalchemy import inspect, text
from sqlite_utils import Database


@dataclass(frozen=True)
class ForeignKey:
    table: str
    column: str
    ref_table: str
    ref_column: str


@dataclass
class Candidate:
    ordinal: int
    key: object
    merchant: object
    score: int
    eligible: bool
    reason: Optional[str]
    rows: Dict[Tuple[str, Tuple[object, ...]], dict] = field(default_factory=dict)


@dataclass
class ScenarioResult:
    name: str
    feasible: bool
    reason: Optional[str]
    total_score: int
    selected_ordinals: List[int]
    selected_keys: List[object]
    rows: Dict[Tuple[str, Tuple[object, ...]], dict]
    quota_usage: Dict[str, int]
    score_delta: Optional[int] = None
    added_rows: Dict[str, List[object]] = field(default_factory=dict)
    removed_rows: Dict[str, List[object]] = field(default_factory=dict)
    added_orders: List[object] = field(default_factory=list)
    removed_orders: List[object] = field(default_factory=list)


def _quote(identifier_preparer, name):
    return identifier_preparer.quote_identifier(name)


def _python_type(column):
    try:
        return column["type"].python_type
    except NotImplementedError:
        return str


def _earlier_selection(left, right):
    """Candidate-order tie break over two sorted ordinal sequences.

    The winner contains the lowest ordinal on which the selections differ
    (set membership, not tuple-prefix order); this matches preferring the
    earlier candidate in the given candidate order when scores tie.
    """
    i = j = 0
    left_len = len(left)
    right_len = len(right)
    while i < left_len and j < right_len:
        if left[i] == right[j]:
            i += 1
            j += 1
        elif left[i] < right[j]:
            return True
        else:
            return False
    return i < left_len


class AuditPlanner:
    def __init__(self, connection, order_table, score_column, merchant_column,
                 rank_column=None):
        self.connection = connection
        self.preparer = connection.dialect.identifier_preparer
        self.inspector = inspect(connection)
        self.order_table = order_table
        self.score_column = score_column
        self.merchant_column = merchant_column
        self.rank_column = rank_column

        self.tables = self.inspector.get_table_names()
        if order_table not in self.tables:
            raise ValueError("unknown order table: {}".format(order_table))

        self.pks = {}
        self.nullable = {}
        self.fks = {}
        for table in self.tables:
            pk_columns = self.inspector.get_pk_constraint(table)[
                "constrained_columns"
            ]
            if not pk_columns:
                raise ValueError(
                    "table {!r} has no primary key; rows cannot be identified "
                    "for de-duplication".format(table)
                )
            if len(pk_columns) > 1:
                raise ValueError(
                    "composite primary keys are not supported: {!r}".format(table)
                )
            self.pks[table] = pk_columns[0]
            self.nullable[table] = {
                column["name"]: column["nullable"]
                for column in self.inspector.get_columns(table)
            }
            table_fks = []
            for fk in self.inspector.get_foreign_keys(table):
                if len(fk["constrained_columns"]) != 1:
                    raise ValueError(
                        "composite foreign keys are not supported: {!r}".format(
                            table
                        )
                    )
                table_fks.append(
                    ForeignKey(
                        table=table,
                        column=fk["constrained_columns"][0],
                        ref_table=fk["referred_table"],
                        ref_column=fk["referred_columns"][0],
                    )
                )
            self.fks[table] = table_fks

        if score_column not in self.nullable[order_table]:
            raise ValueError(
                "score column {!r} not found on {!r}".format(
                    score_column, order_table
                )
            )
        if merchant_column not in self.nullable[order_table]:
            raise ValueError(
                "merchant column {!r} not found on {!r}".format(
                    merchant_column, order_table
                )
            )

        self._row_cache = {}  # table -> {pk value: row dict}

    def preload(self):
        """Load every source table into the row cache in one scan per table."""
        for table in self.tables:
            sql = "SELECT * FROM {}".format(
                _quote(self.preparer, table)
            )
            cache = self._row_cache.setdefault(table, {})
            for result in self.connection.execute(text(sql)):
                row = dict(result._mapping)
                cache[row[self.pks[table]]] = row
        return self

    def _load_row(self, table, key):
        cache = self._row_cache.setdefault(table, {})
        if key not in cache:
            pk = self.pks[table]
            sql = "SELECT * FROM {table} WHERE {pk} = :key".format(
                table=_quote(self.preparer, table),
                pk=_quote(self.preparer, pk),
            )
            result = self.connection.execute(text(sql), {"key": key}).fetchone()
            cache[key] = None if result is None else dict(result._mapping)
        return cache[key]

    def closure(self, order_key):
        """Return (rows, missing) reachable from one order row.

        rows maps (table, pk tuple) to the source row. missing lists the
        non-null foreign keys whose referenced row does not exist.
        """
        order_row = self._load_row(self.order_table, order_key)
        if order_row is None:
            return {}, [
                "{} row {!r} does not exist".format(self.order_table, order_key)
            ]

        seen = {}
        missing = []
        stack = [
            (
                self.order_table,
                (order_key,),
                order_row,
            )
        ]
        while stack:
            table, key, row = stack.pop()
            identifier = (table, key)
            if identifier in seen:
                continue
            seen[identifier] = row
            for fk in self.fks.get(table, []):
                value = row.get(fk.column)
                if value is None:
                    # Declared nullable foreign keys are allowed to stay empty.
                    continue
                referenced = self._load_row(fk.ref_table, value)
                if referenced is None:
                    missing.append(
                        "{table}.{column}={value!r} references missing "
                        "{ref_table}.{ref_column}".format(
                            table=table,
                            column=fk.column,
                            value=value,
                            ref_table=fk.ref_table,
                            ref_column=fk.ref_column,
                        )
                    )
                    continue
                stack.append((fk.ref_table, (value,), referenced))
        return seen, missing

    def load_candidates(self):
        columns = [
            self.pks[self.order_table],
            self.score_column,
            self.merchant_column,
        ]
        order_clause = ""
        if self.rank_column:
            if self.rank_column not in self.nullable[self.order_table]:
                raise ValueError(
                    "rank column {!r} not found on {!r}".format(
                        self.rank_column, self.order_table
                    )
                )
            columns.append(self.rank_column)
            order_clause = " ORDER BY {rank}".format(
                rank=_quote(self.preparer, self.rank_column)
            )
        sql = "SELECT {columns} FROM {table}{order_clause}".format(
            columns=", ".join(_quote(self.preparer, column) for column in columns),
            table=_quote(self.preparer, self.order_table),
            order_clause=order_clause,
        )
        candidates = []
        for ordinal, result in enumerate(self.connection.execute(text(sql))):
            mapping = dict(result._mapping)
            key = mapping[self.pks[self.order_table]]
            rows, missing = self.closure(key)
            reason = None
            eligible = not missing
            if missing:
                reason = "; ".join(missing)
            candidates.append(
                Candidate(
                    ordinal=ordinal,
                    key=key,
                    merchant=mapping[self.merchant_column],
                    score=int(mapping[self.score_column]),
                    eligible=eligible,
                    reason=reason,
                    rows=rows,
                )
            )
        return candidates

    def plan(self, candidates, limits, forced_order=None):
        """Return (selected ordinals, total score) or raise Infeasible."""
        quota_tables = list(limits)
        for table in quota_tables:
            if table not in self.tables:
                raise ValueError("unknown quota table: {}".format(table))
            if not isinstance(limits[table], int) or limits[table] < 0:
                raise ValueError("quota for {!r} must be a non-negative int")

        groups = {}
        group_order = []
        for candidate in candidates:
            if candidate.merchant not in groups:
                groups[candidate.merchant] = []
                group_order.append(candidate.merchant)
            groups[candidate.merchant].append(candidate)

        forced_ordinal = None
        if forced_order is not None:
            for candidate in candidates:
                if str(candidate.key) == str(forced_order):
                    forced_ordinal = candidate.ordinal
                    if not candidate.eligible:
                        raise Infeasible(
                            "order {!r} is missing required originals: {}".format(
                                forced_order, candidate.reason
                            )
                        )
                    break
            if forced_ordinal is None:
                raise Infeasible(
                    "forced order {!r} is not among the candidates".format(
                        forced_order
                    )
                )
            forced_candidate = candidates[forced_ordinal]
            forced_usage = [
                len(
                    {
                        key
                        for (table, key) in forced_candidate.rows
                        if table == quota_table
                    }
                )
                for quota_table in quota_tables
            ]
            over = [
                "{} needs {} rows but quota is {}".format(
                    quota_tables[i], forced_usage[i], limits[quota_tables[i]]
                )
                for i in range(len(quota_tables))
                if forced_usage[i] > limits[quota_tables[i]]
            ]
            if over:
                raise Infeasible(
                    "forced order {!r} cannot fit: {}".format(
                        forced_order, "; ".join(over)
                    )
                )

        zero_usage = tuple(0 for _ in quota_tables)
        # State key: per-quota-table distinct row counts.
        # State value: (score, selection) where selection is the sorted tuple
        # of chosen ordinals. Its length never exceeds the order quota, so it
        # stays a handful of small ints even for 20k candidates; the symmetric
        # difference comparator (_earlier_selection) implements the given
        # candidate-order tie break exactly.
        dp = {zero_usage: (0, ())}

        for merchant in group_order:
            group = groups[merchant]
            if len(group) > 8:
                raise ValueError(
                    "merchant {!r} has {} candidate orders; group size limit "
                    "is 8".format(merchant, len(group))
                )
            options = self._group_options(group, quota_tables, forced_ordinal)
            merged = {}
            merged_get = merged.get
            dimension = len(quota_tables)
            for usage, current in dp.items():
                current_score, current_selection = current
                for option_usage, option_score, option_ordinals in options:
                    candidate_usage = tuple(
                        usage[i] + option_usage[i] for i in range(dimension)
                    )
                    if any(
                        candidate_usage[i] > limits[quota_tables[i]]
                        for i in range(dimension)
                    ):
                        continue
                    candidate_score = current_score + option_score
                    existing = merged_get(candidate_usage)
                    if existing is not None and candidate_score < existing[0]:
                        # Common path: a better option already owns this usage.
                        continue
                    if option_ordinals:
                        candidate_selection = tuple(
                            sorted(current_selection + option_ordinals)
                        )
                    else:
                        candidate_selection = current_selection
                    if (
                        existing is None
                        or candidate_score > existing[0]
                        or _earlier_selection(
                            candidate_selection, existing[1]
                        )
                    ):
                        merged[candidate_usage] = (
                            candidate_score,
                            candidate_selection,
                        )
            dp = merged

        if not dp:
            raise Infeasible("no batch fits the row quotas")
        best_score = None
        best_selection = ()
        for score, selection in dp.values():
            if best_score is None or score > best_score or (
                score == best_score
                and _earlier_selection(selection, best_selection)
            ):
                best_score = score
                best_selection = selection
        return list(best_selection), best_score

    def _group_options(self, group, quota_tables, forced_ordinal):
        eligible = [candidate for candidate in group if candidate.eligible]
        # Only the group containing the forced order is restricted; other
        # merchant groups still keep their full option set (including empty).
        forced_position = None
        if forced_ordinal is not None:
            for position, candidate in enumerate(eligible):
                if candidate.ordinal == forced_ordinal:
                    forced_position = position
                    break
        best_by_usage = {}
        for bits in range(1 << len(eligible)):
            if forced_position is not None and not (
                bits & (1 << forced_position)
            ):
                continue
            score = 0
            ordinals = []
            rows = {}
            for position, candidate in enumerate(eligible):
                if bits & (1 << position):
                    ordinals.append(candidate.ordinal)
                    score += candidate.score
                    rows.update(candidate.rows)
            usage = tuple(
                len({key for (table, key) in rows if table == quota_table})
                for quota_table in quota_tables
            )
            ordinals = tuple(ordinals)
            previous = best_by_usage.get(usage)
            if (
                previous is None
                or score > previous[0]
                or (
                    score == previous[0]
                    and _earlier_selection(ordinals, previous[1])
                )
            ):
                best_by_usage[usage] = (score, ordinals)
        return [
            (usage, score, ordinals)
            for usage, (score, ordinals) in best_by_usage.items()
        ]


class Infeasible(Exception):
    pass


def build_scenarios(connection, sqlite_path, order_table, score_column,
                    merchant_column, limits, rank_column=None,
                    force_orders=()):
    """Plan baseline and forced scenarios and write the SQLite sample."""
    planner = AuditPlanner(
        connection,
        order_table=order_table,
        score_column=score_column,
        merchant_column=merchant_column,
        rank_column=rank_column,
    ).preload()
    candidates = planner.load_candidates()

    baseline_ordinals, baseline_score = planner.plan(candidates, limits)
    baseline = _scenario(
        planner, candidates, "baseline", baseline_ordinals, baseline_score, limits
    )

    results = [baseline]
    for forced_order in force_orders:
        name = "forced:{}".format(forced_order)
        try:
            ordinals, score = planner.plan(
                candidates, limits, forced_order=forced_order
            )
        except Infeasible as exc:
            results.append(
                ScenarioResult(
                    name=name,
                    feasible=False,
                    reason=str(exc),
                    total_score=0,
                    selected_ordinals=[],
                    selected_keys=[],
                    rows={},
                    quota_usage={},
                )
            )
            continue
        scenario = _scenario(
            planner, candidates, name, ordinals, score, limits
        )
        _diff(planner, baseline, scenario)
        results.append(scenario)

    write_sample(planner, candidates, results, limits, sqlite_path)
    return results


def _scenario(planner, candidates, name, ordinals, score, limits):
    rows = {}
    selected_keys = []
    for ordinal in ordinals:
        candidate = candidates[ordinal]
        rows.update(candidate.rows)
        selected_keys.append(candidate.key)
    quota_usage = {
        table: len({key for (row_table, key) in rows if row_table == table})
        for table in limits
    }
    return ScenarioResult(
        name=name,
        feasible=True,
        reason=None,
        total_score=score,
        selected_ordinals=list(ordinals),
        selected_keys=selected_keys,
        rows=rows,
        quota_usage=quota_usage,
    )


def _diff(planner, baseline, scenario):
    baseline_orders = {
        key
        for (table, key) in baseline.rows
        if table == planner.order_table
    }
    scenario_orders = {
        key
        for (table, key) in scenario.rows
        if table == planner.order_table
    }
    scenario.added_orders = sorted(key[0] for key in scenario_orders - baseline_orders)
    scenario.removed_orders = sorted(
        key[0] for key in baseline_orders - scenario_orders
    )
    tables = {table for (table, key) in baseline.rows} | {
        table for (table, key) in scenario.rows
    }
    for table in sorted(tables):
        before = {
            key[0]
            for (row_table, key) in baseline.rows
            if row_table == table
        }
        after = {
            key[0]
            for (row_table, key) in scenario.rows
            if row_table == table
        }
        if after - before:
            scenario.added_rows[table] = sorted(after - before)
        if before - after:
            scenario.removed_rows[table] = sorted(before - after)
    scenario.score_delta = scenario.total_score - baseline.total_score


def _sql_quote(name):
    return '"{}"'.format(str(name).replace('"', '""'))


def _sqlite_type_name(column):
    py_type = _python_type(column)
    if py_type is int:
        return "INTEGER"
    if py_type is float:
        return "REAL"
    if py_type is bytes:
        return "BLOB"
    if py_type is bool:
        return "INTEGER"
    return "TEXT"


def _create_source_tables(db, planner):
    """Create source tables with inline foreign keys.

    Inline REFERENCES (instead of sqlite-utils' table rebuild) is required so
    mutually referencing tables such as a contract/store cycle can be declared
    regardless of creation order.
    """
    fk_by_column = {}
    for table in planner.tables:
        for fk in planner.fks[table]:
            fk_by_column[(table, fk.column)] = fk
    for table in planner.tables:
        parts = []
        for column in planner.inspector.get_columns(table):
            piece = "{} {}".format(
                _sql_quote(column["name"]),
                _sqlite_type_name(column),
            )
            fk = fk_by_column.get((table, column["name"]))
            if fk:
                piece += " REFERENCES {}({})".format(
                    _sql_quote(fk.ref_table), _sql_quote(fk.ref_column)
                )
            if column["name"] == planner.pks[table]:
                piece += " PRIMARY KEY"
            if not column["nullable"]:
                piece += " NOT NULL"
            parts.append(piece)
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS {} ({})".format(
                _sql_quote(table), ", ".join(parts)
            )
        )
    db.conn.commit()


def write_sample(planner, candidates, results, limits, sqlite_path):
    # Foreign keys are switched off while loading because reachable rows may
    # form reference cycles; integrity is verified afterwards with
    # PRAGMA foreign_key_check.
    db = Database(sqlite_path)
    db.conn.execute("PRAGMA foreign_keys=OFF")
    _create_source_tables(db, planner)

    baseline = results[0]
    for (table, key), row in sorted(baseline.rows.items()):
        db[table].insert(row, replace=True)

    db["audit_candidate"].create(
        {
            "ordinal": int,
            "order_key": str,
            "merchant_id": str,
            "score": int,
            "eligible": int,
            "reason": str,
        },
        pk="ordinal",
        if_not_exists=True,
    )
    db["audit_candidate"].insert_all(
        (
            {
                "ordinal": candidate.ordinal,
                "order_key": str(candidate.key),
                "merchant_id": str(candidate.merchant),
                "score": candidate.score,
                "eligible": int(candidate.eligible),
                "reason": candidate.reason,
            }
            for candidate in candidates
        ),
        pk="ordinal",
        replace=True,
    )

    db["audit_scenario"].create(
        {
            "scenario": str,
            "feasible": int,
            "total_score": int,
            "score_delta": int,
            "fk_violations": int,
            "reason": str,
            "limits_json": str,
        },
        pk="scenario",
        if_not_exists=True,
    )
    db["audit_selection"].create(
        {
            "scenario": str,
            "ordinal": int,
            "order_key": str,
            "merchant_id": str,
            "score": int,
        },
        pk=("scenario", "ordinal"),
        if_not_exists=True,
    )
    db["audit_row_usage"].create(
        {
            "scenario": str,
            "table_name": str,
            "used": int,
            "quota": int,
        },
        pk=("scenario", "table_name"),
        if_not_exists=True,
    )
    db["audit_swap"].create(
        {
            "scenario": str,
            "change": str,
            "table_name": str,
            "row_key": str,
        },
        pk=("scenario", "change", "table_name", "row_key"),
        if_not_exists=True,
    )

    fk_violations = len(db.conn.execute("PRAGMA foreign_key_check").fetchall())

    for scenario in results:
        db["audit_scenario"].insert(
            {
                "scenario": scenario.name,
                "feasible": int(scenario.feasible),
                "total_score": scenario.total_score,
                "score_delta": scenario.score_delta,
                "fk_violations": fk_violations if scenario.feasible else None,
                "reason": scenario.reason,
                "limits_json": json.dumps(limits, sort_keys=True),
            },
            replace=True,
        )
        if not scenario.feasible:
            continue
        for ordinal in scenario.selected_ordinals:
            candidate = candidates[ordinal]
            db["audit_selection"].insert(
                {
                    "scenario": scenario.name,
                    "ordinal": ordinal,
                    "order_key": str(candidate.key),
                    "merchant_id": str(candidate.merchant),
                    "score": candidate.score,
                },
                replace=True,
            )
        for table, used in sorted(scenario.quota_usage.items()):
            db["audit_row_usage"].insert(
                {
                    "scenario": scenario.name,
                    "table_name": table,
                    "used": used,
                    "quota": limits[table],
                },
                replace=True,
            )
        if scenario.added_orders or scenario.removed_orders:
            db["audit_swap"].insert_all(
                [
                    {
                        "scenario": scenario.name,
                        "change": "order_in",
                        "table_name": planner.order_table,
                        "row_key": str(key),
                    }
                    for key in scenario.added_orders
                ]
                + [
                    {
                        "scenario": scenario.name,
                        "change": "order_out",
                        "table_name": planner.order_table,
                        "row_key": str(key),
                    }
                    for key in scenario.removed_orders
                ],
                pk=("scenario", "change", "table_name", "row_key"),
                replace=True,
            )
        for table, keys in scenario.added_rows.items():
            db["audit_swap"].insert_all(
                (
                    {
                        "scenario": scenario.name,
                        "change": "row_in",
                        "table_name": table,
                        "row_key": str(key),
                    }
                    for key in keys
                ),
                pk=("scenario", "change", "table_name", "row_key"),
                replace=True,
            )
        for table, keys in scenario.removed_rows.items():
            db["audit_swap"].insert_all(
                (
                    {
                        "scenario": scenario.name,
                        "change": "row_out",
                        "table_name": table,
                        "row_key": str(key),
                    }
                    for key in keys
                ),
                pk=("scenario", "change", "table_name", "row_key"),
                replace=True,
            )

    db.conn.execute(
        """
        CREATE VIEW IF NOT EXISTS audit_self_check AS
        SELECT
            u.scenario AS scenario,
            u.table_name AS table_name,
            u.used AS used,
            u.quota AS quota,
            CASE WHEN u.used <= u.quota THEN 'ok' ELSE 'over_quota' END AS status,
            s.fk_violations AS fk_violations
        FROM audit_row_usage u
        JOIN audit_scenario s ON s.scenario = u.scenario
        """
    )
    db.conn.commit()


def results_as_json(results):
    payload = []
    for scenario in results:
        item = {
            "scenario": scenario.name,
            "feasible": scenario.feasible,
            "total_score": scenario.total_score,
        }
        if not scenario.feasible:
            item["reason"] = scenario.reason
            payload.append(item)
            continue
        item["selected_orders"] = list(scenario.selected_keys)
        item["quota_usage"] = scenario.quota_usage
        if scenario.score_delta is not None:
            item["score_delta"] = scenario.score_delta
            item["orders_in"] = scenario.added_orders
            item["orders_out"] = scenario.removed_orders
            item["rows_in"] = scenario.added_rows
            item["rows_out"] = scenario.removed_rows
        payload.append(item)
    return json.dumps(payload, indent=2, sort_keys=True, default=str)
