import itertools
import random

import pytest

from ordered_set import OrderedSet
from ordered_set.reorder import (
    PrecedenceCycleError,
    ReorderReport,
    explain_reorder,
    find_cycle,
    reorder,
    reorder_with_new_codes,
)


def inversions(sequence, old_index):
    """Count old-code pairs that appear in the opposite order from the old list."""
    positions = [old_index[item] for item in sequence if item in old_index]
    return sum(
        positions[i] > positions[j]
        for i in range(len(positions))
        for j in range(i + 1, len(positions))
    )


def obeys(sequence, rules):
    position = {item: index for index, item in enumerate(sequence)}
    return all(position[before] < position[after] for before, after in rules)


def best_order(old, rules, new=()):
    """Brute-force reference implementation for small inputs."""
    old_index = {item: index for index, item in enumerate(old)}
    items = list(old) + list(new)
    best = None
    for candidate in itertools.permutations(items):
        if not obeys(candidate, rules):
            continue
        cost = inversions(candidate, old_index)
        key = tuple(old_index[item] for item in candidate if item in old_index)
        if best is None or (cost, key) < (best[0], best[1]):
            best = (cost, key, candidate)
    return best


def test_sample_problem():
    old = OrderedSet("ABCDE")
    old_index = {item: index for index, item in enumerate(old)}
    result = reorder(old, [("E", "A"), ("E", "B")])

    assert result == OrderedSet("EABCD")
    assert inversions(result, old_index) == 4
    # The old-greedy answer, C D E A B, would invert six pairs.
    assert inversions(OrderedSet("CDEAB"), old_index) == 6


def test_old_set_is_not_modified():
    old = OrderedSet("ABCDE")
    reorder(old, [("E", "A")])

    assert old == OrderedSet("ABCDE")
    assert old.index("A") == 0
    assert old[0] == "A"


def test_result_supports_key_and_position_lookup():
    old = OrderedSet("ABCDE")
    result = reorder(old, [("E", "A"), ("E", "B")])

    assert result.index("E") == 0
    assert result.index(["E", "A"]) == [0, 1]
    assert result[0] == "E"
    assert result[1:3] == OrderedSet("AB")


def test_new_code_indirect_constraint_is_explained():
    old = OrderedSet("ABCDE")
    report = explain_reorder(old, [("B", "N"), ("N", "A")])

    assert isinstance(report, ReorderReport)
    assert report.order == OrderedSet("BNACDE")
    assert report.new_items == ["N"]
    assert ("B", "A") in report.inverted_pairs
    assert report.causes[("B", "A")] == [("B", "N"), ("N", "A")]
    assert report.cause_paths[("B", "A")] == ["B", "N", "A"]


def test_new_codes_use_registration_order():
    old = OrderedSet("ABCD")
    result = reorder(old, [("Z", "A"), ("Y", "A"), ("Z", "B")])

    assert [item for item in result if item not in old] == ["Z", "Y"]


def test_multiple_workshop_groups_combine():
    old = OrderedSet("ABCDE")

    assert reorder(old, [("E", "A")], [("E", "B")]) == OrderedSet("EABCD")
    assert reorder(old, {"E": ["A", "B"]}) == OrderedSet("EABCD")
    assert reorder(old, ("E", "A")) == OrderedSet("BCDEA")


def test_cycle_reports_concrete_rule_ring():
    old = OrderedSet("ABC")

    with pytest.raises(PrecedenceCycleError) as caught:
        reorder(old, [("A", "B"), ("B", "C"), ("C", "A")])

    error = caught.value
    assert error.cycle == ["A", "B", "C", "A"]
    assert error.rules == [("A", "B"), ("B", "C"), ("C", "A")]
    assert error.rule_indices == [0, 1, 2]


def test_cycle_involving_new_code():
    old = OrderedSet("AB")

    with pytest.raises(PrecedenceCycleError) as caught:
        reorder(old, [("A", "N"), ("N", "B"), ("B", "A")])

    assert caught.value.cycle[0] == caught.value.cycle[-1]
    assert set(caught.value.cycle) == {"A", "B", "N"}


def test_explain_flag_on_reorder():
    report = reorder(OrderedSet("AB"), [("B", "A")], explain=True)

    assert isinstance(report, ReorderReport)
    assert report.order == OrderedSet("BA")


def test_empty_rules_preserve_order():
    assert reorder(OrderedSet("ABCDE")) == OrderedSet("ABCDE")


def test_large_sparse_input_stays_fast_and_valid():
    old = OrderedSet("X%03d" % index for index in range(300))
    rules = [("X250", "X010"), ("X200", "X020")]

    result = reorder(old, rules)

    assert obeys(result, rules)
    assert len(result) == 300


def test_old_order_controls_tie_break():
    # Both rotations invert one pair; the tie-break prefers the one that keeps
    # the earliest old position as early as possible.
    old = OrderedSet([0, 1, 2, 3, 5, 4])

    assert reorder(old, [(4, 5)]) == OrderedSet([0, 1, 2, 3, 4, 5])


def test_find_cycle_returns_checkable_ring():
    assert find_cycle([("A", "B"), ("B", "C"), ("C", "A")]) == ["A", "B", "C", "A"]
    assert find_cycle([("A", "B"), ("B", "C")]) is None


def test_reorder_with_declared_new_codes():
    result = reorder_with_new_codes("AB", ["N", "M"], [("N", "A")])

    assert result == OrderedSet("NABM")
    assert [item for item in result if item not in "AB"] == ["N", "M"]


def test_tuple_codes_are_ordered_atomically():
    old = OrderedSet([("x", 1), ("y", 2)])

    assert reorder(old, [(("y", 2), ("x", 1))]) == OrderedSet([("y", 2), ("x", 1)])


def test_invalid_rule_group():
    with pytest.raises(TypeError):
        reorder(OrderedSet("AB"), "not a rule")


@pytest.mark.parametrize("seed", range(8))
def test_matches_brute_force(seed):
    rng = random.Random(seed)
    old = list("ABCD")
    rng.shuffle(old)
    new = ["N0", "N1"][: rng.randint(0, 2)]
    items = old + new
    topology = list(items)
    rng.shuffle(topology)
    rules = [
        (topology[i], topology[j])
        for i in range(len(topology))
        for j in range(i + 1, len(topology))
        if rng.random() < 0.3
    ]

    expected_cost, expected_key, _ = best_order(old, rules, new)
    result = reorder(OrderedSet(old), rules)
    old_index = {item: index for index, item in enumerate(old)}

    assert obeys(result, rules)
    assert inversions(result, old_index) == expected_cost
    assert tuple(old_index[item] for item in result if item in old_index) == expected_key
