import random

import pytest

from toolz.ledger import (Outcome, build_ledger, query_ledger, replay_bin,
                          safe_openings)


def pairs(*items):
    return list(items)


def test_example_from_spec():
    ledger = build_ledger(pairs(('a', 5), ('a', -5)), capacity=(0, 10))
    result = query_ledger(ledger, 'a', [5, 8])

    assert result[5].final == 5
    assert result[5].first_position is None
    assert result[5].first_bound is None
    assert result[5].total_upper == 0
    assert result[5].total_lower == 0

    assert result[8].final == 5
    assert result[8].first_position == 0
    assert result[8].first_bound == 'upper'
    assert result[8].first_clipped == 3
    assert result[8].total_upper == 3
    assert result[8].total_lower == 0

    assert safe_openings(ledger, 'a') == (0, 5)


def test_other_bins_are_not_applied():
    stream = [('a', 5), ('b', -9), ('a', -5)]
    ledger = build_ledger(stream, capacity=(0, 10))

    for opening in (5, 8):
        assert ledger.query('a', [opening])[opening] == \
            replay_bin(stream, 'a', [opening], capacity=(0, 10))[opening]

    b_result = ledger.query('b', [5])[5]
    assert b_result.final == 0
    assert b_result.first_position == 1
    assert b_result.first_bound == 'lower'
    assert b_result.first_clipped == 4


def test_window_uses_original_positions():
    stream = [('a', 2), ('b', 7), ('a', 3), ('a', -8), ('a', 6)]
    ledger = build_ledger(stream, capacity=(0, 10))

    window = ledger.query('a', [3, 9], start=2, end=5)
    assert window[3].final == 6
    assert window[3].first_position == 3
    assert window[3].first_bound == 'lower'
    assert window[3].first_clipped == 2
    assert window[9].final == 8
    assert window[9].first_position == 2
    assert window[9].first_bound == 'upper'
    assert window[9].first_clipped == 2

    assert ledger.query('a', [10], start=0, end=2)[10].final == 10
    assert ledger.query('a', [10], start=0, end=2)[10].first_position == 0
    assert ledger.query('a', [10], start=0, end=2)[10].first_clipped == 2


def test_empty_window():
    ledger = build_ledger([('a', 5), ('a', -5)], capacity=(0, 10))
    result = ledger.query('a', [0, 10], start=1, end=1)
    assert result[0].final == 0
    assert result[10].final == 10
    assert result[10].first_position is None
    assert ledger.safe_openings('a', start=1, end=1) == (0, 10)


def test_upper_and_lower_spill_totals():
    stream = [('a', 4), ('a', -8), ('a', 12), ('a', -13)]
    ledger = build_ledger(stream, capacity=(0, 10))
    result = ledger.query('a', [5])[5]

    assert result.final == 0
    assert result.first_position == 2
    assert result.first_bound == 'upper'
    assert result.first_clipped == 3
    assert result.total_upper == 3
    assert result.total_lower == 3


def test_first_breach_is_the_earliest_one():
    stream = [('a', 20), ('a', -30), ('a', 5)]
    ledger = build_ledger(stream, capacity=(-10, 10))
    result = ledger.query('a', [5])[5]

    assert result.first_position == 0
    assert result.first_bound == 'upper'
    assert result.first_clipped == 15
    assert result.final == -5


def test_per_bin_capacity():
    capacities = {'a': (0, 10), 'b': (2, 4)}
    stream = [('a', 5), ('b', 5), ('a', -8), ('b', -5)]
    ledger = build_ledger(stream, capacity=capacities)

    assert ledger.bounds('a') == (0, 10)
    assert ledger.bounds('b') == (2, 4)
    assert ledger.query('a', [3])[3].final == 0
    assert ledger.query('b', [4])[4].final == 2


def test_callable_capacity_and_custom_accessors():
    def capacity(bin_):
        return (0, bin_)

    def key(item):
        return item['bin']

    def delta(item):
        return item['delta']

    stream = [{'bin': 4, 'delta': 3}, {'bin': 4, 'delta': 3},
              {'bin': 9, 'delta': 12}]
    ledger = build_ledger(stream, key=key, delta=delta, capacity=capacity)

    assert ledger.query(4, [1])[1].final == 4
    assert ledger.query(4, [1])[1].first_position == 1
    assert ledger.query(4, [1])[1].first_clipped == 3
    assert ledger.query(9, [0])[0].final == 9


def test_namedtuple_and_bounds_validation():
    ledger = build_ledger([('a', 5)], capacity=(0, 10))
    outcome = ledger.query('a', [3])[3]
    assert isinstance(outcome, Outcome)
    assert outcome._fields == (
        'final', 'first_position', 'first_bound', 'first_clipped',
        'total_upper', 'total_lower')

    with pytest.raises(ValueError):
        ledger.query('a', [11])
    with pytest.raises(ValueError):
        ledger.query('a', [-1])
    with pytest.raises(ValueError):
        build_ledger([('a', 1)], capacity=(10, 0))


def test_default_capacity_is_zero_to_infinity():
    ledger = build_ledger([('a', 5), ('a', -9)])
    assert ledger.query('a', [5])[5].final == 1
    assert ledger.query('a', [5])[5].first_position is None
    assert ledger.query('a', [5])[5].total_lower == 0
    assert ledger.safe_openings('a') == (4, float('inf'))


def test_duplicate_openings_are_evaluated():
    ledger = build_ledger([('a', 3)], capacity=(0, 5))
    result = ledger.query('a', [2, 2, 4, 4])
    assert result[2].final == 5
    assert result[4].final == 5
    assert result[4].first_position == 0


def test_unknown_key_raises():
    ledger = build_ledger([('a', 3)], capacity=(0, 10))
    with pytest.raises(KeyError):
        ledger.query('missing', [1])


def test_log_blocks_do_not_change_results():
    stream = [('a', (index * 37) % 17 - 8) for index in range(200)]
    small = build_ledger(stream, capacity=(-10, 10), block_size=1)
    large = build_ledger(stream, capacity=(-10, 10), block_size=1024)
    openings = range(-10, 11)
    for start, end in [(None, None), (0, 50), (73, 120), (199, 200),
                       (50, 51), (0, 1)]:
        assert small.query('a', openings, start, end) == \
            large.query('a', openings, start, end)
        assert small.safe_openings('a', start, end) == \
            large.safe_openings('a', start, end)


def test_differential_against_replay():
    rng = random.Random(12345)
    for _ in range(200):
        lower = rng.randint(-5, 2)
        upper = lower + rng.choice([1, 2, 3, 5, 10, 20])
        stream = [(rng.choice('abc'), rng.randint(-upper + lower - 8,
                                                   upper - lower + 8))
                  for _ in range(rng.randint(0, 40))]
        block_size = rng.choice([1, 2, 3, 7, 1024])
        ledger = build_ledger(stream, capacity=(lower, upper),
                              block_size=block_size)
        openings = list(range(lower, upper + 1))
        positions = range(len(stream))
        windows = [(None, None)]
        for _ in range(4):
            start = rng.choice(positions) if positions else 0
            end = rng.choice(positions) if positions else 0
            windows.append((min(start, end), max(start, end)))
        for key in 'abc':
            if key not in ledger:
                continue
            for start, end in windows:
                expected = replay_bin(stream, key, openings, start=start,
                                      end=end, capacity=(lower, upper))
                assert ledger.query(key, openings, start, end) == expected
                safe = [opening for opening in openings
                        if expected[opening].first_position is None]
                assert ledger.safe_openings(key, start, end) == \
                    (None if not safe else (safe[0], safe[-1]))
