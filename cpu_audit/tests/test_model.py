"""核账模型测试：区间、合计确知、补证据、PID 复用、未观测、冲突。"""

from fractions import Fraction as F

import pytest

from cpu_audit import (
    Audit,
    AuditConflict,
    CapacitySegment,
    Handoff,
    Process,
    Reading,
)


def base_audit():
    processes = [Process(51, -1, "W"), Process(52, -1, "V")]
    readings = [
        Reading(51, -1, 0, 4, kind="initial"),
        Reading(52, -1, 0, 10, kind="initial"),
        Reading(51, -1, 4, 6),
        Reading(52, -1, 4, 12),
    ]
    handoffs = [Handoff(0, "A"), Handoff(2, "B")]
    return Audit(processes, readings, handoffs, [CapacitySegment(0, None, 1)], 4)


def test_team_totals_are_exact_while_items_are_ranges():
    audit = base_audit()
    ledger = audit.ledger()
    assert ledger["teams"]["A"].exact
    assert ledger["teams"]["B"].exact
    assert ledger["teams"]["A"].low == 2
    assert ledger["teams"]["B"].low == 2
    w = next(i for i in ledger["items"] if i["process"].name == "W")
    assert w["per_team"]["A"] == (0, 2)
    assert w["per_team"]["B"] == (0, 2)
    # 两个单项的上界不能直接相加：任一班的单项上界和为 4，远超合计 2
    v = next(i for i in ledger["items"] if i["process"].name == "V")
    assert (
        w["per_team"]["A"].high + v["per_team"]["A"].high == 4
        and ledger["teams"]["A"].high == 2
    )


def test_item_extremes_produce_two_distinct_feasible_allocations():
    audit = base_audit()
    w = next(p for p in audit.processes if p.name == "W")
    witness = audit.item_witnesses(w, "A")
    assert (witness["low"], witness["high"]) == (0, 2)
    assert witness["min_allocation"] != witness["max_allocation"]
    n = len(audit.vars)
    for allocation in (witness["min_allocation"], witness["max_allocation"]):
        solution = [F(0)] * n
        for key, amount in allocation.items():
            solution[audit.var_index[key]] = amount
        assert audit.check_solution(solution) == []


def test_anchor_evidence_pins_every_item_but_keeps_team_total():
    before = base_audit()
    after = before.add_reading(Reading(51, -1, 2, F(21, 4)))  # W 累计 5.25
    items = {i["process"].name: i for i in after.ledger()["items"]}
    assert items["W"]["per_team"]["A"].low == F(5, 4)  # 5.25 - 4
    assert items["W"]["per_team"]["B"].low == F(3, 4)  # 6 - 5.25
    assert items["V"]["per_team"]["A"].low == F(3, 4)  # 班 A 合计 2 反推
    assert items["V"]["per_team"]["B"].low == F(5, 4)
    for item in items.values():
        assert all(rng.exact for rng in item["per_team"].values())
    assert after.ledger()["teams"]["A"] == (2, 2)
    assert after.ledger()["teams"]["B"] == (2, 2)


def test_reused_pid_is_separate_identity_and_cannot_backfill_old_ledger():
    processes = [Process(51, -1, "W"), Process(52, -1, "V"), Process(52, 5, "W2")]
    readings = [
        Reading(51, -1, 0, 4, kind="initial"),
        Reading(52, -1, 0, 10, kind="initial"),
        Reading(51, -1, 4, 6),
        Reading(52, -1, 4, 12, kind="exit"),
        Reading(52, 5, 6, F(1, 2)),
    ]
    handoffs = [
        Handoff(0, "A"),
        Handoff(2, "B"),
        Handoff(5, "C", pid=52, start_time=5),
    ]
    audit = Audit(processes, readings, handoffs, [CapacitySegment(0, None, 1)], 6)
    ledger = audit.ledger()
    old_v = next(
        i
        for i in ledger["items"]
        if i["process"].start_time == -1 and i["process"].pid == 52
    )
    new_w = next(i for i in ledger["items"] if i["process"].start_time == 5)
    assert "C" not in old_v["per_team"]
    assert new_w["per_team"]["C"] == (F(1, 2), F(1, 2))
    assert ledger["teams"]["C"].low == F(1, 2)


def test_overlapping_lifetimes_of_same_pid_are_rejected():
    with pytest.raises(ValueError, match="存活区间重叠"):
        Audit(
            [Process(9, 0), Process(9, 3)],
            [Reading(9, 0, 2, 1), Reading(9, 3, 5, 1)],
            [Handoff(0, "A")],
            [CapacitySegment(0, None, 1)],
            6,
        )


def test_unobserved_tail_only_gets_provable_upper_bound():
    audit = Audit(
        [Process(7, 0, "P")],
        [Reading(7, 0, 4, 3)],
        [Handoff(0, "A"), Handoff(4, "B")],
        [CapacitySegment(0, 5, 1), CapacitySegment(5, None, F(1, 2))],
        8,
    )
    item = audit.ledger()["items"][0]
    # t=4..5 至多 1 秒（一核），t=5..8 至多 1.5 秒（半核）
    assert item["unobserved"] == (0, F(5, 2))
    assert audit.ledger()["teams"]["B"] == (0, F(5, 2))
    # 已观测段被锚点钉死
    assert item["per_team"]["A"] == (3, 3)


def test_capacity_violation_is_a_conflict_not_a_range():
    bad = Audit(
        [Process(51, -1, "W"), Process(52, -1, "V")],
        [
            Reading(51, -1, 0, 4, kind="initial"),
            Reading(52, -1, 0, 10, kind="initial"),
            Reading(51, -1, 4, 7),
            Reading(52, -1, 4, 12),
        ],
        [Handoff(0, "A"), Handoff(2, "B")],
        [CapacitySegment(0, None, 1)],
        4,
    )
    with pytest.raises(AuditConflict):
        bad.check_feasible()


def test_monotonicity_violation_is_conflict():
    with pytest.raises(AuditConflict):
        Audit(
            [Process(1, 0)],
            [Reading(1, 0, 1, 2), Reading(1, 0, 2, 1)],
            [Handoff(0, "A")],
            [CapacitySegment(0, None, 1)],
            3,
        )


def test_range_reading_is_squeezed_by_capacity():
    # 留存快照本身只是区间 [2, 4]，一核 2 秒容量把真实值夹到 <=2
    audit = Audit(
        [Process(1, 0)],
        [Reading(1, 0, 2, (2, 4))],
        [Handoff(0, "A")],
        [CapacitySegment(0, None, 1)],
        2,
    )
    item = audit.ledger()["items"][0]
    assert item["per_team"]["A"] == (2, 2)


def test_exit_reading_closes_the_ledger():
    audit = Audit(
        [Process(1, 0)],
        [Reading(1, 0, 3, F(3, 2), kind="exit")],
        [Handoff(0, "A"), Handoff(2, "B")],
        [CapacitySegment(0, None, 1)],
        5,
    )
    item = audit.ledger()["items"][0]
    assert item["unobserved"] == (0, 0)
    # 退出读数把总量钉死，班组之间仍只是区间，但各班组上下界互补
    per_team = item["per_team"]
    assert per_team["A"] == (F(1, 2), F(3, 2))
    assert per_team["B"] == (0, 1)
    assert per_team["A"].low + per_team["B"].high == F(3, 2)
    assert per_team["A"].high + per_team["B"].low == F(3, 2)


def test_team_claim_reconciliation_flags_overcount():
    audit = base_audit()
    # 班 A 真实合计被容量锁成 2；若按两个单项上界之和误报 4，应判冲突
    result = audit.reconcile_team_claims({"A": 2, "B": 4})
    assert result["A"][0] == "exact"
    assert result["B"][0] == "conflict"
    assert result["B"][1] == (2, 2)


def test_team_claim_within_range_is_feasible_not_exact():
    audit = Audit(
        [Process(1, 0)],
        [Reading(1, 0, 3, F(3, 2), kind="exit")],
        [Handoff(0, "A"), Handoff(2, "B")],
        [CapacitySegment(0, None, 1)],
        5,
    )
    result = audit.reconcile_team_claims({"A": F(5, 4), "B": F(1, 4)})
    assert result["A"][0] == "within"
    assert result["B"][0] == "within"
