"""Tests for forensic recovery of move_argmax (window, min_count)."""

import time

import numpy as np
import pytest

import bottleneck as bn
from bottleneck.forensics import legal_pairs, recover_config


def brute_force_pairs(a, receipts, max_window):
    """Reference: evaluate every legal pair with the slow entry point."""
    survivors = set()
    for window, min_count in legal_pairs(max_window):
        output = bn.slow.move_argmax(a, window=window, min_count=min_count)
        ok = True
        for slot, archived in receipts.items():
            actual = output[slot]
            if np.isnan(archived):
                if not np.isnan(actual):
                    ok = False
                    break
            elif np.isnan(actual) or actual != archived:
                ok = False
                break
        if ok:
            survivors.add((window, min_count))
    return survivors


def test_example_narrows_to_three_pairs():
    a = np.array([4.0, np.nan, 4.0, 2.0, 5.0])
    result = recover_config(a, {2: np.nan, 3: 1})

    assert result.is_solved()
    assert set(result.pairs) == {(2, 2), (4, 3), (5, 3)}
    assert [c.window for c in result.candidates] == [2, 4, 5]

    by_window = {c.window: c for c in result.candidates}
    assert by_window[2].min_count_lo == by_window[2].min_count_hi == 2
    assert by_window[4].min_count_lo == by_window[4].min_count_hi == 3
    assert by_window[5].min_count_lo == by_window[5].min_count_hi == 3

    # At slot 3 the window holds three valid samples and the nearer 4
    # (slot 2, rightmost tie of the two 4s) must be the chosen peak.
    for window in (4, 5):
        slot, archived, count, peak_slot = by_window[window].audit[1]
        assert slot == 3
        assert archived == 1
        assert count == 3
        assert peak_slot == 2


def test_slot_zero_distance_zero_makes_it_unsolvable():
    a = np.array([4.0, np.nan, 4.0, 2.0, 5.0])
    receipts = {2: np.nan, 3: 1, 0: 0}
    result = recover_config(a, receipts)

    assert not result.is_solved()
    assert result.candidates == ()
    assert result.witness

    all_pairs = set(legal_pairs(5))
    covered = set()
    for window, min_count in all_pairs:
        output = bn.slow.move_argmax(a, window=window, min_count=min_count)
        for slot, archived in result.witness:
            actual = output[slot]
            disagrees = np.isnan(archived) != np.isnan(actual) or (
                not np.isnan(archived) and actual != archived
            )
            if disagrees:
                covered.add((window, min_count))
                break
    assert covered == all_pairs
    receipt_indices = {(slot,) for slot in receipts}
    assert {index for index, _ in result.witness}.issubset(receipt_indices)


def test_runs_match_brute_force_on_random_archives():
    rs = np.random.RandomState(20261201)
    for _ in range(40):
        size = rs.randint(4, 10)
        a = rs.standard_normal(size).astype(np.float64)
        a[rs.rand(size) < 0.3] = np.nan
        max_window = rs.randint(1, size + 1)
        slots = rs.choice(size, size=rs.randint(1, 4), replace=False)

        receipts = {}
        for slot in slots:
            if rs.rand() < 0.4:
                receipts[int(slot)] = np.nan
            else:
                window = rs.randint(1, max_window + 1)
                output = bn.slow.move_argmax(a, window=window, min_count=1)
                receipts[int(slot)] = output[int(slot)]

        result = recover_config(a, receipts, max_window=max_window)
        expected = brute_force_pairs(a, receipts, max_window)
        assert set(result.pairs) == expected

        for candidate in result.candidates:
            for slot, archived, count, peak_slot in candidate.audit:
                start = max(0, slot - candidate.window + 1)
                assert count == np.sum(~np.isnan(a[start : slot + 1]))
                if not np.isnan(archived):
                    assert peak_slot == slot - int(archived)
                    assert a[peak_slot] == np.nanmax(a[start : slot + 1])

            # Every min_count in the reported range reproduces the
            # receipts; values just outside the range fail.
            window = candidate.window
            for min_count in candidate.pairs:
                output = bn.move_argmax(a, window=window, min_count=min_count[1])
                for slot, archived in receipts.items():
                    actual = output[slot]
                    if np.isnan(archived):
                        assert np.isnan(actual)
                    else:
                        assert actual == archived
            for min_count in (
                candidate.min_count_lo - 1,
                candidate.min_count_hi + 1,
            ):
                if 1 <= min_count <= window:
                    output = bn.move_argmax(a, window=window, min_count=min_count)
                    assert any(
                        np.isnan(archived) != np.isnan(output[slot])
                        or (not np.isnan(archived) and output[slot] != archived)
                        for slot, archived in receipts.items()
                    )


def test_tie_resolves_to_rightmost_peak():
    a = np.array([5.0, 1.0, 5.0, 0.0])
    result = recover_config(a, {2: 0})
    # Window 3 at slot 2 is [5, 1, 5]; the rightmost 5 wins, distance 0.
    assert (3, 1) in set(result.pairs)
    candidate = next(c for c in result.candidates if c.window == 3)
    assert candidate.audit[0] == (2, 0.0, 3, 2)


def test_all_nan_window_forces_nan_for_every_min_count():
    a = np.array([np.nan, np.nan, 1.0])
    result = recover_config(a, {1: np.nan}, max_window=2)
    assert set(result.pairs) == set(legal_pairs(2))
    for candidate in result.candidates:
        assert candidate.audit[0] == (1, np.nan, 0, -1)


def test_two_dimensional_axis():
    rs = np.random.RandomState(7)
    a = rs.standard_normal((3, 8))
    a[rs.rand(*a.shape) < 0.3] = np.nan
    receipts = {(1, 4): np.nan, (2, 6): 1.0}

    result = recover_config(a, receipts, axis=1)
    for window, min_count in result.pairs:
        output = bn.move_argmax(a, window=window, min_count=min_count, axis=1)
        for (row, slot), archived in receipts.items():
            actual = output[row, slot]
            if np.isnan(archived):
                assert np.isnan(actual)
            else:
                assert actual == archived


def test_invalid_inputs():
    a = np.array([1.0, 2.0, 3.0])
    with pytest.raises(ValueError):
        recover_config(np.array(1.0), {0: 0.0})
    with pytest.raises(ValueError):
        recover_config(a, {3: 0.0})
    with pytest.raises(ValueError):
        recover_config(a, {0: 0.0}, max_window=4)
    with pytest.raises(ValueError):
        recover_config(a, {(0, 0): 0.0})


def test_long_archive_uses_one_pass_per_window(monkeypatch):
    from bottleneck import forensics

    size = 3_000_019
    a = np.random.default_rng(11).standard_normal(size)
    a[10:1_000_010] = np.nan
    a[2_000_000:2_900_000] = np.nan

    true_window, true_min_count = 37, 5
    full = bn.move_argmax(a, window=true_window, min_count=true_min_count)
    receipt_slots = [5, 1_500_003, 2_950_007, size - 1]
    receipts = {slot: full[slot] for slot in receipt_slots}

    calls = []
    original = forensics.move_argmax

    def counting(a, window, min_count, axis=-1):
        calls.append((window, min_count))
        return original(a, window=window, min_count=min_count, axis=axis)

    monkeypatch.setattr(forensics, "move_argmax", counting)
    start = time.monotonic()
    result = forensics.recover_config(a, receipts, max_window=64)
    elapsed = time.monotonic() - start

    assert len(calls) == 64
    assert all(min_count == 1 for _, min_count in calls)
    assert elapsed < 30
    assert (true_window, true_min_count) in set(result.pairs)

    # Every surviving pair really reproduces each archived receipt.
    for window, min_count in result.pairs:
        output = bn.move_argmax(a, window=window, min_count=min_count)
        for slot, archived in receipts.items():
            actual = output[slot]
            if np.isnan(archived):
                assert np.isnan(actual)
            else:
                assert actual == archived
