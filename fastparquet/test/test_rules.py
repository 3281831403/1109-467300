"""Tests for multi-rule tagged extraction (GSB1109-PERSONAL-59378 scenario).

The fixture mirrors the procurement-audit statement: hive partitions
``north`` and ``south`` each hold amounts 30/70/90 with statuses
过审/过审/待审.  Rules are registered in order and every result row must
carry its original row number and all matched rule numbers without being
duplicated across rules.
"""
import os

import numpy as np
import pandas as pd
import pytest

import fastparquet
from fastparquet import ParquetFile, write
from fastparquet.filtering import evaluate_filters, normalize_filters
from fastparquet.rules import Rule, coerce_rules


NORTH_STATUSES = ["过审", "过审", "待审"]
SOUTH_STATUSES = ["过审", "过审", "待审"]
AMOUNTS = [30, 70, 90]

R1 = (1, [("region", "==", "north"), ("amount", "<", 80)])
R2 = (2, [("region", "==", "north"), ("status", "!=", "过审")])
R3 = (3, [("region", "==", "south")])
R4 = (4, [("region", "==", "south"), ("amount", ">", 80)])


def make_partitioned(root, north_middle_status="过审", nullable_int=False,
                     extra_rows=None):
    rows = []
    for region, statuses in (("north", ["过审", north_middle_status, "待审"]),
                             ("south", SOUTH_STATUSES)):
        for i, (amount, status) in enumerate(zip(AMOUNTS, statuses)):
            rows.append({
                "order_id": "%s-PO-%03d" % (region[0].upper(), i + 1),
                "region": region,
                "amount": amount,
                "status": status,
            })
    if extra_rows:
        rows.extend(extra_rows)
    df = pd.DataFrame(rows)
    if nullable_int:
        df["amount"] = pd.array(df["amount"], dtype="Int64")
    path = os.path.join(str(root), "purchases")
    write(path, df, partition_on=["region"], file_scheme="hive")
    return path


def tag_map(df):
    return {row.order_id: list(row.rule_ids) for row in df.itertuples()}


def test_normalize_filters_semantics():
    assert normalize_filters(None) == []
    assert normalize_filters([]) == []
    flat = [("a", "<", 80), ("b", "==", "x")]
    assert normalize_filters(flat) == [[("a", "<", 80), ("b", "==", "x")]]
    dnf = [[("a", "<", 1)], [("b", "==", 2)]]
    assert normalize_filters(dnf) == dnf
    assert normalize_filters(("a", "==", 1)) == [[("a", "==", 1)]]


def test_evaluate_filters_flat_and_group_semantics():
    df = pd.DataFrame({
        "region": ["north", "north", "south", "south"],
        "amount": [30, 90, 30, 90],
        "status": ["过审", "待审", "过审", "待审"],
    })
    # Flat list is AND, not OR: north AND amount<80 -> only first row.
    mask = evaluate_filters(df, [("region", "==", "north"),
                                  ("amount", "<", 80)])
    assert mask.tolist() == [True, False, False, False]
    # DNF OR of the two groups selects the expected rows.
    mask = evaluate_filters(df, [
        [("region", "==", "north"), ("amount", "<", 80)],
        [("region", "==", "south")],
    ])
    assert mask.tolist() == [True, False, True, True]


def test_null_amount_does_not_become_zero():
    df = pd.DataFrame({"amount": pd.array([30, None, 90], dtype="Int64")})
    mask = evaluate_filters(df, [("amount", "<", 80)])
    assert mask.tolist() == [True, False, False]
    mask = evaluate_filters(df, [("amount", ">", 80)])
    assert mask.tolist() == [False, False, True]
    # Float NaN behaves the same.
    dff = pd.DataFrame({"amount": [30.0, np.nan, 90.0]})
    assert evaluate_filters(dff, [("amount", "<", 80)]).tolist() == [
        True, False, False]


def test_coerce_rules_shapes():
    assert [r.id for r in coerce_rules([R1, R2, R3])] == [1, 2, 3]
    bare = coerce_rules([R1[1], R2[1]])
    assert [r.id for r in bare] == [1, 2]
    assert bare[0].filters == R1[1]
    mapping = coerce_rules({7: R3[1]})
    assert mapping[0].id == 7 and mapping[0].filters == R3[1]
    spec = coerce_rules([{"id": 9, "filters": R1[1], "name": "n"}])[0]
    assert isinstance(spec, Rule) and spec.id == 9 and spec.name == "n"
    assert coerce_rules(R1)[0].id == 1


def test_three_rules_baseline(tmp_path):
    path = make_partitioned(tmp_path)
    pf = ParquetFile(path)
    result = pf.read_rules([R1, R2, R3], columns=["order_id", "amount", "status"])

    assert len(result) == 6
    assert result["order_id"].is_unique
    tags = tag_map(result)
    assert tags["N-PO-001"] == [1]   # north 30 过审
    assert tags["N-PO-002"] == [1]   # north 70 过审
    assert tags["N-PO-003"] == [2]   # north 90 待审
    assert tags["S-PO-001"] == [3]
    assert tags["S-PO-002"] == [3]
    assert tags["S-PO-003"] == [3]

    # Original global row numbers follow row-group/file order.
    assert result["row_number"].tolist() == [0, 1, 2, 3, 4, 5]
    file_rows = dict(zip(result["order_id"], result["file_row_number"]))
    assert file_rows == {
        "N-PO-001": 0, "N-PO-002": 1, "N-PO-003": 2,
        "S-PO-001": 0, "S-PO-002": 1, "S-PO-003": 2,
    }
    assert all("region=north" in f for f in
               result.loc[result["order_id"].str.startswith("N"),
                          "source_file"])
    assert all("region=south" in f for f in
               result.loc[result["order_id"].str.startswith("S"),
                          "source_file"])
    assert result.attrs["rule_ids"] == [1, 2, 3]


def test_north_70_pending_hits_both_first_rules(tmp_path):
    path = make_partitioned(tmp_path, north_middle_status="待审")
    result = ParquetFile(path).read_rules(
        [R1, R2, R3], columns=["order_id", "amount", "status"])
    tags = tag_map(result)
    assert len(result) == 6 and result["order_id"].is_unique
    assert tags["N-PO-001"] == [1]
    assert tags["N-PO-002"] == [1, 2]  # 70 < 80 and now 未过审
    assert tags["N-PO-003"] == [2]
    assert all(tags[o] == [3] for o in
               ("S-PO-001", "S-PO-002", "S-PO-003"))


def test_add_south_amount_rule(tmp_path):
    path = make_partitioned(tmp_path)
    pf = ParquetFile(path)
    result = pf.read_rules([R1, R2, R3, R4],
                           columns=["order_id", "amount", "status"])
    tags = tag_map(result)
    assert len(result) == 6 and result["order_id"].is_unique
    assert tags["S-PO-003"] == [3, 4]  # south 90 > 80
    assert tags["N-PO-003"] == [2]     # north 90 still only rule 2
    assert tags["S-PO-001"] == [3]
    assert tags["S-PO-002"] == [3]
    assert tags["N-PO-001"] == [1]
    assert tags["N-PO-002"] == [1]

    only_r4 = pf.read_rules([R4], columns=["order_id"])
    assert only_r4["order_id"].tolist() == ["S-PO-003"]


def test_entry_points_and_bridges(tmp_path):
    path = make_partitioned(tmp_path)
    pf = ParquetFile(path)
    tags = tag_map(fastparquet.read_rules(path, [R1, R2, R3],
                                          columns=["order_id"]))
    assert tags["N-PO-003"] == [2] and tags["S-PO-003"] == [3]

    bridged = pf.to_pandas(rules=[R1, R2, R3], columns=["order_id"])
    assert tag_map(bridged)["N-PO-002"] == [1]
    assert tag_map(pf.read_with_rules([R1, R2, R3],
                                      columns=["order_id"]))["S-PO-001"] == [3]


def test_existing_row_wise_port_matches_documented_semantics(tmp_path):
    path = make_partitioned(tmp_path)
    pf = ParquetFile(path)
    # Flat AND list used to be evaluated as OR across clauses, leaking rows
    # from the other partition / clause groups.
    out = pf.to_pandas(filters=[("region", "==", "north"),
                                ("amount", "<", 80)],
                       row_filter=True, index=False)
    assert out["order_id"].tolist() == ["N-PO-001", "N-PO-002"]

    dnf = [R1[1], R2[1], R3[1]]
    out = pf.to_pandas(filters=dnf, row_filter=True, index=False)
    assert sorted(out["order_id"]) == [
        "N-PO-001", "N-PO-002", "N-PO-003",
        "S-PO-001", "S-PO-002", "S-PO-003"]

    south_only = pf.to_pandas(filters=[("region", "==", "south")],
                             row_filter=True, index=False)
    assert sorted(south_only["order_id"]) == [
        "S-PO-001", "S-PO-002", "S-PO-003"]
    assert pf.count(filters=[("region", "==", "north"),
                             ("amount", "<", 80)], row_filter=True) == 2


def test_legacy_group_read_unchanged_without_row_filter(tmp_path):
    path = make_partitioned(tmp_path)
    pf = ParquetFile(path)
    # Default behaviour prunes whole row-groups by statistics/partition
    # metadata and returns every row of surviving groups: north group keeps
    # the amount-90 row even though amount < 80 cannot be decided by stats.
    out = pf.to_pandas(filters=[("region", "==", "north"),
                                 ("amount", "<", 80)], index=False)
    assert sorted(out["order_id"]) == [
        "N-PO-001", "N-PO-002", "N-PO-003"]
    south = pf.to_pandas(filters=[("region", "==", "south")], index=False)
    assert sorted(south["order_id"]) == [
        "S-PO-001", "S-PO-002", "S-PO-003"]


def test_null_amount_row_in_rule_read(tmp_path):
    rows = [
        {"order_id": "A-1", "region": "north", "amount": 30, "status": "过审"},
        {"order_id": "A-2", "region": "north", "amount": None, "status": "待审"},
        {"order_id": "A-3", "region": "north", "amount": 90, "status": "待审"},
    ]
    path = os.path.join(str(tmp_path), "nulls")
    write(path, pd.DataFrame(rows), partition_on=["region"],
          file_scheme="hive")
    pf = ParquetFile(path)
    out = pf.read_rules(
        [(1, [("region", "==", "north"), ("amount", "<", 80)])],
        columns=["order_id", "amount"])
    assert out["order_id"].tolist() == ["A-1"]

    path_int = os.path.join(str(tmp_path), "nulls_int")
    df = pd.DataFrame(rows)
    df["amount"] = pd.array([30, None, 90], dtype="Int64")
    write(path_int, df, partition_on=["region"], file_scheme="hive")
    pfi = ParquetFile(path_int)
    out_int = pfi.read_rules([(1, [("amount", "<", 80)])],
                            columns=["order_id"])
    assert out_int["order_id"].tolist() == ["A-1"]
    legacy = pfi.to_pandas(filters=[("amount", "<", 80)],
                           row_filter=True, index=False)
    assert legacy["order_id"].tolist() == ["A-1"]


def test_single_file_region_column(tmp_path):
    path = os.path.join(str(tmp_path), "single.parquet")
    df = pd.DataFrame([
        {"order_id": "N-1", "region": "north", "amount": 30, "status": "过审"},
        {"order_id": "N-2", "region": "north", "amount": 70, "status": "过审"},
        {"order_id": "N-3", "region": "north", "amount": 90, "status": "待审"},
        {"order_id": "S-1", "region": "south", "amount": 30, "status": "过审"},
        {"order_id": "S-2", "region": "south", "amount": 70, "status": "过审"},
        {"order_id": "S-3", "region": "south", "amount": 90, "status": "待审"},
    ])
    write(path, df)
    pf = ParquetFile(path)
    assert pf.cats == {}
    result = pf.read_rules([R1, R2, R3, R4], columns=["order_id"])
    tags = tag_map(result)
    assert tags["N-1"] == [1]
    assert tags["N-2"] == [1]
    assert tags["N-3"] == [2]
    assert tags["S-1"] == [3]
    assert tags["S-2"] == [3]
    assert tags["S-3"] == [3, 4]
    assert result["row_number"].tolist() == [0, 1, 2, 3, 4, 5]


def test_stats_unavailable_still_checks_actual_rows(tmp_path):
    # Write without column statistics: row-group pruning cannot decide the
    # amount condition, so the rule read must decode and evaluate every row.
    path = os.path.join(str(tmp_path), "nostats")
    df = pd.DataFrame([
        {"order_id": "N-1", "region": "north", "amount": 30, "status": "过审"},
        {"order_id": "N-2", "region": "north", "amount": 70, "status": "过审"},
        {"order_id": "N-3", "region": "north", "amount": 90, "status": "待审"},
        {"order_id": "S-1", "region": "south", "amount": 30, "status": "过审"},
        {"order_id": "S-2", "region": "south", "amount": 70, "status": "过审"},
        {"order_id": "S-3", "region": "south", "amount": 90, "status": "待审"},
    ])
    write(path, df, partition_on=["region"], file_scheme="hive", stats=False)
    pf = ParquetFile(path)
    for rg in pf.row_groups:
        for col in rg.columns:
            stats = col.meta_data.statistics
            assert stats is None or (
                stats.min is None and stats.min_value is None
                and stats.max is None and stats.max_value is None)
    result = pf.read_rules([R1, R2, R3, R4], columns=["order_id"])
    tags = tag_map(result)
    assert tags["N-1"] == [1]
    assert tags["N-2"] == [1]
    assert tags["N-3"] == [2]
    assert tags["S-1"] == [3]
    assert tags["S-2"] == [3]
    assert tags["S-3"] == [3, 4]
    # The legacy row-wise port agrees when stats are absent.
    legacy = pf.to_pandas(filters=[R1[1], R2[1], R3[1], R4[1]],
                          row_filter=True, index=False)
    assert sorted(legacy["order_id"]) == [
        "N-1", "N-2", "N-3", "S-1", "S-2", "S-3"]


def test_rule_read_does_not_duplicate_overlapping_rules(tmp_path):
    # Overlapping rules: north rows match both, south rows only the amount
    # rule.  Output must still have one row per order with all tags.
    path = make_partitioned(tmp_path)
    pf = ParquetFile(path)
    result, masks = pf.read_rules(
        [(1, [("region", "==", "north")]),
         (2, [("amount", ">=", 0)])],
        columns=["order_id"], return_masks=True)
    tags = tag_map(result)
    assert len(result) == 6
    assert result["order_id"].is_unique
    assert all(tags[o] == [1, 2] for o in ("N-PO-001", "N-PO-002", "N-PO-003"))
    assert all(tags[o] == [2] for o in
               ("S-PO-001", "S-PO-002", "S-PO-003"))
    assert set(masks) == {1, 2}
    assert masks[1].sum() == 3 and masks[2].sum() == 6

    # A match-all rule (empty expression) tags every row with its id.
    all_rule = pf.read_rules([(9, [])], columns=["order_id"])
    assert len(all_rule) == 6
    assert all(t == [9] for t in tag_map(all_rule).values())
