"""Tests for recomputing reports from releases with revisions and revocations.

The scenario mirrors a statistics portal recomputing a report from an older SDMX
package:

- series ``FISCAL`` has an October-start, end-year-labelled fiscal calendar: the
  quarterly observation labelled ``2024-Q1`` covers ``[2023-10-01, 2024-01-01)``;
- a later monthly release revises only its December part, explicitly declaring the
  replaced range of the original quarterly observation;
- a separate series ``NATURAL`` keeps natural calendar quarters and must not see the
  fiscal series' revision;
- a still later release revokes the monthly revision; the old quarter becomes effective
  again, while the previously checked-out snapshot stays re-queryable.
"""

import pandas as pd
import pytest

from sdmx.model.common import Key
from sdmx.model.v21 import Observation
from sdmx.revision import (
    ObservationCalendar,
    ObservationRelease,
    Replacement,
    RevisionLedger,
    read_observations,
    validate_report,
)

FISCAL = {"INDICATOR": "FISCAL"}
NATURAL = {"INDICATOR": "NATURAL"}

# True half-open boundaries of the fiscal quarter labelled 2024-Q1.
Q_START = pd.Timestamp("2023-10-01")
Q_END = pd.Timestamp("2024-01-01")
# December part of that quarter, revised by the monthly release.
DEC_START = pd.Timestamp("2023-12-01")
JAN_START = pd.Timestamp("2024-01-01")


def _obs(indicator: str, time_period: str, value: float) -> Observation:
    return Observation(
        dimension=Key(INDICATOR=indicator, TIME_PERIOD=time_period), value=value
    )


def _quarter_release() -> ObservationRelease:
    fiscal_calendar = ObservationCalendar(
        id="FY-OCT", month_start=10, year_by_end=True
    )
    # The second series of the same delivery keeps natural calendar quarters.
    natural_calendar = ObservationCalendar(id="GREG", natural_quarters=True)
    return ObservationRelease(
        release_id="R1",
        structure_version="1.0",
        observations=[
            _obs("FISCAL", "2024-Q1", 100.0),
            _obs("NATURAL", "2024-Q1", 7.0),
        ],
        calendar=fiscal_calendar,
        series_calendars=[(NATURAL, natural_calendar)],
        received_at="2024-02-01",
    )


def _monthly_revision() -> ObservationRelease:
    # The monthly delivery carries its own calendar; reporting months are natural months.
    monthly_calendar = ObservationCalendar(id="WORK-M", month_start=10)
    return ObservationRelease(
        release_id="R2",
        structure_version="1.1",
        observations=[_obs("FISCAL", "2023-12", 42.0)],
        calendar=monthly_calendar,
        revision_of="R1",
        replaces=[
            Replacement(
                series_key=FISCAL,
                interval=pd.Interval(DEC_START, JAN_START, closed="left"),
                release_id="R1",
            )
        ],
        received_at="2024-02-10",
    )


def _revocation() -> ObservationRelease:
    return ObservationRelease(
        release_id="R3",
        structure_version="1.2",
        observations=[],
        calendar=ObservationCalendar(id="WORK-M", month_start=10),
        revokes="R2",
        received_at="2024-02-20",
    )


def _ledger() -> RevisionLedger:
    return RevisionLedger([_quarter_release(), _monthly_revision(), _revocation()])


def test_calendar_resolves_fiscal_label_to_true_interval() -> None:
    calendar = ObservationCalendar(id="FY-OCT", month_start=10, year_by_end=True)
    assert calendar.interval("2024-Q1") == pd.Interval(Q_START, Q_END, closed="left")
    # Months remain natural calendar months even on an October-start fiscal calendar.
    assert calendar.interval("2023-12") == pd.Interval(
        DEC_START, JAN_START, closed="left"
    )
    # The natural-quarter series uses a different calendar and is unaffected.
    natural = ObservationCalendar(id="GREG", natural_quarters=True)
    assert natural.interval("2024-Q1") == pd.Interval(
        pd.Timestamp("2024-01-01"), pd.Timestamp("2024-04-01"), closed="left"
    )


def test_original_observation_keeps_its_own_calendar() -> None:
    # A newer monthly calendar must not be used to reinterpret the old quarter label.
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])

    report = read_observations(
        ledger, FISCAL, ("2023-10-01", "2024-01-01"), mode="intersect"
    )

    quarter_rows = report[report["TIME_PERIOD"] == "2024-Q1"]
    assert len(quarter_rows) == 1
    row = quarter_rows.iloc[0]
    assert (row["obs_start"], row["obs_end"]) == (Q_START, Q_END)
    assert (row["valid_start"], row["valid_end"]) == (
        Q_START,
        DEC_START,
    )  # December was revised away
    assert row["release_id"] == "R1"
    assert row["structure_version"] == "1.0"


def test_revision_replaces_only_declared_december_range() -> None:
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])

    report = read_observations(
        ledger, FISCAL, ("2023-10-01", "2024-01-01"), mode="intersect"
    )

    # Exactly one effective source per date segment; old and new December never coexist.
    assert report["valid_start"].is_monotonic_increasing
    boundaries = list(zip(report["valid_start"], report["valid_end"]))
    assert boundaries == [
        (Q_START, DEC_START),
        (DEC_START, JAN_START),
    ]

    december = report[report["valid_start"] == DEC_START].iloc[0]
    assert december["TIME_PERIOD"] == "2023-12"
    assert december["value"] == 42.0
    assert december["release_id"] == "R2"
    assert december["structure_version"] == "1.1"
    # The true observation boundary of the monthly observation is the December month.
    assert (december["obs_start"], december["obs_end"]) == (DEC_START, JAN_START)

    # Full key, release number and applicable structure version travel with every row.
    assert set(report["INDICATOR"]) == {"FISCAL"}
    assert set(report["release_id"]) == {"R1", "R2"}


def test_small_cross_year_window_does_not_drop_quarter() -> None:
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])

    # A small window wholly inside December still surfaces the *revised* monthly value…
    december_window = read_observations(
        ledger, FISCAL, ("2023-12-10", "2023-12-20"), mode="intersect"
    )
    assert len(december_window) == 1
    assert december_window.iloc[0]["TIME_PERIOD"] == "2023-12"
    assert december_window.iloc[0]["value"] == 42.0
    # …clipped to the requested half-open window while the obs boundary stays intact.
    assert (
        december_window.iloc[0]["valid_start"],
        december_window.iloc[0]["valid_end"],
    ) == (pd.Timestamp("2023-12-10"), pd.Timestamp("2023-12-20"))
    assert (
        december_window.iloc[0]["obs_start"],
        december_window.iloc[0]["obs_end"],
    ) == (DEC_START, JAN_START)

    # A small October window does not drop the old quarterly observation.
    october_window = read_observations(
        ledger, FISCAL, ("2023-10-10", "2023-10-20"), mode="intersect"
    )
    assert len(october_window) == 1
    assert october_window.iloc[0]["TIME_PERIOD"] == "2024-Q1"
    assert october_window.iloc[0]["value"] == 100.0


def test_contained_mode_requires_full_coverage_in_window() -> None:
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])

    # The old quarter (and its October fragment) is not fully inside this small window.
    contained = read_observations(
        ledger, FISCAL, ("2023-10-10", "2023-10-20"), mode="contained"
    )
    assert contained.empty

    # The December month fits, so the revised monthly observation is returned unclipped.
    contained_december = read_observations(
        ledger, FISCAL, ("2023-12-01", "2024-01-01"), mode="contained"
    )
    assert len(contained_december) == 1
    row = contained_december.iloc[0]
    assert (row["valid_start"], row["valid_end"]) == (DEC_START, JAN_START)


def test_revision_does_not_leak_into_other_series() -> None:
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])

    natural = read_observations(
        ledger, NATURAL, ("2024-01-01", "2024-04-01"), mode="intersect"
    )
    assert len(natural) == 1
    row = natural.iloc[0]
    assert row["INDICATOR"] == "NATURAL"
    assert row["TIME_PERIOD"] == "2024-Q1"
    assert row["value"] == 7.0
    assert row["release_id"] == "R1"
    assert (row["valid_start"], row["valid_end"]) == (
        pd.Timestamp("2024-01-01"),
        pd.Timestamp("2024-04-01"),
    )


def test_revocation_restores_old_quarter_but_snapshot_remains() -> None:
    ledger = _ledger()

    # Current report after revocation: the old quarter is effective over its full range.
    current = read_observations(
        ledger, FISCAL, ("2023-10-01", "2024-01-01"), mode="intersect"
    )
    assert len(current) == 1
    restored = current.iloc[0]
    assert restored["TIME_PERIOD"] == "2024-Q1"
    assert restored["value"] == 100.0
    assert (restored["valid_start"], restored["valid_end"]) == (Q_START, Q_END)
    assert restored["release_id"] == "R1"
    # The row carries the identifier of the revision that was revoked.
    assert restored["revocation_of"] == "R2"

    # The checked-out version at R2 remains re-queryable with the revised December value.
    snapshot = ledger.checkout("R2")
    archived = read_observations(
        snapshot, FISCAL, ("2023-10-01", "2024-01-01"), mode="intersect"
    )
    assert len(archived) == 2
    assert set(archived["release_id"]) == {"R1", "R2"}
    assert archived[archived["release_id"] == "R2"].iloc[0]["value"] == 42.0
    assert snapshot.release_ids == ("R1", "R2")
    assert ledger.release_ids == ("R1", "R2", "R3")


def test_as_of_uses_receipt_dates_not_latest_calendar() -> None:
    ledger = _ledger()

    before_revision = read_observations(
        ledger,
        FISCAL,
        ("2023-10-01", "2024-01-01"),
        mode="intersect",
        as_of="2024-02-05",
    )
    assert len(before_revision) == 1
    assert before_revision.iloc[0]["release_id"] == "R1"

    after_revision = read_observations(
        ledger,
        FISCAL,
        ("2023-10-01", "2024-01-01"),
        mode="intersect",
        as_of="2024-02-15",
    )
    assert set(after_revision["release_id"]) == {"R1", "R2"}

    # The exact receipt date is inclusive; a checkout at R1 predates the revision.
    baseline = ledger.checkout("R1")
    baseline_report = read_observations(
        baseline, FISCAL, ("2023-10-01", "2024-01-01")
    )
    assert len(baseline_report) == 1
    assert baseline_report.iloc[0]["release_id"] == "R1"
    assert baseline_report.iloc[0]["TIME_PERIOD"] == "2024-Q1"


def test_long_window_stays_segment_based() -> None:
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])

    # A multi-year window returns one row per segment, not one row per day.
    report = read_observations(
        ledger, FISCAL, ("2020-01-01", "2030-01-01"), mode="intersect"
    )
    assert len(report) == 2
    assert report["valid_start"].tolist() == [Q_START, DEC_START]
    # Coverage is expressed with actual intervals; no daily expansion.
    assert all(
        (row.valid_end - row.valid_start).days >= 31 for row in report.itertuples()
    )


def test_undeclared_overlap_is_rejected() -> None:
    bad_monthly = ObservationRelease(
        release_id="R2-BAD",
        structure_version="1.1",
        observations=[_obs("FISCAL", "2023-12", 42.0)],
        calendar=ObservationCalendar(id="WORK-M", month_start=10),
    )
    with pytest.raises(ValueError, match="overlaps active segment"):
        RevisionLedger([_quarter_release(), bad_monthly])


def test_validate_report_checks_sources_values_and_keys() -> None:
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])
    report = read_observations(
        ledger, FISCAL, ("2023-10-01", "2024-01-01"), mode="intersect"
    )

    expected = {
        ("FISCAL", "2024-Q1"): 100.0,
        ("FISCAL", "2023-12"): 42.0 + 1e-12,  # accepted apart from rounding
    }
    check = validate_report(report, expected)
    assert check.ok
    assert check.overlaps == []

    # An unexplained key in the report is flagged.
    unexpected = report.copy()
    unexpected.loc[:, "TIME_PERIOD"] = unexpected["TIME_PERIOD"].replace(
        "2023-12", "2099-12"
    )
    bad = validate_report(unexpected, expected)
    assert not bad.ok
    assert ("FISCAL", "2099-12") in bad.unexplained_keys

    # A value mismatch beyond rounding is flagged, as is a key absent from the report.
    wrong = {
        ("FISCAL", "2024-Q1"): 999.0,
        ("FISCAL", "2023-12"): 42.0,
        ("FISCAL", "2025-06"): 1.0,
    }
    mismatch = validate_report(report, wrong)
    assert mismatch.value_mismatches
    assert ("FISCAL", "2025-06") in mismatch.missing_keys


def test_validate_report_accepts_dataframe_expected() -> None:
    ledger = RevisionLedger([_quarter_release(), _monthly_revision()])
    report = read_observations(
        ledger, FISCAL, ("2023-10-01", "2024-01-01"), mode="intersect"
    )
    expected = pd.DataFrame(
        [
            {"INDICATOR": "FISCAL", "TIME_PERIOD": "2024-Q1", "value": 100.0},
            {"INDICATOR": "FISCAL", "TIME_PERIOD": "2023-12", "value": 42.0},
        ]
    )
    assert validate_report(report, expected).ok

    # A report without interval columns still supports key/value checks.
    assert validate_report(report.drop(columns=["valid_start", "valid_end"]), expected).ok


def test_ledger_rejects_duplicate_and_unknown_revocation() -> None:
    with pytest.raises(ValueError, match="Duplicate release_id"):
        RevisionLedger([_quarter_release(), _quarter_release()])

    bogus = ObservationRelease(
        release_id="RX",
        structure_version="2.0",
        observations=[],
        calendar=ObservationCalendar(id="GREG"),
        revokes="NO-SUCH",
    )
    with pytest.raises(ValueError, match="revokes unknown release"):
        RevisionLedger([_quarter_release(), bogus])
