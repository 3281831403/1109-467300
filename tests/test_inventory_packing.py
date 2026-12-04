"""Tests for approved packaging and signed switch boundaries."""

import pytest

from x12.inventory.packing import ApprovedPackaging, CartonSpec
from x12.inventory.switch import PackagingSwitch


def test_carton_spec_label_and_pieces():
    spec = CartonSpec.from_label("4/3")

    assert spec.pieces_per_box == 4
    assert spec.boxes_per_pallet == 3
    assert spec.pieces_per_pallet == 12
    assert spec.pieces(pallets=1, boxes=2) == 20


@pytest.mark.parametrize("pieces, boxes", [(0, 3), (4, 0), (-1, 3), (True, 3)])
def test_carton_spec_rejects_invalid_values(pieces, boxes):
    with pytest.raises(ValueError):
        CartonSpec(pieces, boxes)


def test_approve_merges_duplicate_keys():
    packaging = ApprovedPackaging()
    packaging.approve("F", "I", "V1", CartonSpec(4, 3))
    packaging.approve("F", "I", "V1", CartonSpec(6, 2))
    packaging.approve("F", "I", "V1", CartonSpec(4, 3))

    specs = packaging.specs("F", "I", "V1")

    assert len(specs) == 2
    assert CartonSpec(4, 3) in specs
    assert CartonSpec(6, 2) in specs
    assert len(packaging) == 1


def test_versions_can_be_filtered():
    packaging = ApprovedPackaging()
    packaging.approve("A", "I", "V1", CartonSpec(4, 3))
    packaging.approve("B", "J", "V2", CartonSpec(6, 2))

    assert len(list(packaging.versions(factory="A"))) == 1
    assert len(list(packaging.versions(item="J"))) == 1


def test_unknown_key_has_no_specs_and_require_raises():
    packaging = ApprovedPackaging()

    assert packaging.specs("F", "I", "V1") == ()
    with pytest.raises(KeyError):
        packaging.require("F", "I", "V1")


def test_switch_boundary_versions():
    switch = PackagingSwitch("F", "I", "OLD", "NEW", "T2")

    assert switch.version_at(0, boundary_position=1, boundary_inclusive=True) == "OLD"
    assert switch.version_at(1, boundary_position=1, boundary_inclusive=True) == "OLD"
    assert switch.version_at(2, boundary_position=1, boundary_inclusive=True) == "NEW"


def test_switch_before_arrival_puts_arrival_on_new_version():
    switch = PackagingSwitch(
        "F", "I", "OLD", "NEW", "T2", boundary_inclusive=False
    )

    assert switch.version_at(1, boundary_position=1, boundary_inclusive=False) == "NEW"


def test_ambiguous_switch_has_two_placements():
    switch = PackagingSwitch(
        "F", "I", "OLD", "NEW", "T2", boundary_inclusive=None
    )

    assert switch.placements == (True, False)


def test_switch_rejects_identical_versions():
    with pytest.raises(ValueError):
        PackagingSwitch("F", "I", "V1", "V1", "T2")
