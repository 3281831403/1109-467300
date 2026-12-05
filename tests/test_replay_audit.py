"""Audit tests for archive replay against the Logbook limiting handler.

These tests encode the audit contract:

* limiting windows run on actual processing time, never record occurrence time;
* one shared handler configuration and processing clock serve every source;
* a buffered flush shares one processing time but preserves each record's own
  occurrence time and its original submission order;
* by-template and by-vendor reports reuse the same delivery time and template;
* identical text hashed into different groups produces different outcomes;
* billing proportions have a provable report-only range and an exact archive
  value, and impossible endpoint claims get an earliest-incompatibility witness.
"""

from datetime import datetime, timedelta

import pytest

from logbook.base import ERROR
from tests.replay_audit import (
    ArchiveEntry,
    ReplayConfig,
    ReplayEngine,
    archive_proportion,
    build_flush_pair_archive,
    build_identical_text_archive,
    build_window_renewed_archive,
    earliest_incompatibility,
    report_proportion_interval,
)
from tests.replay_audit.bounds import cross_report_views, expected_templates

DAY = datetime(2026, 12, 6)
WINDOW = timedelta(seconds=20)
CONFIG = ReplayConfig(record_limit=1, record_delta=WINDOW)
GROUP = "rule-import-7"


def replay(entries, config=CONFIG):
    return ReplayEngine(config).run(entries)


def test_same_processing_time_cannot_deliver_both_buffered_records():
    # Both records reach the limiter at 00:00:05, even though the second
    # original happened at 00:00:04 and the flush preserves that time.
    entries = build_flush_pair_archive(second_processing_second=5)
    assert [entry.occurred_at for entry in entries] == [
        DAY + timedelta(seconds=0),
        DAY + timedelta(seconds=4),
    ]
    assert [entry.processing_at for entry in entries] == [
        DAY + timedelta(seconds=5),
        DAY + timedelta(seconds=5),
    ]
    assert {entry.flush_id for entry in entries} == {"flush-1"}

    result = replay(entries)

    assert result.delivered_ids == ["r1"]
    assert [entry.entry_id for entry in result.suppressions] == ["r2"]
    assert result.round_totals(entries) == {
        "total": 2,
        "delivered": 1,
        "suppressed": 1,
    }


def test_alternative_legal_processing_time_allows_both_deliveries():
    # 00:00:26 is strictly past the 20 s window opened by the first delivery
    # processed at 00:00:05, so both originals are genuinely sent.
    entries = build_flush_pair_archive(second_processing_second=26)
    result = replay(entries)

    assert [entry.flush_id for entry in entries] == [None, None]
    assert result.delivered_ids == ["r1", "r2"]
    assert result.suppressions == []
    assert result.round_totals(entries) == {
        "total": 2,
        "delivered": 2,
        "suppressed": 0,
    }
    assert [delivery.processing_at for delivery in result.deliveries] == [
        DAY + timedelta(seconds=5),
        DAY + timedelta(seconds=26),
    ]


def test_window_boundary_is_strict_at_exactly_twenty_seconds():
    # A second record processed exactly at 00:00:25 stays inside the window
    # (now <= last + delta) and is suppressed; one microsecond later delivers.
    boundary = build_flush_pair_archive(second_processing_second=25)
    assert replay(boundary).delivered_ids == ["r1"]

    reopened = build_flush_pair_archive(second_processing_second=25)
    late_entry = ArchiveEntry(
        entry_id="r2",
        source=reopened[1].source,
        channel=reopened[1].channel,
        level=reopened[1].level,
        filename=reopened[1].filename,
        lineno=reopened[1].lineno,
        message=reopened[1].message,
        group=reopened[1].group,
        occurred_at=reopened[1].occurred_at,
        processing_at=DAY + timedelta(seconds=25, microseconds=1),
        flush_id=reopened[1].flush_id,
    )
    assert replay([reopened[0], late_entry]).delivered_ids == ["r1", "r2"]


def test_decisions_ignore_occurrence_time_inside_its_licence_interval():
    entries = build_flush_pair_archive(second_processing_second=5)
    engine = ReplayEngine(CONFIG)

    assert engine.occurrence_time_invariant_holds(entries)
    # Sanity: the same run still suppresses the second record.
    assert replay(entries).delivered_ids == ["r1"]


def test_renewed_window_uses_processing_time_not_occurrence_time():
    # The second original occurs only nine seconds after the first but is
    # processed 21 seconds later, so it starts a fresh limiting round.
    entries = build_window_renewed_archive()
    result = replay(entries)

    assert result.delivered_ids == ["w1", "w2"]
    assert result.deliveries[1].occurred_at == DAY + timedelta(seconds=9)
    assert result.deliveries[1].processing_at == DAY + timedelta(seconds=26)


def test_buffered_flush_preserves_occurrence_times_and_submission_order():
    entries = build_flush_pair_archive(second_processing_second=5)
    result = replay(entries)

    delivered = result.deliveries[0]
    suppressed = result.suppressions[0]
    assert delivered.occurred_at == DAY
    assert suppressed.occurred_at == DAY + timedelta(seconds=4)
    # Both limiter checks read the single flush processing time.
    assert delivered.processing_at == suppressed.processing_at
    assert [entry.flush_id for entry in entries] == ["flush-1", "flush-1"]
    assert [decision[0] for decision in result.decisions] == ["r1", "r2"]


def test_by_template_and_by_vendor_reports_share_one_ledger():
    entries = build_flush_pair_archive(second_processing_second=26)
    result = replay(entries)
    views = cross_report_views(result)
    templates = expected_templates(entries)

    assert views["by_template"] == views["by_vendor"]
    for delivery in result.deliveries:
        assert views["by_template"][delivery.entry_id] == (
            delivery.processing_at,
            templates[delivery.entry_id],
        )
    # The same second record cannot take a different template in either report.
    second = next(item for item in result.deliveries if item.entry_id == "r2")
    assert views["by_template"]["r2"] == views["by_vendor"]["r2"]
    assert second.template == "import-rule-template"


def test_identical_text_in_different_hash_groups_delivers_separately():
    entries = build_identical_text_archive()
    assert entries[0].message == entries[1].message
    assert entries[0].group != entries[1].group

    result = replay(entries)

    assert result.delivered_ids == ["t1", "t2"]
    assert {delivery.template for delivery in result.deliveries} == {
        "import-rule-template",
        "vendor-template",
    }


def test_identical_text_merged_into_one_group_is_limited():
    # Control case: if the hash rule collapsed the same text into one group,
    # the shared one-per-round quota would suppress the second record.
    entries = build_identical_text_archive()
    merged = [
        ArchiveEntry(
            entry_id=entry.entry_id,
            source=entry.source,
            channel="merged",
            level=entry.level,
            filename=entry.filename,
            lineno=entry.lineno,
            message=entry.message,
            group="merged",
            occurred_at=entry.occurred_at,
            processing_at=entry.processing_at,
            flush_id=entry.flush_id,
        )
        for entry in entries
    ]

    assert replay(merged).delivered_ids == ["t1"]


def test_report_proportion_range_brackets_exact_archive_share():
    entries = _three_same_group_then_two_other()
    result = replay(entries)
    interval = report_proportion_interval(result, entries, GROUP)

    assert interval["total_failures"] == 5
    assert interval["delivered_for_group"] == 1
    assert interval["suppressed_total"] == 2
    assert interval["low"] == pytest.approx(1 / 5)
    assert interval["high"] == pytest.approx(3 / 5)
    assert interval["exact_archive"] == pytest.approx(3 / 5)
    assert interval["low"] <= interval["exact_archive"] <= interval["high"]
    assert archive_proportion(entries, GROUP) == pytest.approx(3 / 5)


def test_report_only_data_cannot_identify_the_archive_proportion():
    # Two archives produce identical delivered mail bodies and round totals
    # while the true import-rule share differs, which is exactly the ambiguity
    # billing must resolve against the local archive rather than the report.
    first = _three_same_group_then_two_other()
    second = _one_same_group_four_other()

    first_result = replay(first)
    second_result = replay(second)
    assert len(first_result.deliveries) == 3
    assert [delivery.message for delivery in first_result.deliveries] == [
        delivery.message for delivery in second_result.deliveries
    ]
    assert first_result.round_totals(first) == second_result.round_totals(second)
    assert archive_proportion(first, GROUP) == pytest.approx(3 / 5)
    assert archive_proportion(second, GROUP) == pytest.approx(1 / 5)
    first_interval = report_proportion_interval(first_result, first, GROUP)
    second_interval = report_proportion_interval(second_result, second, GROUP)
    assert (first_interval["low"], first_interval["high"]) == (
        second_interval["low"],
        second_interval["high"],
    )


def test_impossible_second_delivery_returns_earliest_incompatibility():
    entries = build_flush_pair_archive(second_processing_second=5)
    intervals = {
        entry.entry_id: (entry.processing_at, entry.processing_at) for entry in entries
    }
    # Claiming both records were delivered cannot be replayed legally.
    witness = earliest_incompatibility(entries, intervals, [True, True], CONFIG)

    assert witness is not None
    assert witness.index == 1
    assert witness.common_total == 2
    assert witness.common_delivered == 1
    assert witness.originals == ["r1", "r2"]


def test_legal_interval_assignment_reproduces_the_two_delivery_claim():
    entries = build_flush_pair_archive(second_processing_second=26)
    intervals = {
        "r1": (DAY + timedelta(seconds=5), DAY + timedelta(seconds=5)),
        "r2": (DAY + timedelta(seconds=5), DAY + timedelta(seconds=30)),
    }

    assert earliest_incompatibility(entries, intervals, [True, True], CONFIG) is None


def test_witness_is_earliest_shared_count_with_originals():
    entries = build_flush_pair_archive(second_processing_second=5)
    tight = {
        entry.entry_id: (entry.processing_at, entry.processing_at) for entry in entries
    }
    witness = earliest_incompatibility(entries, tight, [True, True], CONFIG)

    assert witness.originals[-1] == "r2"
    assert "r2" in witness.reason
    assert witness.common_delivered == 1


def _three_same_group_then_two_other():
    make = entry_factory()
    return [
        make("g1", GROUP, 0, 5),
        make("g2", GROUP, 1, 5),
        make("g3", GROUP, 2, 5),
        make("o1", "other-rule", 3, 5),
        make("o2", "other-rule", 4, 26),
    ]


def _one_same_group_four_other():
    make = entry_factory()
    return [
        make("g1", GROUP, 0, 5),
        make("o1", "other-rule", 1, 5),
        make("o2", "other-rule", 2, 5),
        make("o3", "other-rule", 3, 5),
        make("o4", "other-rule", 4, 26),
    ]


def entry_factory():
    def make(entry_id, group, occurred_second, processing_second):
        return ArchiveEntry(
            entry_id=entry_id,
            source=f"source-{entry_id}",
            channel=group,
            level=ERROR,
            filename="ingest/importer.py",
            lineno=12,
            message="shared failure text",
            group=group,
            occurred_at=DAY + timedelta(seconds=occurred_second),
            processing_at=DAY + timedelta(seconds=processing_second),
        )

    return make
