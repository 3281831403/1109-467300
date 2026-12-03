"""Tests for the new two-version daily ET cross-check entry.

The bundled ``crosscheck_data/`` case realises the irrigation-district story:
a four-day station arc (two common days, a new-only radiation day, a
withdrawn-humidity archived-final day), a second weighted station with
registered rn fill / withdrawal cascade / range rejects, and a zero-common
station.  Additional synthetic frames pin the carry/withdrawal/weight rules.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import daily_crosscheck as dc  # noqa: E402

DATA = ROOT / "crosscheck_data"


@pytest.fixture(scope="module")
def bundled():
    table = dc.load_station_table(DATA / "station_daily.csv")
    policy = dc.load_policy(DATA / "policy.json")
    withdrawals = dc.load_withdrawals(DATA / "withdrawals.csv")
    comparison = dc.compare_withdrawal_states(table, policy, withdrawals, use_calculate_all=True)
    current = comparison["current_report"]
    current.withdrawal_compare = {
        k: v for k, v in comparison.items() if k not in ("current_report", "pre_report")
    }
    return table, policy, withdrawals, comparison, current


def _policy(**overrides):
    base = dict(
        ranges={"tmean": (-5.0, 40.0), "rh": (0.0, 100.0), "wind": (0.0, 12.0), "rn": (-2.0, 60.0)},
        approved_rn_sources=frozenset({"supplement:lab_qc"}),
        old_accepted_rn_sources=frozenset({"routine"}),
        rn_carry_max_days=1,
        station_weights={"Sx": 1.0},
        old_publication_means={},
    )
    base.update(overrides)
    return dc.Policy(**base)


def _station_frame(rows, station="Sx"):
    frame = pd.DataFrame(rows)
    frame["station_id"] = station
    frame["date"] = pd.to_datetime(frame["date"])
    for col, default in [("elevation", 100.0), ("lat", 0.4)]:
        if col not in frame.columns:
            frame[col] = default
    if "rn_source" not in frame.columns:
        frame["rn_source"] = "routine"
    else:
        frame["rn_source"] = frame["rn_source"].fillna("routine")
    base_cols = [
        "station_id", "date", "tmean", "tmax", "tmin", "rh", "wind", "rn",
        "rn_source", "rs", "elevation", "lat", "old_delivered",
    ]
    extra_cols = [c for c in frame.columns if c not in base_cols]
    return frame.reindex(columns=base_cols + extra_cols)


# ---------------------------------------------------------------------------
# Bundled narrative case
# ---------------------------------------------------------------------------


def test_bundled_common_days_are_exactly_the_first_two_for_db01(bundled):
    _, _, _, _, report = bundled
    assert report.common_dates("DB-01") == ["2026-01-05", "2026-01-06"]
    assert report.common_dates("DB-02") == ["2026-01-05", "2026-01-08"]
    assert report.station_summary.loc[
        report.station_summary["station_id"] == "DB-03", "n_common"
    ].iloc[0] == 0
    assert {z["station_id"] for z in report.zero_common_stations} == {"DB-03"}
    assert int(report.audit["comparable"].sum()) == 4


def test_clipped_zero_is_a_real_common_result(bundled):
    _, _, _, _, report = bundled
    row = report.audit[(report.audit["station_id"] == "DB-01") &
                       (report.audit["date"] == pd.Timestamp("2026-01-06"))].iloc[0]
    assert row["new_clipped"] is np.True_ or bool(row["new_clipped"])
    assert row["new_raw"] < 0
    assert row["new_value"] == 0.0
    assert np.isfinite(row["old_value"])
    pair = report.pairs[(report.pairs["station_id"] == "DB-01") &
                        (report.pairs["date"] == pd.Timestamp("2026-01-06"))].iloc[0]
    assert pair["new_value"] == 0.0
    assert pair["delta"] == pytest.approx(-pair["old_value"], abs=1e-12)
    assert pair["delta"] < 0


def test_headline_means_and_legal_weight_merge(bundled):
    _, policy, _, _, report = bundled
    summary = report.station_summary.set_index("station_id")
    assert summary.loc["DB-01", "station_mean_delta_common"] == pytest.approx(0.0828653, abs=1e-6)
    assert summary.loc["DB-02", "station_mean_delta_common"] == pytest.approx(0.1426933, abs=1e-6)
    assert report.formula_coverage["common"]["pooled_mean_delta"] == pytest.approx(0.1127793, abs=1e-6)
    weighted = report.weighted_merge["overall"]["legal_weighted_station_mean_delta"]
    assert weighted == pytest.approx(0.1067965, abs=1e-6)
    assert report.weighted_merge["station_weights_normalized"] == {
        "DB-01": pytest.approx(0.6), "DB-02": pytest.approx(0.4)
    }
    assert policy.station_weights == {"DB-01": 0.6, "DB-02": 0.4}


def test_db01_day3_is_new_only_and_day4_is_revoked(bundled):
    _, _, _, _, report = bundled
    d3 = report.audit[(report.audit["station_id"] == "DB-01") &
                      (report.audit["date"] == pd.Timestamp("2026-01-07"))].iloc[0]
    assert not bool(d3["old_eligible"]) and "missing:rh" in d3["old_reasons"]
    assert "missing:wind" in d3["old_reasons"]
    assert bool(d3["new_eligible"]) and np.isfinite(d3["new_value"])
    assert d3["pair_status"] == "new_only"

    d4 = report.audit[(report.audit["station_id"] == "DB-01") &
                      (report.audit["date"] == pd.Timestamp("2026-01-08"))].iloc[0]
    assert not bool(d4["old_eligible"])
    assert "withdrawn:rh" in d4["old_reasons"]
    assert np.isnan(d4["old_value"])
    assert d4["old_archived"] == 2.92
    assert bool(d4["new_eligible"]) and np.isfinite(d4["new_value"])
    assert d4["pair_status"] == "archived_old_without_current_basis"


def test_pair_lookup_by_original_index_retrieves_the_revoked_pair(bundled):
    _, _, _, _, report = bundled
    pair = report.pair_lookup("DB-01", "2026-01-08")
    assert pair is not None
    assert pair["pair_key"] == "DB-01|2026-01-08"
    assert pair["old_delivered"] == 2.92
    assert pair["old_delivered_source"] == "archived_report"
    assert pair["new_delivered"] == pytest.approx(2.848536, abs=1e-4)
    assert pair["current_comparable"] is False
    assert pair["paired_in_previous_print"] is True
    assert "withdrawn_measurement" in pair["exclude_reasons"]
    assert report.pair_lookup("DB-01", "1999-01-01") is None


def test_previous_print_error_provenance(bundled):
    _, policy, _, _, report = bundled
    diag = report.diagnosis
    assert diag["recorded_previous_printed_mean_diff"] == 0.03
    assert diag["recomputed_naive_mean_from_delivered_ledger"] == pytest.approx(0.0298068, abs=1e-5)
    assert diag["naive_pair_count"] == 3
    assert diag["recorded_value_reproduced_by_naive_rule"] is True
    contaminant_keys = [c["pair_key"] for c in diag["contaminating_non_comparable_pairs"]]
    assert contaminant_keys == ["DB-01|2026-01-08"]
    assert diag["correct_rule_common_mean_same_scope"] == pytest.approx(0.0828653, abs=1e-6)


def test_withdrawal_before_after_and_dplus1_cascade(bundled):
    _, _, _, comparison, current = bundled
    pre_brief = comparison["pre_withdrawal"]
    cur_brief = comparison["current"]
    db01_pre = next(s for s in pre_brief["stations"] if s["station_id"] == "DB-01")
    db01_cur = next(s for s in cur_brief["stations"] if s["station_id"] == "DB-01")
    assert db01_cur["common_dates"] == ["2026-01-05", "2026-01-06"]
    assert db01_pre["common_dates"] == ["2026-01-05", "2026-01-06", "2026-01-08"]
    assert db01_pre["station_mean_delta_common"] == pytest.approx(0.03077, abs=1e-3)
    # Restoring the withdrawn RH reproduces the archived old final and the
    # old-journal printed mean within rounding.
    pre_d4 = comparison["pre_report"].audit[
        (comparison["pre_report"].audit["station_id"] == "DB-01") &
        (comparison["pre_report"].audit["date"] == pd.Timestamp("2026-01-08"))
    ].iloc[0]
    assert pre_d4["old_value"] == pytest.approx(2.921968, abs=1e-4)
    assert db01_pre["delta_old_vs_publication"] == pytest.approx(-0.0043, abs=1e-3)
    assert db01_cur["delta_old_vs_publication"] == pytest.approx(-0.4824, abs=1e-3)

    # The D+1 row DB-02 2026-01-07 changes because D's registered supplement is
    # withdrawn: pre state carries D's 9.6 into D+1, current state has no donor.
    diff = {(d["station_id"], d["date"]): d for d in comparison["state_diff"]}
    cascade = diff[("DB-02", "2026-01-07")]
    assert "new_value" in cascade["changed_fields"]
    assert cascade["current"]["new_value"] is None or pd.isna(cascade["current"]["new_value"])
    assert cascade["pre_withdrawal"]["new_value"] == pytest.approx(2.882857, abs=1e-4)

    event = next(e for e in comparison["impact_events"]
                 if e["station_id"] == "DB-02" and e["date"] == "2026-01-06")
    assert event["rn_provenance_current"].startswith("carryforward:2026-01-05")
    assert event["rn_provenance_pre"] == "supplement:bureau_qc"
    assert "new_pt" in event["affected_results"]

    # The headline current report is the one attached to the CLI-style report.
    assert current.weighted_merge["overall"]["legal_weighted_station_mean_delta"] == \
        pytest.approx(0.1067965, abs=1e-6)


def test_formula_coverage_counts_and_reasons(bundled):
    _, _, _, _, report = bundled
    cov = report.formula_coverage
    assert cov["old"]["total_computable_station_days"] == 4
    assert cov["new"]["total_computable_station_days"] == 11
    assert cov["old"]["missing_reason_counts"]["withdrawn:rh"] == 1
    assert cov["old"]["missing_reason_counts"]["out_of_range:rh"] == 2
    assert cov["new"]["missing_reason_counts"]["rn_breakpoint_unresolved:rn"] == 1


def test_calculate_all_original_layer_is_still_used(bundled):
    _, _, _, _, report = bundled
    assert set(report.original_all) == {"DB-01", "DB-02", "DB-03"}
    for sid, frame in report.original_all.items():
        assert isinstance(frame, pd.DataFrame)
        assert "FAO-56" in frame.columns
        assert "Priestley-Taylor" in frame.columns


def test_cli_writes_report_artifacts(tmp_path):
    rc = dc.main([
        "--table", str(DATA / "station_daily.csv"),
        "--policy", str(DATA / "policy.json"),
        "--withdrawals", str(DATA / "withdrawals.csv"),
        "--outdir", str(tmp_path),
    ])
    assert rc == 0
    for name in [
        "crosscheck_report.md", "crosscheck_results.json",
        "crosscheck_common_pairs.csv", "crosscheck_daily_audit.csv",
        "crosscheck_delivered_pairs.csv", "crosscheck_station_summary.csv",
    ]:
        assert (tmp_path / name).exists()
    import json
    payload = json.loads((tmp_path / "crosscheck_results.json").read_text(encoding="utf-8"))
    assert payload["overall"]["legal_weighted_station_mean_delta"] == pytest.approx(0.1067965, abs=1e-6)


# ---------------------------------------------------------------------------
# Synthetic rule tests
# ---------------------------------------------------------------------------


def test_rn_carry_is_one_day_and_never_chains():
    table = _station_frame([
        {"date": "2026-03-01", "tmean": 15.0, "rh": 60.0, "wind": 2.0, "rn": 12.0},
        {"date": "2026-03-02", "tmean": 15.0, "rh": 60.0, "wind": 2.0, "rn": None},
        {"date": "2026-03-03", "tmean": 15.0, "rh": 60.0, "wind": 2.0, "rn": None},
    ])
    report = dc.reconcile_station_days(table, _policy(), use_calculate_all=False)
    a = report.audit.set_index("date")
    d1 = pd.Timestamp("2026-03-02")
    d2 = pd.Timestamp("2026-03-03")
    assert bool(a.loc[d1, "new_eligible"])
    assert a.loc[d1, "rn_effective"] == pytest.approx(12.0)
    assert a.loc[d1, "rn_kind"] == "carryforward"
    assert str(a.loc[d1, "rn_provenance"]).startswith("carryforward:2026-03-01")
    assert not bool(a.loc[d2, "new_eligible"])
    assert "rn_breakpoint_unresolved:rn" in a.loc[d2, "new_reasons"]
    assert a.loc[d2, "rn_kind"] == "none"
    # Day 0 is fully valid for both formulas and is the only common pair; the
    # carry day is new-only (old rejects the derived rn provenance) and D+1 is
    # unresolved for both.
    assert report.common_dates("Sx") == ["2026-03-01"]
    assert int(report.audit["comparable"].sum()) == 1
    d1_row = report.audit[(report.audit["station_id"] == "Sx") &
                          (report.audit["date"] == pd.Timestamp("2026-03-02"))].iloc[0]
    assert d1_row["pair_status"] == "new_only"


def test_withdrawn_supplement_blocks_dplus1_carry_in_current_state():
    table = _station_frame([
        {"date": "2026-03-01", "tmean": 15.0, "rh": 60.0, "wind": 2.0, "rn": 10.0},
        {"date": "2026-03-02", "tmean": 15.0, "rh": 60.0, "wind": 2.0, "rn": 11.0,
         "rn_source": "supplement:lab_qc"},
        {"date": "2026-03-03", "tmean": 15.0, "rh": 60.0, "wind": 2.0, "rn": None},
    ], station="Sy")
    ledger = pd.DataFrame([{
        "station_id": "Sy", "date": pd.Timestamp("2026-03-02"), "variable": "rn",
        "original_value": 11.0, "original_source": "supplement:lab_qc", "reason": "revoked",
    }])
    policy = _policy(station_weights={"Sy": 1.0})
    comparison = dc.compare_withdrawal_states(table, policy, ledger, use_calculate_all=False)

    cur = comparison["current_report"].audit.set_index("date")
    pre = comparison["pre_report"].audit.set_index("date")
    d, d1 = pd.Timestamp("2026-03-02"), pd.Timestamp("2026-03-03")

    # Current: D's supplement is void; D itself is back-filled from D-1 routine;
    # D+1 cannot chain D's derived fill and cannot reach D-1 (two days away).
    assert str(cur.loc[d, "rn_provenance"]).startswith("carryforward:2026-03-01")
    assert not bool(cur.loc[d1, "new_eligible"])
    assert pd.isna(cur.loc[d1, "new_value"])

    # Pre-withdrawal: D's registered supplement is a qualified donor and the
    # one-day carry reaches D+1 using D's registered measurement.
    assert pre.loc[d, "rn_kind"] == "supplement"
    assert bool(pre.loc[d1, "new_eligible"])
    assert pre.loc[d1, "rn_effective"] == pytest.approx(11.0)
    assert str(pre.loc[d1, "rn_provenance"]).startswith("carryforward:2026-03-02:supplement")


def test_weight_renormalises_over_stations_with_common_days_only():
    good = _station_frame([
        {"date": "2026-03-01", "tmean": 12.0, "rh": 70.0, "wind": 1.8, "rn": 9.0},
    ], station="S1")
    bad = _station_frame([
        {"date": "2026-03-01", "tmean": None, "rh": 70.0, "wind": 1.8, "rn": 9.0},
    ], station="S2")
    table = pd.concat([good, bad], ignore_index=True)
    policy = _policy(station_weights={"S1": 3.0, "S2": 1.0})
    report = dc.reconcile_station_days(table, policy, use_calculate_all=False)
    summary = report.station_summary.set_index("station_id")
    assert summary.loc["S1", "n_common"] == 1
    assert summary.loc["S2", "n_common"] == 0
    assert report.weighted_merge["stations_used"] == ["S1"]
    assert report.weighted_merge["station_weights_normalized"] == {"S1": 1.0}
    assert report.weighted_merge["overall"]["legal_weighted_station_mean_delta"] == \
        pytest.approx(summary.loc["S1", "station_mean_delta_common"])
    assert {z["station_id"] for z in report.zero_common_stations} == {"S2"}


def test_clipped_zero_day_alone_is_a_real_common_pair():
    table = _station_frame([
        {"date": "2026-03-01", "tmean": 11.0, "rh": 92.0, "wind": 0.8, "rn": -0.15,
         "elevation": 650.0, "lat": 0.40596},
    ], station="Sz")
    policy = _policy(station_weights={"Sz": 1.0})
    report = dc.reconcile_station_days(table, policy, use_calculate_all=False)
    assert len(report.pairs) == 1
    pair = report.pairs.iloc[0]
    assert pair["new_value"] == 0.0
    assert bool(pair["new_clipped"])
    assert np.isfinite(pair["old_value"])
    assert report.weighted_merge["overall"]["legal_weighted_station_mean_delta"] == \
        pytest.approx(pair["delta"], abs=1e-12)


def test_old_line_never_uses_reported_ea_or_humidity_fallback():
    table = _station_frame([
        {"date": "2026-03-01", "tmean": 15.0, "rh": None, "wind": 2.0, "rn": 10.0,
         "ea": 1.23},
    ], station="Se")
    policy = _policy(station_weights={"Se": 1.0})
    report = dc.reconcile_station_days(table, policy, use_calculate_all=False)
    row = report.audit.iloc[0]
    assert not bool(row["old_eligible"])
    assert "missing:rh" in row["old_reasons"]
    assert pd.isna(row["old_value"])
    # The extra caller column 'ea' is not part of the handoff contract.
    assert "ea" not in dc.REQUIRED_TABLE_COLUMNS
