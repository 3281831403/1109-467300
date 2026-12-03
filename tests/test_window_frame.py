# encoding: utf-8
"""
Regression tests for window frame kind preservation.

The parser used to collapse ``ROWS`` and ``RANGE`` frames into the same
``over["range"]`` bounds dict (and the formatter always re-emitted ``ROWS``).
That made ``RANGE ... CURRENT ROW`` over rows with equal sort keys round-trip
as a row-wise frame, changing the cumulative sums for tied timestamps.

The contract now is:

* ``over["range"]`` keeps the historical bounds shape and units
  (plain signed ints for row offsets, ``{"neg": expr}`` for expression
  offsets) so old AST consumers and archived trees keep reading
  ``range["min"]`` / ``range["max"]`` unchanged.
* The frame kind lives in the new sibling key ``over["frame"]`` with value
  ``"rows"`` or ``"range"`` whenever the keyword was written explicitly.
* A query with no frame written has neither key and the formatter emits no
  ``ROWS`` / ``RANGE`` keyword.
* Old ASTs that only have ``range`` (no ``frame``) are formatted with the
  original ``ROWS`` reading.
* ``EXCLUDE ...`` is recorded as ``over["exclude"]`` and a window definition
  that extends another named window (``w_rows AS (w ROWS ...)``) records the
  base name in ``over["window_ref"]``.  Window clauses are formatted at every
  query scope, so the same window name may be reused by independent
  subqueries.

The SQLite cases run the whole daily-report pipeline the task describes:
parse -> rename one display alias -> format -> execute, and check the
semantics of the two tied trades (amounts 2 and 3 at the same timestamp,
then 7 at the next).
"""

import sqlite3
from unittest import TestCase

from mo_sql_parsing import format, parse

TS_TIE = "2026-12-03 09:00:00"  # one day before the next trade
TS_NEXT = "2026-12-04 09:00:00"

RANGE_TIE_SQL = """
SELECT ts, amt, SUM(amt) OVER (ORDER BY ts RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum
FROM trades
"""

ROWS_TIE_SQL = """
SELECT ts, amt, SUM(amt) OVER (ORDER BY ts ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum
FROM trades
"""

FORMULA_RANGE_SQL = """
SELECT day, amt, SUM(amt) OVER (ORDER BY day RANGE BETWEEN (2 - 1) PRECEDING AND CURRENT ROW) AS cum
FROM num_trades
"""

ROWS_OFFSET_SQL = """
SELECT ts, amt, SUM(amt) OVER (ORDER BY ts ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS cum2
FROM trades
"""

NO_FRAME_SQL = """
SELECT ts, amt, SUM(amt) OVER (ORDER BY ts) AS cum
FROM trades
"""

EXCLUDE_SQL = """
SELECT ts, amt,
       SUM(amt) OVER (
           ORDER BY ts, amt
           ROWS BETWEEN 1 PRECEDING AND 2 FOLLOWING EXCLUDE CURRENT ROW
       ) AS cum
FROM trades
"""

NAMED_WINDOWS_SQL = """
SELECT
    t.grp,
    t.ts AS trade_time,
    t.amt,
    SUM(t.amt) OVER w AS base_range_cum,
    SUM(t.amt) OVER w_rows AS rows_frame_cum,
    (
        SELECT GROUP_CONCAT(s.cum)
        FROM (
            SELECT s2.ts, s2.amt, SUM(s2.amt) OVER w AS cum
            FROM trades s2
            WHERE s2.grp = t.grp
            WINDOW w AS (
                PARTITION BY s2.grp
                ORDER BY s2.ts
                RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            )
        ) s
        WHERE s.ts = t.ts
    ) AS inner_tie_cum
FROM trades t
WINDOW w AS (PARTITION BY t.grp ORDER BY t.ts),
       w_rows AS (w ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
ORDER BY t.ts, t.amt
"""


def window_over(tree):
    """Return the first inline ``OVER (...)`` spec dict in a select tree."""
    select = tree["select"]
    items = select if isinstance(select, list) else [select]
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("over"), dict):
            return item["over"]
    raise AssertionError("no dict-shaped OVER spec found")


def frame_descriptors(tree):
    """Collect every frame spec (kind + legacy bounds + extras) in the tree."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("range"), dict):
                found.append({
                    key: node[key]
                    for key in ("frame", "range", "exclude", "window_ref")
                    if key in node
                })
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(tree)
    return found


def rename_alias(tree, old_name, new_name):
    """Rename a display column alias anywhere in a parsed query tree."""

    def walk(node):
        if isinstance(node, dict):
            if node.get("name") == old_name:
                node["name"] = new_name
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(tree)


def make_trades_db():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    cur.execute("CREATE TABLE trades (grp TEXT, ts TEXT, amt INTEGER)")
    cur.executemany(
        "INSERT INTO trades (grp, ts, amt) VALUES (?, ?, ?)",
        [
            ("g1", TS_TIE, 2),
            ("g1", TS_TIE, 3),
            ("g1", TS_NEXT, 7),
        ],
    )
    cur.execute("CREATE TABLE num_trades (day INTEGER, amt INTEGER)")
    cur.executemany(
        "INSERT INTO num_trades (day, amt) VALUES (?, ?)",
        [(1, 10), (2, 20), (3, 30)],
    )
    con.commit()
    return con


class TestWindowFrameTree(TestCase):
    def test_range_and_rows_keep_same_bounds_but_distinct_kind(self):
        range_over = window_over(parse(RANGE_TIE_SQL))
        rows_over = window_over(parse(ROWS_TIE_SQL))

        # The historical bound key is untouched: identical numeric coordinates,
        # same units (0 means CURRENT ROW end, start is UNBOUNDED PRECEDING).
        self.assertEqual(range_over["range"], {"max": 0})
        self.assertEqual(rows_over["range"], {"max": 0})
        self.assertIsInstance(range_over["range"]["max"], int)

        # The new, clearly-located marker carries the user's frame choice.
        self.assertEqual(range_over["frame"], "range")
        self.assertEqual(rows_over["frame"], "rows")

    def test_missing_frame_writes_no_frame_keys(self):
        over = window_over(parse(NO_FRAME_SQL))
        self.assertNotIn("range", over)
        self.assertNotIn("frame", over)
        sql = format(parse(NO_FRAME_SQL))
        self.assertEqual(
            sql,
            "SELECT ts, amt, SUM(amt) OVER (ORDER BY ts) AS cum FROM trades",
        )
        self.assertNotIn("ROWS", sql[sql.index("OVER"):])
        self.assertNotIn("RANGE", sql[sql.index("OVER"):])

    def test_formula_offset_range_keeps_expression_units(self):
        over = window_over(parse(FORMULA_RANGE_SQL))
        self.assertEqual(over["frame"], "range")
        # The offset is an expression, not a folded row count: the legacy
        # {"neg": expr} encoding is preserved exactly.
        self.assertEqual(over["range"], {"min": {"neg": {"sub": [2, 1]}}, "max": 0})

    def test_rows_offset_only_uses_row_count_bounds(self):
        over = window_over(parse(ROWS_OFFSET_SQL))
        self.assertEqual(over["frame"], "rows")
        self.assertEqual(over["range"], {"min": -1, "max": 0})

    def test_exclude_current_row_is_recorded_with_its_frame(self):
        tree = parse(EXCLUDE_SQL)
        over = window_over(tree)
        self.assertEqual(over["frame"], "rows")
        self.assertEqual(over["range"], {"min": -1, "max": 2})
        self.assertEqual(over["exclude"], "current_row")

        sql = format(tree)
        self.assertIn(
            "ROWS BETWEEN 1 PRECEDING AND 2 FOLLOWING EXCLUDE CURRENT ROW", sql
        )
        # Re-parsing the emitted SQL restores the same frame meaning.
        self.assertEqual(frame_descriptors(parse(sql)), frame_descriptors(tree))
        self.assertEqual(parse(sql), tree)

    def test_named_window_extension_records_base_reference(self):
        tree = parse(NAMED_WINDOWS_SQL)
        window_clause = tree["window"]
        entries = window_clause if isinstance(window_clause, list) else [window_clause]
        by_name = {entry["name"]: entry["value"] for entry in entries}

        # Base window w has partition + order but no frame of its own.
        self.assertEqual(
            by_name["w"],
            {"partitionby": "t.grp", "orderby": {"value": "t.ts"}},
        )
        # w_rows inherits partition/order from w and declares its own ROWS frame.
        self.assertEqual(
            by_name["w_rows"],
            {
                "window_ref": "w",
                "frame": "rows",
                "range": {"max": 0},
            },
        )

    def test_same_window_name_in_independent_subquery_is_scoped(self):
        tree = parse(NAMED_WINDOWS_SQL)
        descriptors = frame_descriptors(tree)
        # Outer w_rows (ROWS extending w) plus the correlated subquery's own
        # w (explicit RANGE).  Order follows tree traversal (the subquery lives
        # in the SELECT list), so compare as an unordered collection.
        expected = [
            {"window_ref": "w", "frame": "rows", "range": {"max": 0}},
            {"frame": "range", "range": {"max": 0}},
        ]
        self.assertEqual(
            sorted(descriptors, key=lambda d: repr(sorted(d.items()))),
            sorted(expected, key=lambda d: repr(sorted(d.items()))),
        )
        sql = format(tree)
        # Both WINDOW clauses are emitted at their own query scope.
        self.assertIn(
            "WINDOW w AS (PARTITION BY t.grp ORDER BY t.ts), "
            "w_rows AS (w ROWS UNBOUNDED PRECEDING)",
            sql,
        )
        self.assertIn(
            "WINDOW w AS (PARTITION BY s2.grp ORDER BY s2.ts "
            "RANGE UNBOUNDED PRECEDING)",
            sql,
        )

    def test_round_trip_preserves_frame_meaning(self):
        for sql in (
            RANGE_TIE_SQL,
            ROWS_TIE_SQL,
            FORMULA_RANGE_SQL,
            ROWS_OFFSET_SQL,
            NO_FRAME_SQL,
            EXCLUDE_SQL,
        ):
            tree = parse(sql)
            reformatted = format(tree)
            reparsed = parse(reformatted)
            self.assertEqual(
                frame_descriptors(reparsed),
                frame_descriptors(tree),
                msg=f"frame mismatch for {sql}",
            )
            self.assertEqual(reparsed, tree, msg=f"full tree mismatch for {sql}")

    def test_legacy_ast_without_frame_still_formats_as_rows(self):
        # Archived AST shape: only the historical "range" bounds key, no
        # frame-kind marker.  The formatter must keep its original ROWS
        # reading and output.
        legacy_unbounded = {
            "select": {
                "name": "cum",
                "value": {"sum": "amt"},
                "over": {"partitionby": "a", "range": {"max": 0}},
            },
            "from": "t",
        }
        self.assertEqual(
            format(legacy_unbounded),
            "SELECT SUM(amt) OVER (PARTITION BY a ROWS UNBOUNDED PRECEDING) AS cum FROM t",
        )

        legacy_signed = {
            "select": {
                "value": {"sum": "x"},
                "over": {"orderby": {"value": "ts"}, "range": {"min": -2, "max": 0}},
            },
            "from": "t",
        }
        self.assertEqual(
            format(legacy_signed),
            "SELECT SUM(x) OVER (ORDER BY ts ROWS 2 PRECEDING) FROM t",
        )

        # The old formatter popped the ROWS keyword for empty bounds; that
        # quirk is preserved for marker-less ASTs.
        legacy_empty = {
            "select": {
                "value": {"sum": "x"},
                "over": {"partitionby": "a", "range": {}},
            },
        }
        self.assertEqual(
            format(legacy_empty),
            "SELECT SUM(x) OVER (PARTITION BY a)",
        )

        # Old expression bounds used to crash the formatter; they now render
        # through the same legacy ROWS branch without changing the units.
        legacy_expr = {
            "select": {
                "value": {"sum": "x"},
                "over": {
                    "orderby": {"value": "b"},
                    "range": {"max": 0, "min": {"neg": {"interval": [1, "day"]}}},
                },
            },
        }
        self.assertEqual(
            format(legacy_expr),
            "SELECT SUM(x) OVER (ORDER BY b ROWS INTERVAL '1' DAY PRECEDING)",
        )

    def test_legacy_and_new_asts_are_read_by_same_bounds_keys(self):
        def read_bounds(over):
            bounds = over["range"]
            return bounds.get("min"), bounds.get("max")

        legacy_over = {"range": {"max": 0}}
        new_range_over = window_over(parse(RANGE_TIE_SQL))
        new_rows_over = window_over(parse(ROWS_TIE_SQL))

        # An old display component reads the same numeric coordinates from
        # legacy and new ASTs; the kind marker is an extra sibling.
        self.assertEqual(read_bounds(legacy_over), (None, 0))
        self.assertEqual(read_bounds(new_range_over), (None, 0))
        self.assertEqual(read_bounds(new_rows_over), (None, 0))
        self.assertEqual(new_range_over["frame"], "range")
        self.assertEqual(new_rows_over["frame"], "rows")


class TestWindowFrameSqliteSemantics(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = make_trades_db()

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def run_pipeline(self, sql, old_alias=None, new_alias=None):
        """parse -> rename one display alias -> format, return formatted SQL."""
        tree = parse(sql)
        if old_alias is not None:
            rename_alias(tree, old_alias, new_alias)
        return format(tree)

    def tie_cumulatives(self, sql_out):
        rows = self.con.execute(sql_out).fetchall()
        tie = [row for row in rows if row["ts"] == TS_TIE]
        nxt = [row for row in rows if row["ts"] == TS_NEXT]
        return tie, nxt, rows

    def test_range_tie_gives_both_tied_rows_cumulative_five(self):
        original = RANGE_TIE_SQL
        pipeline_sql = self.run_pipeline(original, "cum", "cum_renamed")
        self.assertIn("RANGE", pipeline_sql)
        self.assertNotIn("ROWS", pipeline_sql[pipeline_sql.index("OVER"):])

        tie, nxt, _ = self.tie_cumulatives(pipeline_sql)
        self.assertEqual(sorted(row["cum_renamed"] for row in tie), [5, 5])
        self.assertEqual([row[2] for row in nxt], [12])

        # The edited-and-reformatted query matches the original semantics.
        orig_rows = self.con.execute(original).fetchall()
        pipe_rows = self.con.execute(pipeline_sql).fetchall()
        self.assertEqual([tuple(r)[:3] for r in orig_rows], [tuple(r)[:3] for r in pipe_rows])

    def test_rows_tie_gives_one_single_amount_and_one_five(self):
        pipeline_sql = self.run_pipeline(ROWS_TIE_SQL, "cum", "cum_renamed")
        self.assertIn("ROWS", pipeline_sql)
        self.assertNotIn("RANGE", pipeline_sql[pipeline_sql.index("OVER"):])

        tie, nxt, _ = self.tie_cumulatives(pipeline_sql)
        cum_values = sorted(row[2] for row in tie)
        # Exactly the task's requirement: among the first two rows one
        # cumulative is the single row amount (2) and the other is 5.
        self.assertEqual(cum_values, [2, 5])
        self.assertTrue(any(row[2] == row["amt"] for row in tie))
        self.assertIn(5, [row[2] for row in tie])
        self.assertEqual([row[2] for row in nxt], [12])

    def test_formula_range_offset_is_evaluated_as_value_offset(self):
        pipeline_sql = self.run_pipeline(FORMULA_RANGE_SQL, "cum", "cum_formula")
        # The formula survives the parse/format round trip instead of being
        # folded or dropped.
        self.assertIn("2 - 1", pipeline_sql)
        rows = self.con.execute(pipeline_sql).fetchall()
        by_day = {row["day"]: row[2] for row in rows}
        # Offset 1 over numeric day values: day 1 -> 10; day 2 -> 10+20;
        # day 3 covers days 2..3 -> 20+30.
        self.assertEqual(by_day, {1: 10, 2: 30, 3: 50})

    def test_rows_offset_counts_rows_only(self):
        pipeline_sql = self.run_pipeline(ROWS_OFFSET_SQL, "cum2", "cum_offset")
        self.assertIn("ROWS 1 PRECEDING", pipeline_sql)
        rows = self.con.execute(pipeline_sql).fetchall()
        by_ts = {}
        for row in rows:
            by_ts.setdefault(row["ts"], []).append(row[2])
        self.assertEqual(sorted(by_ts[TS_TIE]), [2, 5])
        self.assertEqual(by_ts[TS_NEXT], [10])  # 3 (amt) + 7

    def test_no_frame_query_does_not_emit_rows_and_keeps_default_range(self):
        pipeline_sql = self.run_pipeline(NO_FRAME_SQL, "cum", "cum_default")
        over_text = pipeline_sql[pipeline_sql.index("OVER"):]
        self.assertNotIn("ROWS", over_text)
        self.assertNotIn("RANGE", over_text)

        tie, nxt, _ = self.tie_cumulatives(pipeline_sql)
        # SQL's default frame for an ordered window is RANGE ... CURRENT ROW,
        # so equal timestamps still share the cumulative 5.
        self.assertEqual(sorted(row[2] for row in tie), [5, 5])
        self.assertEqual([row[2] for row in nxt], [12])

    def test_named_windows_extension_and_correlated_same_name(self):
        tree = parse(NAMED_WINDOWS_SQL)
        rename_alias(tree, "trade_time", "trade_ts")
        pipeline_sql = format(tree)

        # The outer sort field alias was changed; the window ORDER BY the
        # underlying column is untouched and both WINDOW clauses survive.
        self.assertIn("t.ts AS trade_ts", pipeline_sql)
        self.assertIn("PARTITION BY t.grp ORDER BY t.ts", pipeline_sql)
        self.assertIn("w_rows AS (w ROWS", pipeline_sql)
        self.assertIn("WINDOW w AS (PARTITION BY s2.grp ORDER BY s2.ts", pipeline_sql)

        rows = self.con.execute(pipeline_sql).fetchall()
        self.assertEqual(
            [tuple(r) for r in rows],
            [
                ("g1", TS_TIE, 2, 5, 2, "5,5"),
                ("g1", TS_TIE, 3, 5, 5, "5,5"),
                ("g1", TS_NEXT, 7, 12, 12, "12"),
            ],
        )

        # The formatted query re-parses to the mutated tree exactly.
        self.assertEqual(parse(pipeline_sql), tree)

    def test_exclude_current_row_with_following_endpoint(self):
        pipeline_sql = self.run_pipeline(EXCLUDE_SQL)
        self.assertIn("EXCLUDE CURRENT ROW", pipeline_sql)
        try:
            rows = self.con.execute(pipeline_sql).fetchall()
        except sqlite3.OperationalError as cause:
            # EXCLUDE is a PostgreSQL/modern-SQLite frame feature; the
            # parse/format/round-trip contract is covered unconditionally in
            # TestWindowFrameTree.
            self.skipTest(f"SQLite engine does not support EXCLUDE: {cause}")
        by_amount = {row["amt"]: row[2] for row in rows}
        # Frame is 1 preceding .. 2 following with the current row excluded:
        # amt 2 -> rows 3+7 = 10; amt 3 -> rows 2+7 = 9; amt 7 -> row 3 = 3.
        self.assertEqual(by_amount, {2: 10, 3: 9, 7: 3})


if __name__ == "__main__":
    from unittest import main

    main()
