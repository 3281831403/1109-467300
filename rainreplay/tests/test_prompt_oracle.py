"""Acceptance oracle for the exact A/B/O/P/C scenario stated in the task."""

from pathlib import Path

import pytest

from rainreplay.attachments import query_sqlite
from rainreplay.query import query_state_at, query_two_issuances
from rainreplay.replay import run_correction, run_first

from .conftest import PROMPT_CASE


def _signing_map(run):
    mapping = {}
    for signing in run.snapshot["signings"]:
        mapping.setdefault(signing["source_id"], []).append(
            (signing["port_id"], signing["minute"], pytest.approx(signing["amount"]))
        )
    for values in mapping.values():
        values.sort(key=lambda item: (item[1], item[0]))
    return mapping


def _handover_rows(run, edge_id=None, source_id=None):
    rows = run.snapshot["handovers"]
    if edge_id:
        rows = [row for row in rows if row["edge_id"] == edge_id]
    if source_id:
        rows = [row for row in rows if row["source_id"] == source_id]
    return rows


def test_v1_matches_stated_original_report(tmp_path):
    v1 = run_first(PROMPT_CASE / "incoming", tmp_path / "v1", issuance="V1", label="首版原签发")
    signings = _signing_map(v1)

    assert signings["A"] == [("O", 2, pytest.approx(1.0))]
    assert signings["B"] == [("P", 3, pytest.approx(1.0))]
    assert signings["C"] == [("Q", 3, pytest.approx(1.0))]
    assert len(v1.snapshot["signings"]) == 3

    op = _handover_rows(v1, edge_id="e_OP")
    assert len(op) == 1
    row = op[0]
    assert row["source_id"] == "B"
    assert row["volume"] == pytest.approx(1.0)
    assert row["depart_minute"] == 2
    assert row["travel_minutes"] == 1
    assert row["arrive_minute"] == 3

    assert v1.snapshot["conservation"]["unaccounted"] == 0.0
    assert (v1.run_dir / "receipts.jsonl").exists()
    assert (v1.run_dir / "report.md").exists()
    assert (v1.run_dir / "attachments.sqlite").exists()


def test_state_at_checkpoints_distinguishes_signed_in_transit(tmp_path):
    v1 = run_first(PROMPT_CASE / "incoming", tmp_path / "v1", issuance="V1")
    db = v1.run_dir / "attachments.sqlite"

    at_2 = {(row["source_id"]): row for row in query_state_at(db, 2, issuance="V1")}
    assert at_2["A"]["already_first_received"] == pytest.approx(1.0)
    assert at_2["A"]["in_transit"] == 0.0
    assert at_2["B"]["already_first_received"] == 0.0
    assert at_2["B"]["in_transit"] == pytest.approx(1.0)
    assert at_2["C"]["in_transit"] == pytest.approx(1.0)

    at_3 = {(row["source_id"]): row for row in query_state_at(db, 3, issuance="V1")}
    for source in ("A", "B", "C"):
        assert at_3[source]["already_first_received"] == pytest.approx(1.0)
        assert at_3[source]["in_transit"] == 0.0


def test_correction_a_propagates_b_to_o_with_only_a_page(tmp_path):
    v1 = run_first(PROMPT_CASE / "incoming", tmp_path / "v1", issuance="V1")
    combined = tmp_path / "attachments.sqlite"
    v2, diff = run_correction(
        v1.run_dir,
        [PROMPT_CASE / "corrections" / "corr_A_no_rain.json"],
        tmp_path / "v2",
        issuance="V2",
        label="更正签发-A无入雨",
        combined_db=combined,
    )

    signings = _signing_map(v2)
    assert "A" not in signings
    assert signings["B"] == [("O", 2, pytest.approx(1.0))]
    assert signings["C"] == [("Q", 3, pytest.approx(1.0))]
    assert not [s for s in v2.snapshot["signings"] if s["port_id"] == "P"]
    assert _handover_rows(v2, edge_id="e_OP") == []

    changes = {row["source_id"]: row for row in diff.destination_changes}
    assert changes["A"]["status"] == "removed"
    assert changes["A"]["corrected"] is True
    assert changes["B"]["status"] == "changed"
    assert changes["B"]["corrected"] is False
    assert changes["B"]["propagated"] is True
    assert changes["B"]["old_allocation"] == [{"port_id": "P", "minute": 3, "amount": 1.0}]
    assert changes["B"]["new_allocation"] == [{"port_id": "O", "minute": 2, "amount": 1.0}]
    assert changes["C"]["status"] == "unchanged"

    assert set(diff.blast_radius_sources) == {"A", "B"}
    assert diff.unaffected_sources == ["C"]
    assert diff.receipt_carry_guarantee is True
    carry = {row["source_id"]: row for row in diff.carry_forward}
    assert carry["C"]["identical"] is True
    assert carry["C"]["in_blast_radius"] is False
    assert carry["B"]["identical"] is False
    assert carry["B"]["in_blast_radius"] is True

    delta = {
        (row["edge_id"], row["source_id"], row["depart_minute"]): row
        for row in diff.edge_handover_deltas
    }
    assert delta[("e_AO", "A", 0)]["v1_volume"] == 1.0
    assert delta[("e_AO", "A", 0)]["v2_volume"] == 0.0
    assert delta[("e_AO", "A", 0)]["delta"] == pytest.approx(-1.0)
    assert delta[("e_OP", "B", 2)]["v1_volume"] == 1.0
    assert delta[("e_OP", "B", 2)]["v2_volume"] == 0.0
    assert delta[("e_OP", "B", 2)]["delta"] == pytest.approx(-1.0)
    assert delta[("e_BO", "B", 0)]["delta"] == 0.0
    assert delta[("e_CQ", "C", 0)]["delta"] == 0.0

    two = {row["source_id"]: row for row in query_two_issuances(combined)}
    assert two["A"]["v1_port"] == "O" and two["A"]["v1_sign_minute"] == 2
    assert two["A"]["v2_port"] is None
    assert two["B"]["v1_port"] == "P" and two["B"]["v1_sign_minute"] == 3
    assert two["B"]["v2_port"] == "O" and two["B"]["v2_sign_minute"] == 2
    assert two["C"]["v1_port"] == "Q" and two["C"]["v2_port"] == "Q"

    rows = query_sqlite(combined, "SELECT COUNT(*) AS n FROM signings")
    assert rows[0]["n"] == 5  # 3 in V1 + 2 in V2


def test_correction_old_amount_mismatch_is_rejected(tmp_path):
    import json

    v1 = run_first(PROMPT_CASE / "incoming", tmp_path / "v1")
    bad = tmp_path / "bad_corr.json"
    bad.write_text(json.dumps({
        "correction_id": "CORR-BAD", "source_id": "A",
        "old_amount": 999, "new_amount": 0,
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="旧量"):
        run_correction(v1.run_dir, [bad], tmp_path / "v2")
