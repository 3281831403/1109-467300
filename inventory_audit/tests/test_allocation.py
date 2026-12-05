"""Allocation rules: single-attachment batches, conflicts, unproven items."""

import json

from audit.allocation import ALLOCATED, CONFLICT, UNPROVEN, run_audit
from audit.build_fixtures import build


def _dirs(root):
    """Return the mail, receipt and table directories for a fixture root."""
    return root / "mail", root / "receipts", root / "tables"


def _batches(result):
    """Index batch summaries by sign batch id."""
    return {item["sign_batch"]: item for item in result["batch_summaries"]}


def test_baseline_assigns_b_outer_and_a_inner(tmp_path):
    build(tmp_path)
    result = run_audit(*_dirs(tmp_path), "baseline")
    batches = _batches(result)

    assert batches["A"]["status"] == ALLOCATED
    assert batches["A"]["chosen_occurrence"]["mime_path"] == "1.3.1.2"
    assert batches["B"]["status"] == ALLOCATED
    assert batches["B"]["chosen_occurrence"]["mime_path"] == "1.2"
    # Distinct physical occurrences, so no reuse finding in the baseline.
    assert result["reuse_findings"] == []


def test_b_uses_one_attachment_for_both_digest_bases(tmp_path):
    build(tmp_path)
    result = run_audit(*_dirs(tmp_path), "baseline")
    b_reports = [
        item for item in result["receipt_reports"] if item["sign_batch"] == "B"
    ]
    assert {item["basis"] for item in b_reports} == {
        "content",
        "representation",
    }
    locations = {
        (
            item["allocation"]["source_file"],
            item["allocation"]["mime_path"],
        )
        for item in b_reports
    }
    assert locations == {("relay_notice.eml", "1.2")}


def test_returned_origin_does_not_inherit_prior_attachment(tmp_path):
    build(tmp_path)
    result = run_audit(*_dirs(tmp_path), "baseline")
    batches = _batches(result)
    chosen = batches["C"]["chosen_occurrence"]
    assert chosen["source_file"] == "returned_origin.eml"
    assert chosen["mime_path"] == "1.2"
    assert chosen["message_id"] == "<notice@origin.example>"


def test_outer_only_candidates_conflict_while_each_digest_passes(tmp_path):
    build(tmp_path)
    result = run_audit(*_dirs(tmp_path), "a_outer_only")
    batches = _batches(result)
    assert batches["A"]["status"] == ALLOCATED
    assert batches["B"]["status"] == ALLOCATED

    a_reports = [
        item for item in result["receipt_reports"] if item["sign_batch"] == "A"
    ]
    b_reports = [
        item for item in result["receipt_reports"] if item["sign_batch"] == "B"
    ]
    all_reports = a_reports + b_reports
    assert all(item["individual_digest_pass"] for item in all_reports)

    assert len(result["reuse_findings"]) == 1
    finding = result["reuse_findings"][0]
    assert finding["status"] == CONFLICT
    assert finding["batches"] == ["A", "B"]
    assert finding["shared_occurrence"]["mime_path"] == "1.2"


def test_explicit_reuse_permission_clears_the_conflict(tmp_path):
    build(tmp_path)
    relations_path = tmp_path / "tables" / "transit_relations.json"
    relations = json.loads(relations_path.read_text())
    relations[0]["allows_reuse"] = True
    relations_path.write_text(json.dumps(relations))

    result = run_audit(*_dirs(tmp_path), "a_outer_only")
    assert result["reuse_findings"] == []


def test_missing_layer_is_unproven_and_names_the_candidate(tmp_path):
    build(tmp_path)
    result = run_audit(*_dirs(tmp_path), "baseline")
    batches = _batches(result)
    assert batches["D"]["status"] == UNPROVEN

    d_report = next(
        item
        for item in result["receipt_reports"]
        if item["receipt_id"] == "R-D1"
    )
    assert d_report["individual_digest_pass"] is False
    assert d_report["allocation"] is None
    reason = " ".join(d_report["rejected_candidate_reasons"])
    assert "relay_notice_incomplete.eml" in reason
    assert "1.3.1.2" in reason
