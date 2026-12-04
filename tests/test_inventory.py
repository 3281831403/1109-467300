"""Tests for packaging quantity reconciliation."""

import pytest

from x12.inventory.evidence import AggregateObservation, QuantityVoid, Ticket
from x12.inventory.packing import ApprovedPackaging, CartonSpec
from x12.inventory.quantity import Quantity
from x12.inventory.reconcile import Reconciler
from x12.inventory.switch import PackagingSwitch

SPEC_4_3 = CartonSpec(4, 3)
SPEC_6_2 = CartonSpec(6, 2)


def approved(*, factories=("F",), versions=("V1",), specs=(SPEC_4_3, SPEC_6_2)):
    packaging = ApprovedPackaging()
    for factory in factories:
        for version in versions:
            packaging.approve(factory, "I", version, *specs)
    return packaging


def ticket(
    ticket_id,
    quantity,
    *,
    version="V1",
    factory="F",
    item="I",
    group=None,
    observed=None,
):
    return Ticket(
        ticket_id=ticket_id,
        factory=factory,
        item=item,
        version=version,
        quantity=quantity,
        group=group,
        observed_pieces=observed,
    )


def test_one_pallet_has_two_carton_candidates():
    resolution = Reconciler(approved()).reconcile(
        [ticket("T1", Quantity(pallets=1))]
    )

    assert resolution.assignments == 2
    assert resolution.ticket("T1").pieces == 12
    assert resolution.ticket("T1").spec is None
    assert resolution.ticket("T1").version == "V1"


def test_co_versioned_second_ticket_pins_four_per_box():
    resolution = Reconciler(approved()).reconcile(
        [
            ticket("T1", Quantity(pallets=1), observed=12),
            ticket("T2", Quantity(pallets=1, boxes=2), observed=20),
        ]
    )

    assert resolution.assignments == 1
    assert resolution.confirmed
    first = resolution.ticket("T1")
    second = resolution.ticket("T2")
    assert first.spec == SPEC_4_3
    assert first.pieces == 12
    assert second.pieces == 20


def test_group_aggregate_leaves_two_replayable_outcomes():
    reconciler = Reconciler(
        approved(factories=("A", "B")),
        aggregates=[AggregateObservation("G", 44)],
    )
    resolution = reconciler.reconcile(
        [
            ticket("A1", Quantity(pallets=1, boxes=2), factory="A", group="G"),
            ticket("B1", Quantity(pallets=1, boxes=2), factory="B", group="G"),
        ]
    )

    assert resolution.assignments == 2
    outcomes = {
        (scenario.pieces("A1"), scenario.pieces("B1"))
        for scenario in resolution.scenarios
    }
    assert outcomes == {(20, 24), (24, 20)}
    assert resolution.group("G").pieces == 44


def test_void_forces_the_joint_outcome_not_20_per_factory():
    reconciler = Reconciler(
        approved(factories=("A", "B")),
        aggregates=[AggregateObservation("G", 44)],
    )
    resolution = reconciler.reconcile(
        [
            ticket(
                "A1",
                Quantity(pallets=1, boxes=2),
                factory="A",
                group="G",
                observed=20,
            ),
            ticket(
                "B1",
                Quantity(pallets=1, boxes=2),
                factory="B",
                group="G",
                observed=20,
            ),
        ]
    )

    assert resolution.assignments == 0
    assert "no consistent carton spec assignment" in resolution.constraints


def test_joint_settlement_reports_20_24_pair():
    reconciler = Reconciler(
        approved(factories=("A", "B")),
        aggregates=[AggregateObservation("G", 44)],
    )
    resolution = reconciler.reconcile(
        [
            ticket("A1", Quantity(pallets=1, boxes=2), factory="A", group="G"),
            ticket("B1", Quantity(pallets=1, boxes=2), factory="B", group="G"),
        ]
    )

    pairs = {
        (scenario.pieces("A1"), scenario.pieces("B1"))
        for scenario in resolution.scenarios
    }
    assert pairs == {(20, 24), (24, 20)}
    group = resolution.group("G")
    assert group.pieces == 44
    assert group.confirmed
    assert set(group.outcomes) == {(20, 24), (24, 20)}
    assert group.ticket_pieces("A1") is None


def test_switch_before_second_ticket_moves_only_later_ticket():
    packaging = ApprovedPackaging()
    packaging.approve("F", "I", "OLD", SPEC_4_3)
    packaging.approve("F", "I", "NEW", SPEC_6_2)

    reconciler = Reconciler(
        packaging,
        switches=[
            PackagingSwitch(
                "F",
                "I",
                "OLD",
                "NEW",
                boundary_ticket="T2",
                boundary_inclusive=False,
            )
        ],
    )
    resolution = reconciler.reconcile(
        [
            ticket("T1", Quantity(pallets=1), version="OLD", observed=12),
            ticket("T2", Quantity(pallets=1, boxes=2), version="OLD", observed=24),
        ]
    )

    assert resolution.confirmed
    assert resolution.ticket("T1").version == "OLD"
    assert resolution.ticket("T1").pieces == 12
    assert resolution.ticket("T2").version == "NEW"
    assert resolution.ticket("T2").pieces == 24


def test_switch_after_second_ticket_keeps_old_for_both():
    packaging = ApprovedPackaging()
    packaging.approve("F", "I", "OLD", SPEC_4_3)
    packaging.approve("F", "I", "NEW", SPEC_6_2)

    reconciler = Reconciler(
        packaging,
        switches=[
            PackagingSwitch(
                "F",
                "I",
                "OLD",
                "NEW",
                boundary_ticket="T2",
                boundary_inclusive=True,
            )
        ],
    )
    resolution = reconciler.reconcile(
        [
            ticket("T1", Quantity(pallets=1), version="OLD", observed=12),
            ticket("T2", Quantity(pallets=1, boxes=2), version="OLD", observed=20),
        ]
    )

    assert resolution.confirmed
    assert resolution.ticket("T2").version == "OLD"
    assert resolution.ticket("T2").pieces == 20


def test_ambiguous_switch_keeps_both_placements():
    packaging = ApprovedPackaging()
    packaging.approve("F", "I", "OLD", SPEC_4_3)
    packaging.approve("F", "I", "NEW", SPEC_6_2)

    reconciler = Reconciler(
        packaging,
        switches=[
            PackagingSwitch(
                "F",
                "I",
                "OLD",
                "NEW",
                boundary_ticket="T2",
                boundary_inclusive=None,
            )
        ],
    )
    resolution = reconciler.reconcile(
        [
            ticket("T1", Quantity(pallets=1), version="OLD"),
            ticket("T2", Quantity(pallets=1, boxes=2), version="OLD"),
        ]
    )

    assert resolution.assignments == 2
    assert resolution.ticket("T2").version is None


def test_coexisting_specs_per_version_stay_available():
    packaging = ApprovedPackaging()
    packaging.approve("A", "I", "V1", SPEC_4_3)
    packaging.approve("B", "I", "V1", SPEC_4_3, SPEC_6_2)

    resolution = Reconciler(packaging).reconcile(
        [ticket("A1", Quantity(pallets=1), factory="A", version="V1")]
    )

    assert resolution.ticket("A1").spec == SPEC_4_3
    assert resolution.ticket("A1").pieces == 12


@pytest.mark.parametrize("spec, expected", [(SPEC_4_3, 12), (SPEC_6_2, 12)])
def test_one_pallet_is_twelve_for_both_specs(spec, expected):
    assert Quantity(pallets=1).as_pieces(spec) == expected
    boxes = Quantity(pallets=1, boxes=2)
    assert boxes.as_pieces(spec) == expected + 2 * spec.pieces_per_box


def test_signed_void_keeps_the_joint_outcomes_alive():
    packaging = ApprovedPackaging()
    packaging.approve("A", "I", "AV", SPEC_4_3, SPEC_6_2)
    packaging.approve("B", "I", "BV", SPEC_4_3, SPEC_6_2)

    reconciler = Reconciler(
        packaging,
        aggregates=[AggregateObservation("G", 44)],
        voids=[QuantityVoid("A1"), QuantityVoid("B1")],
    )
    resolution = reconciler.reconcile(
        [
            ticket(
                "A1",
                Quantity(pallets=1, boxes=2),
                factory="A",
                version="AV",
                group="G",
                observed=20,
            ),
            ticket(
                "B1",
                Quantity(pallets=1, boxes=2),
                factory="B",
                version="BV",
                group="G",
                observed=20,
            ),
        ]
    )

    assert resolution.assignments == 2
    assert set(resolution.group("G").outcomes) == {(20, 24), (24, 20)}
    assert resolution.ticket("A1").voided
    assert resolution.ticket("A1").spec is None
    assert set(resolution.group("G").ticket_ids) == {"A1", "B1"}


def test_pinned_old_version_keeps_a_20_and_b_24():
    packaging = ApprovedPackaging()
    packaging.approve("A", "I", "OLD", SPEC_4_3)
    packaging.approve("A", "I", "NEW", SPEC_6_2)
    packaging.approve("B", "I", "BV", SPEC_4_3, SPEC_6_2)

    reconciler = Reconciler(
        packaging,
        switches=[
            PackagingSwitch(
                "A", "I", "OLD", "NEW", boundary_ticket="A1", boundary_inclusive=True
            )
        ],
        aggregates=[AggregateObservation("G", 44)],
    )
    resolution = reconciler.reconcile(
        [
            ticket("A1", Quantity(pallets=1, boxes=2), factory="A", group="G"),
            ticket(
                "B1",
                Quantity(pallets=1, boxes=2),
                factory="B",
                version="BV",
                group="G",
            ),
        ]
    )

    assert resolution.assignments == 1
    assert resolution.ticket("A1").version == "OLD"
    assert resolution.ticket("A1").pieces == 20
    assert resolution.ticket("B1").pieces == 24
    assert resolution.group("G").outcomes == ((20, 24),)


def test_duplicate_ids_across_factories_stay_separate():
    packaging = ApprovedPackaging()
    packaging.approve("A", "I", "AV", SPEC_4_3)
    packaging.approve("B", "I", "BV", SPEC_6_2)

    reconciler = Reconciler(
        packaging,
        aggregates=[AggregateObservation("G", 44)],
    )
    resolution = reconciler.reconcile(
        [
            ticket(
                "T1",
                Quantity(pallets=1, boxes=2),
                factory="A",
                version="AV",
                group="G",
            ),
            ticket(
                "T1",
                Quantity(pallets=1, boxes=2),
                factory="B",
                version="BV",
                group="G",
            ),
        ]
    )

    assert resolution.assignments == 1
    group = resolution.group("G")
    assert group.outcomes == ((20, 24),)


def test_unpinned_specs_keep_both_joint_outcomes():
    packaging = ApprovedPackaging()
    packaging.approve("A", "I", "AV", SPEC_4_3, SPEC_6_2)
    packaging.approve("B", "I", "BV", SPEC_4_3, SPEC_6_2)

    reconciler = Reconciler(
        packaging,
        aggregates=[AggregateObservation("G", 44)],
    )
    resolution = reconciler.reconcile(
        [
            ticket(
                "A1",
                Quantity(pallets=1, boxes=2),
                factory="A",
                version="AV",
                group="G",
            ),
            ticket(
                "B1",
                Quantity(pallets=1, boxes=2),
                factory="B",
                version="BV",
                group="G",
            ),
        ]
    )

    assert set(resolution.group("G").outcomes) == {(20, 24), (24, 20)}

