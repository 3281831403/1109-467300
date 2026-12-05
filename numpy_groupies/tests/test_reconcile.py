"""Re-opening an old summary: the identity evidence behind two daily reports.

The scenario is the pages P and Q of the intake:

- page P carries a read nan at 10s, an item X somewhere between 11 and 19s,
  and a valid 7 at 20s;
- page Q carries an item Y at 18s, the 20s item again (same source as the
  one on P), and a valid 8 at 30s;
- the new window splits at 15s, the later bucket starting at the boundary;
- the intake's received counts per window can only be (1, 3), (2, 3) or
  (1, 4) - never (2, 4).

The tests pin every rule: same-source positions are one event with one
actual time, equal integers or nans never imply identity on their own, an
ambiguous link allows both readings, pinning X at 12s rules the X/Y merge
out and leaves (2, 3), and an unaddressed original keeps its own
provenance instead of becoming a fourth bucket item.
"""

import math

import pytest

import numpy_groupies as npg
from numpy_groupies.reconcile import (
    IdentityLink,
    SourceRecord,
    WindowScheme,
    compare_reports,
    feasible_reports,
    reopen_summary,
)

NAN = math.nan
P, Q = "P", "Q"
BOUNDARY = 15.0
BUCKETS = ("before_15", "from_15")


def _window_scheme() -> WindowScheme:
    return WindowScheme(boundary=BOUNDARY, buckets=BUCKETS)


def _old_records() -> list[SourceRecord]:
    """The six source positions before X's actual time is known."""
    return [
        SourceRecord(P, 0, order=0, observed=NAN, nan_read=True, time_window=(10.0, 10.0),
                     actual_time=10.0, label="nan@10"),
        SourceRecord(P, 1, order=1, observed=None, time_window=(11.0, 19.0), label="X"),
        SourceRecord(P, 2, order=2, observed=7.0, last_valid=7.0, time_window=(20.0, 20.0),
                     actual_time=20.0, label="7"),
        SourceRecord(Q, 0, order=0, observed=None, time_window=(18.0, 18.0), actual_time=18.0,
                     label="Y"),
        SourceRecord(Q, 1, order=1, observed=7.0, last_valid=7.0, time_window=(20.0, 20.0),
                     actual_time=20.0, label="7-again"),
        SourceRecord(Q, 2, order=2, observed=8.0, last_valid=8.0, time_window=(30.0, 30.0),
                     actual_time=30.0, label="8"),
    ]


def _old_links() -> list[IdentityLink]:
    """The signed evidence of the old summary: one same link, one ambiguous."""
    return [
        IdentityLink(frozenset({(P, 2), (Q, 1)}), "same", "ledger cross-reference: both cite original 7"),
        IdentityLink(frozenset({(P, 1), (Q, 0)}), "ambiguous", "X and Y could be one item or two"),
    ]


def _counts_pairs(reports):
    return {tuple(report.counts[bucket] for bucket in BUCKETS) for report in reports}


# ---------------------------------------------------------------------------
# the frozen old summary


def test_reopen_summary_builds_a_frozen_case():
    case = reopen_summary(_old_records(), _old_links())
    assert case.positions == tuple(record.position for record in _old_records())
    # the case is frozen: later evidence is a new object, never an edit
    with pytest.raises(AttributeError):
        case.links = ()  # type: ignore[misc]


def test_equal_values_never_imply_identity_without_a_link():
    """The two 7s are one item only because the link says so.

    Records carrying equal integers, and the read nan, stay separate
    positions unless an explicit identity link relates them.
    """
    records = _old_records()
    no_links = reopen_summary(records, links=[])
    partitions = no_links.partitions()
    assert len(partitions) == 1
    groups = partitions[0].groups
    assert frozenset({(P, 2)}) in groups and frozenset({(Q, 1)}) in groups
    # the read nan is a position of its own with its own provenance
    assert no_links.record((P, 0)).nan_read is True


def test_read_nan_must_be_declared_so_its_provenance_is_kept():
    with pytest.raises(ValueError, match="nan_read=True"):
        SourceRecord(P, 0, order=0, observed=NAN, time_window=(10.0, 10.0))
    nan_record = SourceRecord(P, 0, order=0, observed=NAN, nan_read=True, time_window=(10.0, 10.0))
    assert nan_record.nan_read is True


def test_same_link_requires_one_actual_time_and_intersecting_windows():
    records = _old_records()
    bad_window = SourceRecord(Q, 1, order=1, observed=7.0, time_window=(21.0, 22.0))
    swapped = [bad_window if record.position == (Q, 1) else record for record in records]
    with pytest.raises(ValueError, match="windows do not intersect"):
        reopen_summary(swapped, _old_links())

    bad_time = SourceRecord(Q, 1, order=1, observed=7.0, time_window=(20.0, 21.0), actual_time=21.0)
    swapped = [bad_time if record.position == (Q, 1) else record for record in records]
    with pytest.raises(ValueError, match="pinned times disagree"):
        reopen_summary(swapped, _old_links())


def test_distinct_evidence_forbids_the_merge_even_transitively():
    records = _old_records()
    links = [
        *_old_links(),
        IdentityLink(frozenset({(P, 1), (Q, 0)}), "distinct", "two separate intake slips"),
    ]
    case = reopen_summary(records, links)
    groups = case.partitions()[0].groups
    assert frozenset({(P, 1)}) in groups and frozenset({(Q, 0)}) in groups

    # a same link contradicting the distinct one is refused up front
    contradictory = [
        IdentityLink(frozenset({(P, 1), (Q, 0)}), "same", "a mistaken later claim"),
        IdentityLink(frozenset({(P, 1), (Q, 0)}), "distinct", "two separate intake slips"),
    ]
    with pytest.raises(ValueError, match="distinct evidence contradicted"):
        reopen_summary(records, contradictory)


def test_link_needs_a_stated_basis_and_known_positions():
    with pytest.raises(ValueError, match="stated basis"):
        IdentityLink(frozenset({(P, 1), (Q, 0)}), "same", "  ")
    with pytest.raises(ValueError, match="unknown positions"):
        reopen_summary(
            _old_records(),
            [IdentityLink(frozenset({(P, 1), (Q, 9)}), "same", "cites a slot that is not in the intake")],
        )


# ---------------------------------------------------------------------------
# the partitions the ambiguous evidence allows


def test_old_evidence_allows_two_identity_partitions():
    case = reopen_summary(_old_records(), _old_links())
    partitions = case.partitions()
    assert len(partitions) == 2
    seven = frozenset({(P, 2), (Q, 1)})
    for partition in partitions:
        # the signed same link holds in every reading
        assert seven in partition.groups
    split, merged = sorted(partitions, key=lambda item: len(item.merged_ambiguous))
    assert frozenset({(P, 1)}) in split.groups and frozenset({(Q, 0)}) in split.groups
    assert frozenset({(P, 1), (Q, 0)}) in merged.groups


def test_same_source_positions_form_one_event_with_one_time():
    case = reopen_summary(_old_records(), _old_links())
    partition = case.partitions()[0]
    event = next(item for item in case.events(partition) if item.positions == frozenset({(P, 2), (Q, 1)}))
    assert event.actual_time == 20.0
    assert event.valid_value == 7.0
    assert event.positions == frozenset({(P, 2), (Q, 1)})


# ---------------------------------------------------------------------------
# the bucket reports that can hold at the same time as the evidence


def test_feasible_counts_are_only_the_three_allowed_pairs():
    case = reopen_summary(_old_records(), _old_links())
    reports = feasible_reports(case, _window_scheme())
    pairs = _counts_pairs(reports)
    assert pairs == {(1, 3), (2, 3), (1, 4)}
    assert (2, 4) not in pairs


def test_no_report_claims_more_originals_than_the_intake_has():
    case = reopen_summary(_old_records(), _old_links())
    reports = feasible_reports(case, _window_scheme())
    for report in reports:
        assert sum(report.counts.values()) <= 5
        # merging removes an item, it never creates one
        assert len(report.placements) == sum(report.counts.values())


def test_received_counts_select_the_reports_that_match():
    case = reopen_summary(_old_records(), _old_links())
    reports = feasible_reports(case, _window_scheme(), received={BUCKETS[0]: 2, BUCKETS[1]: 3})
    assert reports and all(report.counts_match for report in reports)
    # (2, 4) is impossible evidence: no report can hold at the same time as it
    impossible = feasible_reports(case, _window_scheme(), received={BUCKETS[0]: 2, BUCKETS[1]: 4})
    assert impossible == ()


def test_reports_keep_first_value_and_last_valid_value_on_true_order():
    case = reopen_summary(_pinned_records(), _old_links())
    report = feasible_reports(case, _window_scheme())[0]

    before, after = BUCKETS
    # the earlier bucket opens with the really-read nan, whose position is kept
    assert math.isnan(report.first[before])
    assert report.first_positions[before] == ((P, 0),)
    # nothing in that bucket is a valid value
    assert report.last_valid[before] is None

    # the later bucket opens on Y in original order; Y carries no read value,
    # while the last valid value is the 8 at 30s
    assert report.first[after] is None
    assert report.first_positions[after] == ((Q, 0),)
    assert report.last_valid[after] == 8.0
    assert report.last_valid_positions[after] == ((Q, 2),)

    # the merged same-source event keeps 7 as its value and both positions
    seven = next(event for event in report.events if event.positions == frozenset({(P, 2), (Q, 1)}))
    assert seven.valid_value == 7.0
    # the read nan is reported with the position it was really read at
    assert report.read_nans == ((P, 0),)


def test_window_boundary_is_right_inclusive():
    scheme = _window_scheme()
    assert scheme.bucket_of(BOUNDARY) == BUCKETS[1]
    assert scheme.bucket_of(BOUNDARY - 0.1) == BUCKETS[0]
    assert scheme.feasible_buckets((14.0, 16.0)) == BUCKETS


# ---------------------------------------------------------------------------
# pinning X at 12s: the later evidence


def _pinned_records():
    return [
        record
        if record.position != (P, 1)
        else SourceRecord(P, 1, order=1, observed=None, time_window=(11.0, 19.0), actual_time=12.0,
                          label="X")
        for record in _old_records()
    ]


def test_pinning_x_at_12_rules_out_the_xy_merge():
    case = reopen_summary(_pinned_records(), _old_links())
    partitions = case.partitions()
    assert len(partitions) == 1
    groups = partitions[0].groups
    assert frozenset({(P, 1)}) in groups and frozenset({(Q, 0)}) in groups


def test_pinned_case_gives_two_three_and_only_that_pair():
    case = reopen_summary(_pinned_records(), _old_links())
    reports = feasible_reports(case, _window_scheme())
    assert _counts_pairs(reports) == {(2, 3)}
    for report in reports:
        assert report.counts == {BUCKETS[0]: 2, BUCKETS[1]: 3}
        x_event = next(event for event in report.events if event.positions == frozenset({(P, 1)}))
        y_event = next(event for event in report.events if event.positions == frozenset({(Q, 0)}))
        assert dict(report.placements)[x_event.positions] == BUCKETS[0]
        assert dict(report.placements)[y_event.positions] == BUCKETS[1]


def test_later_case_does_not_edit_the_old_summary():
    old_case = reopen_summary(_old_records(), _old_links())
    new_case = reopen_summary(_pinned_records(), _old_links())
    assert len(old_case.partitions()) == 2  # the old ambiguity is still queryable
    assert len(new_case.partitions()) == 1
    old_x = old_case.record((P, 1))
    assert old_x.actual_time is None


def test_discrepancy_between_old_and_new_table_is_located_by_layer():
    old_case = reopen_summary(_old_records(), _old_links())
    new_case = reopen_summary(_pinned_records(), _old_links())
    old_report = next(
        report
        for report in feasible_reports(old_case, _window_scheme())
        if frozenset({(P, 1), (Q, 0)}) in dict(report.placements)
    )
    new_report = feasible_reports(new_case, _window_scheme())[0]
    discrepancies = compare_reports(old_report, new_report)
    assert any(item.kind == "identity" for item in discrepancies)
    assert all(item.kind != "time" for item in discrepancies)  # X was unpinned, not re-pinned


def test_window_layer_discrepancy_when_identity_and_time_hold():
    case = reopen_summary(_pinned_records(), _old_links())
    old_scheme = WindowScheme(boundary=10.0, buckets=BUCKETS)
    new_scheme = _window_scheme()
    old_report = feasible_reports(case, old_scheme)[0]
    new_report = feasible_reports(case, new_scheme)[0]
    discrepancies = compare_reports(old_report, new_report)
    assert any(item.kind == "window" for item in discrepancies)
    assert all(item.kind != "identity" for item in discrepancies)


# ---------------------------------------------------------------------------
# unaddressed originals keep their own provenance


def _records_with_unaddressed():
    records = _pinned_records()
    records.append(
        SourceRecord(Q, 3, order=3, observed=None, time_window=(25.0, 28.0), addressed=False, label="pending")
    )
    return records


def test_unaddressed_original_keeps_its_provenance_and_stays_out_of_buckets():
    case = reopen_summary(_records_with_unaddressed(), _old_links())
    assert case.unaddressed == ((Q, 3),)
    reports = feasible_reports(case, _window_scheme())
    for report in reports:
        assert report.unaddressed == ((Q, 3),)
        assert report.counts == {BUCKETS[0]: 2, BUCKETS[1]: 3}
        assert all((Q, 3) not in group for group, _ in report.placements)


def test_unaddressed_original_cannot_enter_an_identity_link():
    with pytest.raises(ValueError, match="unaddressed originals"):
        reopen_summary(
            _records_with_unaddressed(),
            [
                *_old_links(),
                IdentityLink(frozenset({(Q, 3), (Q, 2)}), "same", "a guess before the original is addressed"),
            ],
        )


def test_public_names_are_exported_from_the_package():
    for name in (
        "SourceRecord",
        "IdentityLink",
        "ReconciliationCase",
        "WindowScheme",
        "BucketReport",
        "CanonicalEvent",
        "IdentityPartition",
        "Discrepancy",
        "reopen_summary",
        "feasible_reports",
        "compare_reports",
    ):
        assert hasattr(npg, name)
