# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""Tests for world enumeration, bounds, witnesses and overage verdicts."""

import pathlib

import pytest

from audit.engine import AuditEngine
from audit.engine import round_share
from audit.lifecycle import LifecycleLedger
from audit.schema import AuditInput
from audit.schema import MappingRecord
from audit.schema import ProcessRecord
from audit.schema import Reading
from audit.schema import Sample
from audit.schema import Window
from audit.schema import load_input
from fractions import Fraction


EXAMPLE = (
    pathlib.Path(__file__).resolve().parents[1]
    / "examples"
    / "worked_example.json"
)


def build(samples, group=("100@0.0", "200@0.0"), processes=None,
          mappings=None, emin=1, emax=2, rounding="floor", quota=None):
    if processes is None:
        processes = (ProcessRecord(100, 0.0), ProcessRecord(200, 0.0))
    if mappings is None:
        mappings = (MappingRecord("sh1", "shared"),)
    archive = AuditInput(
        page_size=4096,
        share_rounding=rounding,
        external_sharers_min=emin,
        external_sharers_max=emax,
        group=group,
        processes=processes,
        mappings=mappings,
        samples=tuple(samples),
        quota_pages=quota,
    )
    return AuditEngine(archive, LifecycleLedger.build(archive))


def stable_sample(sample_id, readings):
    return Sample(
        sample_id=sample_id,
        window=Window(0, 10),
        signed_stable=True,
        stable_window=Window(1, 9),
        readings=tuple(readings),
    )


def test_unit_fraction_pss_pins_exact_holder_count():
    engine = build([
        stable_sample("s", (
            Reading("100@0.0", "sh1", pss_pages=0.5),
            Reading("200@0.0", "sh1", pss_pages=0.5),
        ))
    ])
    worlds = engine.worlds_at(5)
    assert worlds, "a registration must exist"
    assert all(
        state.total_holders == 2
        for world in worlds
        for state in world.states.values()
    )
    bound = engine.bound_at(5)
    assert bound.low == bound.high == 1
    assert bound.billed_low == bound.billed_high == Fraction(2, 2)
    assert not bound.rounding_only
    assert "exactly 2 holders" in bound.witnesses[0]


def test_pss_denies_any_other_holder_count():
    engine = build([
        stable_sample("s", (
            Reading("100@0.0", "sh1", pss_pages=Fraction(1, 3)),
            Reading("200@0.0", "sh1", pss_pages=Fraction(1, 3)),
        ))
    ], emin=1, emax=2)
    bound = engine.bound_at(5)
    # Two observed group holders + exactly one outsider = 3 total.
    assert bound.low == bound.high == 1
    assert bound.billed_low == Fraction(2, 3)
    assert all(
        state.total_holders == 3
        for world in engine.worlds_at(5)
        for state in world.states.values()
    )


def test_without_pss_the_outsider_range_drives_the_spread():
    engine = build([
        stable_sample("s", (
            Reading("100@0.0", "sh1", rss_pages=1),
            Reading("200@0.0", "sh1", rss_pages=1),
        ))
    ], emin=1, emax=2)
    bound = engine.bound_at(5)
    # One shared physical page regardless; billed share varies 2/3..2/4.
    assert bound.low == bound.high == 1
    assert bound.billed_low == Fraction(1, 2)
    assert bound.billed_high == Fraction(2, 3)
    assert bound.rounding_only is True
    assert bound.witnesses == []


def test_private_mappings_are_distinct_physical_pages():
    engine = build([
        stable_sample("s", (
            Reading("100@0.0", "priv", uss_pages=1),
            Reading("200@0.0", "priv", uss_pages=1),
        ))
    ], mappings=(MappingRecord("priv", "private"),))
    bound = engine.bound_at(5)
    assert bound.low == bound.high == 2


def test_page_precision_keeps_both_reclaim_and_new_page_branches():
    engine = build([
        Sample(
            "s", Window(90, 100), False, None,
            readings=(Reading("100@0.0", "sh1", page_rounded_pages=1),),
        )
    ], group=("100@0.0",),
        processes=(ProcessRecord(100, 0.0),))
    branches = {
        state.branch
        for world in engine.worlds_at(95)
        for state in world.states.values()
    }
    assert branches == {"reclaim", "new_page"}
    bound = engine.bound_at(95)
    assert bound.low == 0
    assert bound.high == 1
    assert set(bound.branch_spread) == {"reclaim", "new_page"}


def test_same_registration_must_satisfy_every_holder_at_once():
    engine = build([
        stable_sample("s", (
            Reading("100@0.0", "sh1", pss_pages=0.5),
            Reading("200@0.0", "sh1", pss_pages=Fraction(1, 3)),
        ))
    ])
    # Contradictory PSS values on the same physical page -> no feasible world.
    assert engine.worlds_at(5) == [] or not engine.bound_at(5).feasible


def test_disjoint_windows_never_form_a_joint_snapshot():
    engine = build([
        Sample(
            "s", Window(70, 80), False, None,
            readings=(
                Reading("100@0.0", "sh1", pss_pages=0.5,
                        read_window=Window(71, 73)),
                Reading("200@0.0", "sh1", pss_pages=0.5,
                        read_window=Window(76, 78)),
            ),
        )
    ])
    # At t=72 only the first process is co-valid; at t=77 only the second.
    assert {att.process for att in engine.ledger.attestations_at(72)} == {
        "100@0.0"
    }
    assert {att.process for att in engine.ledger.attestations_at(77)} == {
        "200@0.0"
    }


def test_pid_reincarnation_keeps_two_separate_lifetimes():
    processes = (
        ProcessRecord(300, 0.0, exit_time=45.0),
        ProcessRecord(300, 48.0),
    )
    engine = build([
        stable_sample("old", (
            Reading("300@0.0", "sh1", pss_pages=1.0),
        )),
    ], group=("300@0.0", "300@48.0"), processes=processes)
    assert engine._alive(5) == frozenset({"300@0.0"})
    assert engine._alive(60) == frozenset({"300@48.0"})


def test_overage_verdicts_are_definite_only_when_all_worlds_agree():
    engine = build([
        stable_sample("s", (
            Reading("100@0.0", "sh1", rss_pages=1),
            Reading("200@0.0", "sh1", rss_pages=1),
        ))
    ], emin=1, emax=2, quota=1)
    bound = engine.bound_at(5)
    # Billed share spans 1/2 .. 2/3, floor -> 0 <= 1 in the low world.
    assert engine.overage_verdict(bound) in {"uncertain",
                                             "definite-within-quota"}
    tight = build([
        stable_sample("s", (
            Reading("100@0.0", "sh1", pss_pages=0.5),
            Reading("200@0.0", "sh1", pss_pages=0.5),
        ))
    ], emin=0, emax=0, quota=0)
    tight_bound = tight.bound_at(5)
    assert tight.overage_verdict(tight_bound) == "definite-overage"


def test_rounding_modes():
    value = Fraction(5, 2)
    assert round_share(value, "floor") == 2
    assert round_share(value, "ceil") == 3
    assert round_share(value, "half-up") == 3
    assert round_share(Fraction(2, 3), "half-up") == 1


def test_worked_example_end_to_end():
    archive = load_input(EXAMPLE)
    engine = AuditEngine(archive, LifecycleLedger.build(archive))
    rows = {row["instant"]: row for row in
            __import__("audit.report", fromlist=["build_report"])
            .build_report(archive)["instants"]}
    # Stable interval: 3 private pages + 2 shared physical pages.
    stable = engine.bound_at(5)
    assert stable.low == stable.high == 5
    assert stable.witnesses
    # Quarantined reclaim contributes nothing at t=55.
    pending = engine.ledger.quarantined
    assert any(item.sample_id == "s3" for item in pending)
    assert engine.bound_at(55).has_evidence is False
    assert engine.bound_at(55).rounding_only is False
    # Disjoint windows at t=72 expose only one holder's reading.
    assert rows[72]["co_valid_samples"] == ["s4"]
    # Page-precision ambiguity survives to the final instant.
    final = engine.bound_at(95)
    assert final.low == 0 and final.high == 1
