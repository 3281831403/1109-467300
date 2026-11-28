# SPDX-License-Identifier: MIT

"""放行诊断的行为锁定测试。

运行：.venv/bin/pytest warehouse_diagnostic/
"""

from __future__ import annotations

import pytest

from warehouse_diagnostic.engine import (
    EVIDENCE_LACK,
    MERGE_FAIL,
    ORDER_FAIL,
    ORDER_OK,
    DiagnosticEngine,
)
from warehouse_diagnostic.scenario import INPUT_ORDERS, MANIFESTS, TICKETS


@pytest.fixture(scope="module")
def engine() -> DiagnosticEngine:
    return DiagnosticEngine()


def _runs(subengine):
    return {
        label: subengine.run(label, lane_order)
        for label, lane_order in INPUT_ORDERS.items()
    }


def test_manifest_limits() -> None:
    assert len(MANIFESTS.order_groups) <= 8
    assert len(MANIFESTS.identity_groups) <= 8
    for group in (*MANIFESTS.order_groups, *MANIFESTS.identity_groups):
        assert len(group.members) <= 12


def test_unguarded_relations_confined_to_listed_groups(
    engine: DiagnosticEngine,
) -> None:
    # 未担保的先后关系只能出现在 O3（X,Y,E）票组内。
    unknown_pairs = set()
    for left in TICKETS:
        for right in TICKETS:
            if left == right or TICKETS[left].impl == TICKETS[right].impl:
                continue
            if engine.strict.weight_relation(left, right).status == "unknown":
                unknown_pairs.add((left, right))
    o3 = {"X", "Y", "E"}
    assert unknown_pairs == {
        (l, r) for l in o3 for r in o3 if l != r
    }

    # 未担保（待核对）的同票关系只能出现在 I2（X,E）票组内。
    tentative = set()
    for ticket_id in TICKETS:
        for twin in engine.strict.tentative_twins(ticket_id):
            tentative.add(tuple(sorted((ticket_id, twin))))
    assert tentative == {("E", "X")}


def test_confirmed_prefix_stable_across_orders(engine: DiagnosticEngine) -> None:
    for subengine in (engine.strict, engine.optimistic):
        prefixes = {
            tuple(item.representative for item in report.confirmed_prefix)
            for report in _runs(subengine).values()
        }
        assert prefixes == {("A", "B")}

    prefix = engine.strict.confirmed_prefix(
        ["A", "X", "B", "Y", "C", "D", "E"]
    )[0]
    first, second = prefix
    assert first.representative == "A"
    assert [source.split("（")[0] for source in first.sources] == ["A", "C"]
    assert second.representative == "B"
    assert [source.split("（")[0] for source in second.sources] == ["B"]


def test_phenomenon_one_boundary_ticket_flips(engine: DiagnosticEngine) -> None:
    runs = _runs(engine.strict)
    original = runs["原始次序(P1,P2,P3)"].vendor_sequence
    swapped = runs["对调次序(P2,P1,P3)"].vendor_sequence
    # 安全前缀一致，边界上的首张票随车道次序翻转。
    assert original[:2] == swapped[:2] == ["A", "B"]
    assert original[2] == "X"
    assert swapped[2] == "Y"


def test_phenomenon_two_optimistic_merge_drops_ticket(
    engine: DiagnosticEngine,
) -> None:
    strict_runs = _runs(engine.strict)
    opt_runs = _runs(engine.optimistic)
    for report in strict_runs.values():
        assert len(report.vendor_sequence) == 6
        assert report.vendor_dropped == ["C 被并入 A"]
    for report in opt_runs.values():
        assert len(report.vendor_sequence) == 4
        assert set(report.vendor_dropped) == {
            "C 被并入 A",
            "D 被并入 B",
            "E 被并入 A",
        }


def test_station_fallback_only_after_weight_equality(
    engine: DiagnosticEngine,
) -> None:
    strict = engine.strict
    equal_weight = strict.probe("A", "B")
    assert equal_weight.weight.status == "eq"
    assert equal_weight.station_consulted is True
    assert equal_weight.lt is True

    ordered_weight = strict.probe("B", "D")
    assert ordered_weight.weight.status == "lt"
    assert ordered_weight.station_consulted is False
    assert ordered_weight.lt is True


def test_one_sided_evidence_uses_reflection(engine: DiagnosticEngine) -> None:
    reverse = engine.strict.probe("D", "B")
    assert reverse.weight.status == "gt"
    assert reverse.reflected is True
    assert reverse.lt is False
    assert reverse.station_consulted is False

    forward = engine.strict.probe("B", "D")
    assert forward.reflected is False


def test_undecidable_pair_raises_and_skips_station(
    engine: DiagnosticEngine,
) -> None:
    for left, right in (("X", "Y"), ("X", "E"), ("Y", "E")):
        probe = engine.strict.probe(left, right)
        assert probe.decided is False
        assert probe.lt is None
        assert probe.station_consulted is False
        assert probe.classification == EVIDENCE_LACK


def test_claim_check_distinguishes_order_fail_from_lack(
    engine: DiagnosticEngine,
) -> None:
    assert engine.strict.claim_check("B", "A").classification == ORDER_FAIL
    assert engine.strict.claim_check("D", "B").classification == ORDER_FAIL
    assert engine.strict.claim_check("X", "Y").classification == EVIDENCE_LACK
    assert engine.strict.claim_check("Y", "X").classification == EVIDENCE_LACK
    assert engine.strict.claim_check("A", "B").classification == ORDER_OK


def test_identity_merge_modes(engine: DiagnosticEngine) -> None:
    assert (engine.strict.tickets["X"] == engine.strict.tickets["E"]) is False
    assert (
        engine.optimistic.tickets["X"] == engine.optimistic.tickets["E"]
    ) is True
    same, _ = engine.strict.correct_same_item("X", "E")
    assert same is False

    assert (engine.strict.tickets["A"] == engine.strict.tickets["C"]) is True
    same_ac, why = engine.strict.correct_same_item("A", "C")
    assert same_ac is True
    assert "I1" in why


def test_blockage_classifications(engine: DiagnosticEngine) -> None:
    runs = _runs(engine.strict)
    original_block = runs["原始次序(P1,P2,P3)"].blockage
    swapped_block = runs["对调次序(P2,P1,P3)"].blockage
    assert (original_block.head, original_block.against) == ("X", "E")
    assert original_block.classification == MERGE_FAIL
    assert (swapped_block.head, swapped_block.against) == ("Y", "X")
    assert swapped_block.classification == EVIDENCE_LACK


def test_comparator_budget(engine: DiagnosticEngine) -> None:
    for subengine in (engine.strict, engine.optimistic):
        _runs(subengine)
    total = (
        engine.strict.comparator.calls + engine.optimistic.comparator.calls
    )
    assert total <= 16000
