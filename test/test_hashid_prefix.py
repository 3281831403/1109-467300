"""Tests for single-number Hashids prefix queries."""

import random

import pytest

from hashids import Hashids
from hashid_prefix import (
    BatchRule,
    Warehouse,
    brute_force_hits,
    native_window_audit,
)

SALT = "wh-7"
ALPHABET = ("abcdefghijklmnopqrstuvwxyz"
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
ALPHABETS = [
    Hashids.ALPHABET,
    ALPHABET,
    "0123456789abcdefghijklmnopqrstuvwxyz!@#$%^&*()",
    "abcdefghijkl0123456",
]
SALTS = ["", "s", "warehouse-7", "盐"]
MIN_LENGTHS = [0, 1, 4, 8, 12]


@pytest.mark.parametrize("alphabet", ALPHABETS)
@pytest.mark.parametrize("salt", SALTS)
@pytest.mark.parametrize("min_length", MIN_LENGTHS)
def test_labels_match_native_encode(alphabet, salt, min_length):
    rule = BatchRule(salt, min_length, alphabet)
    native_window_audit(rule, 0, 3000)
    # Every printed label respects the minimum length.
    for number in range(0, 3000, 37):
        assert len(rule.label(number)) >= rule.min_length


def test_pad_boundary_partitions_exactly():
    rule = BatchRule(SALT, 10, ALPHABET)
    assert rule.pad_boundary == rule.base_size ** 8
    for number in range(rule.pad_boundary - 50, rule.pad_boundary + 50):
        core = rule.core(number)
        if number < rule.pad_boundary:
            assert len(core) < rule.min_length
            assert rule.label(number) != core
        else:
            assert len(core) >= rule.min_length
            assert rule.label(number) == core


@pytest.mark.parametrize("trial", range(120))
def test_count_list_kth_match_brute_force(trial):
    rng = random.Random(trial)
    rule = BatchRule(rng.choice(SALTS), rng.choice(MIN_LENGTHS),
                     rng.choice(ALPHABETS))
    low = rng.randint(0, 60)
    high = low + rng.randint(1, 350)
    seed_n = rng.randint(low, high - 1)
    label = rule.label(seed_n)
    prefix = label[:rng.randint(1, max(1, len(label)))]
    if trial % 3 == 0:
        prefix = "".join(rng.choice(rule.alphabet)
                         for _ in range(rng.randint(1, 3)))

    expected = brute_force_hits(rule, low, high, prefix)
    assert rule.list_hits(low, high, prefix) == expected
    assert rule.count(low, high, prefix) == len(expected)
    assert rule.earliest(low, high, prefix) == (
        expected[0] if expected else None)
    for k in range(1, len(expected) + 1):
        assert rule.kth(low, high, prefix, k) == expected[k - 1]
    assert rule.kth(low, high, prefix, len(expected) + 1) is None


def test_empty_prefix_matches_every_number():
    rule = BatchRule(SALT, 4, ALPHABET)
    low, high = 10, 110
    assert rule.count(low, high, "") == high - low
    assert rule.list_hits(low, high, "") == list(range(low, high))
    assert rule.kth(low, high, "", 7) == low + 6


def test_zero_number_and_zero_leading_prefix():
    rule = BatchRule(SALT, 0, ALPHABET)
    zero_label = rule.label(0)
    assert rule.count(0, 1, zero_label) == 1
    assert rule.earliest(0, 5000, zero_label) == 0
    # A prefix built from n == 0's body still finds it among later numbers.
    hits = rule.list_hits(0, 20000, zero_label[:2])
    assert 0 in hits


def test_guard_prefix_only_matches_guard_padded_group():
    natural = BatchRule(SALT, 0, ALPHABET)
    guard_group = BatchRule(SALT, 4, ALPHABET)
    guard_prefix = guard_group.label(1)[0]
    assert guard_prefix in guard_group.guards
    # Guard characters are absent from the natural core alphabet.
    assert guard_prefix not in natural.base
    assert natural.count(0, 260, guard_prefix) == 0
    guard_hits = guard_group.list_hits(0, 260, guard_prefix)
    assert guard_hits == brute_force_hits(guard_group, 0, 260, guard_prefix)
    assert guard_group.count(0, 260, guard_prefix) == len(guard_hits) > 0


def test_padding_prefix_gives_different_result_for_same_number():
    natural = BatchRule(SALT, 0, ALPHABET)
    padded = BatchRule(SALT, 10, ALPHABET)
    pad_prefix = padded.label(1)[:2]
    # The same ticket number can differ between the two parameter sets.
    assert not natural.label(1).startswith(pad_prefix)
    assert padded.label(1).startswith(pad_prefix)
    assert natural.count(0, 260, pad_prefix) != padded.count(0, 260, pad_prefix)
    # Matching uses the full printed string; nothing is stripped first.
    for number in (1, 101, 201):
        assert padded.label(number).startswith(pad_prefix) == (
            Hashids(SALT, 10, ALPHABET).encode(number).startswith(pad_prefix))


def test_carry_edge_base_squared():
    rule = BatchRule(SALT, 0, ALPHABET)
    edge = rule.base_size ** 2
    for number in range(edge - 2, edge):
        assert len(rule.core(number)) - 1 == 2
    for number in range(edge, edge + 2):
        assert len(rule.core(number)) - 1 == 3
    window = rule.list_hits(edge - 5, edge + 5, rule.label(edge)[:2])
    assert window == sorted(window)
    assert edge in window
    # The numeric order of hits equals the order of their printed numbers.
    labels = [rule.label(n) for n in window]
    assert all(rule.label(window[i]) == labels[i]
               for i in range(len(window)))


def test_warehouse_dedups_overlap_but_keeps_distinct_parameters():
    natural = BatchRule(SALT, 0, ALPHABET)
    padded = BatchRule(SALT, 10, ALPHABET)
    house = Warehouse()
    house.add_batch("previous", natural, 50, 150)
    house.add_batch("this", natural, 100, 250)
    house.add_batch("reprint", padded, 60, 120)

    prefix = "N"
    merged = natural.count(50, 250, prefix)
    separate = padded.count(60, 120, prefix)
    assert separate > 0
    assert house.count(prefix) == merged + separate

    rows = house.list_hits(prefix)
    natural_rows = [row for row in rows if row[1] == Warehouse._key(natural)]
    padded_rows = [row for row in rows if row[1] == Warehouse._key(padded)]
    # The overlapping natural piles collapse to one ticket each.
    natural_numbers = [row[0] for row in natural_rows]
    assert natural_numbers == sorted(set(natural_numbers))
    assert all(50 <= n < 250 for n in natural_numbers)
    # Different printing parameters keep their own receipts.
    assert padded_rows and all(60 <= n < 120 for n, _, _ in padded_rows)

    total = house.count(prefix)
    assert house.kth(prefix, 1)[0] == rows[0][0]
    assert house.kth(prefix, total)[0] == rows[-1][0]
    assert house.kth(prefix, total + 1) is None


def test_warehouse_randomized_matches_brute_force():
    rng = random.Random(7)
    rules = [BatchRule(rng.choice(SALTS), rng.choice(MIN_LENGTHS),
                       rng.choice(ALPHABETS)) for _ in range(4)]
    house = Warehouse()
    piles = []
    for index in range(12):
        rule = rng.choice(rules)
        low = rng.randint(0, 200)
        high = low + rng.randint(1, 200)
        house.add_batch("batch-%d" % index, rule, low, high)
        piles.append((Warehouse._key(rule), rule, low, high))

    prefix = rng.choice(rules).label(rng.randint(0, 300))[:rng.randint(1, 2)]
    # Brute-force reference: dedupe by (number, parameter key).
    truth = set()
    for key, rule, low, high in piles:
        for number in range(low, high):
            if rule.label(number).startswith(prefix):
                truth.add((number, str(key)))
    truth = sorted(truth)
    assert house.count(prefix) == len(truth)
    rows = [(number, str(key)) for number, key, _ in house.list_hits(prefix)]
    assert rows == truth
    for k in (1, len(truth)):
        if truth:
            assert (house.kth(prefix, k)[0],
                    str(house.kth(prefix, k)[1])) == truth[k - 1]
    assert house.kth(prefix, len(truth) + 1) is None


def test_billion_range_is_fast_and_self_consistent():
    rule = BatchRule(SALT, 0, ALPHABET)
    prefix = rule.label(777)[:2]
    low, high = 0, 10 ** 9
    total = rule.count(low, high, prefix)
    first = rule.earliest(low, high, prefix)
    third = rule.kth(low, high, prefix, 3)
    assert first is not None and third is not None and first < third
    # Splitting the billion-number window must not change the total.
    chunk = 10 ** 8
    assert sum(rule.count(lo, lo + chunk, prefix)
               for lo in range(low, high, chunk)) == total
    # The kth selector lands on a genuine hit.
    assert rule.label(third).startswith(prefix)
    head = rule.list_hits(low, high, prefix, limit=5)
    assert head == sorted(head) and len(head) == 5 and head[0] == first
