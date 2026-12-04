#!/usr/bin/env python
"""Scenario tests for the legacy BSON archive migration engine.

The scenarios mirror the intake narrative: two in-house systems both wire
material objects as class name ``Reading``; source A defaults a missing
``quantity`` to "not weighed", source B carries the previous row forward
only when system/device/outer-source permission match.  The tests use two
confirmed local ``Reading`` classes (same wire name, distinct classes) and
one genuine ordinary dictionary containing the literal
``$$__CLASS_NAME__$$`` token.
"""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import bson
import bson.codec as codec_module
from bson import BSONCoding, dumps, import_class, loads
from bson.archive import (
    CARRY_FORWARD,
    CLASS_NAME_MARKER,
    UNWEIGHED,
    ArchiveImporter,
    ArchiveTable,
    Receipt,
    SourcePolicy,
    path_matches,
)

WORKSPACE = Path(__file__).resolve().parent.parent
CLI_SCRIPT = WORKSPACE / "scripts" / "archive_migrate.py"


def make_reading_class(tag):
    """Build a confirmed local data class whose wire name is ``Reading``."""

    class Reading(BSONCoding):
        __test__ = False

        def __init__(self, payload=None):
            self._payload = dict(payload or {})

        def bson_encode(self):
            return dict(self._payload)

        def bson_init(self, raw_values):
            self.raw_values = dict(raw_values)
            for key, value in raw_values.items():
                try:
                    setattr(self, key, value)
                except Exception:
                    pass

        def __repr__(self):
            return "Reading(tag=%s, id=%r)" % (tag, getattr(self, "id", None))

    Reading.archive_tag = tag
    return Reading


READING_A = make_reading_class("A")
READING_B = make_reading_class("B")


def concat_documents(*documents):
    return b"".join(dumps(document) for document in documents)


def build_receipt(class_a=READING_A, class_b=READING_B, **overrides):
    options = dict(
        sources={
            "A": SourcePolicy(
                "A", quantity_default=UNWEIGHED, trusted_class=class_a,
                aliases={"甲": "A", "system-a": "A"},
            ),
            "B": SourcePolicy(
                "B", quantity_default=CARRY_FORWARD, trusted_class=class_b,
                aliases={"乙": "B", "system-b": "B"},
            ),
        },
        source_paths=[
            "source",
            "source_id",
            "registry.source",
            "registration.source",
            "inner.registration.source",
        ],
        source_marker_positions=["$$__SOURCE__$$", "source_flag"],
        class_marker_paths=["", "reports[]", "reports[*]"],
    )
    options.update(overrides)
    return Receipt(**options)


def row_by_id(result_or_table, record_id):
    rows = result_or_table.rows if hasattr(result_or_table, "rows") else result_or_table
    for row in rows:
        if row.get("record_id") == record_id:
            return row
    raise KeyError(record_id)


@pytest.fixture
def restored_class_registry():
    saved = dict(codec_module.classes)
    codec_module.classes.clear()
    yield
    codec_module.classes.clear()
    codec_module.classes.update(saved)


# ---------------------------------------------------------------------------
# Path machinery
# ---------------------------------------------------------------------------


def test_path_spec_matching_supports_boundaries_and_wildcards():
    assert path_matches("", ())
    assert not path_matches("", ("reports", 0))
    assert path_matches("source", ("source",))
    assert path_matches("registry.source", ("registry", "source"))
    assert path_matches("reports[].source", ("reports", 0, "source"))
    assert path_matches("reports[0].id", ("reports", 0, "id"))
    assert not path_matches("reports[0].id", ("reports", 1, "id"))
    assert path_matches("$.meta.**", ("meta", "a", "b"))
    assert path_matches(["a", 0, "b"], ("a", 0, "b"))


# ---------------------------------------------------------------------------
# Library compatibility: the single-class entry keeps working on originals
# ---------------------------------------------------------------------------


def test_library_single_class_entry_still_reads_original_volumes(restored_class_registry):
    plain = {
        "doc_kind": "cabinet-note",
        "marker_text": CLASS_NAME_MARKER,
        "labels": [CLASS_NAME_MARKER],
        "nested": {"template": CLASS_NAME_MARKER},
        "count": 3,
    }
    reading_a = READING_A(
        {"id": "A-LIB-1", "system": "SYS-A", "device": "DEV-A", "source": "A", "quantity": 10}
    )
    volume = concat_documents(plain, reading_a)

    import_class(READING_A)
    assert codec_module.classes["Reading"] is READING_A

    documents = bson.archive.parse_bson_documents(volume)
    assert len(documents) == 2

    decoded_plain = loads(documents[0].raw)
    assert decoded_plain["marker_text"] == CLASS_NAME_MARKER
    assert decoded_plain["labels"] == [CLASS_NAME_MARKER]
    assert decoded_plain["nested"]["template"] == CLASS_NAME_MARKER

    decoded_reading = loads(documents[1].raw)
    assert isinstance(decoded_reading, READING_A)
    assert decoded_reading.id == "A-LIB-1"
    assert decoded_reading.quantity == 10

    assert loads(dumps(plain))["count"] == 3


def test_root_level_archive_shim_matches_package_module():
    import archive as root_archive

    assert root_archive.ArchiveImporter is ArchiveImporter
    assert root_archive.CLASS_NAME_MARKER == CLASS_NAME_MARKER
    assert root_archive.migrate_volumes is bson.archive.migrate_volumes


# ---------------------------------------------------------------------------
# The exact arrival-order beat from the narrative
# ---------------------------------------------------------------------------


def test_two_equal_readings_then_early_record_then_late_registration():
    receipt = build_receipt()
    importer = ArchiveImporter(receipt)

    equal_a = READING_A(
        {"id": "EQ-A", "system": "SYS-A", "device": "DEV-A", "source": "A", "quantity": 5}
    )
    equal_b = READING_B(
        {"id": "EQ-B", "system": "SYS-B", "device": "DEV-B2", "source": "B", "quantity": 5}
    )
    early_record = READING_B(
        {"id": "EARLY", "system": "SYS-B", "device": "DEV-B2"}
    )
    late_registration = {
        "kind": "SourceRegistration",
        "target_id": "EARLY",
        "source": "B",
        "arrived_last": True,
    }
    volume = concat_documents(equal_a, equal_b, early_record, late_registration)

    result = importer.ingest(volume, volume_id="beat-volume", batch_id="beat-batch")

    assert result.conflicts == []
    ids_in_order = [row["record_id"] for row in result.rows]
    assert ids_in_order == ["EQ-A", "EQ-B", "EARLY", None]

    eq_a = row_by_id(result, "EQ-A")
    eq_b = row_by_id(result, "EQ-B")
    assert eq_a["quantity"] == 5 and eq_b["quantity"] == 5
    assert eq_a["row_id"] != eq_b["row_id"]
    assert [row["row_id"] for row in result.rows if row["record_id"] in ("EQ-A", "EQ-B")] == [
        eq_a["row_id"],
        eq_b["row_id"],
    ]
    assert isinstance(eq_a.object, READING_A)
    assert isinstance(eq_b.object, READING_B)

    early = row_by_id(result, "EARLY")
    assert early["source"] == "B"
    assert early["quantity_present"] is False
    assert early["quantity"] == 5
    assert early["quantity_default"] == CARRY_FORWARD
    assert early["quantity_status"] == CARRY_FORWARD
    assert early["carried_from_row_id"] == eq_b["row_id"]
    assert isinstance(early.object, READING_B)
    registration_evidence = [
        item for item in early["evidence"] if item["kind"] == "registration"
    ]
    assert registration_evidence and registration_evidence[0]["doc_index"] == 3

    registration_row = result.rows[-1]
    assert registration_row["record_kind"] == "registration"
    assert registration_row["data"]["target_id"] == "EARLY"
    assert registration_row["data"]["source"] == "B"


# ---------------------------------------------------------------------------
# Two batches into one table, then read back the first batch
# ---------------------------------------------------------------------------


def test_two_batches_readback_keeps_interpretation_and_order(tmp_path):
    receipt = build_receipt()
    table = ArchiveTable(name="new_table")
    importer = ArchiveImporter(receipt, table=table)

    ordinary_dict = {
        "cabinet": "archive-cabinet-1",
        "literal_class_token": CLASS_NAME_MARKER,
        "shape": {"template": CLASS_NAME_MARKER},
        "tags": ["material", CLASS_NAME_MARKER],
        "count": 7,
    }
    batch_a_volume = concat_documents(
        READING_A(
            {"id": "B1-EQ", "system": "SYS-A", "device": "DEV-A", "source": "A", "quantity": 5}
        ),
        READING_A(
            {"id": "B1-UNWEIGHED", "system": "SYS-A", "device": "DEV-A", "source": "A"}
        ),
        ordinary_dict,
    )
    batch_b_volume = concat_documents(
        READING_B(
            {"id": "B2-EQ", "system": "SYS-B", "device": "DEV-B2", "source": "B", "quantity": 5}
        ),
        READING_B(
            {"id": "B2-PENDING", "system": "SYS-B", "device": "DEV-B2"}
        ),
        {
            "kind": "SourceRegistration",
            "target_id": "B2-PENDING",
            "source": "B",
        },
    )

    result_a = importer.ingest(batch_a_volume, volume_id="volume-a", batch_id="batch-A")
    result_b = importer.ingest(batch_b_volume, volume_id="volume-b", batch_id="batch-B")
    assert result_a.conflicts == [] and result_b.conflicts == []

    expected_a_snapshot = [
        (row["record_id"], row["record_kind"], row["source"], row["quantity"],
         row["quantity_default"], row["quantity_status"], row["path"])
        for row in table.read_batch("batch-A")
    ]
    assert [item[0] for item in expected_a_snapshot] == ["B1-EQ", "B1-UNWEIGHED", None]

    unweighed = row_by_id(table.read_batch("batch-A"), "B1-UNWEIGHED")
    assert unweighed["quantity"] is None
    assert unweighed["quantity_default"] == UNWEIGHED
    assert unweighed["quantity_status"] == UNWEIGHED
    assert isinstance(unweighed.object, READING_A)

    plain = [row for row in table.read_batch("batch-A") if row["record_kind"] == "plain_dict"][0]
    assert plain["data"]["literal_class_token"] == CLASS_NAME_MARKER
    assert plain["data"]["shape"]["template"] == CLASS_NAME_MARKER
    assert CLASS_NAME_MARKER in plain["data"]["tags"]

    pending = row_by_id(table.read_batch("batch-B"), "B2-PENDING")
    assert pending["source"] == "B"
    assert pending["quantity"] == 5
    assert pending["quantity_default"] == CARRY_FORWARD

    jsonl_path = tmp_path / "new_table.jsonl"
    conflicts_path = tmp_path / "conflicts.json"
    sqlite_path = tmp_path / "new_table.sqlite"
    table.save_jsonl(jsonl_path)
    table.save_conflicts_json(conflicts_path)
    table.save_sqlite(sqlite_path, "readings")

    reloaded = ArchiveTable.load_jsonl(jsonl_path)
    reloaded_a = [
        (row["record_id"], row["record_kind"], row["source"], row["quantity"],
         row["quantity_default"], row["quantity_status"], row["path"])
        for row in reloaded.read_batch("batch-A")
    ]
    assert reloaded_a == expected_a_snapshot

    reloaded_sqlite = ArchiveTable.load_sqlite(sqlite_path, "readings")
    sqlite_a_ids = [row["record_id"] for row in reloaded_sqlite.read_batch("batch-A")]
    assert sqlite_a_ids == ["B1-EQ", "B1-UNWEIGHED", None]
    sqlite_unweighed = row_by_id(reloaded_sqlite.read_batch("batch-A"), "B1-UNWEIGHED")
    assert sqlite_unweighed["quantity"] is None
    assert sqlite_unweighed["quantity_default"] == UNWEIGHED
    sqlite_pending = row_by_id(reloaded_sqlite.read_batch("batch-B"), "B2-PENDING")
    assert sqlite_pending["quantity"] == 5
    assert sqlite_pending["quantity_default"] == CARRY_FORWARD

    connection = sqlite3.connect(str(sqlite_path))
    try:
        pending_quantity, pending_default = connection.execute(
            "SELECT quantity, quantity_default FROM readings WHERE record_id = ?",
            ("B2-PENDING",),
        ).fetchone()
        assert pending_quantity == 5 and isinstance(pending_quantity, int)
        assert pending_default == CARRY_FORWARD
        unweighed_quantity = connection.execute(
            "SELECT quantity FROM readings WHERE record_id = ?", ("B1-UNWEIGHED",)
        ).fetchone()[0]
        assert unweighed_quantity is None
        plain_count = connection.execute(
            "SELECT COUNT(*) FROM readings WHERE record_kind = 'plain_dict'"
        ).fetchone()[0]
        assert plain_count == 1
        batch_a_order = [
            row[0] for row in connection.execute(
                "SELECT record_id FROM readings WHERE batch_id = 'batch-A' ORDER BY seq"
            ).fetchall()
        ]
        assert batch_a_order == ["B1-EQ", "B1-UNWEIGHED", None]
    finally:
        connection.close()

    report = ArchiveImporter(build_receipt()).migrate(
        [{"data": batch_a_volume, "batch_id": "re-read-A"}],
        output=tmp_path / "migrated.jsonl",
    )
    assert len(report.rows) == 3


# ---------------------------------------------------------------------------
# Nested actual objects keep their own approved source and default
# ---------------------------------------------------------------------------


def test_nested_outer_a_inner_b_apply_each_own_default():
    receipt = build_receipt()
    importer = ArchiveImporter(receipt)

    inner_previous = READING_B(
        {"id": "IN-PREV", "system": "SYS-B", "device": "DEV-B3",
         "registration": {"source": "B"}, "quantity": 9}
    )
    inner_next = READING_B(
        {"id": "IN-NEXT", "system": "SYS-B", "device": "DEV-B3",
         "registration": {"source": "B"}}
    )
    outer = READING_A(
        {"id": "OUT-A", "system": "SYS-A", "device": "DEV-OUT", "source": "A",
         "reports": [inner_previous, inner_next]}
    )
    volume = dumps(outer)

    result = importer.ingest(volume, volume_id="nested-volume", batch_id="nested")
    assert result.conflicts == []
    assert [row["record_id"] for row in result.rows] == ["OUT-A", "IN-PREV", "IN-NEXT"]
    assert [row["path"] for row in result.rows] == [
        "$", "$.reports[0]", "$.reports[1]"
    ]

    outer_row = row_by_id(result, "OUT-A")
    assert outer_row["source"] == "A"
    assert outer_row["outer_source"] == "A"
    assert outer_row["quantity"] is None
    assert outer_row["quantity_default"] == UNWEIGHED
    assert isinstance(outer_row.object, READING_A)

    inner_prev_row = row_by_id(result, "IN-PREV")
    assert inner_prev_row["source"] == "B"
    assert inner_prev_row["outer_source"] == "A"
    assert inner_prev_row["quantity"] == 9
    assert inner_prev_row["quantity_default"] is None
    assert isinstance(inner_prev_row.object, READING_B)

    inner_next_row = row_by_id(result, "IN-NEXT")
    assert inner_next_row["source"] == "B"
    assert inner_next_row["outer_source"] == "A"
    assert inner_next_row["quantity"] == 9
    assert inner_next_row["quantity_default"] == CARRY_FORWARD
    assert inner_next_row["carried_from_row_id"] == inner_prev_row["row_id"]
    assert isinstance(inner_next_row.object, READING_B)


# ---------------------------------------------------------------------------
# Insufficient evidence after EOF: raw bytes + conflict position, no borrowing
# ---------------------------------------------------------------------------


def test_late_registration_can_target_a_nested_object_path():
    receipt = build_receipt()
    importer = ArchiveImporter(receipt)
    outer = READING_A(
        {"id": "OUT", "source": "A", "system": "SYS-A", "device": "DEV-OUT",
         "reports": [READING_B({"id": "INNER-PENDING", "system": "SYS-B", "device": "DEV-B",
                                "quantity": 4})]}
    )
    registration = {
        "kind": "SourceRegistration",
        "target_path": "$.reports[0]",
        "source": "B",
    }
    volume = concat_documents(outer, registration)
    result = importer.ingest(volume, batch_id="nested-reg")
    assert result.conflicts == []
    inner = row_by_id(result, "INNER-PENDING")
    assert inner["source"] == "B"
    assert inner["path"] == "$.reports[0]"
    assert isinstance(inner.object, READING_B)
    assert any(item["kind"] == "registration" for item in inner["evidence"])


def test_unresolved_object_keeps_raw_bytes_and_position(restored_class_registry):
    receipt = build_receipt()
    importer = ArchiveImporter(receipt)

    import_class(READING_A)
    assert codec_module.classes["Reading"] is READING_A

    lost_bytes = dumps(
        READING_B({"id": "R-LOST", "system": "SYS-X", "device": "DEV-X"})
    )
    result = importer.ingest(lost_bytes, volume_id="lost-volume", batch_id="lost")

    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert conflict["reason"] == "missing_source"
    assert conflict["record_id"] == "R-LOST"
    assert conflict["raw"] == lost_bytes
    assert conflict["raw_hex"] == lost_bytes.hex()
    assert conflict["position"]["doc_index"] == 0
    assert conflict["position"]["offset"] == 0
    assert conflict["position"]["length"] == len(lost_bytes)
    assert conflict["position"]["path"] == "$"

    assert [row for row in importer.table.rows if row.get("record_id") == "R-LOST"] == []

    via_library = loads(lost_bytes)
    assert isinstance(via_library, READING_A)
    assert via_library.id == "R-LOST"


def test_carry_forward_requires_matching_system_device_and_outer_source():
    receipt = build_receipt()
    importer = ArchiveImporter(receipt)

    matching = concat_documents(
        READING_B({"id": "CARRY-OK-1", "system": "SYS-B", "device": "DEV-Z",
                   "source": "B", "quantity": 8}),
        READING_B({"id": "CARRY-OK-2", "system": "SYS-B", "device": "DEV-Z",
                   "source": "B"}),
    )
    ok_result = importer.ingest(matching, batch_id="carry-ok")
    assert ok_result.conflicts == []
    carried = row_by_id(ok_result, "CARRY-OK-2")
    assert carried["quantity"] == 8
    assert carried["quantity_default"] == CARRY_FORWARD

    mismatched = concat_documents(
        READING_B({"id": "SCOPE-PREV", "system": "SYS-B", "device": "DEV-X",
                   "source": "B", "quantity": 3}),
        READING_B({"id": "SCOPE-BAD", "system": "SYS-B", "device": "DEV-Y",
                   "source": "B"}),
    )
    prev_bytes = dumps(
        READING_B({"id": "SCOPE-PREV", "system": "SYS-B", "device": "DEV-X",
                   "source": "B", "quantity": 3})
    )
    bad_bytes = dumps(
        READING_B({"id": "SCOPE-BAD", "system": "SYS-B", "device": "DEV-Y",
                   "source": "B"})
    )
    mismatch_result = importer.ingest(mismatched, batch_id="carry-mismatch")
    assert len(mismatch_result.conflicts) == 1
    conflict = mismatch_result.conflicts[0]
    assert conflict["reason"] == "carry_scope_mismatch"
    assert conflict["record_id"] == "SCOPE-BAD"
    assert conflict["raw"] == bad_bytes
    assert conflict["position"]["doc_index"] == 1
    assert conflict["position"]["offset"] == len(prev_bytes)
    assert conflict["position"]["length"] == len(bad_bytes)
    assert conflict["detail"]["current_scope"] == ["SYS-B", "DEV-Y", "B"]
    assert conflict["detail"]["previous_scope"] == ["SYS-B", "DEV-X", "B"]
    assert [row["record_id"] for row in mismatch_result.rows] == ["SCOPE-PREV"]


def test_ambiguous_source_evidence_is_conflict_not_guessed():
    receipt = build_receipt()
    importer = ArchiveImporter(receipt)
    ambiguous = READING_B(
        {"id": "R-AMB", "system": "SYS-B", "device": "DEV-D",
         "source": "A", "registry": {"source": "B"}}
    )
    result = importer.ingest(dumps(ambiguous), batch_id="ambiguous")
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert conflict["reason"] == "ambiguous_source"
    assert set(conflict["detail"]["sources"]) == {"A", "B"}
    assert conflict["raw"] == dumps(ambiguous)


def test_literal_class_marker_key_inside_boundary_is_plain_text():
    receipt = build_receipt(literal_marker_paths=["archive_meta"])
    importer = ArchiveImporter(receipt)
    volume = dumps({
        "keep": 1,
        "archive_meta": {CLASS_NAME_MARKER: "Reading", "note": "literal boundary"},
    })
    result = importer.ingest(volume, batch_id="literal")
    assert result.conflicts == []
    assert len(result.rows) == 1
    plain_row = result.rows[0]
    assert plain_row["record_kind"] == "plain_dict"
    assert plain_row["data"]["archive_meta"][CLASS_NAME_MARKER] == "Reading"
    literal_hits = [
        hit for hit in plain_row["marker_literals"]
        if hit["as"] == "key" and hit["value"] == "Reading"
    ]
    assert literal_hits and literal_hits[0]["path"] == "$.archive_meta." + CLASS_NAME_MARKER


# ---------------------------------------------------------------------------
# Receipt coercion and CLI
# ---------------------------------------------------------------------------


def test_receipt_from_mapping_accepts_python_classes_and_aliases():
    receipt = Receipt.from_mapping({
        "sources": {
            "A": {"quantity_default": "未称重", "trusted_class": READING_A},
            "B": {"quantity_default": "沿用", "trusted_class": READING_B},
        },
        "source_paths": ["origin"],
        "可信对象类型": [
            {"wire": "Reading", "source": "A", "class": READING_A},
            {"wire": "Reading", "source": "B", "class": READING_B},
        ],
        "table_name": "archive_new_table",
    })
    assert receipt.policy_for("A").quantity_default == UNWEIGHED
    assert receipt.policy_for("B").quantity_default == CARRY_FORWARD
    assert receipt.trusted_class_for("Reading", "A") is READING_A
    assert receipt.trusted_class_for("Reading", "B") is READING_B
    assert receipt.source_paths == ("origin",)
    assert receipt.table_name == "archive_new_table"
    assert receipt.canonical_source("甲") == "A"


def test_functional_entry_points_accept_plain_dict_receipt(tmp_path):
    receipt_dict = {
        "sources": {
            "A": {"quantity_default": "unweighed"},
            "B": {"quantity_default": "carry_forward"},
        },
        "source_paths": ["source"],
        "class_marker_paths": [""],
        "trusted_object_types": [
            {"wire": "Reading", "source": "A", "class": READING_A},
            {"wire": "Reading", "source": "B", "class": READING_B},
        ],
    }
    volume = concat_documents(
        READING_A({"id": "F-A", "source": "A", "system": "S", "device": "D", "quantity": 1}),
        READING_B({"id": "F-B1", "source": "B", "system": "S", "device": "D", "quantity": 2}),
        READING_B({"id": "F-B2", "source": "B", "system": "S", "device": "D"}),
    )

    single = bson.archive.ingest_volume(volume, receipt_dict, batch_id="functional")
    assert single.conflicts == []
    carried = row_by_id(single, "F-B2")
    assert carried["quantity"] == 2
    assert carried["quantity_default"] == CARRY_FORWARD
    assert isinstance(row_by_id(single, "F-A").object, READING_A)

    report = bson.archive.migrate_volumes(
        [{"data": volume, "batch_id": "functional-multi"}],
        receipt_dict,
        output=str(tmp_path / "functional.jsonl"),
    )
    assert len(report.rows) == 3
    assert (tmp_path / "functional.jsonl").exists()
    assert bson.archive.migrate is bson.archive.migrate_volumes
    assert bson.archive.ArchiveReader is ArchiveImporter


def test_cli_end_to_end_writes_table_and_conflicts(tmp_path):
    plain_volume = tmp_path / "plain.bson"
    plain_volume.write_bytes(dumps({
        "note": "ordinary dict",
        "token": CLASS_NAME_MARKER,
        "n": 42,
    }))
    reading_volume = tmp_path / "reading.bson"
    reading_volume.write_bytes(dumps(
        READING_B({"id": "CLI-READING", "source": "B", "quantity": 1})
    ))
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text(json.dumps({
        "sources": {
            "A": {"quantity_default": "unweighed"},
            "B": {"quantity_default": "carry_forward"},
        },
        "source_paths": ["source"],
        "class_marker_paths": [""],
    }, ensure_ascii=False), encoding="utf-8")
    output_jsonl = tmp_path / "table.jsonl"
    conflicts_json = tmp_path / "conflicts.json"
    sqlite_path = tmp_path / "table.sqlite"

    env = dict(os.environ)
    env["PYTHONPATH"] = str(WORKSPACE)
    run = subprocess.run(
        [
            sys.executable, CLI_SCRIPT,
            "--receipt", str(receipt_path),
            "--output", str(output_jsonl),
            "--conflicts", str(conflicts_json),
            "--sqlite", str(sqlite_path),
            str(plain_volume), str(reading_volume),
        ],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert run.returncode == 0, run.stderr
    summary = json.loads(run.stdout)
    assert summary["rows"] == 1
    assert summary["conflicts"] == 1

    lines = [json.loads(line) for line in output_jsonl.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1
    plain_lines = [line for line in lines if line["record_kind"] == "plain_dict"]
    assert len(plain_lines) == 1
    assert plain_lines[0]["data"]["token"] == CLASS_NAME_MARKER

    conflicts = json.loads(conflicts_json.read_text(encoding="utf-8"))
    assert len(conflicts) == 1
    assert conflicts[0]["reason"] == "untrusted_type"
    assert conflicts[0]["record_id"] == "CLI-READING"
    assert conflicts[0]["raw_hex"]

    sqlite_table = ArchiveTable.load_sqlite(sqlite_path, "readings")
    assert len(sqlite_table.rows) == 1

    strict_run = subprocess.run(
        [
            sys.executable, CLI_SCRIPT,
            "--receipt", str(receipt_path),
            "--output", str(tmp_path / "strict.jsonl"),
            "--conflicts", str(tmp_path / "strict-conflicts.json"),
            "--strict",
            str(reading_volume),
        ],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert strict_run.returncode == 1
