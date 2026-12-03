"""The sparse, revisable ledger (:mod:`numpy_groupies.sparse`).

The contract the tests pin down:

- a logical shape far too big to allocate is kept as a dictionary of the
  visited bins only, keyed by python integers that do not wrap past the
  int64 ceiling;
- the three states of a bin (never named, named but only nan left, holding a
  value - including zero) stay apart whatever the fill value is;
- the visited bins report in C or F traversal order, and point queries hand
  the fill value to the unvisited bins without building a matrix;
- a correction withdraws an observation by its original number and rebuilds
  only the bins it touched, while the float64 sum follows the original
  observation order rather than the batches.

The small-shape cases are cross-checked against the dense ``aggregate``.
"""

import numpy as np
import pytest

import numpy_groupies as npg
from numpy_groupies.sparse import SparseAggregate, sparse_aggregate

GIANT = (4_000_000_000, 4_000_000_000)
INT64_MAX = 2**63 - 1


def test_giant_shape_keeps_only_visited_bins():
    """The scenario of the contract: three bins of a 16-quintillion-cell grid."""
    ledger = sparse_aggregate(GIANT)
    ledger.record(
        np.array([[0, 3_999_999_999, 3_999_999_999], [1, 0, 3_999_999_999]], dtype=np.uint64),
        np.array([0.0, np.nan, 7.0]),
    )
    ledger.record(np.array([[3_999_999_999], [3_999_999_999]], dtype=np.uint64), np.array([-7.0]))

    assert ledger.n_visited == 3
    # the far corner ravels past the int64 ceiling without wrapping
    far_key = 3_999_999_999 * GIANT[1] + 3_999_999_999
    assert far_key > INT64_MAX

    # measured zero, an all-nan delivery and a real total stay apart
    assert ledger.status(0, 1) == "value"
    assert ledger.query(0, 1) == 0.0
    assert ledger.status(3_999_999_999, 0) == "empty"
    assert np.isnan(ledger.query(3_999_999_999, 0))
    assert ledger.status(3_999_999_999, 3_999_999_999) == "value"
    assert ledger.query(3_999_999_999, 3_999_999_999) == 0.0

    # a bin never named is answered with the fill, and says so
    assert ledger.status(1, 1) == "unvisited"
    assert not ledger.is_visited(1, 1)


@pytest.mark.parametrize("fill_value", [0, -1, np.nan])
def test_fill_value_only_reaches_unvisited_bins(fill_value):
    ledger = sparse_aggregate(4, fill_value=fill_value)
    ledger.record(np.array([0, 1, 2]), np.array([0.0, np.nan, 3.0]))

    assert ledger.query(0) == 0.0  # a measured zero is no fill value
    assert np.isnan(ledger.query(1))  # an all-nan bin is no fill value either
    queried = ledger.query(3)
    assert queried != queried if np.isnan(fill_value) else queried == fill_value


def test_point_queries_touch_only_the_sampled_positions():
    ledger = sparse_aggregate(GIANT, fill_value=np.nan)
    # an empty ledger over the giant grid answers sampled positions only
    points = np.array([[0, 0], [123, 456], [3_999_999_999, 3_999_999_999]])
    answer = ledger.query_points(points)
    np.testing.assert_array_equal(np.isnan(answer), np.ones(3, dtype=bool))
    assert ledger.n_visited == 0

    ledger.record(np.array([[0], [0]]), np.array([5.0]))
    answer = ledger.query_points(np.array([[0, 0], [1, 1]]))
    assert answer[0] == 5.0
    assert np.isnan(answer[1])


def test_visited_cells_follow_c_and_f_order_past_int64():
    ledger = sparse_aggregate(GIANT, order="C")
    cells = [(0, 1), (3_999_999_999, 0), (3_999_999_999, 3_999_999_999)]
    ledger.record(np.array([[c[0] for c in cells], [c[1] for c in cells]], dtype=np.uint64), np.arange(3.0))

    # C order: the last index moves first
    assert ledger.visited_cells() == cells
    # F order: the first index moves first, so (3999..., 0) overtakes (0, 1)
    assert ledger.visited_cells("F") == [
        (3_999_999_999, 0),
        (0, 1),
        (3_999_999_999, 3_999_999_999),
    ]
    # values stay aligned with the cells in either traversal
    np.testing.assert_array_equal(ledger.visited_values(), [0.0, 1.0, 2.0])
    np.testing.assert_array_equal(ledger.visited_values("F"), [1.0, 0.0, 2.0])


def test_f_order_ledger_ravels_with_the_first_index_moving():
    ledger = sparse_aggregate((2, 3), order="F")
    ledger.record(np.array([[0, 1, 0], [0, 0, 2]]), np.array([1.0, 2.0, 3.0]))
    # F ravel: (0,0)->0, (1,0)->1, (0,2)->4 - no wrap, and the switch to C
    # reports the same cells in C order
    assert ledger.visited_cells() == [(0, 0), (1, 0), (0, 2)]
    assert ledger.visited_cells("C") == [(0, 0), (0, 2), (1, 0)]


@pytest.mark.parametrize("order", ["C", "F"])
@pytest.mark.parametrize("func", ["sum", "nansum"])
def test_small_shape_matches_the_dense_aggregate(order, func):
    rng = np.random.default_rng(7)
    labels = rng.integers(0, 4, size=(2, 200))
    values = rng.standard_normal(200)
    values[rng.choice(200, 20, replace=False)] = np.nan

    dense = npg.aggregate(labels, values, func=func, size=(4, 4), order=order, fill_value=0.0)
    ledger = sparse_aggregate((4, 4), func=func, order=order, fill_value=0.0)
    ledger.record(labels, values)

    np.testing.assert_allclose(ledger.to_dense(order=order), dense)
    # the sparse report lists the visited bins in the same traversal order the
    # dense matrix stores its non-fill entries
    flat = dense.ravel(order=order)
    visited_flat = ledger.visited_values(order=order)
    np.testing.assert_allclose(visited_flat, flat[flat != 0.0])


def test_integer_sum_keeps_the_dense_dtype_policy():
    labels = np.array([0, 0, 1])
    values = np.array([1, 2, 3], dtype=np.int32)
    dense = npg.aggregate(labels, values, size=3, fill_value=0)

    ledger = sparse_aggregate(3, fill_value=0)
    ledger.record(labels, values)
    assert ledger.dtype == dense.dtype == np.dtype(np.int64)
    np.testing.assert_array_equal(ledger.to_dense(), dense)
    assert ledger.visited_values().tolist() == [3, 3]


def test_float64_sequential_sum_follows_observation_numbers_not_batches():
    """The acceptance case: batches (1, 3) then (2), summed as 1, 2, 3."""
    ledger = sparse_aggregate(1, fill_value=0)
    ledger.record(np.array([0, 0]), np.array([1e16, -1e16]), observation_id=[1, 3])
    ledger.record(np.array([0]), np.array([1.0]), observation_id=[2])

    assert ledger.query(0) == 0.0

    ledger.correct(1, np.array([10.0]))
    assert repr(ledger.query(0)) == repr(np.float64(-9999999999999988.0))


def test_correction_replaces_the_value_in_place():
    ledger = sparse_aggregate(2, fill_value=0)
    ledger.record(np.array([0, 0, 1]), np.array([1.0, 2.0, 4.0]), observation_id=[1, 2, 3])
    ledger.correct(2, np.array([20.0]))
    assert ledger.query(0) == 21.0
    assert ledger.query(1) == 4.0  # the bins the correction did not touch stand


def test_correction_can_move_an_observation_to_another_bin():
    ledger = sparse_aggregate(3)
    ledger.record(np.array([0]), np.array([7.0]), observation_id=1)
    ledger.correct(1, np.array([9.0]), group_idx=np.array([1]))
    assert ledger.status(0) == "unvisited"
    assert ledger.status(1) == "value"
    assert ledger.query(1) == 9.0


def test_withdrawing_the_last_valid_item_returns_the_bin_to_unvisited():
    ledger = sparse_aggregate(2)
    ledger.record(np.array([0]), np.array([7.0]), observation_id=1)
    ledger.correct(1, np.array([np.nan]), group_idx=np.array([1]))
    assert ledger.status(0) == "unvisited"
    assert ledger.status(1) == "empty"


def test_all_nan_bin_is_empty_under_sum_and_skipped_under_nansum():
    labels = np.array([0, 0, 1])
    values = np.array([np.nan, np.nan, 2.0])

    plain = sparse_aggregate(2, func="sum")
    plain.record(labels, values)
    assert plain.status(0) == "empty"
    assert np.isnan(plain.query(0))

    skipping = sparse_aggregate(2, func="nansum")
    skipping.record(labels, values)
    assert skipping.status(0) == "empty"
    assert np.isnan(skipping.query(0))
    assert skipping.query(1) == 2.0


def test_nansum_keeps_adding_after_a_corrected_nan():
    ledger = sparse_aggregate(1, func="nansum", fill_value=0)
    ledger.record(np.array([0, 0]), np.array([np.nan, 3.0]), observation_id=[1, 2])
    assert ledger.query(0) == 3.0
    ledger.correct(1, np.array([4.0]))
    assert ledger.query(0) == 7.0


def test_complex_nan_poisons_one_component_at_a_time():
    labels = np.array([0, 0, 1])
    values = np.array([1.0 + 2.0j, np.nan + 1.0j, np.nan + np.nan * 1j])
    dense = npg.aggregate(labels, values, size=2)

    ledger = sparse_aggregate(2)
    ledger.record(labels, values)
    np.testing.assert_array_equal(ledger.to_dense(), dense)
    assert ledger.status(0) == "value"  # the imaginary part still sums
    assert ledger.status(1) == "empty"  # both parts nan


def test_scalar_values_book_every_label():
    ledger = sparse_aggregate(3, fill_value=0)
    ledger.record(np.array([0, 0, 2]), 1)
    assert ledger.to_dense().tolist() == [2, 0, 1]


def test_unnumbered_batches_are_journaled_and_survive_a_rebuild():
    # without ids the ledger still journals the rows, so a later numbered
    # correction rebuilds a shared bin without losing the unnumbered rows;
    # integer arithmetic makes the result independent of the fold order
    ledger = sparse_aggregate(1, fill_value=0)
    ledger.record(np.array([0, 0]), np.array([10, 20]))
    ledger.record(np.array([0]), np.array([5]), observation_id=[1])
    assert ledger.query(0) == 35
    ledger.correct(1, np.array([7]))
    assert ledger.query(0) == 37


def test_duplicate_and_unknown_observations_are_refused():
    ledger = sparse_aggregate(2)
    ledger.record(np.array([0, 1]), np.array([1.0, 2.0]), observation_id=[1, 2])
    with pytest.raises(ValueError, match="already booked"):
        ledger.record(np.array([0]), np.array([3.0]), observation_id=[1])
    with pytest.raises(KeyError, match="never booked"):
        ledger.correct(9, np.array([3.0]))


def test_one_observation_id_can_span_a_whole_batch():
    # a batch-level id repeats over the rows of one call and names one
    # observation whose correction replaces the whole batch
    ledger = sparse_aggregate(3, fill_value=0)
    ledger.record(np.array([0, 1, 2]), np.array([1.0, 2.0, 3.0]), observation_id="batch-a")
    ledger.correct("batch-a", np.array([10.0, 20.0, 30.0]))
    assert ledger.to_dense().tolist() == [10.0, 20.0, 30.0]
    with pytest.raises(ValueError, match="already booked"):
        ledger.record(np.array([0]), np.array([1.0]), observation_id="batch-a")


def test_failed_correction_leaves_the_ledger_untouched():
    ledger = sparse_aggregate(2)
    ledger.record(np.array([0]), np.array([1.0]), observation_id=1)
    with pytest.raises(ValueError, match="too large"):
        ledger.correct(1, np.array([2.0]), group_idx=np.array([5]))
    assert ledger.query(0) == 1.0
    assert ledger.n_visited == 1


def test_only_touched_bins_are_rebuilt():
    ledger = sparse_aggregate(4, fill_value=0)
    ledger.record(np.array([0, 1, 2, 3]), np.array([1.0, 2.0, 3.0, 4.0]), observation_id=[1, 2, 3, 4])
    ledger.correct(2, np.array([20.0]))
    assert ledger.to_dense().tolist() == [1.0, 20.0, 3.0, 4.0]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"func": "mean"}, "supports only"),
        ({"order": "K"}, "'C' or 'F'"),
    ],
)
def test_constructor_refuses_unsupported_arguments(kwargs, message):
    with pytest.raises(ValueError, match=message):
        SparseAggregate(4, **kwargs)


@pytest.mark.parametrize("shape", [0, (), (2, 0), -3])
def test_shape_must_be_positive_dimensions(shape):
    with pytest.raises(ValueError, match="shape"):
        SparseAggregate(shape)


def test_labels_are_validated_like_the_dense_path():
    ledger = sparse_aggregate(3)
    with pytest.raises(TypeError, match="integer type"):
        ledger.record(np.array([0.5, 1.0]), np.array([1.0, 2.0]))
    with pytest.raises(ValueError, match="negative"):
        ledger.record(np.array([0, -1]), np.array([1.0, 2.0]))
    with pytest.raises(ValueError, match="too large"):
        ledger.record(np.array([0, 3]), np.array([1.0, 2.0]))
    # two rows of labels name two output dimensions, but the shape has one
    with pytest.raises(ValueError, match="output dimension"):
        sparse_aggregate(3).record(np.array([[0, 1], [0, 1]]), np.array([1.0, 2.0]))
    # and the other way round: a 2-D shape with one row of labels
    with pytest.raises(ValueError, match="output dimension"):
        sparse_aggregate((3, 3)).record(np.array([0, 1]), np.array([1.0, 2.0]))
    with pytest.raises(ValueError, match="same length"):
        ledger.record(np.array([0, 1, 2]), np.array([1.0, 2.0]))


def test_giant_bounds_check_uses_python_integers_not_the_label_dtype():
    # the bound of a four-billion-wide axis exceeds every 32-bit label; the
    # check runs on python integers after tolist and still sees the overflow
    ledger = sparse_aggregate((GIANT[0], GIANT[1]))
    with pytest.raises(ValueError, match="too large"):
        ledger.record(np.array([[0], [GIANT[1]]], dtype=np.int64), np.array([1.0]))
    # a coordinate one inside the bound is accepted and ravels correctly
    ledger.record(np.array([[0], [GIANT[1] - 1]], dtype=np.int64), np.array([1.0]))
    assert ledger.query(0, GIANT[1] - 1) == 1.0
