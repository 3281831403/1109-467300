import logging
import sys
import os
from pathlib import Path

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), os.pardir))

import pytest

from dtaidistance import dtw, util_numpy
from dtaidistance import dtw_barycenter as b
from dtaidistance import dtw_barycenter_time as t


logger = logging.getLogger("be.kuleuven.dtai.distance")
numpyonly = pytest.mark.skipif("util_numpy.test_without_numpy()")


def _cells():
    return [t.TemplateCell(0, 2), t.TemplateCell(2, 4)]


def _sane_rounding(value, digits=7):
    return round(float(value), digits)


@numpyonly
def test_device_weighted_cell_average():
    with util_numpy.test_uses_numpy():
        cells = [t.TemplateCell(0, 2)]
        samples = [
            t.Sample(10.0, 0.0, 0.5, device="A"),
            t.Sample(10.0, 0.5, 1.0, device="A"),
            t.Sample(10.0, 1.0, 1.5, device="A"),
            t.Sample(4.0, 0.0, 2.0, device="B"),
        ]
        result = t.dba_loop_time_aware(samples, template=cells, c=[0.0], max_it=1)
        assert _sane_rounding(result.center[0]) == 7.0
        cell = result.cells[0]
        assert cell.missing is False
        assert _sane_rounding(cell.valid_seconds) == 3.5
        assert [(d.device, _sane_rounding(d.value), _sane_rounding(d.seconds))
                for d in cell.devices] == [("A", 10.0, 1.5), ("B", 4.0, 2.0)]


@numpyonly
def test_half_open_overlap_seconds():
    with util_numpy.test_uses_numpy():
        cells = _cells()
        samples = [t.Sample(1.0, 1.0, 4.0, device="A")]
        result = t.dba_loop_time_aware(samples, template=cells, c=[0.0, 0.0], max_it=1)
        assert result.devices[0].path == [(0, 0), (1, 0)]
        seconds = {(pair.cell, pair.sample): pair.seconds for pair in result.pairs}
        assert seconds == {(0, 0): 1.0, (1, 0): 2.0}


@numpyonly
def test_constrained_path_beats_cheaper_invalid_path():
    with util_numpy.test_uses_numpy():
        cells = _cells()
        center = [0.0, 0.0]
        samples = [
            t.Sample(0.0, 1.0, 4.0, device="A"),
            t.Sample(0.0, 3.0, 3.5, device="A"),
        ]
        ordinary = dtw.warping_path(center, [s.value for s in samples])
        ordinary_seconds = {}
        for ci, si in ordinary:
            seconds = samples[si].overlap(cells[ci].start, cells[ci].end)
            ordinary_seconds[ci] = ordinary_seconds.get(ci, 0.0) + seconds
        assert ordinary == [(0, 0), (1, 1)]
        assert ordinary_seconds[1] < 2.0

        requirements = [
            t.CoverageRequirement(0, "A", 1.0),
            t.CoverageRequirement(1, "A", 2.0),
        ]
        result = t.constrained_warping_path(center, samples, cells,
                                            requirements=requirements)
        assert result.feasible is True
        covered = {req.cell: req.covered_seconds for req in result.requirements}
        assert covered[0] >= 1.0
        assert covered[1] >= 2.0


@numpyonly
def test_single_pinned_end_still_uses_ordinary_alignment():
    with util_numpy.test_uses_numpy():
        cells = _cells()
        samples = [
            t.Sample(10.0, 0.0, 1.0, device="A"),
            t.Sample(10.0, 1.0, 2.0, device="A"),
            t.Sample(4.0, 2.0, 4.0, device="A"),
        ]
        requirements = [t.CoverageRequirement(1, "A", 2.0)]
        result = t.dba_loop_time_aware(samples, template=cells, c=[10.0, 10.0],
                                       max_it=1, requirements=requirements)
        device = result.devices[0]
        assert device.feasible is True
        assert device.requirements[0].satisfied is True


@numpyonly
def test_conflict_reports_offending_device_and_requirements():
    with util_numpy.test_uses_numpy():
        cells = _cells()
        samples = [
            t.Sample(1.0, 0.0, 2.0, device="X"),
            t.Sample(1.0, 0.0, 2.0, device="X"),
        ]
        requirements = [
            t.CoverageRequirement(0, "X", 1.0),
            t.CoverageRequirement(1, "X", 2.0),
        ]
        result = t.dba_loop_time_aware(samples, template=cells, c=[0.0, 0.0],
                                       max_it=1, requirements=requirements)
        assert len(result.conflicts) == 1
        conflict = result.conflicts[0]
        assert isinstance(conflict, t.CoverageConflictError)
        assert conflict.device == "X"
        assert {req.cell for req in conflict.requirements} == {0, 1}
        device = result.devices[0]
        assert device.feasible is False
        assert device.used is False
        assert device.conflict is conflict


@numpyonly
def test_conflict_is_not_filled_by_another_device():
    with util_numpy.test_uses_numpy():
        cells = _cells()
        samples = [
            t.Sample(1.0, 0.0, 2.0, device="X"),
            t.Sample(1.0, 0.0, 2.0, device="X"),
            t.Sample(5.0, 0.0, 4.0, device="Y"),
        ]
        requirements = [
            t.CoverageRequirement(0, "X", 1.0),
            t.CoverageRequirement(1, "X", 2.0),
        ]
        result = t.dba_loop_time_aware(samples, template=cells, c=[0.0, 0.0],
                                       max_it=1, requirements=requirements)
        assert [report.device for report in result.devices] == ["X", "Y"]
        assert result.devices[0].used is False
        assert result.devices[1].used is True


@numpyonly
def test_missing_segment_paths_but_has_no_valid_seconds():
    with util_numpy.test_uses_numpy():
        cells = [t.TemplateCell(0, 1), t.TemplateCell(1, 2), t.TemplateCell(2, 3)]
        samples = [
            t.Sample(1.0, 0.0, 0.5, device="A"),
            t.Sample(2.0001, 0.5, 1.5, device="A", missing=True),
            t.Sample(2.0, 1.5, 2.0, device="A"),
            t.Sample(3.0, 2.0, 3.0, device="A"),
        ]
        requirements = [t.CoverageRequirement(1, "A", 1.0)]
        result = t.constrained_warping_path([1.0, 2.0, 3.0], samples, cells,
                                            requirements=requirements)
        missing_pairs = [pair for pair in result.pairs if pair.missing]
        assert missing_pairs
        assert all(pair.seconds == 0.0 for pair in missing_pairs)
        assert result.requirements[0].covered_seconds == pytest.approx(0.5)
        assert result.requirements[0].satisfied is False


@numpyonly
def test_missing_cell_keeps_old_value_and_is_flagged():
    with util_numpy.test_uses_numpy():
        cells = [t.TemplateCell(0, 1), t.TemplateCell(1, 2), t.TemplateCell(10, 11)]
        samples = [t.Sample(5.0, 0.0, 1.0, device="A")]
        result = t.dba_loop_time_aware(samples, template=cells, c=[7.0, 8.0, 9.0],
                                       max_it=2)
        assert result.missing_cells == [1, 2]
        assert result.cells[1].center == 8.0
        assert result.cells[2].center == 9.0
        assert result.cells[1].missing is True
        assert result.cells[2].missing is True


@numpyonly
def test_resubmitted_missing_material_reruns_on_remaining_evidence():
    with util_numpy.test_uses_numpy():
        cells = [t.TemplateCell(0, 2)]
        samples = [
            t.Sample(10.0, 0.0, 1.0, device="A"),
            t.Sample(4.0, 0.0, 2.0, device="B", missing=True),
        ]
        first = t.dba_loop_time_aware(samples, template=cells, c=[0.0], max_it=1)
        assert _sane_rounding(first.center[0]) == 10.0
        assert first.cells[0].missing is False

        samples[1].missing = False
        second = t.dba_loop_time_aware(samples, template=cells, c=[0.0], max_it=1)
        assert _sane_rounding(second.center[0]) == 7.0
        assert second.cells[0].missing is False


@numpyonly
def test_ordinary_dba_without_time_option_is_unchanged():
    with util_numpy.test_uses_numpy() as np:
        series = np.array(
            [[0., 1, 1, 1],
             [0., 2, 0, 0],
             [1., 0, 0, 0],
             [0., 1, 1, 1],
             [0., 2, 0, 0],
             [1., 0, 0, 0]])
        expected = np.array([0.33333333, 1.33333333, 0.25, 0.33333333])
        for use_c in [False]:
            result = b.dba_loop(series, use_c=use_c)
            np.testing.assert_array_almost_equal(result, expected)


@numpyonly
def test_rounds_realign_from_previous_center():
    with util_numpy.test_uses_numpy():
        cells = [t.TemplateCell(0, 2), t.TemplateCell(2, 4)]
        samples = [
            t.Sample(1.0, 0.0, 1.0, device="A"),
            t.Sample(1.0, 1.0, 2.0, device="A"),
            t.Sample(3.0, 2.0, 3.0, device="A"),
            t.Sample(3.0, 3.0, 4.0, device="A"),
        ]
        result = t.dba_loop_time_aware(samples, template=cells, c=[0.0, 0.0],
                                       max_it=3, thr=None)
        assert result.performed_it == 3
        assert len(result.iterations) == 3
        assert _sane_rounding(result.center[0]) == 1.0
        assert _sane_rounding(result.center[1]) == 3.0
        assert result.iterations[1].center[0] == result.iterations[0].center[0]


@numpyonly
def test_time_aware_dispatch_via_dba_loop():
    with util_numpy.test_uses_numpy():
        cells = [t.TemplateCell(0, 2)]
        samples = [t.Sample(5.0, 0.0, 2.0, device="A")]
        result = b.dba_loop(samples, template=cells, c=[0.0], max_it=1)
        assert isinstance(result, t.TimeAwareDBAResult)
        assert result.center[0] == pytest.approx(5.0)
        assert result.cells[0].valid_seconds == pytest.approx(2.0)


@numpyonly
def test_result_acts_like_center_sequence():
    with util_numpy.test_uses_numpy() as np:
        cells = [t.TemplateCell(0, 2), t.TemplateCell(2, 4)]
        samples = [
            t.Sample(1.0, 0.0, 2.0, device="A"),
            t.Sample(3.0, 2.0, 4.0, device="A"),
        ]
        result = t.dba_loop_time_aware(samples, template=cells, c=[0.0, 0.0], max_it=1)
        assert len(result) == 2
        assert result[0] == pytest.approx(1.0)
        assert np.asarray(result)[1] == pytest.approx(3.0)
        assert result.tolist() == pytest.approx([1.0, 3.0])


if __name__ == "__main__":
    logger.setLevel(logging.DEBUG)
    logger.addHandler(logging.StreamHandler(sys.stdout))
    test_device_weighted_cell_average()
    test_half_open_overlap_seconds()
    test_constrained_path_beats_cheaper_invalid_path()
    test_single_pinned_end_still_uses_ordinary_alignment()
    test_conflict_reports_offending_device_and_requirements()
    test_conflict_is_not_filled_by_another_device()
    test_missing_segment_paths_but_has_no_valid_seconds()
    test_missing_cell_keeps_old_value_and_is_flagged()
    test_resubmitted_missing_material_reruns_on_remaining_evidence()
    test_ordinary_dba_without_time_option_is_unchanged()
    test_rounds_realign_from_previous_center()
    test_time_aware_dispatch_via_dba_loop()
    test_result_acts_like_center_sequence()
