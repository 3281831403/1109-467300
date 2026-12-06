"""
Tests for pinned versus derived unit entries and cross-ledger audits.

The scenario mirrors a vocabulary change where span, rod and cable used to be
length units of 2 m (every saved kilo-prefixed entry therefore equals 2000 m).
Two old ledgers each record exactly one pinned entry on overlapping name
lists, so their constraints must be solved with a single joint signature.
"""

import os

import pytest

from unyt.dimensions import length, time
from unyt.exceptions import SymbolNotFoundError
from unyt.pinned import (
    DERIVED,
    FROZEN,
    PINNED,
    Ledger,
    PinnedEntry,
    SignatureAudit,
    UnitEdition,
    adjudicate,
    check_batch_conversion,
    check_ratio_and_dimension,
    edition_from_registry,
    settle,
)
from unyt.unit_object import Unit
from unyt.unit_registry import UnitRegistry

OLD_JSON_PATH = os.sep.join(
    [os.path.dirname(__file__), "data", "old_json_registry.txt"]
)

KILO = 1000.0
OLD_SIGNED_VALUE = 2000.0


def _pins():
    return [
        PinnedEntry("kspan", OLD_SIGNED_VALUE, length),
        PinnedEntry("krod", OLD_SIGNED_VALUE, length),
        PinnedEntry("kcable", OLD_SIGNED_VALUE, length),
    ]


def _length_edition(base_value):
    return UnitEdition(
        bases={
            "span": (base_value, length),
            "rod": (base_value, length),
            "cable": (base_value, length),
        },
        pins=_pins(),
    )


def _audit():
    return SignatureAudit(
        [
            Ledger(("kspan", "krod"), 1, name="ledger-a"),
            Ledger(("krod", "kcable"), 1, name="ledger-b"),
        ]
    )


def test_ledgers_have_exactly_two_joint_assignments():
    audit = _audit()
    assignments = audit.feasible_assignments()
    assert assignments == (
        frozenset({"krod"}),
        frozenset({"kspan", "kcable"}),
    )
    for assignment in assignments:
        assert sum(name in assignment for name in ("kspan", "krod")) == 1
        assert sum(name in assignment for name in ("krod", "kcable")) == 1


def test_inconsistent_ledgers_are_rejected():
    with pytest.raises(ValueError):
        SignatureAudit(
            [
                Ledger(("kspan", "krod"), 1),
                Ledger(("krod", "kcable"), 1),
                # the two feasible joint signatures pin either krod alone or
                # kspan and kcable together, so exactly one of this pair is
                # impossible
                Ledger(("kspan", "kcable"), 1),
            ]
        ).feasible_assignments()


def test_ledger_count_must_fit_the_name_list():
    with pytest.raises(ValueError):
        Ledger(("kspan", "krod"), 3)


def test_pinned_entries_keep_signed_ratio_and_dimensions():
    edition = _length_edition(3.0)
    pin_assignment = frozenset({"krod"})
    entry = edition.resolve("krod", pin_assignment)
    assert entry.kind == PINNED
    assert entry.base_value == OLD_SIGNED_VALUE
    assert entry.dimensions == length

    derived = edition.resolve("kspan", pin_assignment)
    assert derived.kind == DERIVED
    assert derived.base_value == KILO * 3.0
    assert derived.dimensions == length


def test_derived_entries_follow_the_current_edition():
    edition = _length_edition(3.0)
    assignment = frozenset({"krod"})
    for symbol in ("kspan", "kcable"):
        entry = edition.resolve(symbol, assignment)
        assert entry.kind == DERIVED
        assert entry.base_value == 3000.0
        assert entry.dimensions == length


def test_kspan_times_krod_is_always_six_million_square_metres():
    edition = _length_edition(3.0)
    audit = _audit()
    verdict = check_ratio_and_dimension(
        edition, audit, ("kspan", "krod"), 6.0e6, length ** 2
    )
    assert verdict.accepted is True
    assert not verdict.indeterminate

    batch = check_batch_conversion(
        edition, audit, [("kspan", "krod")], "m**2"
    )
    assert batch.accepted is True
    factors = dict(batch.symbols[0][1].factors)
    assert set(factors.values()) == {6.0e6}


def test_kspan_times_kcable_is_four_or_nine_million():
    edition = _length_edition(3.0)
    audit = _audit()
    for ratio in (4.0e6, 9.0e6):
        verdict = check_ratio_and_dimension(
            edition, audit, ("kspan", "kcable"), ratio, length ** 2
        )
        assert verdict.indeterminate
        assert verdict.supporting and verdict.contradicting

    settled, pending = settle(
        edition, audit, [("kspan", "kcable")]
    )
    assert not settled
    resolutions = pending[("kspan", "kcable")]
    assert sorted(entry.base_value for entry in resolutions) == [4.0e6, 9.0e6]
    assert {entry.dimensions for entry in resolutions} == {length ** 2}


def test_dimension_change_splits_metre_square_from_metre_second():
    length_edition = _length_edition(3.0)
    time_edition = length_edition.with_bases(rod=(3.0, time))
    audit = _audit()

    square_metres = check_ratio_and_dimension(
        time_edition, audit, ("kspan", "krod"), 6.0e6, length ** 2
    )
    metre_seconds = check_ratio_and_dimension(
        time_edition, audit, ("kspan", "krod"), 6.0e6, length * time
    )

    assert square_metres.indeterminate
    assert metre_seconds.indeterminate
    assert square_metres.supporting == (frozenset({"krod"}),)
    assert metre_seconds.supporting == (frozenset({"kspan", "kcable"}),)

    # The bare number 6e6 is the same on both sides, but a target expressed
    # in square metres must not accept the metre-second assignment.
    batch = check_batch_conversion(
        time_edition, audit, [("kspan", "krod")], "m**2"
    )
    assert batch.indeterminate
    symbol_verdict = batch.symbols[0][1]
    factors = dict(symbol_verdict.factors)
    assert factors[frozenset({"krod"})] == 6.0e6
    assert factors[frozenset({"kspan", "kcable"})] is None


def test_bare_number_match_with_wrong_dimensions_is_never_accepted():
    edition = _length_edition(3.0)
    audit = _audit()
    verdict = check_ratio_and_dimension(
        edition, audit, "kcable", OLD_SIGNED_VALUE, time
    )
    assert verdict.accepted is False


def test_batch_conversion_aggregates_every_expression():
    edition = _length_edition(3.0)
    audit = _audit()
    batch = check_batch_conversion(
        edition,
        audit,
        ["kspan", "kcable"],
        "m",
    )
    assert batch.accepted is True
    assert {label for label, _ in batch.symbols} == {"kspan", "kcable"}
    for _, verdict in batch.symbols:
        assert set(dict(verdict.factors).values()) == {2000.0, 3000.0}


def test_settle_separates_warehouse_entries_from_pending_review():
    edition = _length_edition(3.0)
    audit = _audit()
    settled, pending = settle(edition, audit, ["rod", "kspan"])

    assert settled["rod"].base_value == 3.0
    assert settled["rod"].dimensions == length
    assert set(pending) == {"kspan"}
    assert sorted(entry.base_value for entry in pending["kspan"]) == [
        2000.0,
        3000.0,
    ]


def test_adjudicate_runs_a_predicate_per_assignment():
    audit = _audit()
    verdict = adjudicate(audit, lambda assignment: "krod" in assignment)
    assert verdict.indeterminate
    assert verdict.supporting == (frozenset({"krod"}),)
    assert verdict.contradicting == (frozenset({"kspan", "kcable"}),)


def test_unknown_symbol_raises():
    edition = _length_edition(3.0)
    with pytest.raises(SymbolNotFoundError):
        edition.resolve("kfurlong", frozenset())


def test_pinned_name_without_signed_entry_raises():
    edition = UnitEdition(bases={"span": (3.0, length)})
    with pytest.raises(SymbolNotFoundError):
        edition.resolve("kspan", frozenset({"kspan"}))


def test_historical_registry_is_frozen_for_old_batch_queries():
    with open(OLD_JSON_PATH) as f:
        registry = UnitRegistry.from_json(f.read())

    # Looking up a prefixed combination caches it inside the registry; the
    # frozen edition must preserve that warmed-up combination as-is.
    Unit("km", registry=registry)
    assert "km" in registry.lut

    edition = edition_from_registry(registry)
    registry.modify("m", 2.0)

    metre = edition.resolve("m")
    assert metre.kind == FROZEN
    assert metre.base_value == 1.0
    assert metre.dimensions == length

    kilometre = edition.resolve("km")
    assert kilometre.kind == FROZEN
    assert kilometre.base_value == KILO
    assert kilometre.dimensions == length


def test_frozen_historical_edition_ignores_new_edition_signatures():
    historical = UnitEdition(
        frozen={
            "span": (2.0, length),
            "rod": (2.0, length),
            "cable": (2.0, length),
            "kspan": (2000.0, length),
            "krod": (2000.0, length),
            "kcable": (2000.0, length),
        }
    )
    audit = _audit()
    for assignment in audit.feasible_assignments():
        entry = historical.resolve("krod", assignment)
        assert entry.kind == FROZEN
        assert entry.base_value == OLD_SIGNED_VALUE
        assert entry.dimensions == length
