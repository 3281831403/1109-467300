from fractions import Fraction

import numpy as np
import pytest
from numpy.testing import assert_array_equal

import bottleneck as bn

from .util import DTYPES


def _pages():
    # North segment: page 1 has three 5s and four 7s; page 2 has two 5s and
    # one 9.  Both pages share the default acquisition segment.
    return [bn.CountPage([5, 7], [3, 4]), bn.CountPage([5, 9], [2, 1])]


def test_default_segment_ties_across_pages():
    index = bn.RankIndex(_pages())
    actual = index.value_ranks([5, 7, 9])
    assert_array_equal(actual.values, [5, 7, 9])
    assert_array_equal(actual.rank, [3.0, 7.5, 10.0])
    assert_array_equal(actual.count, [5, 4, 1])


def test_page_scope_changes_ranking_population():
    index = bn.RankIndex(_pages())
    actual = index.value_ranks([5, 9], pages=1)
    assert_array_equal(actual.rank, [1.5, 3.0])
    assert_array_equal(actual.count, [2, 1])


def test_explicit_segments_do_not_tie():
    pages = [
        bn.CountPage([5, 7], [3, 4], segment="a"),
        bn.CountPage([5, 9], [2, 1], segment="b"),
    ]
    index = bn.RankIndex(pages)
    assert_array_equal(index.value_ranks([5], segments="a").rank, [2.0])
    assert_array_equal(index.value_ranks([5], segments="b").rank, [1.5])


def test_display_ranges_do_not_change_scope():
    index = bn.RankIndex(_pages())
    result = index.query(display=[(0, 1), (7, 8)])
    assert_array_equal(result.start, [0, 7])
    assert_array_equal(result.stop, [1, 8])
    assert_array_equal(result.rank, [3.0, 3.0])
    assert_array_equal(result.count, [5, 5])
    assert_array_equal(result.contributed, [3, 2])


def test_each_run_keeps_original_range():
    index = bn.RankIndex(_pages())
    result = index.query()
    assert_array_equal(result.value, [5, 7, 5, 9])
    assert_array_equal(result.start, [0, 3, 7, 9])
    assert_array_equal(result.stop, [3, 7, 9, 10])
    assert_array_equal(result.page, [0, 0, 1, 1])


def test_missing_and_excluded_are_distinct():
    index = bn.RankIndex(
        bn.CountPage(
            [np.nan, 5, 7, 8],
            [2, 3, 4, 1],
            eligible=[True, True, False, True],
        )
    )
    result = index.query()
    assert_array_equal(result.status, ["missing", "ok", "excluded", "ok"])
    assert_array_equal(result.value[1], 5)
    assert result.rank[0] != result.rank[0]
    assert result.rank[2] != result.rank[2]
    assert_array_equal(result.count, [0, 3, 0, 1])
    assert_array_equal(index.value_ranks([5, 7, 8]).rank, [2.0, np.nan, 4.0])


def test_missing_does_not_enter_denominator():
    expanded = np.array([np.nan, np.nan, 5, 5, 5, 7, 7, 7, 7])
    index = bn.RankIndex(bn.CountPage([np.nan, 5, 7], [2, 3, 4]))
    for value in (5, 7):
        expected = bn.nanrankdata(expanded)[np.flatnonzero(expanded == value)[0]]
        assert index.rank(value) == Fraction(int(expected * 2), 2)


def test_huge_counts_keep_half_rank_exact():
    counts = [2**53 + 2, 2**53 + 4]
    index = bn.RankIndex(bn.CountPage([5, 7], counts))
    result = index.value_ranks([5, 7])
    assert result.rank.dtype == object
    assert result.rank[0] == Fraction(2**53 + 3, 2)
    assert result.rank[1] == Fraction(3 * 2**53 + 9, 2)
    assert_array_equal(result.rank2, [2**53 + 3, 3 * 2**53 + 9])
    assert_array_equal(result.count, counts)


def test_small_ranks_stay_numeric():
    index = bn.RankIndex(_pages())
    result = index.value_ranks()
    assert result.rank.dtype == np.float64
    assert result.rank2.dtype == np.int64


def test_overlapping_ranges_count_once():
    first = bn.CountPage([5, 7], [3, 4], starts=[0, 3])
    second = bn.CountPage([5, 9], [2, 1], starts=[5, 7])
    index = bn.RankIndex([first, second])
    result = index.value_ranks([5, 7, 9], ranges=[(0, 6), (5, 8)])
    assert_array_equal(result.count, [3, 4, 1])
    assert_array_equal(result.rank, [2.0, 5.5, 8.0])


def test_overlapping_original_page_ranges_count_once():
    first = bn.CountPage([5, 7], [3, 4], starts=[0, 3])
    second = bn.CountPage([7, 9], [2, 1], starts=[5, 7])
    index = bn.RankIndex([first, second])
    result = index.value_ranks([7], ranges=(0, 8))
    assert_array_equal(result.count, [4])
    assert result.rank[0] == Fraction(11, 2)


def test_identical_original_positions_count_once():
    first = bn.CountPage([5], [3], starts=[0])
    second = bn.CountPage([5], [3], starts=[0])
    index = bn.RankIndex([first, second])
    assert_array_equal(index.value_ranks([5]).count, [3])
    assert_array_equal(index.value_ranks([5]).rank, [2.0])


def test_query_partial_cell_keeps_full_scope():
    index = bn.RankIndex(_pages())
    result = index.query(pages=1, display=(7, 8))
    assert_array_equal(result.value, [5])
    assert_array_equal(result.rank, [1.5])
    assert_array_equal(result.count, [2])
    assert_array_equal(result.start, [7])
    assert_array_equal(result.stop, [8])


def test_query_value_filter():
    index = bn.RankIndex(_pages())
    result = index.query(values=[5])
    assert_array_equal(result.value, [5, 5])
    assert_array_equal(result.rank, [3.0, 3.0])


def test_ragged_and_matrix_inputs_match():
    pages = bn.RankIndex([np.array([5, 7]), np.array([5, 9])], counts=[[3, 4], [2, 1]])
    matrix = bn.RankIndex(
        values=np.array([[5, 7], [5, 9]]), counts=np.array([[3, 4], [2, 1]])
    )
    assert_array_equal(pages.query().value, matrix.query().value)
    assert_array_equal(pages.query().rank, matrix.query().rank)


def test_wrapper_accepts_page_objects():
    result = bn.rankdata_counts(_pages(), scope_pages=1)
    assert_array_equal(result.value, [5, 9])
    assert_array_equal(result.rank, [1.5, 3.0])


def test_append_continues_position_cursor():
    index = bn.RankIndex([bn.CountPage([5, 7], [3, 4])])
    index.add_page([5, 9], [2, 1])
    result = index.query()
    assert_array_equal(result.start, [0, 3, 7, 9])
    assert_array_equal(result.stop, [3, 7, 9, 10])


@pytest.mark.parametrize("dtype", DTYPES)
def test_against_nanrankdata(dtype):
    rs = np.random.RandomState(42)
    values = np.array([0, 1, 2, 3, 4, 5], dtype=dtype)
    counts = rs.randint(1, 8, size=len(values))
    if np.issubdtype(dtype, np.floating):
        page_values = np.concatenate([[np.nan], values])
        page_counts = np.concatenate([[2], counts])
        expanded = np.repeat(page_values, page_counts)
    else:
        page_values = values
        page_counts = counts
        expanded = np.repeat(values, counts)
    expected = bn.slow.nanrankdata(expanded)
    index = bn.RankIndex(bn.CountPage(page_values, page_counts))
    for value in np.unique(values):
        positions = np.flatnonzero(expanded == value)
        assert index.rank(value) == Fraction(int(expected[positions[0]] * 2), 2)
        assert index.count(value) == len(positions)


def test_random_subsets_against_expansion():
    rs = np.random.RandomState(7)
    for _ in range(25):
        n_runs = rs.randint(1, 10)
        values = np.sort(rs.randint(0, 6, size=n_runs))
        counts = rs.randint(1, 6, size=n_runs)
        starts = np.cumsum(np.r_[0, counts[:-1]])
        page = bn.CountPage(values, counts)
        index = bn.RankIndex(page)
        for _ in range(5):
            lo = rs.randint(0, int(starts[-1] + counts[-1]))
            hi = rs.randint(lo, int(starts[-1] + counts[-1]) + 1)
            expanded = np.repeat(values, counts)[lo:hi]
            expected = bn.slow.nanrankdata(expanded)
            for value in np.unique(expanded):
                positions = np.flatnonzero(expanded == value)
                assert index.rank(value, ranges=(lo, hi)) == Fraction(
                    int(expected[positions[0]] * 2), 2
                )
                assert index.count(value, ranges=(lo, hi)) == len(positions)
