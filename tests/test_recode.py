"""Tests for the ``sqlite-transform recode`` precheck + apply workflow.

These tests encode the cleaning-order scenario from the task brief:

* a composite primary key ``(warehouse, code)`` inside one warehouse, with
  an A/B swap resolved through a usable temp code (Y) while another granted
  temp (X) is rejected by an existing CHECK constraint;
* collation-aware final-code collisions (``Foo`` vs ``foo`` under NOCASE)
  that must never produce a plan which always collides;
* minimum-update planning with approval-row / temp-order tie breaking;
* ON UPDATE CASCADE child rows staying with their original materials;
* snapshot drift detection so a stale precheck cannot be partially applied;
* preservation of every existing constraint and of unrelated tables.
"""

import json
import pathlib
import sqlite3

import pytest
from click.testing import CliRunner

from sqlite_transform import cli, recode


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


CANONICAL_SCHEMA = """
CREATE TABLE mat (
    wh     TEXT NOT NULL,
    code   TEXT NOT NULL COLLATE NOCASE,
    source TEXT NOT NULL DEFAULT 'normal',
    CHECK (code <> 'X' OR source = 'special'),
    PRIMARY KEY (wh, code)
) WITHOUT ROWID;

CREATE TABLE detail (
    id    INTEGER PRIMARY KEY,
    wh    TEXT NOT NULL,
    mcode TEXT NOT NULL,
    qty   INTEGER,
    FOREIGN KEY (wh, mcode) REFERENCES mat (wh, code) ON UPDATE CASCADE
);

CREATE TABLE manual_ledger (
    id   INTEGER PRIMARY KEY,
    note TEXT
);
"""

CANONICAL_ROWS = [
    ("W", "A", "normal"),
    ("W", "B", "normal"),
    ("W", "C", "special"),
]
CANONICAL_DETAILS = [
    (1, "W", "A", 10),
    (2, "W", "B", 20),
    (3, "W", "A", 5),
]


def build_canonical_db(db_path: pathlib.Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(CANONICAL_SCHEMA)
    conn.executemany("INSERT INTO mat VALUES (?, ?, ?)", CANONICAL_ROWS)
    conn.executemany(
        "INSERT INTO detail (id, wh, mcode, qty) VALUES (?, ?, ?, ?)",
        CANONICAL_DETAILS,
    )
    conn.execute("INSERT INTO manual_ledger (id, note) VALUES (1, 'hand-written row')")
    conn.commit()
    conn.close()


def canonical_order() -> dict:
    """Approval order lists the B row first (its blocked temp X), then A (Y)."""
    return {
        "table": "mat",
        "rows": [
            {
                "label": "B行",
                "key": {"wh": "W", "code": "B"},
                "final": "A",
                "temps": ["X"],
            },
            {
                "label": "A行",
                "key": {"wh": "W", "code": "A"},
                "final": "B",
                "temps": ["Y"],
            },
        ],
    }


def step_triples(plan: recode.Plan) -> list[tuple]:
    return [
        (s.row_index, s.old, s.new, s.role, s.temp_index)
        for s in plan.steps
    ]


def read_mat(db_path: pathlib.Path) -> list[tuple]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT wh, code FROM mat ORDER BY wh, code"
        ).fetchall()
    finally:
        conn.close()


def read_mat_sources(db_path: pathlib.Path) -> list[tuple]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT code, source FROM mat ORDER BY code").fetchall()
    finally:
        conn.close()


def read_details(db_path: pathlib.Path) -> list[tuple]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT id, wh, mcode, qty FROM detail ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


def schema_dump(db_path: pathlib.Path) -> list[tuple]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "ORDER BY type, name"
        ).fetchall()
    finally:
        conn.close()


@pytest.fixture
def canonical_db(tmp_path):
    db_path = tmp_path / "warehouse.db"
    build_canonical_db(db_path)
    return db_path


@pytest.fixture
def runner():
    return CliRunner()


# ---------------------------------------------------------------------------
# The headline scenario from the task brief
# ---------------------------------------------------------------------------


def test_precheck_finds_canonical_three_step_plan(canonical_db):
    report = recode.precheck(str(canonical_db), canonical_order())

    assert report.table == "mat"
    assert report.code_column == "code"
    assert report.key_columns == ["wh", "code"]
    assert report.collation == "NOCASE"

    plan = report.plan
    assert plan.feasible is True
    assert plan.minimum_updates == 3
    # Exactly the arrangement mandated by the brief:
    # A -> Y (A row's usable temp), B -> A (B row's approved final),
    # Y -> B (A row's approved final).
    assert step_triples(plan) == [
        (1, "A", "Y", "temp", 0),
        (0, "B", "A", "final", None),
        (1, "Y", "B", "final", None),
    ]


def test_precheck_explains_why_constraints_block_candidates(canonical_db):
    report = recode.precheck(str(canonical_db), canonical_order())
    by_key = {
        (c.row_index, c.role, c.temp_index): c
        for c in report.plan.candidates
    }

    # B row's granted temp X is rejected by the existing CHECK because the
    # B row's source type is not the one allowed to use X.
    x_assessment = by_key[(0, "temp", 0)]
    assert x_assessment.legal_now is False
    assert x_assessment.resolvable_by_order is False
    check_blockers = [b for b in x_assessment.blockers if b.kind == "check"]
    assert len(check_blockers) == 1
    blocker = check_blockers[0]
    assert "code <> 'X' OR source = 'special'" in blocker.definition
    assert 'source="normal"' in blocker.detail
    assert "求值结果=0" in blocker.detail

    # B row's final A is blocked right now only because the A row holds A;
    # that is an ordering conflict, not a hard impossibility.
    b_final = by_key[(0, "final", None)]
    assert b_final.legal_now is False
    assert b_final.resolvable_by_order is True
    unique_blocker = next(b for b in b_final.blockers if b.kind == "unique")
    assert unique_blocker.constraint == "sqlite_autoindex_mat_1"
    occupant = unique_blocker.occupants[0]
    assert occupant["row_index"] == 1
    assert occupant["key"] == {"wh": "W", "code": "A"}

    # A row's temp Y genuinely passes every existing constraint.
    y_assessment = by_key[(1, "temp", 0)]
    assert y_assessment.legal_now is True
    assert y_assessment.blockers == []

    text = recode.render_precheck(report)
    assert "最少更新次数 = 3" in text
    assert "'A' → 'Y'" in text
    assert "'B' → 'A'" in text
    assert "'Y' → 'B'" in text
    assert "CHECK" in text and "code <> 'X' OR source = 'special'" in text
    assert "sha256:" in text


def test_precheck_is_read_only(canonical_db):
    before = read_mat(canonical_db)
    recode.precheck(str(canonical_db), canonical_order())
    after = read_mat(canonical_db)
    assert before == after


def test_apply_swaps_codes_and_cascades_children(canonical_db):
    before_schema = schema_dump(canonical_db)
    result = recode.apply_order(str(canonical_db), canonical_order())

    assert result.committed is True
    assert result.applied_steps == 3

    # The two approved finals are in place; the unrelated C row is untouched.
    assert read_mat(canonical_db) == [
        ("W", "A"),   # originally the B row (source normal)
        ("W", "B"),   # originally the A row (source normal)
        ("W", "C"),    # special-source row, not part of the order
    ]
    assert read_mat_sources(canonical_db) == [
        ("A", "normal"),
        ("B", "normal"),
        ("C", "special"),
    ]

    # Child detail rows stay with their own original material:
    # details 1 and 3 belonged to A and now follow to B; detail 2 belonged
    # to B and now follows to A. Quantities are preserved.
    assert read_details(canonical_db) == [
        (1, "W", "B", 10),
        (2, "W", "A", 20),
        (3, "W", "B", 5),
    ]

    # Temp codes never survive in the final database.
    codes = {row[1] for row in read_mat(canonical_db)}
    assert "Y" not in codes and "X" not in codes

    # No DDL happened: the full sqlite_master dump is identical.
    assert schema_dump(canonical_db) == before_schema

    # Existing constraints are still enforced.
    conn = sqlite3.connect(str(canonical_db))
    conn.execute("PRAGMA foreign_keys=ON")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO mat (wh, code, source) VALUES ('W', 'X', 'normal')")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute(
            "INSERT INTO detail (id, wh, mcode, qty) VALUES (9, 'W', 'NOPE', 1)"
        )
    conn.close()

    # The hand-written unrelated table was not modified.
    conn = sqlite3.connect(str(canonical_db))
    assert conn.execute("SELECT note FROM manual_ledger").fetchall() == [
        ("hand-written row",)
    ]
    conn.close()


# ---------------------------------------------------------------------------
# Collation-aware final collisions
# ---------------------------------------------------------------------------


def test_nocase_final_collision_is_reported_not_planned(tmp_path):
    db_path = tmp_path / "nocase.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        "CREATE TABLE mat (wh TEXT, code TEXT COLLATE NOCASE, "
        "PRIMARY KEY (wh, code)); "
        "INSERT INTO mat VALUES ('W', 'A1'), ('W', 'A2');"
    )
    conn.commit()
    conn.close()

    order = {
        "table": "mat",
        "rows": [
            {"label": "r1", "key": {"wh": "W", "code": "A1"}, "final": "Foo", "temps": []},
            {"label": "r2", "key": {"wh": "W", "code": "A2"}, "final": "foo", "temps": []},
        ],
    }

    report = recode.precheck(str(db_path), order)
    assert report.plan.feasible is False
    assert report.plan.steps == []
    assert report.plan.goal_conflicts
    conflict = report.plan.goal_conflicts[0]
    assert conflict.kind == "unique"
    assert "NOCASE" in (conflict.detail or "")
    assert "Foo" in conflict.message and "foo" in conflict.message

    text = recode.render_precheck(report)
    assert "不存在满足现有全部约束的合法安排" in text
    assert "NOCASE" in text

    # Applying the impossible order raises and leaves the database untouched.
    before = read_mat(db_path)
    with pytest.raises(recode.InfeasibleError):
        recode.apply_order(str(db_path), order)
    assert read_mat(db_path) == before


def test_binary_collation_allows_case_distinct_finals(tmp_path):
    db_path = tmp_path / "binary.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        "CREATE TABLE mat (wh TEXT, code TEXT, PRIMARY KEY (wh, code)); "
        "INSERT INTO mat VALUES ('W', 'A1'), ('W', 'A2');"
    )
    conn.commit()
    conn.close()

    order = {
        "table": "mat",
        "rows": [
            {"key": {"wh": "W", "code": "A1"}, "final": "Foo", "temps": []},
            {"key": {"wh": "W", "code": "A2"}, "final": "foo", "temps": []},
        ],
    }
    report = recode.precheck(str(db_path), order)
    assert report.plan.feasible is True
    assert step_triples(report.plan) == [
        (0, "A1", "Foo", "final", None),
        (1, "A2", "foo", "final", None),
    ]
    result = recode.apply_order(str(db_path), order)
    assert result.applied_steps == 2
    assert read_mat(db_path) == [("W", "Foo"), ("W", "foo")]


# ---------------------------------------------------------------------------
# Tie breaking: approval row order and temp order
# ---------------------------------------------------------------------------


def test_temp_order_prefers_earlier_usable_temp(canonical_db):
    order = canonical_order()
    # A row now has two genuinely usable temps; the earlier one must win.
    order["rows"][1]["temps"] = ["Y1", "Y2"]

    report = recode.precheck(str(canonical_db), order)
    assert report.plan.feasible is True
    assert step_triples(report.plan) == [
        (1, "A", "Y1", "temp", 0),
        (0, "B", "A", "final", None),
        (1, "Y1", "B", "final", None),
    ]
    assert "Y2" not in [s.new for s in report.plan.steps]


def test_blocked_first_temp_is_skipped_in_favour_of_later_one(canonical_db):
    order = canonical_order()
    # For the A row (source normal) X is CHECK-blocked; Y is usable and is
    # the second listed temp. The planner must skip X and still use Y.
    order["rows"][1]["temps"] = ["X", "Y"]

    report = recode.precheck(str(canonical_db), order)
    assert report.plan.feasible is True
    temp_step = next(s for s in report.plan.steps if s.role == "temp")
    assert (temp_step.new, temp_step.temp_index) == ("Y", 1)

    x_assessment = next(
        c for c in report.plan.candidates
        if c.row_index == 1 and c.role == "temp" and c.value == "X"
    )
    assert x_assessment.legal_now is False
    assert any(b.kind == "check" for b in x_assessment.blockers)


def test_approval_order_orders_independent_swaps(tmp_path):
    db_path = tmp_path / "swaps.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        "CREATE TABLE mat (wh TEXT, code TEXT, PRIMARY KEY (wh, code)); "
        "INSERT INTO mat VALUES "
        "('W','A'),('W','B'),('W','D'),('W','E');"
    )
    conn.commit()
    conn.close()

    order = {
        "table": "mat",
        "rows": [
            {"label": "r0", "key": {"wh": "W", "code": "A"}, "final": "B", "temps": ["T0"]},
            {"label": "r1", "key": {"wh": "W", "code": "B"}, "final": "A", "temps": []},
            {"label": "r2", "key": {"wh": "W", "code": "D"}, "final": "E", "temps": ["T1"]},
            {"label": "r3", "key": {"wh": "W", "code": "E"}, "final": "D", "temps": []},
        ],
    }
    report = recode.precheck(str(db_path), order)
    assert report.plan.minimum_updates == 6
    assert step_triples(report.plan) == [
        (0, "A", "T0", "temp", 0),
        (1, "B", "A", "final", None),
        (0, "T0", "B", "final", None),
        (2, "D", "T1", "temp", 0),
        (3, "E", "D", "final", None),
        (2, "T1", "E", "final", None),
    ]
    result = recode.apply_order(str(db_path), order)
    assert result.committed is True
    assert read_mat(db_path) == [
        ("W", "A"),
        ("W", "B"),
        ("W", "D"),
        ("W", "E"),
    ]


def test_three_cycle_needs_one_temp_detour(tmp_path):
    db_path = tmp_path / "cycle.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        "CREATE TABLE mat (wh TEXT, code TEXT, PRIMARY KEY (wh, code)); "
        "INSERT INTO mat VALUES ('W','A'),('W','B'),('W','C');"
    )
    conn.commit()
    conn.close()

    # A row ends at C, B row ends at A, C row ends at B: a 3-cycle.
    order = {
        "table": "mat",
        "rows": [
            {"key": {"wh": "W", "code": "A"}, "final": "C", "temps": ["T"]},
            {"key": {"wh": "W", "code": "B"}, "final": "A", "temps": []},
            {"key": {"wh": "W", "code": "C"}, "final": "B", "temps": []},
        ],
    }
    report = recode.precheck(str(db_path), order)
    assert report.plan.feasible is True
    # Three mandatory final moves plus one temp hop = 4 updates (minimum).
    assert report.plan.minimum_updates == 4
    assert step_triples(report.plan) == [
        (0, "A", "T", "temp", 0),
        (1, "B", "A", "final", None),
        (2, "C", "B", "final", None),
        (0, "T", "C", "final", None),
    ]
    recode.apply_order(str(db_path), order)
    assert read_mat(db_path) == [("W", "A"), ("W", "B"), ("W", "C")]


def test_swap_without_any_usable_temp_is_infeasible(canonical_db):
    order = canonical_order()
    # Strip every granted temp: a pure A/B swap has no spare slot.
    order["rows"][0]["temps"] = []
    order["rows"][1]["temps"] = []

    report = recode.precheck(str(canonical_db), order)
    assert report.plan.feasible is False
    assert report.plan.steps == []
    assert "合法顺序" in (report.plan.reason or "") or "约束" in (report.plan.reason or "")

    before = read_mat(canonical_db)
    with pytest.raises(recode.InfeasibleError):
        recode.apply_order(str(canonical_db), order)
    assert read_mat(canonical_db) == before
    assert read_details(canonical_db) == CANONICAL_DETAILS


def test_direct_recode_and_already_final_row(tmp_path):
    db_path = tmp_path / "direct.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        "CREATE TABLE items (code TEXT PRIMARY KEY, label TEXT); "
        "INSERT INTO items VALUES ('A', 'alpha'), ('B', 'beta'), ('K', 'keep');"
    )
    conn.commit()
    conn.close()

    order = {
        "table": "items",
        "code_column": "code",
        "key_columns": ["code"],
        "rows": [
            {"key": {"code": "A"}, "final": "Z", "temps": []},
            {"key": {"code": "B"}, "final": "Q", "temps": []},
            {"key": {"code": "K"}, "final": "K", "temps": []},
        ],
    }
    report = recode.precheck(str(db_path), order)
    assert report.plan.minimum_updates == 2
    assert [(s.old, s.new) for s in report.plan.steps] == [("A", "Z"), ("B", "Q")]
    recode.apply_order(str(db_path), order)
    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT code, label FROM items ORDER BY code").fetchall() == [
        ("K", "keep"),
        ("Q", "beta"),
        ("Z", "alpha"),
    ]
    conn.close()


# ---------------------------------------------------------------------------
# Snapshot drift / stale plan protection
# ---------------------------------------------------------------------------


def test_saved_plan_refused_when_new_row_occupies_temp(canonical_db, tmp_path):
    order = canonical_order()
    plan_path = tmp_path / "plan.json"
    report = recode.precheck(str(canonical_db), order)
    plan_path.write_text(report.to_json(), encoding="utf-8")

    # After the precheck, a new row occupies the temp code Y.
    conn = sqlite3.connect(str(canonical_db))
    conn.execute("INSERT INTO mat (wh, code, source) VALUES ('W', 'Y', 'normal')")
    conn.commit()
    conn.close()

    loaded = recode.load_report_file(plan_path)
    with pytest.raises(recode.PlanStaleError) as exc_info:
        recode.apply_report(str(canonical_db), loaded)
    message = str(exc_info.value)
    assert "Y" in message
    assert any(["W", "Y"] == key for key in exc_info.value.added)

    # The stale arrangement was not partially applied.
    assert read_mat(canonical_db) == [
        ("W", "A"),
        ("W", "B"),
        ("W", "C"),
        ("W", "Y"),
    ]
    assert read_details(canonical_db) == CANONICAL_DETAILS


def test_fresh_apply_after_drift_replans_around_occupied_temp(canonical_db):
    order = canonical_order()
    # Precheck first with only Y available.
    report = recode.precheck(str(canonical_db), order)
    assert step_triples(report.plan)[0][2] == "Y"

    # A new row takes Y after the precheck.
    conn = sqlite3.connect(str(canonical_db))
    conn.execute("INSERT INTO mat (wh, code, source) VALUES ('W', 'Y', 'normal')")
    conn.commit()
    conn.close()

    # Give the A row a second usable temp; a fresh apply must replan, not
    # copy the stale Y route.
    order["rows"][1]["temps"] = ["Y", "Y2"]
    result = recode.apply_order(str(canonical_db), order)
    assert [(s.old, s.new) for s in result.report.plan.steps] == [
        ("A", "Y2"),
        ("B", "A"),
        ("Y2", "B"),
    ]
    # The drifted-in Y row remains untouched; the approved swap completed.
    assert read_mat(canonical_db) == [
        ("W", "A"),
        ("W", "B"),
        ("W", "C"),
        ("W", "Y"),
    ]
    assert read_details(canonical_db) == [
        (1, "W", "B", 10),
        (2, "W", "A", 20),
        (3, "W", "B", 5),
    ]


def test_mutated_plan_failure_rolls_back_entire_transaction(canonical_db):
    report = recode.precheck(str(canonical_db), canonical_order())
    # Corrupt the first step's destination to the CHECK-forbidden X.
    report.plan.steps[0].new = "X"
    with pytest.raises(recode.ApplyFailure):
        recode.apply_order(str(canonical_db), report=report)
    # Nothing was committed: original rows and children intact.
    assert read_mat(canonical_db) == [("W", "A"), ("W", "B"), ("W", "C")]
    assert read_details(canonical_db) == CANONICAL_DETAILS


# ---------------------------------------------------------------------------
# Order / schema validation
# ---------------------------------------------------------------------------


def test_missing_row_key_is_rejected(canonical_db):
    order = canonical_order()
    order["rows"][0]["key"]["code"] = "GHOST"
    with pytest.raises(recode.OrderError, match="找不到当前主键"):
        recode.precheck(str(canonical_db), order)


def test_missing_table_is_rejected(tmp_path):
    db_path = tmp_path / "empty.db"
    sqlite3.connect(str(db_path)).close()
    order = {
        "table": "nope",
        "rows": [{"key": {"id": 1}, "final": "x"}],
    }
    with pytest.raises(recode.OrderError, match="找不到表"):
        recode.precheck(str(db_path), order)


def test_empty_rows_rejected(canonical_db):
    with pytest.raises(recode.OrderError, match="rows"):
        recode.precheck(str(canonical_db), {"table": "mat", "rows": []})


def test_targeting_a_view_is_rejected(tmp_path):
    db_path = tmp_path / "view.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, code TEXT)")
    conn.execute("CREATE VIEW v AS SELECT code FROM t")
    conn.commit()
    conn.close()
    order = {"table": "v", "rows": [{"key": {"id": 1}, "final": "x"}]}
    with pytest.raises(recode.OrderError, match="视图"):
        recode.precheck(str(db_path), order)


def test_inline_json_order_spec(canonical_db):
    spec_text = json.dumps(canonical_order(), ensure_ascii=False)
    report = recode.precheck(str(canonical_db), spec_text)
    assert report.plan.feasible is True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def write_order(tmp_path, order=None, name="order.json") -> pathlib.Path:
    path = tmp_path / name
    path.write_text(
        json.dumps(order or canonical_order(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def test_cli_precheck_json_and_write_plan(canonical_db, tmp_path, runner):
    order_path = write_order(tmp_path)
    plan_path = tmp_path / "plan.json"

    result = runner.invoke(
        cli.cli,
        [
            "recode", "precheck", str(canonical_db), str(order_path),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["plan"]["feasible"] is True
    assert len(payload["plan"]["steps"]) == 3
    fingerprint = payload["snapshot"]["fingerprint"]
    assert not fingerprint.startswith("sha256:")
    assert len(fingerprint) == 64

    result = runner.invoke(
        cli.cli,
        [
            "recode", "precheck", str(canonical_db), str(order_path),
            "--write-plan", str(plan_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "最少更新次数 = 3" in result.output
    saved = json.loads(plan_path.read_text(encoding="utf-8"))
    assert saved["plan"]["steps"][0]["old"] == "A"


def test_cli_apply_with_saved_plan_and_json(canonical_db, tmp_path, runner):
    order_path = write_order(tmp_path)
    plan_path = tmp_path / "plan.json"
    pre = runner.invoke(
        cli.cli,
        ["recode", "precheck", str(canonical_db), str(order_path),
         "--write-plan", str(plan_path)],
    )
    assert pre.exit_code == 0, pre.output

    result = runner.invoke(
        cli.cli,
        ["recode", "apply", str(canonical_db), "--plan", str(plan_path), "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["committed"] is True
    assert payload["applied_steps"] == 3
    assert read_details(canonical_db) == [
        (1, "W", "B", 10),
        (2, "W", "A", 20),
        (3, "W", "B", 5),
    ]


def test_cli_bare_apply_fresh(canonical_db, tmp_path, runner):
    order_path = write_order(tmp_path)
    result = runner.invoke(
        cli.cli, ["recode", "apply", str(canonical_db), str(order_path)]
    )
    assert result.exit_code == 0, result.output
    assert "已提交更新步骤: 3" in result.output
    assert "'A' → 'Y'" in result.output
    # The swap completed and children followed.
    assert read_details(canonical_db) == [
        (1, "W", "B", 10),
        (2, "W", "A", 20),
        (3, "W", "B", 5),
    ]
    assert read_mat(canonical_db) == [("W", "A"), ("W", "B"), ("W", "C")]


def test_cli_dry_run_does_not_write(canonical_db, tmp_path, runner):
    order_path = write_order(tmp_path)
    before = schema_dump(canonical_db)
    result = runner.invoke(
        cli.cli,
        ["recode", "apply", str(canonical_db), str(order_path), "--dry-run"],
    )
    assert result.exit_code == 0, result.output
    assert "最少更新次数 = 3" in result.output
    assert read_mat(canonical_db) == [("W", "A"), ("W", "B"), ("W", "C")]
    assert read_details(canonical_db) == CANONICAL_DETAILS
    assert schema_dump(canonical_db) == before


def test_cli_stale_plan_exits_nonzero_without_changes(canonical_db, tmp_path, runner):
    order_path = write_order(tmp_path)
    plan_path = tmp_path / "plan.json"
    pre = runner.invoke(
        cli.cli,
        ["recode", "precheck", str(canonical_db), str(order_path),
         "--write-plan", str(plan_path)],
    )
    assert pre.exit_code == 0, pre.output

    conn = sqlite3.connect(str(canonical_db))
    conn.execute("INSERT INTO mat (wh, code, source) VALUES ('W', 'Y', 'normal')")
    conn.commit()
    conn.close()

    result = runner.invoke(
        cli.cli,
        ["recode", "apply", str(canonical_db), "--plan", str(plan_path)],
    )
    assert result.exit_code == 1
    assert "过期" in result.output or "变化" in result.output
    # No partial application.
    assert read_details(canonical_db) == CANONICAL_DETAILS
    codes = {row[1] for row in read_mat(canonical_db)}
    assert {"A", "B", "C", "Y"} == codes


def test_cli_infeasible_nocase_exits_nonzero(tmp_path, runner):
    db_path = tmp_path / "nocase.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        "CREATE TABLE mat (wh TEXT, code TEXT COLLATE NOCASE, "
        "PRIMARY KEY (wh, code)); "
        "INSERT INTO mat VALUES ('W', 'A1'), ('W', 'A2');"
    )
    conn.commit()
    conn.close()
    order = {
        "table": "mat",
        "rows": [
            {"key": {"wh": "W", "code": "A1"}, "final": "Foo", "temps": []},
            {"key": {"wh": "W", "code": "A2"}, "final": "foo", "temps": []},
        ],
    }
    order_path = write_order(tmp_path, order, name="nocase.json")
    result = runner.invoke(
        cli.cli, ["recode", "apply", str(db_path), str(order_path)]
    )
    assert result.exit_code == 1
    assert "合法安排" in result.output
    assert read_mat(db_path) == [("W", "A1"), ("W", "A2")]


@pytest.mark.parametrize("alias", ["recode-precheck", "recode-apply"])
def test_top_level_aliases_work(canonical_db, tmp_path, runner, alias):
    order_path = write_order(tmp_path)
    if alias == "recode-precheck":
        result = runner.invoke(
            cli.cli, [alias, str(canonical_db), str(order_path), "--json"]
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["plan"]["feasible"] is True
    else:
        result = runner.invoke(
            cli.cli, [alias, str(canonical_db), str(order_path)]
        )
        assert result.exit_code == 0, result.output
        assert "换码应用完成" in result.output


def test_cli_bad_order_file_exits_nonzero(canonical_db, tmp_path, runner):
    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json", encoding="utf-8")
    result = runner.invoke(
        cli.cli, ["recode", "precheck", str(canonical_db), str(bad)]
    )
    assert result.exit_code == 1
