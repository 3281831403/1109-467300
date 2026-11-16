import json

import pytest
from click.testing import CliRunner

from sqlite_utils import Database
from sqlite_utils.cli import cli
from sqlite_utils.reconcile import (
    KeyRange,
    KeyRangeChecklist,
    SnapshotMismatchError,
    TypedValue,
    compare_ranges,
    diff_key_range,
    reconcile_table_ranges,
    snapshot_id,
    split_range,
    summarize_key_range,
)


def make_databases(rows_left, rows_right, pk="id", table="items", columns=None):
    left = Database(memory=True)
    right = Database(memory=True)
    kwargs = {"pk": pk}
    if columns is not None:
        kwargs["columns"] = columns
    if rows_left:
        left[table].insert_all(rows_left, **kwargs)
    else:
        left[table].create(columns or {"id": int, "v": str}, pk=pk)
    if rows_right:
        right[table].insert_all(rows_right, **kwargs)
    else:
        right[table].create(columns or {"id": int, "v": str}, pk=pk)
    return left, right


def test_typed_value_keeps_null_and_blob_distinct():
    assert TypedValue("null", None).to_json() == {"type": "null", "value": None}
    blob = TypedValue("blob", b"abc")
    restored = TypedValue.from_json(blob.to_json())
    assert restored.type == "blob"
    assert restored.value == b"abc"
    assert TypedValue("integer", 1) != TypedValue("text", "1")


def test_key_range_json_roundtrip_with_blob_and_null_parts():
    key_range = KeyRange(lower=(b"\x00\x01", None, 3), upper=(b"\xff", "x", 9))
    restored = KeyRange.from_json(json.loads(json.dumps(key_range.to_json())))
    assert restored == key_range


def test_snapshot_id_stable_for_reads_and_changes_on_write(tmpdir):
    path = str(tmpdir / "snap.db")
    db = Database(path)
    db["t"].insert_all([{"id": 1, "v": "a"}], pk="id")
    first = snapshot_id(db["t"])
    assert snapshot_id(db["t"]) == first
    # A pure read must not move the snapshot id
    summarize_key_range(db["t"], KeyRange())
    assert snapshot_id(db["t"]) == first
    db["t"].insert({"id": 2, "v": "b"})
    assert snapshot_id(db["t"]) != first


def test_summarize_rejects_stale_snapshot_id():
    left, _ = make_databases([{"id": 1, "v": "a"}], [{"id": 1, "v": "a"}])
    stale = snapshot_id(left["items"])
    left["items"].insert({"id": 2, "v": "b"})
    with pytest.raises(SnapshotMismatchError):
        summarize_key_range(left["items"], KeyRange(), stale)


def test_summarize_reports_all_five_storage_classes():
    left, _ = make_databases(
        [
            {"id": 1, "v": 1},
            {"id": 2, "v": 1.5},
            {"id": 3, "v": "text"},
            {"id": 4, "v": b"blob"},
            {"id": 5, "v": None},
        ],
        [],
    )
    summary = summarize_key_range(left["items"], KeyRange())
    assert summary.count == 5
    assert summary.first_key == (1,)
    assert summary.last_key == (5,)
    assert summary.observed_lower == (1,)
    assert summary.observed_upper == (5,)
    assert len(summary.row_hash) == 64


def test_identical_tables_produce_only_equal_items():
    rows = [{"id": i, "v": i * 2} for i in range(2500)]
    left, right = make_databases(rows, rows)
    checklist = reconcile_table_ranges(left["items"], right["items"], chunk_size=1000)
    assert [item.status for item in checklist.items] == ["equal", "equal", "equal"]
    assert [item.left_summary.count for item in checklist.items] == [1000, 1000, 500]
    # Boundaries are real keys, half-open and adjacent
    assert checklist.items[0].range == KeyRange(lower=(0,), upper=(1000,))
    assert checklist.items[1].range == KeyRange(lower=(1000,), upper=(2000,))
    assert checklist.items[2].range == KeyRange(lower=(2000,), upper=None)


def test_front_insert_does_not_misalign_later_ranges():
    rows = [{"id": i, "v": i} for i in range(2500)]
    left, right = make_databases(rows, [{"id": -1, "v": -1}, *rows])
    checklist = reconcile_table_ranges(left["items"], right["items"], chunk_size=1000)
    # Only the first range is uncertain; every later range still matches
    assert checklist.items[0].status == "uncertain"
    assert all(item.status == "equal" for item in checklist.items[1:])
    exact = diff_key_range(left["items"], right["items"], KeyRange())
    assert [(d.kind, d.key) for d in exact.differences] == [("added", (-1,))]
    assert exact.left_first_key == (0,)
    assert exact.left_last_key == (2499,)
    assert exact.right_first_key == (-1,)
    assert exact.right_last_key == (2499,)
    assert (exact.left_count, exact.right_count) == (2500, 2501)


def test_reconcile_reports_added_removed_and_changed():
    left, right = make_databases(
        [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}, {"id": 3, "v": "c"}],
        [{"id": 1, "v": "a"}, {"id": 2, "v": "B"}, {"id": 4, "v": "d"}],
    )
    checklist = reconcile_table_ranges(left["items"], right["items"], chunk_size=1)
    statuses = {item.range.lower: item.status for item in checklist.items}
    assert statuses[(1,)] == "equal"
    exact = diff_key_range(left["items"], right["items"], KeyRange())
    assert sorted((d.kind, d.key) for d in exact.differences) == [
        ("added", (4,)),
        ("changed", (2,)),
        ("removed", (3,)),
    ]


def test_subdivide_drills_down_to_single_keys():
    left, right = make_databases(
        [{"id": i, "v": i} for i in range(10)],
        [
            *( {"id": i, "v": (99 if i == 7 else i)} for i in range(10) ),
            {"id": 10, "v": 10},
        ],
    )
    checklist = reconcile_table_ranges(left["items"], right["items"], chunk_size=10)
    # Union of keys is 0..10, so the first range covers 0..9 and the
    # remaining key 10 gets its own range
    assert [item.range.lower for item in checklist.items] == [(0,), (10,)]
    assert [item.status for item in checklist.items] == ["uncertain", "different"]
    leaves = checklist.refine(max_row_count=1)
    status_by_key = {item.range.lower: item.status for item in leaves}
    assert status_by_key[(7,)] == "uncertain"
    assert status_by_key[(10,)] == "different"
    # Every shared-but-unchanged key is proven equal at the leaf level
    assert all(
        status == "equal"
        for key, status in status_by_key.items()
        if key not in ((7,), (10,))
    )
    exact = diff_key_range(
        left["items"],
        right["items"],
        KeyRange(lower=(7,), upper=(8,)),
        left_snapshot_id=checklist.left_snapshot_id,
        right_snapshot_id=checklist.right_snapshot_id,
    )
    assert [(d.kind, d.key) for d in exact.differences] == [("changed", (7,))]


def test_refine_leaves_equal_items_untouched():
    left, right = make_databases(
        [{"id": i, "v": i} for i in range(4)],
        [{"id": 0, "v": 0}, {"id": 1, "v": 1}, {"id": 2, "v": -2}, {"id": 3, "v": 3}],
    )
    checklist = reconcile_table_ranges(left["items"], right["items"], chunk_size=4)
    leaves = checklist.refine(max_row_count=1)
    assert {item.range.lower: item.status for item in leaves} == {
        (0,): "equal",
        (1,): "equal",
        (2,): "uncertain",
        (3,): "equal",
    }


def test_only_uncertain_items_can_subdivide():
    left, right = make_databases(
        [{"id": 1, "v": "a"}], [{"id": 1, "v": "a"}]
    )
    checklist = reconcile_table_ranges(left["items"], right["items"])
    equal_item = checklist.items[0]
    assert equal_item.can_subdivide is False
    with pytest.raises(ValueError):
        checklist.subdivide(equal_item)


def test_diff_distinguishes_storage_types_null_and_blob():
    # BLOB affinity never coerces inserted values, so each value keeps its
    # native SQLite storage class on both sides.
    left = Database(memory=True)
    right = Database(memory=True)
    for db in (left, right):
        db["items"].create({"id": int, "v": bytes}, pk="id")
    left.conn.executemany(
        "insert into items (id, v) values (?, ?)",
        [(1, 1), (2, None), (3, b"abc"), (4, 1.0)],
    )
    right.conn.executemany(
        "insert into items (id, v) values (?, ?)",
        [(1, "1"), (2, "NULL"), (3, "abc"), (4, 1)],
    )
    exact = diff_key_range(left["items"], right["items"], KeyRange())
    by_key = {d.key: d for d in exact.differences}
    assert by_key[(1,)].left["v"].type == "integer"
    assert by_key[(1,)].right["v"].type == "text"
    assert by_key[(2,)].left["v"].type == "null"
    assert by_key[(2,)].right["v"].type == "text"
    assert by_key[(3,)].left["v"].type == "blob"
    assert by_key[(3,)].right["v"].type == "text"
    assert by_key[(3,)].left["v"].value == b"abc"
    # REAL 1.0 vs INTEGER 1 are different storage classes
    assert by_key[(4,)].left["v"].type == "real"
    assert by_key[(4,)].right["v"].type == "integer"


def test_rowid_only_tables_use_rowid_as_key():
    left = Database(memory=True)
    right = Database(memory=True)
    left["logs"].insert_all([{"msg": "a"}, {"msg": "b"}])
    right["logs"].insert_all([{"msg": "a"}, {"msg": "c"}])
    checklist = reconcile_table_ranges(left["logs"], right["logs"])
    assert checklist.key_columns == ("rowid",)
    assert checklist.items[0].status == "uncertain"
    exact = diff_key_range(left["logs"], right["logs"], KeyRange(lower=(2,)))
    assert [(d.kind, d.key) for d in exact.differences] == [("changed", (2,))]
    assert exact.left_first_key == (2,)


def test_composite_primary_key_uses_declaration_order():
    left, right = make_databases(
        [
            {"a": 1, "b": "x", "v": 1},
            {"a": 1, "b": "y", "v": 2},
            {"a": 2, "b": "x", "v": 3},
        ],
        [
            {"a": 1, "b": "x", "v": 1},
            {"a": 1, "b": "y", "v": 20},
            {"a": 2, "b": "x", "v": 3},
        ],
        pk=("a", "b"),
    )
    checklist = reconcile_table_ranges(left["items"], right["items"], chunk_size=2)
    assert checklist.key_columns == ("a", "b")
    exact = diff_key_range(left["items"], right["items"], KeyRange())
    assert [(d.kind, d.key) for d in exact.differences] == [
        ("changed", (1, "y"))
    ]


def test_blob_and_null_primary_key_values():
    rows_left = [
        {"id": b"\x00", "v": "blob-key"},
        {"id": None, "v": "null-key"},
        {"id": "plain", "v": "text-key"},
    ]
    rows_right = [
        {"id": b"\x00", "v": "blob-key"},
        {"id": None, "v": "null-key changed"},
        {"id": "plain", "v": "text-key"},
    ]
    left, right = make_databases(rows_left, rows_right)
    exact = diff_key_range(left["items"], right["items"], KeyRange())
    assert [(d.kind, d.key) for d in exact.differences] == [
        ("changed", (None,))
    ]
    checklist = reconcile_table_ranges(left["items"], right["items"])
    restored = KeyRangeChecklist.from_json(
        json.loads(json.dumps(checklist.to_json()))
    )
    assert restored.key_columns == checklist.key_columns
    assert [item.status for item in restored.items] == [
        item.status for item in checklist.items
    ]


def test_null_primary_keys_stay_inside_bounded_ranges():
    # A NULL bound must not silently drop rows: SQL comparisons against NULL
    # are unknown, so the range builder uses explicit null-safe ordering.
    left = Database(memory=True)
    right = Database(memory=True)
    for db in (left, right):
        db["c"].insert_all(
            [
                {"a": 1, "b": None, "v": "x"},
                {"a": 1, "b": "y", "v": "z"},
                {"a": 2, "b": None, "v": "w"},
            ],
            pk=("a", "b"),
        )
    checklist = reconcile_table_ranges(left["c"], right["c"], chunk_size=1)
    assert sum(item.left_summary.count for item in checklist.items) == 3
    assert all(item.status == "equal" for item in checklist.items)

    single = Database(memory=True)
    single["t"].create({"id": str, "v": str}, pk="id")
    single.conn.executemany(
        "insert into t (id, v) values (?, ?)",
        [(None, "null"), ("a", "text"), (b"k", "blob")],
    )
    summary = summarize_key_range(single["t"], KeyRange(lower=(None,)))
    assert summary.count == 3


def test_empty_tables():
    left, right = make_databases([], [])
    checklist = reconcile_table_ranges(left["items"], right["items"])
    assert len(checklist.items) == 1
    assert checklist.items[0].status == "equal"
    assert checklist.items[0].left_summary.count == 0


def test_one_sided_rows_are_different_not_uncertain():
    left, right = make_databases(
        [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}], []
    )
    checklist = reconcile_table_ranges(left["items"], right["items"])
    item = checklist.items[0]
    assert item.status == "different"
    assert "left" in item.detail


def test_schema_mismatch_is_uncertain_with_detail():
    left = Database(memory=True)
    right = Database(memory=True)
    left["s"].create({"id": int, "a": str}, pk="id")
    right["s"].create({"id": int, "b": str}, pk="id")
    checklist = reconcile_table_ranges(left["s"], right["s"])
    assert len(checklist.items) == 1
    assert checklist.items[0].status == "uncertain"
    assert "column lists differ" in checklist.items[0].detail


def test_declared_type_drift_is_reported_as_warning_but_compared():
    left = Database(memory=True)
    right = Database(memory=True)
    left["s"].create({"id": int, "v": int}, pk="id")
    right["s"].create({"id": int, "v": str}, pk="id")
    left.conn.executemany("insert into s (id, v) values (?, ?)", [(1, 5)])
    right.conn.executemany("insert into s (id, v) values (?, ?)", [(1, "5")])
    checklist = reconcile_table_ranges(left["s"], right["s"])
    assert checklist.schema_warnings
    assert "declared type differs" in checklist.schema_warnings[0]
    # The storage classes still differ, so the row is reported as changed
    exact = diff_key_range(left["s"], right["s"], KeyRange())
    assert exact.differences[0].kind == "changed"
    # Warnings survive a JSON round trip
    restored = KeyRangeChecklist.from_json(
        json.loads(json.dumps(checklist.to_json()))
    )
    assert restored.schema_warnings == checklist.schema_warnings


def test_explicit_ranges_resume_a_run_with_snapshot_ids():
    left, right = make_databases(
        [{"id": i, "v": i} for i in range(6)],
        [{"id": i, "v": (0 if i == 5 else i)} for i in range(6)],
    )
    checklist = reconcile_table_ranges(
        left["items"],
        right["items"],
        ranges=[KeyRange(lower=(0,), upper=(3,)), KeyRange(lower=(3,), upper=None)],
    )
    assert [item.status for item in checklist.items] == ["equal", "uncertain"]
    # Re-using the recorded snapshot ids is accepted while nothing changed
    again = compare_ranges(
        left["items"],
        right["items"],
        [KeyRange(lower=(0,), upper=(3,))],
        left_snapshot_id=checklist.left_snapshot_id,
        right_snapshot_id=checklist.right_snapshot_id,
    )
    assert again[0].status == "equal"
    # After a write the stale snapshot id is refused
    left["items"].insert({"id": 99, "v": 99})
    with pytest.raises(SnapshotMismatchError):
        compare_ranges(
            left["items"],
            right["items"],
            [KeyRange()],
            left_snapshot_id=checklist.left_snapshot_id,
            right_snapshot_id=checklist.right_snapshot_id,
        )


def test_diff_rejects_stale_snapshot_id():
    left, right = make_databases(
        [{"id": 1, "v": "a"}], [{"id": 1, "v": "a"}]
    )
    stale = snapshot_id(left["items"])
    left["items"].insert({"id": 2, "v": "b"})
    with pytest.raises(SnapshotMismatchError):
        diff_key_range(
            left["items"],
            right["items"],
            KeyRange(),
            left_snapshot_id=stale,
            right_snapshot_id=snapshot_id(right["items"]),
        )


def test_split_range_uses_observed_boundary_keys():
    left, right = make_databases(
        [{"id": i, "v": i} for i in range(6)],
        [{"id": i, "v": i} for i in range(4)],
    )
    left_summary = summarize_key_range(left["items"], KeyRange())
    right_summary = summarize_key_range(right["items"], KeyRange())
    pieces = split_range(
        KeyRange(), 2, left_summary=left_summary, right_summary=right_summary
    )
    assert pieces[0].lower == (0,)
    # The last child ends at the largest observed key, and children are
    # adjacent half-open intervals
    assert pieces[-1].upper == (5,)
    for earlier, later in zip(pieces, pieces[1:]):
        assert earlier.upper == later.lower


def test_summary_and_diff_json_payloads_are_serializable():
    left, right = make_databases(
        [{"id": 1, "v": b"\x01"}, {"id": 2, "v": None}],
        [{"id": 1, "v": "x"}, {"id": 2, "v": None}],
    )
    checklist = reconcile_table_ranges(left["items"], right["items"])
    json.dumps(checklist.to_json())
    exact = diff_key_range(left["items"], right["items"], KeyRange())
    payload = json.loads(json.dumps(exact.to_json()))
    assert payload["left_count"] == 2
    assert payload["left_snapshot_id"] == exact.left_snapshot_id


def write_db(path, rows, pk="id", table="items"):
    db = Database(path)
    db[table].insert_all(rows, pk=pk)
    db.close()


def test_cli_reconcile_outputs_checklist_json(tmpdir):
    left_path = str(tmpdir / "left.db")
    right_path = str(tmpdir / "right.db")
    write_db(left_path, [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}])
    write_db(right_path, [{"id": 1, "v": "a"}, {"id": 2, "v": "B"}])
    result = CliRunner().invoke(
        cli, ["reconcile", left_path, right_path, "items"]
    )
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["table"] == "items"
    assert payload["key_columns"] == ["id"]
    assert len(payload["left_snapshot_id"]) == 16
    assert len(payload["right_snapshot_id"]) == 16
    assert payload["items"][0]["status"] == "uncertain"


def test_cli_reconcile_refine_and_diff_and_nl(tmpdir):
    left_path = str(tmpdir / "left.db")
    right_path = str(tmpdir / "right.db")
    write_db(
        left_path,
        [{"id": i, "v": i} for i in range(5)],
    )
    write_db(
        right_path,
        [
            {"id": 0, "v": 0},
            {"id": 1, "v": 1},
            {"id": 2, "v": -2},
            {"id": 3, "v": 3},
            {"id": 4, "v": 4},
        ],
    )
    result = CliRunner().invoke(
        cli,
        [
            "reconcile",
            left_path,
            right_path,
            "items",
            "--chunk-size",
            "5",
            "--refine",
            "1",
            "--diff",
        ],
    )
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert len(payload["items"]) == 5
    statuses = {
        tuple(item["range"]["lower"]): item["status"] for item in payload["items"]
    }
    assert statuses == {
        (0,): "equal",
        (1,): "equal",
        (2,): "uncertain",
        (3,): "equal",
        (4,): "equal",
    }
    assert len(payload["diffs"]) == 1
    assert payload["diffs"][0]["differences"][0]["kind"] == "changed"
    assert payload["diffs"][0]["differences"][0]["key"] == [2]

    nl_result = CliRunner().invoke(
        cli,
        ["reconcile", left_path, right_path, "items", "--nl"],
    )
    assert nl_result.exit_code == 0
    lines = [json.loads(line) for line in nl_result.output.strip().splitlines()]
    assert all("status" in line for line in lines)


def test_cli_reconcile_missing_table_errors(tmpdir):
    left_path = str(tmpdir / "left.db")
    right_path = str(tmpdir / "right.db")
    write_db(left_path, [{"id": 1}])
    write_db(right_path, [{"id": 1}])
    result = CliRunner().invoke(
        cli, ["reconcile", left_path, right_path, "nope"]
    )
    assert result.exit_code != 0
    assert "does not exist" in result.output


def test_cli_reconcile_help():
    result = CliRunner().invoke(cli, ["reconcile", "--help"])
    assert result.exit_code == 0
    for expected in ("--chunk-size", "--refine", "--diff", "--nl"):
        assert expected in result.output
