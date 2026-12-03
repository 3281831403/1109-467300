"""Scenarios from the oven-batch reporting spec."""

import quantities as pq
import pytest

from oven_report import (
    ABSOLUTE,
    LEFT,
    RELATIVE,
    RIGHT,
    Batch,
    ConfirmBoundary,
    RegisterDevice,
    RegisterSample,
    ReportStore,
    Retract,
    Sample,
    SetZero,
    ZeroEpoch,
)

SETPOINT = 20 * pq.degC
UNIT = "degC*min"


def area(report, device_id, unit=UNIT):
    return float(report.devices[device_id].total_area.rescale(unit).magnitude)


def absolute_batch():
    """Device A: absolute logger, 18 degC -> 24 degC over 600 s."""
    batch = Batch("batch-A")
    batch.apply(RegisterDevice("A", ABSOLUTE))
    batch.apply(RegisterSample(Sample("a0", "A", 0 * pq.s, 18 * pq.degC)))
    batch.apply(RegisterSample(Sample("a1", "A", 600 * pq.s, 24 * pq.degC)))
    return batch


def relative_batch():
    """Device B: same physical ramp as deviations in degF around a 20 degC zero."""
    batch = Batch("batch-B")
    batch.apply(RegisterDevice("B", RELATIVE))
    batch.apply(SetZero(ZeroEpoch("zb0", "B", 0 * pq.s, 20 * pq.degC)))
    batch.apply(RegisterSample(Sample("b0", "B", 0 * pq.s, -3.6 * pq.degF)))
    batch.apply(RegisterSample(Sample("b1", "B", 600 * pq.s, 7.2 * pq.degF)))
    return batch


def switch_batch():
    """Device C: relative logger with a calibration switch at t=300 s.

    19 degC (t=0) -> 19.5 degC (t=200) under the old zero, switch at t=300,
    22.5 degC (t=400) -> 23 degC (t=600) under the new zero.
    """
    batch = Batch("batch-C")
    batch.apply(RegisterDevice("C", RELATIVE))
    batch.apply(SetZero(ZeroEpoch("zc1", "C", 0 * pq.s, 20 * pq.degC)))
    batch.apply(RegisterSample(Sample("c0", "C", 0 * pq.s, -1.8 * pq.degF)))
    batch.apply(RegisterSample(Sample("c1", "C", 200 * pq.s, -0.9 * pq.degF)))
    batch.apply(SetZero(ZeroEpoch("zc2", "C", 300 * pq.s, 22 * pq.degC)))
    batch.apply(RegisterSample(Sample("c2", "C", 400 * pq.s, 0.9 * pq.degF)))
    batch.apply(RegisterSample(Sample("c3", "C", 600 * pq.s, 1.8 * pq.degF)))
    return batch


# -- absolute logger, partial exceedance ---------------------------------------


def test_absolute_ramp_integrates_only_the_exceeded_part():
    report = absolute_batch().query(0 * pq.s, 600 * pq.s, SETPOINT)
    # crosses 20 degC at t=200; triangle 4 degC x 400 s / 2 = 800 s*degC
    assert area(report, "A") == pytest.approx(800.0 / 60.0)
    assert area(report, "A", "s*degC") == pytest.approx(800.0)
    assert report.devices["A"].covered_seconds == pytest.approx(600.0)
    assert report.devices["A"].unknown_seconds == pytest.approx(0.0)


def test_subwindow_before_crossing_has_zero_area():
    report = absolute_batch().query(0 * pq.s, 200 * pq.s, SETPOINT)
    assert area(report, "A") == pytest.approx(0.0)
    assert report.devices["A"].covered_seconds == pytest.approx(200.0)


def test_subwindow_clips_the_ramp_linearly():
    report = absolute_batch().query(100 * pq.s, 400 * pq.s, SETPOINT)
    # 19 degC -> 22 degC, crosses at t=200; triangle 2 degC x 200 s / 2
    assert area(report, "A", "s*degC") == pytest.approx(200.0)


def test_window_beyond_samples_is_not_extrapolated():
    report = absolute_batch().query(0 * pq.s, 1000 * pq.s, SETPOINT)
    assert area(report, "A", "s*degC") == pytest.approx(800.0)
    assert report.devices["A"].covered_seconds == pytest.approx(600.0)
    assert report.devices["A"].unknown_seconds == pytest.approx(400.0)
    gaps = [s for s in report.devices["A"].segments if s.kind == "gap"]
    assert [g.reason for g in gaps] == ["no-samples"]


def test_report_unit_is_the_chosen_difference_times_time_unit():
    report = absolute_batch().query(0, 600, SETPOINT, report_unit="degF*min")
    assert area(report, "A", "degF*min") == pytest.approx(800.0 * 1.8 / 60.0)
    report_h = absolute_batch().query(0, 600, SETPOINT, report_unit="degC*h")
    assert area(report_h, "A", "degC*h") == pytest.approx(800.0 / 3600.0)


# -- relative logger reads back to the same result ------------------------------


def test_relative_deviations_in_fahrenheit_match_absolute_logger():
    both = Batch("batch-AB")
    both.apply(RegisterDevice("A", ABSOLUTE))
    both.apply(RegisterSample(Sample("a0", "A", 0, 18 * pq.degC)))
    both.apply(RegisterSample(Sample("a1", "A", 600, 24 * pq.degC)))
    both.apply(RegisterDevice("B", RELATIVE))
    both.apply(SetZero(ZeroEpoch("zb0", "B", 0, 20 * pq.degC)))
    both.apply(RegisterSample(Sample("b0", "B", 0, -3.6 * pq.degF)))
    both.apply(RegisterSample(Sample("b1", "B", 600, 7.2 * pq.degF)))
    report = both.query(0, 600, SETPOINT)
    assert area(report, "B", "s*degC") == pytest.approx(800.0)
    assert area(report, "A") == pytest.approx(area(report, "B"))


# -- calibration switch without boundary values ---------------------------------


def test_switch_without_boundaries_is_not_joined_into_a_ramp():
    report = switch_batch().query(0, 600, SETPOINT)
    segs = report.devices["C"].segments
    kinds = [(s.kind, s.reason) for s in segs]
    assert kinds == [
        ("ramp", None),                                  # 0-200 s, below setpoint
        ("gap", "missing-left-boundary:zc2"),            # 200-300 s
        ("gap", "missing-right-boundary:zc2"),           # 300-400 s
        ("ramp", None),                                  # 400-600 s, exceeded
    ]
    # only the genuinely exceeded tail integrates: (2.5 + 3.0)/2 x 200 s
    assert area(report, "C", "s*degC") == pytest.approx(550.0)
    assert report.devices["C"].covered_seconds == pytest.approx(400.0)
    assert report.devices["C"].unknown_seconds == pytest.approx(200.0)


def test_subintervals_requeryable_by_original_sampling():
    batch = switch_batch()
    before = batch.query(0, 200, SETPOINT)       # known not exceeded
    assert area(before, "C") == pytest.approx(0.0)
    assert before.devices["C"].covered_seconds == pytest.approx(200.0)
    gap = batch.query(200, 400, SETPOINT)        # break point, no basis
    assert gap.devices["C"].unknown_seconds == pytest.approx(200.0)
    assert area(gap, "C") == pytest.approx(0.0)
    after = batch.query(400, 600, SETPOINT)      # genuinely exceeded
    assert area(after, "C", "s*degC") == pytest.approx(550.0)
    ramp = [s for s in after.devices["C"].segments if s.kind == "ramp"][0]
    assert set(ramp.inputs) == {"c2", "c3", "zc2"}
    assert batch.observation("c2").value == 0.9 * pq.degF


# -- corrections: confirm right side, then retract the left side ----------------


def corrected_batch():
    batch = switch_batch()
    batch.sign()                                   # v6: signed original
    v_signed = batch.version
    v_right = batch.apply(                         # right side confirmed first
        ConfirmBoundary("C", "zc2", RIGHT, 21 * pq.degC)
    )
    v_left = batch.apply(                          # then the left side
        ConfirmBoundary("C", "zc2", LEFT, 19.8 * pq.degC)
    )
    v_retracted = batch.apply(Retract("C", "zc2@left"))  # left withdrawn again
    return batch, v_signed, v_right, v_left, v_retracted


def test_correction_sequence_areas_and_coverage():
    batch, v_signed, v_right, v_left, v_retracted = corrected_batch()
    base = batch.query(0, 600, SETPOINT, version=v_signed)
    assert area(base, "C", "s*degC") == pytest.approx(550.0)
    assert base.devices["C"].unknown_seconds == pytest.approx(200.0)

    right = batch.query(0, 600, SETPOINT, version=v_right)
    # right interval 21 -> 22.5 degC over 100 s: (1 + 2.5)/2 x 100
    assert area(right, "C", "s*degC") == pytest.approx(725.0)
    assert right.devices["C"].unknown_seconds == pytest.approx(100.0)

    both = batch.query(0, 600, SETPOINT, version=v_left)
    # left interval 19.5 -> 19.8 degC stays below the setpoint: area unchanged
    assert area(both, "C", "s*degC") == pytest.approx(725.0)
    assert both.devices["C"].covered_seconds == pytest.approx(600.0)
    assert both.devices["C"].unknown_seconds == pytest.approx(0.0)

    retracted = batch.query(0, 600, SETPOINT, version=v_retracted)
    assert area(retracted, "C", "s*degC") == pytest.approx(725.0)
    assert retracted.devices["C"].unknown_seconds == pytest.approx(100.0)


def test_diff_attributes_changes_to_dependent_segments_only():
    batch, v_signed, v_right, v_left, v_retracted = corrected_batch()

    diff = batch.diff(v_signed, v_right, 0, 600, SETPOINT)
    device = diff.devices["C"]
    assert device.affected_inputs == frozenset({"zc2@right"})
    assert float(device.area_delta.rescale("s*degC").magnitude) == pytest.approx(175.0)
    assert device.covered_delta == pytest.approx(100.0)
    assert device.unknown_delta == pytest.approx(-100.0)
    assert {s.kind for s in device.changed_segments} == {"ramp"}
    assert {s.reason for s in device.removed_segments} == {
        "missing-right-boundary:zc2"
    }
    assert device.unchanged_ok

    diff = batch.diff(v_right, v_left, 0, 600, SETPOINT)
    device = diff.devices["C"]
    assert device.affected_inputs == frozenset({"zc2@left"})
    assert float(device.area_delta.rescale("s*degC").magnitude) == pytest.approx(0.0)
    assert device.covered_delta == pytest.approx(100.0)
    assert device.unchanged_ok

    diff = batch.diff(v_left, v_retracted, 0, 600, SETPOINT)
    device = diff.devices["C"]
    assert device.affected_inputs == frozenset({"zc2@left"})
    assert float(device.area_delta.rescale("s*degC").magnitude) == pytest.approx(0.0)
    assert device.covered_delta == pytest.approx(-100.0)
    assert device.unknown_delta == pytest.approx(100.0)
    assert device.unchanged_ok


def test_signed_version_stays_requeryable_after_corrections():
    batch, v_signed, *_ = corrected_batch()
    assert batch.is_signed(v_signed)
    again = batch.query(0, 600, SETPOINT, version=v_signed)
    assert area(again, "C", "s*degC") == pytest.approx(550.0)
    assert again.version == v_signed


def test_window_crossing_the_break_reports_each_piece():
    batch, _, _, v_left, _ = corrected_batch()
    report = batch.query(100, 500, SETPOINT, version=v_left)
    pieces = report.devices["C"].segments
    assert [p.kind for p in pieces] == ["ramp", "ramp", "ramp", "ramp"]
    # 0 + 0 + 175 + (2.5 + 2.75)/2 x 100
    assert area(report, "C", "s*degC") == pytest.approx(437.5)
    assert report.devices["C"].covered_seconds == pytest.approx(400.0)


def test_other_devices_untouched_by_a_correction():
    batch, v_signed, v_right, *_ = corrected_batch()
    batch.apply(RegisterDevice("A", ABSOLUTE))
    batch.apply(RegisterSample(Sample("a0", "A", 0, 18 * pq.degC)))
    batch.apply(RegisterSample(Sample("a1", "A", 600, 24 * pq.degC)))
    v_before = batch.version
    batch.apply(Retract("C", "zc2@right"))
    diff = batch.diff(v_before, batch.version, 0, 600, SETPOINT)
    device_a = diff.devices["A"]
    assert device_a.affected_inputs == frozenset()
    assert device_a.changed_segments == ()
    assert float(device_a.area_delta.rescale("s*degC").magnitude) == 0.0
    assert device_a.unchanged_ok


# -- published store --------------------------------------------------------------


def test_report_store_queries_published_batches():
    store = ReportStore()
    store.publish(absolute_batch())
    store.publish(relative_batch())
    a = store.query("batch-A", 0, 600, SETPOINT)
    b = store.query("batch-B", 0, 600, SETPOINT)
    assert area(a, "A") == pytest.approx(area(b, "B"))
    assert area(a, "A", "s*degC") == pytest.approx(800.0)
