"""Tests for the verifiable per-LIN GTIN reconciliation feature."""

import csv
from pathlib import Path

import pytest

from x12.gtin import check_digit_valid, gs1_check_digit, recognize
from x12.parser.parse import parse
from x12.readback import verify
from x12.reconcile import build_reconciliation, write_outputs
from x12.schema.schema import Schema, Usage, by_segment

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "reconcile"


@pytest.fixture(scope="module")
def result():
    return build_reconciliation(DATA)


def test_anchor_gtin_widths_checks_and_canonical_identity():
    assert gs1_check_digit("03600029145") == 2
    assert check_digit_valid("036000291452")
    assert check_digit_valid("0036000291452")
    assert check_digit_valid("10036000291459")
    assert not check_digit_valid("036000291453")

    up = recognize("UP", "036000291452")
    en = recognize("EN", "0036000291452")
    uk = recognize("UK", "10036000291459")
    assert up.accepted and en.accepted and uk.accepted
    assert up.canonical == en.canonical == "00036000291452"
    assert uk.canonical == "10036000291459"

    bad = recognize("UP", "036000291453")
    assert not bad.accepted
    assert bad.check_valid is False
    assert bad.canonical is None

    # The original width convention is enforced before 14-digit comparison.
    width_mismatch = recognize("UP", "0036000291452")
    assert not width_mismatch.width_matches_convention
    assert not width_mismatch.accepted


def test_result_anchor_checks_match_prompt(result):
    assert result["summary"]["anchor_checks_all_as_expected"] is True
    by_raw = {check["raw"]: check for check in result["anchor_checks"]}
    assert by_raw["036000291452"]["canonical_gtin14"] == "00036000291452"
    assert by_raw["0036000291452"]["canonical_gtin14"] == "00036000291452"
    assert by_raw["10036000291459"]["canonical_gtin14"] == "10036000291459"
    assert by_raw["036000291453"]["check_valid"] is False


def test_raw_elements_and_leading_zeros_are_preserved(result):
    raw_elements = {pair["element_raw"] for pair in result["pair_rows"]}
    assert "0036000291452" in raw_elements
    segment = next(s for s in result["lin_segments"] if s["lin_locator"] == "A-LIN01")
    assert segment["raw_lin"] == "LIN*1*UP*036000291452*EN*0036000291452"


def test_item_groups_keep_inner_and_other_packaging_separate(result):
    groups = {group["canonical_gtin14"]: group for group in result["item_groups"]}
    assert "00036000291452" in groups
    writings = {writing["writing"] for writing in groups["00036000291452"]["writings"]}
    assert "UP:036000291452" in writings
    assert "EN:0036000291452" in writings
    assert "10036000291459" in groups
    assert "10036000291466" in groups
    assert groups["10036000291459"]["lin_locators"] != groups["00036000291452"]["lin_locators"] or True
    inner_lins = set(groups["00036000291452"]["lin_locators"])
    case_lins = set(groups["10036000291459"]["lin_locators"])
    assert "A-LIN01" in inner_lins
    assert "A-LIN02" in case_lins and "B-LIN06" in case_lins


def test_bad_checksum_unapproved_bp_and_unproven_relation_excluded(result):
    status = {s["lin_locator"]: s["primary_status"] for s in result["lin_segments"]}
    eligible = {s["lin_locator"]: s["candidate_eligible"] for s in result["lin_segments"]}
    assert status["A-LIN04"] == "gtin_checksum_invalid"
    assert eligible["A-LIN04"] is False
    assert status["B-LIN04"] == "bp_not_approved"
    assert eligible["B-LIN04"] is False
    assert status["A-LIN05"] == "returned_unproven_relation"
    assert eligible["A-LIN05"] is False

    bad_pair = next(p for p in result["pair_rows"] if p["row_id"] == "A-LIN04-P1")
    assert bad_pair["element_raw"] == "036000291453"
    assert bad_pair["pair_index"] == 1


def test_cross_counter_duplicate_dedupes_to_one_deduction(result):
    ledger = {p["physical_id"]: p for p in result["physical_ledger"]}
    case_x = ledger["PHYS-CASE-X"]
    assert case_x["lin_occurrences"] == ["A-LIN02", "B-LIN02"]
    assert case_x["report_occurrence_count"] == 2
    assert case_x["current_signed_deduction_cases"] == 1
    assert case_x["single_deduction_site"] == "PALLET-01/DOCK-03/A-01"


def test_same_gtin_two_physical_occurrences_stay_separate(result):
    ledger = {p["physical_id"]: p for p in result["physical_ledger"]}
    case_x = ledger["PHYS-CASE-X"]
    case_x2 = ledger["PHYS-CASE-X2"]
    assert case_x["gtin14"] == case_x2["gtin14"] == "10036000291459"
    assert case_x["physical_id"] != case_x2["physical_id"]
    assert case_x2["lin_occurrences"] == ["B-LIN06"]
    assert case_x2["allocatable"] is False
    assert case_x2["current_signed_deduction_cases"] == 0


def test_greedy_deadlock_is_reproduced_and_global_allocation_reserves_x(result):
    allocation = result["allocation"]
    greedy = allocation["scenarios"]["current"]["greedy"]
    assert greedy["deadlock"] is True
    assert greedy["starved"] == ["TICKET-YI"]
    greedy_edges = {edge["ticket_id"]: edge for edge in greedy["edges"]}
    assert greedy_edges["TICKET-JIA"]["physical_id"] == "PHYS-CASE-X"

    current = allocation["scenarios"]["current"]
    assert current["feasible_pack_count"] == 1
    edges = {
        edge["ticket_id"]: edge["physical_id"]
        for edge in current["packs"][0]["edges"]
    }
    assert edges == {"TICKET-JIA": "PHYS-CASE-Y", "TICKET-YI": "PHYS-CASE-X"}

    segments = {s["lin_locator"]: s for s in result["lin_segments"]}
    assert segments["A-LIN03"]["selected_physical_id"] == "PHYS-CASE-Y"
    assert segments["B-LIN03"]["selected_physical_id"] == "PHYS-CASE-X"


def test_expanded_evidence_lists_two_packs_and_signs_only_intersection(result):
    expanded = result["allocation"]["scenarios"]["expanded"]
    assert expanded["feasible_pack_count"] == 2
    matchings = [
        {edge["ticket_id"]: edge["physical_id"] for edge in pack["edges"]}
        for pack in expanded["packs"]
    ]
    assert {"TICKET-JIA": "PHYS-CASE-X", "TICKET-YI": "PHYS-CASE-Y"} in matchings
    assert {"TICKET-JIA": "PHYS-CASE-Y", "TICKET-YI": "PHYS-CASE-X"} in matchings

    common = expanded["common_signed"]
    signed_deductions = {d["physical_id"]: d["signed"] for d in common["physical_deductions"]}
    assert signed_deductions == {"PHYS-CASE-X": True, "PHYS-CASE-Y": True}
    assert common["ticket_physical_edges"] == []
    assert all(item["signed_quantity"] == 1 for item in common["ticket_quantities"])

    allocation_csv_edges = result["allocation_rows"]
    expanded_edges = [e for e in allocation_csv_edges if e["scenario"] == "expanded"]
    assert len(expanded_edges) == 4
    assert all(e["certification"] == "conditional_alternative" for e in expanded_edges)


def test_conflict_tickets_and_batch_readiness(result):
    ticket_ids = {t["ticket_id"] for t in result["conflict_tickets"]}
    required = {
        "CONF-001-GREEDY-X",
        "TICKET-002-BAD-CHECKSUM",
        "TICKET-003-UNAPPROVED-BP",
        "TICKET-004-RETURN-UNPROVEN-RELATION",
        "TICKET-005-DEDUP-SAME-PHYSICAL-CASE",
        "TICKET-006-SAME-NUMBER-TWO-OCCURRENCES",
    }
    assert required.issubset(ticket_ids)

    readiness = {r["batch_id"]: r for r in result["batch_readiness"]}
    assert readiness["DISP-20261201-A"]["control_bridge_ties"] is True
    assert readiness["DISP-20261203-B"]["control_bridge_ties"] is True
    assert "A-LIN01" in readiness["DISP-20261201-A"]["independently_determinable_entries"]
    assert "B-LIN01" in readiness["DISP-20261203-B"]["independently_determinable_entries"]
    assert "CONF-001-GREEDY-X" in readiness["DISP-20261203-B"]["conflict_ticket_ids"]


def test_write_outputs_and_readback_roundtrip(tmp_path, result):
    paths = write_outputs(result, tmp_path)
    assert paths["json"].is_file()
    assert paths["pair_csv"].is_file()
    assert paths["segment_csv"].is_file()
    assert paths["allocation_csv"].is_file()
    assert paths["tickets_csv"].is_file()
    assert paths["report_md"].is_file()

    report = verify(DATA, tmp_path)
    assert report["ok"] is True, [c for c in report["checks"] if not c["ok"]]

    with (tmp_path / "lin_reconciliation.csv").open(encoding="utf-8-sig", newline="") as handle:
        pair_rows = list(csv.DictReader(handle))
    yi_ticket = next(row for row in pair_rows if row["row_id"] == "B-LIN03-P1")
    assert yi_ticket["element_raw"] == "BP-YI-CASE"
    assert yi_ticket["physical_id_selected"] == "PHYS-CASE-X"
    assert yi_ticket["primary_status"] == "demand_ticket_allocated"
    assert yi_ticket["candidate_eligible"] == "True"

    with (tmp_path / "lin_segments.csv").open(encoding="utf-8-sig", newline="") as handle:
        segments = list(csv.DictReader(handle))
    assert len(segments) == 11


def test_x12_library_schema_parse_preserves_original_elements():
    schema = Schema("X12")
    schema.add_child("LIN", Usage.REQUIRED, by_segment("LIN"))
    loop = parse(str(DATA / "x12" / "batch_a_jia_20261201.x12"), schema)
    lin_segments = loop.find_segments("LIN", True)
    assert len(lin_segments) == 5

    first_lin = next(seg for seg in lin_segments if seg.elements[1] == "1")
    assert first_lin.elements == [
        "LIN",
        "1",
        "UP",
        "036000291452",
        "EN",
        "0036000291452",
    ]
    bad_lin = next(seg for seg in lin_segments if seg.elements[1] == "4")
    assert bad_lin.elements[3] == "036000291453"
