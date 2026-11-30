# Copyright (c) 2016, Science and Technology Facilities Council
# This software is distributed under a BSD licence. See LICENSE.txt.

"""
Tests for periodic_query.py
"""

import os
import tempfile
import unittest

import numpy as np

from mrcfile.mrcfile import MrcFile
from mrcfile.periodic_query import (
    CONTRADICTORY,
    MEASURED,
    UNMEASURED,
    GridPoint,
    LatticeOperation,
    Measurement,
    PeriodicGridQuery,
)


class FakeMrc:
    """Minimal stand-in for an MRC object, exposing only a data array."""

    def __init__(self, data):
        self.data = data


class LatticeOperationTest(unittest.TestCase):
    def test_1d_scalar_forms_are_accepted(self):
        operation = LatticeOperation(1, 2)
        assert operation.matrix.shape == (1, 1)
        assert operation.shift.tolist() == [2]
        assert operation.apply((0,)) == (2,)

    def test_1d_vector_forms_are_accepted(self):
        operation = LatticeOperation([-1], [1])
        assert operation.apply((0,)) == (1,)
        assert operation.apply((1,)) == (0,)

    def test_apply_uses_matrix_and_shift(self):
        operation = LatticeOperation([[0, 1], [-1, 0]], [2, 3])
        assert operation.apply((1, 0)) == (2, 2)

    def test_non_square_matrix_is_rejected(self):
        with self.assertRaises(ValueError):
            LatticeOperation([[1, 0, 0], [0, 1, 0]])

    def test_non_integer_matrix_is_rejected(self):
        with self.assertRaises(ValueError):
            LatticeOperation([[1.5, 0], [0, 1]])

    def test_non_integer_shift_is_rejected(self):
        with self.assertRaises(ValueError):
            LatticeOperation(np.eye(2, dtype=int), [1, 0.5])

    def test_shift_with_wrong_length_is_rejected(self):
        with self.assertRaises(ValueError):
            LatticeOperation(np.eye(2, dtype=int), [1])

    def test_non_integer_point_is_rejected(self):
        operation = LatticeOperation(1, 2)
        with self.assertRaises(ValueError):
            operation.apply((1.5,))

    def test_point_with_wrong_dimensions_is_rejected(self):
        operation = LatticeOperation(np.eye(2, dtype=int))
        with self.assertRaises(ValueError):
            operation.apply((1,))

    def test_compose_applies_other_first(self):
        plus_two = LatticeOperation(1, 2)
        assert plus_two.compose(plus_two).apply((0,)) == (4,)
        mirror = LatticeOperation(-1, 1)
        assert mirror.compose(mirror).apply((7,)) == (7,)

    def test_compose_checks_dimensions(self):
        with self.assertRaises(ValueError):
            LatticeOperation(1).compose(LatticeOperation(np.eye(2, dtype=int)))

    def test_equality_and_hash(self):
        assert LatticeOperation(1, 2) == LatticeOperation([1], [2])
        assert hash(LatticeOperation(1, 2)) == hash(LatticeOperation([1], [2]))
        assert LatticeOperation(1, 2) != LatticeOperation(1, 3)
        assert LatticeOperation(1, 2) != "not an operation"

    def test_repr(self):
        assert repr(LatticeOperation(1, 2)) == "LatticeOperation([[1]], [2])"


class ThinVolumeTest(unittest.TestCase):
    """The single-axis case described in the problem statement."""

    def setUp(self):
        # X axis has 6 grid points; a window of five positions is stored but
        # only X = 0 and X = 4 carry real measurements, both equal to 7.
        self.data = np.array([7, 0, 0, 0, 7], dtype=np.int32)
        self.mask = np.array([True, False, False, False, True])
        self.plus_two = LatticeOperation(1, 2)
        self.query = PeriodicGridQuery(
            FakeMrc(self.data),
            grid_counts=(6,),
            mask=self.mask,
            operations=[self.plus_two],
        )

    def test_measured_points_resolve_to_their_own_value(self):
        for index in (0, 4):
            result = self.query.query((index,))
            assert result.status == MEASURED
            assert result.value == 7
            assert result.is_measured

    def test_equivalent_point_is_resolved_from_basic_measurements(self):
        result = self.query.query((2,))
        assert result.status == MEASURED
        assert result.value == 7
        sources = {measurement.physical_index for measurement in result.evidence}
        assert sources == {(0,), (4,)}
        assert {measurement.value for measurement in result.evidence} == {7}

    def test_unsupported_points_are_not_guessed(self):
        for index in (1, 3, 5):
            result = self.query.query((index,))
            assert result.status == UNMEASURED
            assert result.value is None
            assert result.evidence == ()
            assert result.is_unmeasured

    def test_equivalence_classes_match_translation_by_two(self):
        assert self.query.equivalence_class((0,)) == ((0,), (2,), (4,))
        assert self.query.equivalence_class((1,)) == ((1,), (3,), (5,))

    def test_queries_wrap_across_cell_boundaries(self):
        for outside, inside in ((6, 0), (8, 2), (-2, 4), (-4, 2), (-1, 5)):
            result = self.query.query((outside,))
            assert result.index == (inside,)
            assert result.status == self.query.query((inside,)).status

    def test_query_many_keeps_order(self):
        results = self.query.query_many([(2,), (1,), (4,)])
        assert [result.status for result in results] == [
            MEASURED,
            UNMEASURED,
            MEASURED,
        ]
        assert all(isinstance(result, GridPoint) for result in results)

    def test_rereporting_a_different_value_marks_a_contradiction(self):
        self.query.report_measurement((4,), 9, source="corrected report")
        for index in (0, 2, 4):
            result = self.query.query((index,))
            assert result.status == CONTRADICTORY
            assert result.value is None
            assert result.is_contradictory
            values = [int(measurement.value) for measurement in result.evidence]
            assert sorted(values) == [7, 7, 9]

    def test_both_original_values_are_retained_as_evidence(self):
        self.query.report_measurement((4,), 9)
        result = self.query.query((2,))
        original = [
            measurement
            for measurement in result.evidence
            if measurement.source == "mrc data block"
        ]
        assert len(original) == 2
        assert {measurement.physical_index for measurement in original} == {
            (0,),
            (4,),
        }
        assert all(measurement.value == 7 for measurement in original)
        reported = [
            measurement
            for measurement in result.evidence
            if measurement.source != "mrc data block"
        ]
        assert len(reported) == 1
        assert reported[0].physical_index == (4,)
        assert reported[0].value == 9
        assert reported[0].block_index is None

    def test_block_indices_point_into_the_data_window(self):
        result = self.query.query((0,))
        block_indices = {measurement.block_index for measurement in result.evidence}
        assert block_indices == {(0,), (4,)}

    def test_querying_never_creates_new_measurements(self):
        before = len(self.query.measurements)
        for index in range(-12, 18):
            self.query.query((index,))
            self.query.equivalence_class((index,))
        assert len(self.query.measurements) == before
        assert all(
            isinstance(measurement, Measurement)
            for measurement in self.query.measurements
        )


class MirrorAndTranslationTest(unittest.TestCase):
    """Approved mirror X -> 1 - X together with a +2 translation order."""

    def setUp(self):
        self.data = np.array([7, 0, 0, 0, 7], dtype=np.int32)
        self.mask = np.array([True, False, False, False, True])
        self.mirror = LatticeOperation(-1, 1)
        self.plus_two = LatticeOperation(1, 2)

    def _query(self, operations):
        return PeriodicGridQuery(
            FakeMrc(self.data),
            grid_counts=(6,),
            mask=self.mask,
            operations=operations,
        )

    def test_single_application_of_each_order_misses_points(self):
        mirror_class = self._query([self.mirror]).equivalence_class((0,))
        translation_class = self._query([self.plus_two]).equivalence_class((0,))
        assert mirror_class == ((0,), (1,))
        assert translation_class == ((0,), (2,), (4,))
        assert len(mirror_class) < 6
        assert len(translation_class) < 6

    def test_repeated_combined_applications_reach_the_whole_cell(self):
        query = self._query([self.mirror, self.plus_two])
        assert query.equivalence_class((0,)) == tuple((index,) for index in range(6))
        for index in range(6):
            result = query.query((index,))
            assert result.status == MEASURED
            assert result.value == 7

    def test_boundary_crossing_is_checked_on_the_periodic_grid(self):
        query = self._query([self.mirror, self.plus_two])
        assert query.query((-1,)).index == (5,)
        assert query.query((-1,)).status == MEASURED
        assert query.query((6,)).index == (0,)
        assert query.query((6,)).status == MEASURED
        assert query.equivalence_class((-1,)) == tuple((index,) for index in range(6))


class RepeatedMeasurementTest(unittest.TestCase):
    def setUp(self):
        self.data = np.array([7, 0, 0, 0, 7], dtype=np.int32)
        self.mask = np.array([True, False, False, False, True])
        self.mirror = LatticeOperation(-1, 1)
        self.plus_two = LatticeOperation(1, 2)

    def test_two_new_same_valued_measurements_are_distinct_originals(self):
        query = PeriodicGridQuery(
            FakeMrc(self.data),
            grid_counts=(6,),
            mask=self.mask,
            operations=[self.mirror, self.plus_two],
            measurements=[((1,), 7), ((3,), 7)],
        )
        result = query.query((5,))
        assert result.status == MEASURED
        assert result.value == 7
        assert len(result.evidence) == 4
        ids = [measurement.measurement_id for measurement in result.evidence]
        assert len(ids) == len(set(ids))
        reported = [
            measurement
            for measurement in result.evidence
            if measurement.source == "reported measurement"
        ]
        assert {measurement.physical_index for measurement in reported} == {
            (1,),
            (3,),
        }
        assert all(measurement.block_index is None for measurement in reported)

    def test_re_reporting_the_same_point_keeps_separate_observations(self):
        query = PeriodicGridQuery(
            FakeMrc(self.data),
            grid_counts=(6,),
            mask=self.mask,
            operations=[self.plus_two],
        )
        first = query.report_measurement((0,), 7, source="rerun A")
        second = query.report_measurement((0,), 7, source="rerun B")
        assert first.measurement_id != second.measurement_id
        result = query.query((0,))
        assert result.status == MEASURED
        sources = {measurement.source for measurement in result.evidence}
        assert {"rerun A", "rerun B", "mrc data block"} <= sources

    def test_integer_values_compare_numerically(self):
        query = PeriodicGridQuery(
            FakeMrc(np.array([7], dtype=np.int32)),
            grid_counts=(2,),
            operations=[LatticeOperation(1, 1)],
        )
        query.report_measurement((1,), np.int64(7))
        assert query.query((0,)).status == MEASURED
        assert query.query((1,)).status == MEASURED


class TwoDimensionalGridTest(unittest.TestCase):
    def test_2d_grid_resolves_along_the_approved_axis(self):
        # Data axes are (y, x); the window covers three X positions and two
        # rows, but only the point at physical (x=2, y=1) is measured.
        data = np.zeros((2, 3), dtype=np.int16)
        data[0, 0] = 5
        mask = np.zeros_like(data, dtype=bool)
        mask[0, 0] = True
        translation = LatticeOperation(np.eye(2, dtype=int), (0, 2))
        query = PeriodicGridQuery(
            FakeMrc(data),
            grid_counts=(6, 4),
            origin=(2, 1),
            mask=mask,
            operations=[translation],
        )
        assert query.grid_counts == (6, 4)
        assert query.origin == (2, 1)
        measured = {
            point for point in np.ndindex(6, 4) if query.query(point).status == MEASURED
        }
        assert measured == {(2, 1), (2, 3)}
        result = query.query((2, 3))
        assert result.value == 5
        assert result.evidence[0].physical_index == (2, 1)
        assert result.evidence[0].block_index == (0, 0)
        assert query.query((8, 9)).index == (2, 1)

    def test_2d_equivalence_class_covers_both_dimensions(self):
        data = np.ones((1, 1), dtype=np.int8)
        operations = [
            LatticeOperation(np.eye(2, dtype=int), (2, 0)),
            LatticeOperation(np.eye(2, dtype=int), (0, 2)),
        ]
        query = PeriodicGridQuery(
            FakeMrc(data), grid_counts=(4, 4), operations=operations
        )
        assert query.equivalence_class((0, 0)) == (
            (0, 0),
            (0, 2),
            (2, 0),
            (2, 2),
        )


class ThreeDimensionalGridTest(unittest.TestCase):
    def test_3d_grid_uses_xyz_coordinates(self):
        data = np.zeros((2, 2, 2), dtype=np.float32)
        data[0, 0, 0] = 3.5
        mask = np.zeros_like(data, dtype=bool)
        mask[0, 0, 0] = True
        translation = LatticeOperation(np.eye(3, dtype=int), (0, 0, 2))
        query = PeriodicGridQuery(
            FakeMrc(data),
            grid_counts=(2, 2, 4),
            origin=(0, 0, 0),
            mask=mask,
            operations=[translation],
        )
        for z_index in (0, 2):
            result = query.query((0, 0, z_index))
            assert result.status == MEASURED
            assert result.value == 3.5
        assert query.query((0, 0, 1)).status == UNMEASURED
        assert query.query((0, 0, 3)).status == UNMEASURED


class WindowAndDefaultsTest(unittest.TestCase):
    def test_without_mask_every_block_position_is_measured(self):
        data = np.array([1, 2, 3], dtype=np.int16)
        query = PeriodicGridQuery(FakeMrc(data), grid_counts=(3,))
        assert [query.query((index,)).value for index in range(3)] == [1, 2, 3]
        assert len(query.measurements) == 3

    def test_default_grid_counts_match_the_block(self):
        data = np.zeros((2, 2), dtype=np.int8)
        query = PeriodicGridQuery(FakeMrc(data))
        assert query.grid_counts == (2, 2)
        assert query.origin == (0, 0)

    def test_origin_offsets_the_physical_positions(self):
        data = np.array([9], dtype=np.int16)
        query = PeriodicGridQuery(FakeMrc(data), grid_counts=(5,), origin=(3,))
        assert query.query((3,)).status == MEASURED
        assert query.query((3,)).value == 9
        assert query.query((0,)).status == UNMEASURED

    def test_large_cell_does_not_materialise_the_full_volume(self):
        data = np.array([4, 0, 0], dtype=np.int16)
        mask = np.array([True, False, False])
        query = PeriodicGridQuery(
            FakeMrc(data),
            grid_counts=(1_000_000,),
            mask=mask,
            operations=[LatticeOperation(1, 2)],
        )
        assert query.data.shape == (3,)
        result = query.query((999_998,))
        assert result.index == (999_998,)
        assert result.status == MEASURED
        assert result.value == 4

    def test_mask_is_returned_as_a_copy(self):
        data = np.array([1], dtype=np.int8)
        mask = np.array([True])
        query = PeriodicGridQuery(FakeMrc(data), mask=mask)
        returned = query.mask
        returned[0] = False
        assert query.mask[0] is np.True_


class ValidationTest(unittest.TestCase):
    def test_missing_data_array_is_rejected(self):
        with self.assertRaises(ValueError):
            PeriodicGridQuery(FakeMrc(None), grid_counts=(2,))

    def test_wrong_number_of_grid_counts_is_rejected(self):
        with self.assertRaises(ValueError):
            PeriodicGridQuery(FakeMrc(np.zeros(2, dtype=np.int8)), grid_counts=(2, 2))

    def test_non_positive_grid_count_is_rejected(self):
        with self.assertRaises(ValueError):
            PeriodicGridQuery(FakeMrc(np.zeros(2, dtype=np.int8)), grid_counts=(0,))

    def test_block_larger_than_cell_is_rejected(self):
        with self.assertRaises(ValueError):
            PeriodicGridQuery(FakeMrc(np.zeros(4, dtype=np.int8)), grid_counts=(3,))

    def test_wrong_origin_dimensions_are_rejected(self):
        with self.assertRaises(ValueError):
            PeriodicGridQuery(
                FakeMrc(np.zeros(2, dtype=np.int8)),
                grid_counts=(4, 4),
                origin=(1,),
            )

    def test_mask_with_wrong_shape_is_rejected(self):
        with self.assertRaises(ValueError):
            PeriodicGridQuery(
                FakeMrc(np.zeros(3, dtype=np.int8)),
                grid_counts=(3,),
                mask=np.ones(2, dtype=bool),
            )

    def test_operation_with_wrong_dimensions_is_rejected(self):
        with self.assertRaises(ValueError):
            PeriodicGridQuery(
                FakeMrc(np.zeros(2, dtype=np.int8)),
                grid_counts=(4,),
                operations=[LatticeOperation(np.eye(2, dtype=int))],
            )

    def test_tuple_operation_is_coerced(self):
        query = PeriodicGridQuery(
            FakeMrc(np.array([1, 0], dtype=np.int8)),
            grid_counts=(4,),
            mask=np.array([True, False]),
            operations=[(np.array([[1]]), np.array([2]))],
        )
        assert query.query((2,)).status == MEASURED

    def test_non_integer_query_is_rejected(self):
        query = PeriodicGridQuery(
            FakeMrc(np.array([1], dtype=np.int8)), grid_counts=(2,)
        )
        with self.assertRaises(ValueError):
            query.query((0.5,))

    def test_non_integer_wrap_is_rejected(self):
        query = PeriodicGridQuery(
            FakeMrc(np.array([1], dtype=np.int8)), grid_counts=(2,)
        )
        with self.assertRaises(ValueError):
            query.wrap((0.5,))


class MrcFileIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.mrc_name = os.path.join(self.temp_dir, "partial.mrc")

    def tearDown(self):
        for name in os.listdir(self.temp_dir):
            os.remove(os.path.join(self.temp_dir, name))
        os.rmdir(self.temp_dir)

    def test_query_sits_alongside_an_ordinary_mrc_file(self):
        data = np.array([[[7, 0, 0, 0, 7]]], dtype=np.int8)
        with MrcFile(self.mrc_name, "w+") as mrc:
            mrc.set_data(data)
        mask = np.array([[[True, False, False, False, True]]])
        with MrcFile(self.mrc_name, "r+") as mrc:
            query = PeriodicGridQuery(
                mrc,
                grid_counts=(6, 1, 1),
                mask=mask,
                operations=[LatticeOperation(np.eye(3, dtype=int), (2, 0, 0))],
            )
            assert query.query((2, 0, 0)).status == MEASURED
            assert query.query((2, 0, 0)).value == 7
            assert query.query((1, 0, 0)).status == UNMEASURED
            # The ordinary MRC data block is left untouched.
            assert np.array_equal(mrc.data, data)
        with MrcFile(self.mrc_name) as reopened:
            assert np.array_equal(reopened.data, data)


if __name__ == "__main__":
    unittest.main()
