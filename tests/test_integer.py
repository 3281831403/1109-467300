# -*- coding: utf-8 -*-
"""
Tests for the explicitly selected exact integer binning added to jenkspy.

These cover:
  - the 2**53 / -2**63 precision scenarios from the task spec;
  - exact mathematical cost comparison and the lexicographic tie-break;
  - keeping equal-valued rows in the same class;
  - the "value exactly on an upper bound goes to the lower class" rule;
  - the handover report / JSON round-trip where the next shift classifies
    using saved breaks only and row labels + within-group order line up;
  - parity with an exhaustive brute-force reference on small random cases;
  - input validation and the unchanged legacy float path.
"""
import json
import os
import tempfile
import unittest
from collections import Counter
from fractions import Fraction
from itertools import combinations

import numpy as np

import jenkspy
from jenkspy import (
    IntegerBreaks,
    IntegerJenksNaturalBreaks,
    JenksNaturalBreaks,
    build_integer_report,
    classify_integer_breaks,
    integer_jenks_breaks,
    jenks_breaks,
    load_integer_report,
    save_integer_report,
)
from jenkspy import integer as integer_module

N = 1 << 53
M = -(1 << 63)


def exact_group_cost(values):
    """True within-group sum of squared deviations as an exact Fraction."""
    count = len(values)
    total = sum(values)
    squares = sum(value * value for value in values)
    return Fraction(count * squares - total * total, count)


def weighted_segment_cost(values, weights, start, end):
    total_weight = sum(weights[start:end])
    total_sum = sum(weights[i] * values[i] for i in range(start, end))
    total_sq = sum(weights[i] * values[i] ** 2 for i in range(start, end))
    return Fraction(total_weight * total_sq - total_sum * total_sum, total_weight)


def reference_integer_breaks(rows, n_classes):
    """Exhaustive exact reference over partitions of the distinct values."""
    counts = Counter(rows)
    values = sorted(counts)
    weights = [counts[value] for value in values]
    m = len(values)
    k = n_classes

    best_cost = None
    best_bounds = None
    for cuts in combinations(range(1, m), k - 1):
        bounds = (0,) + cuts + (m,)
        cost = sum(
            (weighted_segment_cost(values, weights, a, b)
             for a, b in zip(bounds[:-1], bounds[1:])),
            Fraction(0),
        )
        internal_bounds = tuple(values[cut - 1] for cut in cuts)
        if (best_cost is None
                or cost < best_cost
                or (cost == best_cost and internal_bounds < best_bounds)):
            best_cost = cost
            best_bounds = internal_bounds
    breaks = [values[0]] + list(best_bounds) + [values[-1]]
    return breaks, best_cost


class NamedPrecisionScenarioTestCase(unittest.TestCase):
    def test_2_pow53_two_classes_low_first_three_cost_two(self):
        data = [N, N + 1, N + 2, N + 100]

        breaks = jenks_breaks(data, 2, integer=True)
        self.assertEqual(breaks, [N, N + 2, N + 100])
        self.assertTrue(all(type(value) is int for value in breaks))

        # The low class is exactly the first three original readings and its
        # true (exact mathematical) within-group sum of squared deviations is 2.
        low_values = [N, N + 1, N + 2]
        self.assertEqual(exact_group_cost(low_values), Fraction(2, 1))
        # The high class is the single N+100 reading, so its cost is 0.
        self.assertEqual(exact_group_cost([N + 100]), Fraction(0, 1))

        labels = IntegerBreaks(breaks).classify(data)
        self.assertEqual(labels, [0, 0, 0, 1])

        # All explicit selector spellings reach the same exact implementation.
        self.assertEqual(integer_jenks_breaks(data, 2), breaks)
        self.assertEqual(jenks_breaks(data, 2, exact=True), breaks)
        self.assertEqual(jenks_breaks(data, 2, method="integer"), breaks)
        self.assertEqual(jenks_breaks(data, 2, method="exact"), breaks)

    def test_add_negative_2_pow63_three_classes_new_value_alone_low(self):
        data = [M, N, N + 1, N + 2, N + 100]

        breaks = jenks_breaks(data, 3, integer=True)
        self.assertEqual(breaks, [M, M, N + 2, N + 100])
        self.assertTrue(all(type(value) is int for value in breaks))

        labels = IntegerBreaks(breaks).classify(data)
        self.assertEqual(labels, [0, 1, 1, 1, 2])

        # The two classes from the two-class scenario are untouched: the
        # [N, N+1, N+2] class keeps upper bound N+2 and [N+100] stays last.
        self.assertEqual(breaks[2], N + 2)
        self.assertEqual(breaks[3], N + 100)

        total_cost = (
            weighted_segment_cost([M, N, N + 1, N + 2, N + 100],
                                  [1, 1, 1, 1, 1], 0, 1)
            + weighted_segment_cost([M, N, N + 1, N + 2, N + 100],
                                    [1, 1, 1, 1, 1], 1, 4)
            + weighted_segment_cost([M, N, N + 1, N + 2, N + 100],
                                    [1, 1, 1, 1, 1], 4, 5)
        )
        self.assertEqual(total_cost, Fraction(2, 1))

    def test_arbitrary_precision_beyond_float64_integer_range(self):
        data = [2 ** 76, 2 ** 76, 3 ** 80]
        breaks = jenks_breaks(data, 2, integer=True)
        # The two equal huge values form the low class, the other huge value
        # the high class; no float rounding can represent these exactly.
        self.assertEqual(breaks, [2 ** 76, 2 ** 76, 3 ** 80])

    def test_numpy_int64_input(self):
        data = np.array([N, N + 1, N + 2, N + 100], dtype=np.int64)
        breaks = jenks_breaks(data, 2, integer=True)
        self.assertEqual(breaks, [N, N + 2, N + 100])
        self.assertTrue(all(type(value) is int for value in breaks))


class TieBreakTestCase(unittest.TestCase):
    def test_equal_cost_picks_lexicographically_smallest_bounds_k2(self):
        # Both cuts below have exact cost 5/2:
        #   [0,1] | [2,3,4] -> bounds (1,)
        #   [0,1,2] | [3,4] -> bounds (2,)
        # The lexicographically smallest internal upper bound is 1.
        self.assertEqual(
            jenks_breaks([0, 1, 2, 3, 4], 2, integer=True),
            [0, 1, 4],
        )

    def test_equal_cost_lexicographic_over_multiple_bounds(self):
        # Optimal cost is 1 with bound tuples (0, 2), (1, 2) and (1, 3);
        # (0, 2) is lexicographically smallest.
        self.assertEqual(
            jenks_breaks([0, 1, 2, 3, 4], 3, integer=True),
            [0, 0, 2, 4],
        )

    def test_negative_values_tie(self):
        self.assertEqual(
            jenks_breaks([-2, -1, 0, 1, 2], 2, integer=True),
            [-2, -1, 2],
        )

    def test_tie_break_matches_exhaustive_oracle_random(self):
        rng = np.random.default_rng(20261206)
        for _ in range(120):
            m = int(rng.integers(3, 8))
            k = int(rng.integers(1, m + 1))
            rows = [int(v) for v in rng.integers(-6, 7, size=int(rng.integers(m, m + 5)))]
            k = min(k, len(set(rows)))
            if k < 1:
                continue
            expected, _ = reference_integer_breaks(rows, k)
            self.assertEqual(jenks_breaks(rows, k, integer=True), expected)


class SameValueAndBoundaryRuleTestCase(unittest.TestCase):
    def test_equal_values_never_split(self):
        # Five rows at 5 (three) and 6 (two), four rows at 10.
        data = [5, 5, 5, 6, 6, 10, 10, 10, 10]
        breaks = jenks_breaks(data, 2, integer=True)
        self.assertEqual(breaks, [5, 6, 10])

        labels = IntegerBreaks(breaks).classify(data)
        self.assertEqual(labels, [0, 0, 0, 0, 0, 1, 1, 1, 1])

        # Every row sharing a value gets the same label.
        for value in (5, 6, 10):
            value_labels = {labels[i] for i, v in enumerate(data) if v == value}
            self.assertEqual(len(value_labels), 1)

    def test_value_exactly_on_upper_bound_goes_lower_class(self):
        breaks = [5, 6, 10]
        classifier = IntegerBreaks(breaks)
        # 6 is the internal upper bound of class 0: it must stay in class 0.
        self.assertEqual(classifier.label(6), 0)
        self.assertEqual(classifier.label(5), 0)
        self.assertEqual(classifier.label(10), 1)
        self.assertEqual(classifier.classify([4, 5, 6, 7, 10, 11]),
                         [0, 0, 0, 1, 1, 1])

    def test_class_predict_and_group(self):
        data = [5, 5, 5, 6, 6, 10, 10, 10, 10]
        model = IntegerJenksNaturalBreaks(2)
        model.fit(data)
        self.assertEqual(model.breaks_, [5, 6, 10])
        self.assertEqual(model.inner_breaks_, [6])
        self.assertEqual(model.get_label_(6), 0)
        self.assertEqual(int(model.predict(6)), 0)
        self.assertEqual(model.predict([5, 6, 10]).tolist(), [0, 0, 1])
        self.assertEqual(model.group([6, 10]), [[6], [10]])
        self.assertEqual([list(group) for group in model.groups_],
                         [[5, 5, 5, 6, 6], [10, 10, 10, 10]])

    def test_legacy_class_integer_flag_uses_same_rule(self):
        data = [5, 5, 5, 6, 6, 10, 10, 10, 10]
        jnb = JenksNaturalBreaks(n_classes=2, integer=True)
        jnb.fit(data)
        self.assertEqual(jnb.breaks_, [5, 6, 10])
        self.assertEqual([int(v) for v in jnb.labels_],
                         [0, 0, 0, 0, 0, 1, 1, 1, 1])
        self.assertEqual(jnb.get_label_(6), 0)
        self.assertEqual(
            [list(group) for group in jnb.group([5, 6, 10])],
            [[5, 6], [10]],
        )

    def test_one_class(self):
        breaks = jenks_breaks([N, N + 1, N + 2], 1, integer=True)
        self.assertEqual(breaks, [N, N + 2])
        model = IntegerJenksNaturalBreaks(1).fit([N, N + 1, N + 2])
        self.assertEqual(int(model.predict(N + 1)), 0)
        self.assertEqual(model.breaks_, [N, N + 2])


class ReportHandoverTestCase(unittest.TestCase):
    def _shuffled_labeled_rows(self):
        # Deliberately shuffled original order with a duplicated N row.
        return [
            ("row-a", N + 100),
            ("row-b", N),
            ("row-c", N + 2),
            ("row-d", N + 1),
            ("row-e", N),
            ("row-f", M),
        ]

    def test_report_breaks_labels_and_original_group_order(self):
        rows = self._shuffled_labeled_rows()
        report = build_integer_report(rows, 3, name="day-report")

        self.assertEqual(report["format"], integer_module.REPORT_FORMAT)
        self.assertEqual(report["n_classes"], 3)
        self.assertEqual(report["breaks"], [M, M, N + 2, N + 100])
        self.assertEqual(report["inner_breaks"], [M, N + 2])
        self.assertTrue(all(type(v) is int for v in report["breaks"]))

        # Fit-time row labels and per-row bins follow the original row order.
        self.assertEqual([row["label"] for row in report["rows"]],
                         [label for label, _ in rows])
        self.assertEqual([row["bin"] for row in report["rows"]],
                         [2, 1, 1, 1, 1, 0])

        # Groups carry labels and values in the original within-group order.
        self.assertEqual([group["labels"] for group in report["groups"]],
                         [["row-f"], ["row-b", "row-c", "row-d", "row-e"], ["row-a"]])
        self.assertEqual(
            [group["values"] for group in report["groups"]],
            [[M], [N, N + 2, N + 1, N], [N + 100]],
        )
        self.assertEqual([group["upper_bound"] for group in report["groups"]],
                         [M, N + 2, N + 100])

    def test_json_roundtrip_next_shift_uses_breaks_only(self):
        rows = self._shuffled_labeled_rows()
        report = build_integer_report(rows, 3)

        # The report crosses the handover boundary as JSON text; integers must
        # survive without becoming float-rounded.
        text = json.dumps(report)
        self.assertIn(str(N), text)
        loaded = json.loads(text)
        self.assertEqual(loaded["breaks"], [M, M, N + 2, N + 100])
        self.assertTrue(all(type(v) is int for v in loaded["breaks"]))

        values = [value for _, value in rows]
        expected_bins = [2, 1, 1, 1, 1, 0]

        # Next shift, path 1: classifier rebuilt from the saved report.
        next_shift = IntegerBreaks.from_report(loaded)
        self.assertEqual(next_shift.classify(values), expected_bins)

        # Next shift, path 2: only the raw saved break list is available.
        breaks_only = IntegerBreaks(loaded["breaks"])
        self.assertEqual(breaks_only.classify(values), expected_bins)
        self.assertEqual(
            classify_integer_breaks(loaded["breaks"], values), expected_bins)

        # Next shift, path 3: the legacy-style class constructed from breaks.
        legacy_next = JenksNaturalBreaks.from_integer_breaks(loaded["breaks"], 3)
        self.assertEqual(
            [int(label) for label in legacy_next.predict(values)], expected_bins)

        # The fitted model itself round-trips through JSON with identical breaks.
        model = IntegerJenksNaturalBreaks.from_json(
            IntegerJenksNaturalBreaks(3).fit(rows).to_json())
        self.assertEqual(model.breaks_, [M, M, N + 2, N + 100])
        self.assertEqual(model.as_classifier().classify(values), expected_bins)

    def test_report_file_save_load(self):
        rows = [("id-1", 10), ("id-2", 20), ("id-3", 30), ("id-4", 40)]
        report = build_integer_report(rows, 2)
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "integer_breaks.json")
            save_integer_report(report, path)
            loaded = load_integer_report(path)
        self.assertEqual(loaded["breaks"], report["breaks"])
        self.assertEqual(IntegerBreaks.from_report(loaded).classify([10, 20, 30, 40]),
                         IntegerBreaks.from_report(report).classify([10, 20, 30, 40]))

    def test_mapping_input_preserves_labels(self):
        data = {"sensor-a": N, "sensor-b": N + 1, "sensor-c": N + 2, "sensor-d": N + 100}
        model = IntegerJenksNaturalBreaks(2).fit(data)
        self.assertEqual(model.row_labels_,
                         ["sensor-a", "sensor-b", "sensor-c", "sensor-d"])
        self.assertEqual(model.group_labels_,
                         [["sensor-a", "sensor-b", "sensor-c"], ["sensor-d"]])
        self.assertEqual(model.breaks_, [N, N + 2, N + 100])

    def test_explicit_labels_argument(self):
        model = IntegerJenksNaturalBreaks(2).fit(
            [N, N + 1, N + 2, N + 100], labels=["x1", "x2", "x3", "x4"])
        self.assertEqual(model.group_labels_, [["x1", "x2", "x3"], ["x4"]])


class BruteForceEquivalenceTestCase(unittest.TestCase):
    def test_public_and_pure_python_core_match_exhaustive_oracle(self):
        rng = np.random.default_rng(777)
        for trial in range(80):
            m = int(rng.integers(2, 8))
            k = int(rng.integers(1, m + 1))
            rows = [int(v) for v in rng.integers(-4, 5, size=int(rng.integers(m, m + 6)))]
            unique_count = len(set(rows))
            k = min(k, unique_count)
            if k < 1:
                continue

            expected, expected_cost = reference_integer_breaks(rows, k)

            # Public entry point (compiled accelerator when available).
            self.assertEqual(jenks_breaks(rows, k, integer=True), expected)

            # Pure-Python core with compressed distinct values + weights.
            counts = Counter(rows)
            values = sorted(counts)
            weights = [counts[v] for v in values]
            pure_breaks, pure_cuts = integer_module._exact_integer_breaks_core(
                values, weights, k)
            self.assertEqual(pure_breaks, expected)

            # The reconstructed partition really attains the oracle cost.
            bounds = [0] + pure_cuts + [len(values)]
            cost = sum(
                (weighted_segment_cost(values, weights, a, b)
                 for a, b in zip(bounds[:-1], bounds[1:])),
                Fraction(0),
            )
            self.assertEqual(cost, expected_cost)


class ValidationAndLegacyPathTestCase(unittest.TestCase):
    def test_integer_mode_requires_integer_values(self):
        with self.assertRaises(TypeError):
            jenks_breaks([1.5, 2.5, 3.5], 2, integer=True)
        # Integral floats are accepted and converted to exact ints.
        self.assertEqual(
            jenks_breaks([1.0, 2.0, 3.0, 4.0], 2, integer=True),
            [1, 2, 4],
        )

    def test_class_count_validation(self):
        with self.assertRaises(ValueError):
            jenks_breaks([1, 1, 2], 3, integer=True)
        with self.assertRaises(ValueError):
            jenks_breaks([1, 2, 3], 0, integer=True)
        with self.assertRaises(TypeError):
            jenks_breaks([1, 2, 3], 2.5, integer=True)
        with self.assertRaises(ValueError):
            jenks_breaks([1, 2, 3], 2, method="nonsense")

    def test_saved_breaks_must_be_ordered(self):
        with self.assertRaises(integer_module.IntegerBreaksError):
            IntegerBreaks([10, 5, 20])
        with self.assertRaises(integer_module.IntegerBreaksError):
            IntegerBreaks.from_report({"breaks": [10, 5, 20], "n_classes": 2})

    def test_legacy_float_path_still_works_and_is_default(self):
        # Historical regression results from tests/test_jenks.py.
        self.assertEqual(jenks_breaks([0, 1, -2], 2), [-2, -2, 1])
        self.assertEqual(jenks_breaks([-1, -1, -1, -1, 2, 2], 2), [-1, -1, 2])

        # The default flag keeps using the float/C implementation (and its
        # historical large-integer overflow error).
        with self.assertRaises(TypeError):
            jenks_breaks([2 ** 76, 2 ** 76, 3 ** 80], 2)

        # Integer mode is opt-in: the package still exposes the old class
        # behavior when integer is not requested.
        jnb = JenksNaturalBreaks(n_classes=4)
        self.assertFalse(jnb.integer)


class PerformanceSmokeTestCase(unittest.TestCase):
    def test_20k_distinct_with_duplicates_is_fast_and_correct(self):
        rng = np.random.default_rng(31337)
        distinct = list(range(20_000))
        rows = []
        for value in distinct:
            rows.extend([value] * int(rng.integers(1, 4)))
        k = 10

        import time
        start = time.time()
        breaks = jenks_breaks(rows, k, integer=True)
        elapsed = time.time() - start

        self.assertLess(elapsed, 20.0)
        self.assertEqual(len(breaks), k + 1)
        self.assertEqual(breaks[0], 0)
        self.assertEqual(breaks[-1], 19_999)
        self.assertEqual(len(set(breaks)), k + 1)
        self.assertTrue(all(type(v) is int for v in breaks))

        labels = IntegerBreaks(breaks).classify(rows[::97])
        self.assertEqual(len(labels), len(rows[::97]))
        self.assertTrue(all(0 <= label < k for label in labels))

    def test_250k_distinct_scale(self):
        # The scale called out in the task: 250k distinct readings, <= 10
        # classes.  This is a smoke test with a generous bound; the algorithm
        # is O(k m log m) exact DP plus O(m log m) sorting, never O(m^2).
        data = list(range(250_000))
        k = 10
        import time
        start = time.time()
        breaks = jenks_breaks(data, k, integer=True)
        elapsed = time.time() - start
        self.assertLess(elapsed, 60.0)
        self.assertEqual(len(breaks), k + 1)
        self.assertEqual(breaks[0], 0)
        self.assertEqual(breaks[-1], 249_999)
        self.assertEqual(breaks[1:-1], [24999, 49999, 74999, 99999,
                                         124999, 149999, 174999, 199999, 224999])


if __name__ == "__main__":
    unittest.main()
