# -*- coding: utf-8 -*-
"""重建入口的验收测试。"""

import pytest
from construct import ChecksumError

from rebuild import (
    ByteRange,
    FillGrant,
    InlineField,
    LayoutConflictError,
    PendingFieldError,
    PointerTarget,
    RebuildSpec,
    SignedField,
    encode_int,
    evidence_report,
    materialize,
    plan_layout,
    rebuild_record,
)
from rebuild.scenarios import (
    additive_digest,
    scenario_multi_pointer,
    scenario_overlap_rejected,
    scenario_p_only_8,
    scenario_partial_overlap,
    scenario_pending_material,
    scenario_pqr,
)


def test_pqr_layout_and_construct_roundtrip():
    spec, fmt, slots = scenario_pqr()
    plan = plan_layout(spec)

    assert plan.pointer_values == {"p": 12, "q": 8, "r": 16}

    data = materialize(plan)
    assert len(data) == 19
    assert data[0:2] == b"\x01\x01"
    assert data[2:4] == encode_int(12, 2, "ub")
    assert data[4:6] == encode_int(8, 2, "ub")
    assert data[6:8] == encode_int(16, 2, "ub")
    assert data[8:10] == encode_int(0x3344, 2, "ub")
    assert data[12:14] == encode_int(0x1122, 2, "ub")
    assert data[16:18] == encode_int(0x5566, 2, "ub")

    result = rebuild_record(
        spec, fmt, plan, slots,
        inline_names=("batch", "mode"), checksum_name="checksum",
    )
    assert result.roundtrip_equal is True
    assert result.checksum_ok is True
    assert result.data[-1:] == additive_digest(result.data[:-1])
    assert {ref.pointer: ref.actual_target for ref in result.references} == {
        "p": 12, "q": 8, "r": 16,
    }
    assert result.parsed.p_node == 0x1122
    assert result.parsed.q_node == 0x3344
    assert result.parsed.r_node == 0x5566
    assert result.inline_positions["batch"][0] == 0
    assert set(plan.coverage) == set(range(19))
    assert all(owner is not None for owner in plan.coverage.values())
    assert result.pending == []
    signed = plan.placement_of("R_node")
    assert signed.range.start == 16 and signed.kind == "signed"


def test_pqr_backtracking_evidence():
    spec, _fmt, _slots = scenario_pqr()
    plan = plan_layout(spec)
    p_attempts = [a for a in plan.attempts if a.owner == "P_node"]
    q_attempts = [a for a in plan.attempts if a.owner == "Q_node"]

    rolled = [a for a in p_attempts if not a.feasible and "回滚" in a.reason]
    assert rolled and rolled[0].target == 8
    assert any(a.feasible and a.target == 12 for a in p_attempts)
    assert any(a.feasible and a.target == 8 for a in q_attempts)
    rejected_q16 = [
        a for a in q_attempts
        if not a.feasible and a.target == 16
        and any(item[1] == "R_node" for item in a.conflicts)
    ]
    assert rejected_q16
    report = evidence_report(plan)
    assert "回滚" in report and "R_node" in report


def test_p_only_8_has_no_solution():
    spec, slots = scenario_p_only_8()
    with pytest.raises(LayoutConflictError) as exc:
        plan_layout(spec)
    attempts = exc.value.attempts
    q_at_8 = [a for a in attempts if a.owner == "Q_node" and a.target == 8]
    q_at_16 = [a for a in attempts if a.owner == "Q_node" and a.target == 16]
    assert q_at_8 and not q_at_8[0].feasible
    assert q_at_16 and not q_at_16[0].feasible
    conflict_owners = {item[1] for item in q_at_8[0].conflicts}
    assert "P_node" in conflict_owners
    conflict_owners_16 = {item[1] for item in q_at_16[0].conflicts}
    assert "R_node" in conflict_owners_16


def test_partial_overlap_shares_only_equal_byte():
    spec, fmt, slots = scenario_partial_overlap()
    plan = plan_layout(spec)
    assert plan.pointer_values == {"p": 8, "q": 9}

    data = materialize(plan)
    assert data[8:10] == b"\x11\x22"
    assert data[9:11] == b"\x22\x11"
    assert data[9] == 0x22

    y_placement = plan.placement_of("Y_node")
    assert "X_node" in y_placement.shared_with
    assert any(item[0] == 9 for item in
               [a for a in plan.attempts if a.owner == "Y_node"][0].shared_bytes)

    result = rebuild_record(spec, fmt, plan, slots,
                            inline_names=("batch", "mode", "reserved"),
                            checksum_name="checksum")
    assert result.parsed.x_node == 0x1122
    assert result.parsed.y_node == 0x1122
    assert result.roundtrip_equal is True


def test_overlap_with_different_byte_is_rejected():
    spec, fmt, slots = scenario_overlap_rejected()
    plan = plan_layout(spec)
    assert plan.pointer_values["q"] == 13
    attempts = [a for a in plan.attempts if a.owner == "Z_node"]
    first = next(a for a in attempts if a.target == 9)
    assert first.feasible is False
    assert any(item[0] == 9 and item[2] == 0x22 and item[3] == 0x44
               for item in first.conflicts)
    result = rebuild_record(spec, fmt, plan, slots,
                            inline_names=("batch", "mode", "reserved"),
                            checksum_name="checksum")
    assert result.parsed.z_node == 0x4455


def test_endianness_requires_actual_byte_check():
    spec, fmt, slots = scenario_partial_overlap()
    plan = plan_layout(spec)
    x_encoded = next(t for t in spec.targets if t.name == "X_node").encoded
    y_encoded = next(t for t in spec.targets if t.name == "Y_node").encoded
    assert x_encoded == b"\x11\x22"
    assert y_encoded == b"\x22\x11"

    data = materialize(plan)
    y_attempt = next(a for a in plan.attempts
                     if a.owner == "Y_node" and a.feasible)
    assert [item[0] for item in y_attempt.shared_bytes] == [9]
    assert data[9] == 0x22
    assert data[10] == 0x11
    assert data[8] == 0x11


def test_multi_pointer_reuses_single_physical_node():
    spec, fmt, slots = scenario_multi_pointer()
    plan = plan_layout(spec)
    assert plan.pointer_values["p"] == plan.pointer_values["s"] == 12
    assert plan.pointer_values["q"] == 10
    assert plan.pointer_values["r"] == 16

    owners_12 = plan.owners_at(12)
    assert "N1" in owners_12 and "N1_dup" in owners_12
    dup = plan.placement_of("N1_dup")
    assert dup.range.start == 12 and dup.shared_with == ("N1",)

    data = materialize(plan)
    assert data[12:14] == encode_int(0x7788, 2, "ub")
    result = rebuild_record(spec, fmt, plan, slots,
                            inline_names=("batch", "mode"),
                            checksum_name="checksum")
    assert result.parsed.p_node == result.parsed.s_node == 0x7788
    assert result.parsed.q_node == 0x99AA
    assert result.checksum_ok is True
    assert result.data[-1:] == additive_digest(result.data[:-1])


def test_pending_material_refused_without_volume():
    spec = scenario_pending_material()
    with pytest.raises(PendingFieldError) as exc:
        plan_layout(spec)
    assert set(exc.value.pending) == {"P_node", "R_node"}


def test_corrupted_byte_fails_checksum_entry():
    spec, fmt, slots = scenario_pqr()
    plan = plan_layout(spec)
    result = rebuild_record(spec, fmt, plan, slots,
                            inline_names=("batch", "mode"),
                            checksum_name="checksum")
    corrupted = bytearray(result.data)
    corrupted[13] ^= 0xFF
    with pytest.raises(ChecksumError):
        fmt.parse(bytes(corrupted))


def test_switch_ul_branch_driven_by_header_mode():
    base, fmt, slots = scenario_pqr()
    spec = RebuildSpec(
        record_length=19,
        inline_fields=[
            InlineField("batch", 0, b"\x06", "批号"),
            InlineField("mode", 1, b"\x02", "mode=2 -> Switch 走 Int16ul"),
        ],
        pointer_fields=base.pointer_fields,
        signed_fields=[
            SignedField("R_node", 16, encode_int(0x5566, 2, "ul"), "ul",
                        original_bytes=encode_int(0x5566, 2, "ul"),
                        references=("r",)),
        ],
        targets=[
            PointerTarget("P_node", encode_int(0x1122, 2, "ul"), (12,), ("p",),
                          endian="ul", signed_value=0x1122),
            PointerTarget("Q_node", encode_int(0x3344, 2, "ul"), (8,), ("q",),
                          endian="ul", signed_value=0x3344),
        ],
        fill_grants=base.fill_grants,
        checksum=base.checksum,
    )
    plan = plan_layout(spec)
    result = rebuild_record(spec, fmt, plan, slots,
                            inline_names=("batch", "mode"),
                            checksum_name="checksum")
    assert result.parsed.mode == 2
    assert result.parsed.p_node == 0x1122
    assert result.parsed.r_node == 0x5566
    assert materialize(plan)[12:14] == b"\x22\x11"


def test_uncovered_bytes_are_not_invented():
    spec, _fmt, _slots = scenario_pqr()
    broken = RebuildSpec(
        record_length=spec.record_length,
        inline_fields=spec.inline_fields,
        pointer_fields=spec.pointer_fields,
        signed_fields=spec.signed_fields,
        targets=spec.targets,
        fill_grants=[FillGrant(ByteRange(8, 4), 0x00, "只覆盖部分区间")],
        checksum=spec.checksum,
    )
    with pytest.raises(Exception):
        plan_layout(broken)


def test_fill_grant_never_overwrites_owned_bytes():
    spec, _fmt, _slots = scenario_pqr()
    plan = plan_layout(spec)
    fill_placement = next(p for p in plan.placements if p.kind == "fill")
    blocked_text = fill_placement.reason
    assert "Q_node" in blocked_text or "P_node" in blocked_text
    assert plan.coverage[8] == "Q_node"
    data = materialize(plan)
    assert data[8:10] == encode_int(0x3344, 2, "ub")


def test_evidence_report_contains_core_sections():
    spec, _fmt, _slots = scenario_pqr()
    plan = plan_layout(spec)
    report = evidence_report(plan)
    for section in ("物理字节属主", "落点与取材证据", "批准区间尝试",
                    "指针回填", "校验和字段"):
        assert section in report
