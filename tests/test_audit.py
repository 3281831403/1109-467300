import json
import time

import pytest
import sqlalchemy
import sqlite_utils
from click.testing import CliRunner

from db_to_sqlite import audit_cli
from db_to_sqlite.audit import (
    AuditPlanner,
    Infeasible,
    build_scenarios,
    results_as_json,
)


def build_source(path, extra_store_target="C2", include_ineligible=True):
    """Build the narrative source database.

    extra_store_target controls M2.extra_contract_id: C2 (fits the one-contract
    quota) or C1 (pulls a second contract into the closure).
    """
    db = sqlite_utils.Database(path)
    # SQLite permits a REFERENCES target table that is created later, which
    # lets the contract/store cycle be declared inline in natural order.
    db.conn.execute(
        """
        CREATE TABLE contracts (
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            store_id TEXT REFERENCES stores(id)
        )
        """
    )
    db.conn.execute(
        """
        CREATE TABLE stores (
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            contract_id TEXT REFERENCES contracts(id),
            extra_contract_id TEXT REFERENCES contracts(id)
        )
        """
    )
    db.conn.execute(
        """
        CREATE TABLE orders (
            id TEXT PRIMARY KEY,
            merchant_id INTEGER NOT NULL,
            score INTEGER NOT NULL,
            rank INTEGER NOT NULL,
            contract_id TEXT NOT NULL REFERENCES contracts(id),
            store_id TEXT NOT NULL REFERENCES stores(id),
            optional_contract_id TEXT REFERENCES contracts(id)
        )
        """
    )
    contracts = [
        {"id": "C1", "label": "contract-1", "store_id": "M1"},
        {"id": "C2", "label": "contract-2", "store_id": "M2"},
        {"id": "C3", "label": "contract-3", "store_id": "M3"},
    ]
    stores = [
        {"id": "M1", "label": "store-1", "contract_id": "C1",
         "extra_contract_id": None},
        {"id": "M2", "label": "store-2", "contract_id": "C2",
         "extra_contract_id": extra_store_target},
        {"id": "M3", "label": "store-3", "contract_id": "C3",
         "extra_contract_id": None},
    ]
    orders = [
        # merchant 1: the three narrative orders; rank gives candidate order.
        {"id": "O1", "merchant_id": 1, "score": 9, "rank": 1,
         "contract_id": "C1", "store_id": "M1", "optional_contract_id": None},
        {"id": "O2", "merchant_id": 1, "score": 6, "rank": 2,
         "contract_id": "C2", "store_id": "M2", "optional_contract_id": None},
        {"id": "O3", "merchant_id": 1, "score": 5, "rank": 3,
         "contract_id": "C2", "store_id": "M2", "optional_contract_id": None},
        # merchant 2, disjoint store region; per the problem's structural
        # guarantee, originals are only shared inside one merchant group.
        {"id": "O4", "merchant_id": 2, "score": 1, "rank": 4,
         "contract_id": "C3", "store_id": "M3", "optional_contract_id": None},
    ]
    if include_ineligible:
        # Non-null FK pointing at a missing contract row: must be excluded.
        orders.append(
            {"id": "O5", "merchant_id": 2, "score": 99, "rank": 5,
             "contract_id": "C99", "store_id": "M3",
             "optional_contract_id": None}
        )
    db["contracts"].insert_all(contracts, pk="id")
    db["stores"].insert_all(stores, pk="id")
    db["orders"].insert_all(orders, pk="id")
    db.conn.commit()
    return db


def planner_for(source_path):
    engine = sqlalchemy.create_engine("sqlite:///{}".format(source_path))
    connection = engine.connect()
    planner = AuditPlanner(
        connection,
        order_table="orders",
        score_column="score",
        merchant_column="merchant_id",
        rank_column="rank",
    ).preload()
    return planner, connection


LIMITS = {"orders": 2, "contracts": 1, "stores": 1}


def test_baseline_prefers_shared_originals_and_dedupes_cycle(tmp_path):
    source = tmp_path / "source.db"
    build_source(source)
    planner, connection = planner_for(source)
    candidates = planner.load_candidates()

    ordinals, score = planner.plan(candidates, LIMITS)
    assert score == 11
    assert [candidates[i].key for i in ordinals] == ["O2", "O3"]

    rows = {}
    for i in ordinals:
        rows.update(candidates[i].rows)
    # Cycle C2<->M2 still costs exactly one contract slot and one store slot.
    assert sorted(table for (table, key) in rows) == [
        "contracts",
        "orders",
        "orders",
        "stores",
    ]
    assert {key[0] for (table, key) in rows if table == "contracts"} == {"C2"}
    assert {key[0] for (table, key) in rows if table == "stores"} == {"M2"}
    connection.close()


def test_extra_reference_to_c1_blocks_pair_and_forced_gives_reason(tmp_path):
    source = tmp_path / "source_c1.db"
    build_source(source, extra_store_target="C1")
    planner, connection = planner_for(source)
    candidates = planner.load_candidates()

    # O2/O3 closures now pull in both C1 and C2, exceeding the contract quota.
    ordinals, score = planner.plan(candidates, LIMITS)
    assert [candidates[i].key for i in ordinals] == ["O1"]
    assert score == 9

    with pytest.raises(Infeasible) as exc_info:
        planner.plan(candidates, LIMITS, forced_order="O2")
    message = str(exc_info.value)
    assert "O2" in message
    assert "contracts" in message
    assert "quota is 1" in message
    connection.close()


def test_missing_originals_and_nullable_fks(tmp_path):
    source = tmp_path / "source_missing.db"
    build_source(source)
    planner, connection = planner_for(source)
    candidates = planner.load_candidates()
    by_key = {candidate.key: candidate for candidate in candidates}

    assert by_key["O5"].eligible is False
    assert "C99" in by_key["O5"].reason
    # Nullable optional_contract_id stays NULL and does not block eligibility.
    assert by_key["O1"].eligible is True
    assert all(
        candidate.rows[("orders", (candidate.key,))]["optional_contract_id"]
        is None
        for candidate in candidates
        if candidate.eligible
    )

    ordinals, _ = planner.plan(candidates, LIMITS)
    assert "O5" not in [candidates[i].key for i in ordinals]
    connection.close()


def test_forced_scenario_with_tight_quota_and_reported_diff(tmp_path):
    source = tmp_path / "source_force.db"
    build_source(source)
    out = tmp_path / "sample.db"
    engine = sqlalchemy.create_engine("sqlite:///{}".format(source))
    connection = engine.connect()
    results = build_scenarios(
        connection,
        sqlite_path=str(out),
        order_table="orders",
        score_column="score",
        merchant_column="merchant_id",
        limits=LIMITS,
        rank_column="rank",
        force_orders=["O1"],
    )
    baseline, forced = results
    assert baseline.selected_keys == ["O2", "O3"]
    assert baseline.total_score == 11
    assert forced.feasible is True
    # One contract/store slot means O1's C1/M1 fill the shared quotas alone.
    assert forced.selected_keys == ["O1"]
    assert forced.total_score == 9
    assert forced.score_delta == -2
    assert forced.added_orders == ["O1"]
    assert forced.removed_orders == ["O2", "O3"]
    assert forced.added_rows == {
        "contracts": ["C1"],
        "orders": ["O1"],
        "stores": ["M1"],
    }
    assert forced.removed_rows == {
        "contracts": ["C2"],
        "orders": ["O2", "O3"],
        "stores": ["M2"],
    }
    payload = json.loads(results_as_json(results))
    assert payload[1]["orders_in"] == ["O1"]
    assert payload[1]["score_delta"] == -2
    connection.close()


def test_dp_matches_brute_force_including_forced_scenarios(tmp_path):
    # The fast group-DP must equal an exhaustive search over every subset,
    # both for the baseline and for every forced-order scenario.
    source = tmp_path / "oracle.db"
    db = sqlite_utils.Database(source)
    db.conn.execute("CREATE TABLE contracts (id TEXT PRIMARY KEY)")
    db.conn.execute(
        "CREATE TABLE stores (id TEXT PRIMARY KEY, c TEXT REFERENCES contracts(id))"
    )
    db.conn.execute(
        "CREATE TABLE orders (id TEXT PRIMARY KEY, merchant_id INTEGER, "
        "score INTEGER, rank INTEGER, contract_id TEXT NOT NULL "
        "REFERENCES contracts(id), store_id TEXT NOT NULL REFERENCES stores(id))"
    )
    # Two merchants, each with shared and distinct origins, 3 orders each.
    contracts = [{"id": "cA"}, {"id": "cB0"}, {"id": "cB1"}, {"id": "cC"}]
    stores = [
        {"id": "sA", "c": "cA"},
        {"id": "sB0", "c": "cB0"},
        {"id": "sB1", "c": "cB1"},
        {"id": "sC", "c": "cC"},
    ]
    db["contracts"].insert_all(contracts, pk="id")
    db["stores"].insert_all(stores, pk="id")
    orders = [
        {"id": "A1", "merchant_id": 1, "score": 8, "rank": 1,
         "contract_id": "cA", "store_id": "sA"},
        {"id": "A2", "merchant_id": 1, "score": 7, "rank": 2,
         "contract_id": "cA", "store_id": "sA"},
        {"id": "A3", "merchant_id": 1, "score": 6, "rank": 3,
         "contract_id": "cB0", "store_id": "sB0"},
        {"id": "B1", "merchant_id": 2, "score": 9, "rank": 4,
         "contract_id": "cB1", "store_id": "sB1"},
        {"id": "B2", "merchant_id": 2, "score": 5, "rank": 5,
         "contract_id": "cB1", "store_id": "sB1"},
        {"id": "B3", "merchant_id": 2, "score": 4, "rank": 6,
         "contract_id": "cC", "store_id": "sC"},
    ]
    db["orders"].insert_all(orders, pk="id")

    planner, connection = planner_for(source)
    candidates = planner.load_candidates()
    n = len(candidates)

    def brute_force(limits, forced_ordinal=None):
        best = None  # (score, order_weight, mask)
        for mask in range(1 << n):
            if forced_ordinal is not None and not (
                mask & (1 << forced_ordinal)
            ):
                continue
            rows = {}
            score = 0
            for i in range(n):
                if mask & (1 << i):
                    candidate = candidates[i]
                    if not candidate.eligible:
                        break
                    rows.update(candidate.rows)
                    score += candidate.score
            else:
                usage = {
                    table: len(
                        {key for (t, key) in rows if t == table}
                    )
                    for table in limits
                }
                if all(usage[t] <= limits[t] for t in limits):
                    weight = sum(
                        1 << (n - 1 - i)
                        for i in range(n)
                        if mask & (1 << i)
                    )
                    value = (score, weight, mask)
                    if best is None or value[:2] > best[:2]:
                        best = value
        return best

    for limits in (
        {"orders": 2, "contracts": 2, "stores": 2},
        {"orders": 3, "contracts": 2, "stores": 2},
        {"orders": 1, "contracts": 1, "stores": 1},
        {"orders": 4, "contracts": 3, "stores": 3},
    ):
        dp_ordinals, dp_score = planner.plan(candidates, dict(limits))
        dp_mask = sum(1 << i for i in dp_ordinals)
        oracle = brute_force(limits)
        assert oracle is not None
        assert (dp_score, dp_mask) == (oracle[0], oracle[2])

        for candidate in candidates:
            dp_ordinals, dp_score = planner.plan(
                candidates, dict(limits), forced_order=candidate.key
            )
            dp_mask = sum(1 << i for i in dp_ordinals)
            oracle = brute_force(limits, forced_ordinal=candidate.ordinal)
            assert oracle is not None, "{} should be feasible".format(
                candidate.key
            )
            assert (dp_score, dp_mask) == (oracle[0], oracle[2])
    connection.close()


def test_forced_order_infeasible_when_its_own_closure_exceeds_quota(tmp_path):
    source = tmp_path / "source_tight.db"
    build_source(source)
    planner, connection = planner_for(source)
    candidates = planner.load_candidates()

    # One contract/store slot: forcing O1 leaves no room for any other group.
    ordinals, score = planner.plan(candidates, LIMITS, forced_order="O1")
    assert [candidates[i].key for i in ordinals] == ["O1"]
    assert score == 9

    # No order slot at all: the forced order's own closure already exceeds it,
    # producing an exact reason rather than a generic failure.
    with pytest.raises(Infeasible) as exc_info:
        planner.plan(
            candidates,
            {"orders": 0, "contracts": 1, "stores": 1},
            forced_order="O1",
        )
    message = str(exc_info.value)
    assert "cannot fit" in message
    assert "orders needs 1 rows but quota is 0" in message
    connection.close()


def test_sqlite_sample_self_check_and_cycle_foreign_keys(tmp_path):
    source = tmp_path / "source_selfcheck.db"
    build_source(source)
    out = tmp_path / "sample.db"
    engine = sqlalchemy.create_engine("sqlite:///{}".format(source))
    connection = engine.connect()
    build_scenarios(
        connection,
        sqlite_path=str(out),
        order_table="orders",
        score_column="score",
        merchant_column="merchant_id",
        limits=LIMITS,
        rank_column="rank",
        force_orders=["O1"],
    )
    sample = sqlite_utils.Database(str(out))
    # Baseline rows only; every referenced original is present.
    order_ids = [
        row[0]
        for row in sample.conn.execute(
            "SELECT id FROM orders ORDER BY id"
        ).fetchall()
    ]
    assert order_ids == ["O2", "O3"]
    assert [row["id"] for row in sample["contracts"].rows] == ["C2"]
    assert [row["id"] for row in sample["stores"].rows] == ["M2"]

    # Mutually declared foreign keys survive the copy.
    contract_fks = {
        (fk.column, fk.other_table) for fk in sample["contracts"].foreign_keys
    }
    store_fks = {
        (fk.column, fk.other_table) for fk in sample["stores"].foreign_keys
    }
    assert ("store_id", "stores") in contract_fks
    assert ("contract_id", "contracts") in store_fks
    assert ("extra_contract_id", "contracts") in store_fks

    # The sample database itself passes SQLite's own integrity checks.
    checked = sample.conn.execute("PRAGMA foreign_key_check").fetchall()
    assert checked == []
    self_check = sample.conn.execute(
        "SELECT scenario, table_name, used, quota, status, fk_violations "
        "FROM audit_self_check ORDER BY scenario, table_name"
    ).fetchall()
    assert all(row[4] == "ok" and row[5] == 0 for row in self_check)
    usage = {
        (row["scenario"], row["table_name"]): (row["used"], row["quota"])
        for row in sample["audit_row_usage"].rows
    }
    assert usage[("baseline", "orders")] == (2, 2)
    assert usage[("baseline", "contracts")] == (1, 1)
    assert usage[("baseline", "stores")] == (1, 1)

    swaps = {
        (row["change"], row["table_name"], row["row_key"])
        for row in sample["audit_swap"].rows
        if row["scenario"] == "forced:O1"
    }
    assert ("order_in", "orders", "O1") in swaps
    assert ("order_out", "orders", "O2") in swaps
    assert ("row_in", "stores", "M1") in swaps
    assert ("row_out", "stores", "M2") in swaps

    candidates = {
        row["order_key"]: row for row in sample["audit_candidate"].rows
    }
    assert candidates["O5"]["eligible"] == 0
    assert "C99" in candidates["O5"]["reason"]
    connection.close()


def test_tie_break_uses_given_candidate_order(tmp_path):
    source = tmp_path / "source_tie.db"
    db = sqlite_utils.Database(source)
    db.conn.execute("CREATE TABLE contracts (id TEXT PRIMARY KEY)")
    db.conn.execute(
        "CREATE TABLE stores (id TEXT PRIMARY KEY, c TEXT REFERENCES contracts(id))"
    )
    db.conn.execute(
        "CREATE TABLE orders (id TEXT PRIMARY KEY, merchant_id INTEGER, "
        "score INTEGER, rank INTEGER, contract_id TEXT NOT NULL "
        "REFERENCES contracts(id), store_id TEXT NOT NULL REFERENCES stores(id))"
    )
    db["contracts"].insert_all([{"id": "CA"}, {"id": "CB"}], pk="id")
    db["stores"].insert_all(
        [{"id": "SA", "c": "CA"}, {"id": "SB", "c": "CB"}], pk="id"
    )
    db["orders"].insert_all(
        [
            {"id": "OA", "merchant_id": 1, "score": 5, "rank": 1,
             "contract_id": "CA", "store_id": "SA"},
            {"id": "OB", "merchant_id": 2, "score": 5, "rank": 2,
             "contract_id": "CB", "store_id": "SB"},
        ],
        pk="id",
    )
    planner, connection = planner_for(source)
    candidates = planner.load_candidates()
    ordinals, score = planner.plan(
        candidates, {"orders": 1, "contracts": 1, "stores": 1}
    )
    assert score == 5
    assert [candidates[i].key for i in ordinals] == ["OA"]
    connection.close()


def test_cli_writes_sample_and_json(tmp_path):
    source = tmp_path / "source_cli.db"
    build_source(source)
    out = tmp_path / "sample_cli.db"
    runner = CliRunner()
    result = runner.invoke(
        audit_cli.audit_sample,
        [
            "sqlite:///{}".format(source),
            str(out),
            "--order-table", "orders",
            "--score-column", "score",
            "--merchant-column", "merchant_id",
            "--rank-column", "rank",
            "--quota", "orders=2",
            "--quota", "contracts=1",
            "--quota", "stores=1",
            "--force-order", "O1",
            "--json",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload[0]["scenario"] == "baseline"
    assert payload[0]["selected_orders"] == ["O2", "O3"]
    assert payload[1]["scenario"] == "forced:O1"
    assert payload[1]["selected_orders"] == ["O1"]
    assert payload[1]["orders_in"] == ["O1"]
    assert payload[1]["orders_out"] == ["O2", "O3"]
    assert payload[1]["score_delta"] == -2
    assert out.exists()


def test_scale_20k_candidates_with_group_size_eight(tmp_path):
    source = tmp_path / "big.db"
    db = sqlite_utils.Database(source)
    db.conn.execute("CREATE TABLE contracts (id INTEGER PRIMARY KEY)")
    db.conn.execute("CREATE TABLE stores (id INTEGER PRIMARY KEY)")
    db.conn.execute(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, merchant_id INTEGER, "
        "score INTEGER, rank INTEGER, contract_id INTEGER NOT NULL "
        "REFERENCES contracts(id), store_id INTEGER NOT NULL REFERENCES stores(id))"
    )
    merchants = 2500
    group_size = 8
    contracts, stores, orders = [], [], []
    rank = 0
    for merchant in range(merchants):
        contracts.append({"id": merchant})
        stores.append({"id": merchant})
        for position in range(group_size):
            rank += 1
            orders.append(
                {
                    "id": rank,
                    "merchant_id": merchant,
                    "score": (position % 3) + 1,
                    "rank": rank,
                    "contract_id": merchant,
                    "store_id": merchant,
                }
            )
    db["contracts"].insert_all(contracts, pk="id")
    db["stores"].insert_all(stores, pk="id")
    db["orders"].insert_all(orders, pk="id")

    planner, connection = planner_for(source)
    candidates = planner.load_candidates()
    assert len(candidates) == merchants * group_size
    # Audit quotas are deliberately small, which keeps the DP resource box
    # bounded regardless of how many candidates/merchants are scanned.
    limits = {"orders": 40, "contracts": 10, "stores": 10}
    started = time.monotonic()
    ordinals, score = planner.plan(candidates, limits)
    elapsed = time.monotonic() - started
    assert elapsed < 30
    rows = {}
    for ordinal in ordinals:
        rows.update(candidates[ordinal].rows)
    usage = {
        table: len({key for (t, key) in rows if t == table})
        for table in limits
    }
    assert usage["orders"] <= 40
    assert usage["contracts"] <= 10
    assert usage["stores"] <= 10
    assert sum(candidates[i].score for i in ordinals) == score

    # A forced rerun reuses the same bounded program and stays linear in the
    # number of groups, rather than re-enumerating merchant combinations.
    forced_key = candidates[12345].key
    started = time.monotonic()
    forced_ordinals, forced_score = planner.plan(
        candidates, limits, forced_order=forced_key
    )
    assert time.monotonic() - started < 30
    assert forced_key in [candidates[i].key for i in forced_ordinals]
    forced_rows = {}
    for ordinal in forced_ordinals:
        forced_rows.update(candidates[ordinal].rows)
    forced_usage = {
        table: len({key for (t, key) in forced_rows if t == table})
        for table in limits
    }
    assert all(forced_usage[t] <= limits[t] for t in limits)
    assert sum(candidates[i].score for i in forced_ordinals) == forced_score
    connection.close()
