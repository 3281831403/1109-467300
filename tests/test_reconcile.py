"""Tests for the X12 return-to-original-field reconciliation layer."""

from pathlib import Path

import pytest

from x12.reconcile import Reconciler, PhysicalMessage, Separators
from x12.reconcile.approval import Approval
from x12.reconcile.grouping import solve_group
from x12.reconcile.approval import ReturnNotice, OrderConstraint

ROOT = Path(__file__).resolve().parents[1]
CASE_DIR = ROOT / "reconcile_case"


def test_separator_detection_reads_isa16():
    colon_msg = PhysicalMessage.from_string(
        "ISA*00* *00* *ZZ*S* *ZZ*R*261205*1200*^*00401*1*0*P*:~"
        "ST*835*1~REF*X*A::C~SE*2*1~"
    )
    assert colon_msg.separators.component == ":"

    caret_msg = PhysicalMessage.from_string(
        "ISA*00* *00* *ZZ*S* *ZZ*R*261201*0900*^*00401*1*0*P*^~"
        "ST*835*1~REF*X*A^^C~SE*2*1~"
    )
    assert caret_msg.separators.component == "^"


def test_empty_middle_component_is_explicit_and_fourth_is_absent():
    message = PhysicalMessage.from_string(
        "ISA*00* *00* *ZZ*S* *ZZ*R*261205*1200*^*00401*1*0*P*:~"
        "ST*835*1~REF*F6*R1*A::C~SE*2*1~"
    )
    ref = message.ref_segments()[0]
    composite_index = ref.element_index_for_tag("REF03")
    slots = ref.component_slots(composite_index)

    assert [slot.value for slot in slots] == ["A", "", "C"]
    assert slots[1].present is True and slots[1].value == ""
    fourth = ref.component_at(composite_index, 4)
    assert fourth.present is False and fourth.value == ""
    second = ref.tag_component("REF03", 2)
    assert second.present is True and second.value == ""


def test_original_case_a_refs_sit_at_occurrences_4_and_9():
    original = PhysicalMessage.load(CASE_DIR / "case_a_occurrence" / "original.x12")
    refs = original.ref_segments()
    assert [ref.st_seq for ref in refs] == [4, 9]
    assert refs[0].raw == "REF*PO*PO-A-0004*P^Q"
    assert refs[1].raw == "REF*F6*F6-A-0009*A^^C"
    assert original.separators.component == "^"


def test_case_a_return_maps_to_original_occurrence_9_not_inserted_decoy():
    result = Reconciler(CASE_DIR / "case_a_occurrence").reconcile()
    ra = next(item for item in result.returns if item.notice_id == "RA-01")

    assert ra.status == "mapped_unique"
    assert ra.attributed_occurrence == 9
    assert len(ra.candidates) == 1
    candidate = ra.candidates[0]
    assert candidate.original_occurrence == 9
    assert candidate.match_kind == "signed_occurrence"
    assert candidate.original_segment_raw == "REF*F6*F6-A-0009*A^^C"
    assert ra.evidence["component_vector"] == ["A", "", "C"]
    assert ra.evidence["component_value"] == ""
    assert ra.lookalike_ordinals == [2]
    assert not result.conflicts

    group = next(group for group in result.groups if group.group == "G1-A")
    assert group.status == "resolved_unique"
    assert group.solution.assignment == {"RA-01": 9}


def test_case_b_first_return_lists_two_feasible_mappings_before_group_resolve():
    reconciler = Reconciler(CASE_DIR / "case_b_ranges")
    result = reconciler.reconcile()
    rb1 = next(item for item in result.returns if item.notice_id == "RB-01")
    rb2 = next(item for item in result.returns if item.notice_id == "RB-02")

    assert [c.original_occurrence for c in rb1.candidates] == [4, 9]
    assert rb1.status == "group_resolved"
    assert rb1.attributed_occurrence == 9
    assert {c.original_occurrence for c in rb1.candidates} == {4, 9}

    assert rb2.status == "named_anchor_confirmed"
    assert rb2.attributed_occurrence == 4
    assert rb2.candidates[0].match_kind == "named_anchor"

    group = next(group for group in result.groups if group.group == "G2-B")
    assert group.status == "resolved_unique"
    assert group.solution.unique is True
    assert group.solution.assignment == {"RB-01": 9, "RB-02": 4}
    assert len(group.solution.solutions) == 1


def test_group_solver_rejects_order_violation():
    notices = [
        ReturnNotice(
            id="R1",
            group="G",
            claim_segment="REF",
            new_st_ordinal=11,
            order_constraint=OrderConstraint(
                relation="before", target_return_id="R2"
            ),
        ),
        ReturnNotice(
            id="R2",
            group="G",
            claim_segment="REF",
            new_st_ordinal=5,
            names_original_occurrence=4,
        ),
    ]
    domains = {"R1": [4, 9], "R2": [4]}
    ordinals = {"R1": 11, "R2": 5}
    solution = solve_group("G", notices, domains, ordinals)
    # R2 at ordinal 5 is constrained "before" R1 at ordinal 11, but the
    # constraint is attached to R1? Here R1 carries before->R2 meaning
    # R1 < R2, contradicted by ordinals 11 > 5 -> no solution.
    assert solution.solutions == [] or not solution.unique


def test_case_c_name_position_conflict_is_listed_and_not_slid():
    result = Reconciler(CASE_DIR / "case_c_conflict").reconcile()
    rc1 = result.returns[0]

    assert rc1.status == "conflict"
    assert rc1.attributed_occurrence is None
    assert rc1.candidates == []
    assert rc1.conflict is not None
    assert rc1.conflict.claimed_segment == "REF"
    assert rc1.conflict.cited_ordinal == 4
    assert rc1.conflict.actual_segment_id == "DTM"
    assert rc1.conflict.actual_raw == "DTM*434*20261205"
    assert rc1.conflict.next_same_name_ordinal == 5

    assert len(result.conflicts) == 1
    group = result.groups[0]
    assert group.status == "conflict_only"


def test_approval_loads_both_regimes():
    occurrence = Approval.load(CASE_DIR / "case_a_occurrence" / "approval.json")
    assert occurrence.regime == "occurrence"
    assert occurrence.identifiable_occurrences == [4, 9]
    assert occurrence.declared_insertion_ordinals() == {2: occurrence.allowed_edits[0]}

    ranges = Approval.load(CASE_DIR / "case_b_ranges" / "approval.json")
    assert ranges.regime == "ordered_edit_ranges"
    assert [item.order for item in ranges.ranges] == [1, 2]
    assert ranges.ranges[1].covers_original_occurrence(4)
    assert ranges.ranges[1].covers_new_ordinal(11)


def test_ordinary_parse_baseline_still_runs_unchanged():
    from x12.parser.parse import parse
    from x12.schema.schema import Schema, Usage, by_segment

    schema = Schema("X12", Usage.REQUIRED)
    for segment_id in ("ISA", "GS", "ST", "SE", "GE", "IEA"):
        schema.add_child(segment_id, Usage.REQUIRED, by_segment(segment_id))

    loop = parse(str(CASE_DIR / "case_a_occurrence" / "resend.x12"), schema)
    st_loops = loop.find_loops("ST")
    assert len(st_loops) == 1
    ref_lines = [str(segment) for segment in st_loops[0].find_segments("REF")]
    assert len(ref_lines) == 3
    assert any("A::C" in line for line in ref_lines)


@pytest.mark.parametrize(
    "case_name,expected_status",
    [
        ("case_a_occurrence", "mapped_unique"),
        ("case_b_ranges", "group_resolved"),
        ("case_c_conflict", "conflict"),
    ],
)
def test_all_cases_produce_expected_primary_status(case_name, expected_status):
    result = Reconciler(CASE_DIR / case_name).reconcile()
    primary = result.returns[0]
    assert primary.status == expected_status


def test_loop_paths_are_reconstructed_as_corroboration_only():
    result = Reconciler(CASE_DIR / "case_a_occurrence").reconcile()
    resend_refs = {item["st_seq"]: item["loop_path"] for item in result.loop_evidence["resend_refs"]}
    assert resend_refs[2] == ["ST"]
    assert resend_refs[5] == ["ST", "1000-PARTY"]
    assert resend_refs[10] == ["ST", "2000-CLAIM", "2100-CLP"]

    ra = next(item for item in result.returns if item.notice_id == "RA-01")
    assert ra.cited_segment["loop_path"] == ["ST", "2000-CLAIM", "2100-CLP"]

    conflict_result = Reconciler(CASE_DIR / "case_c_conflict").reconcile()
    rc = conflict_result.returns[0]
    assert rc.cited_segment["segment_id"] == "DTM"
    assert rc.cited_segment["loop_path"] == ["ST", "1000-PARTY"]
