# -*- coding: utf-8 -*-
import math
import time
import unittest
from itertools import combinations, product

from jenkspy import (
    InconsistentConstraintsError,
    jenks_breaks,
    linked_jenks_breaks,
)


def brute_force_linked(stations, n_classes, locked_breaks=None):
    """Exhaustive reference: enumerate every per-station partition and filter."""
    prepared = []
    for rows in stations:
        aggregated = {}
        for item, value, *rest in rows:
            weight = rest[0] if rest else 1
            aggregated.setdefault(value, [0.0, set()])
            aggregated[value][0] += weight
            aggregated[value][1].add(item)
        values = sorted(aggregated)
        weights = [aggregated[v][0] for v in values]
        items = [aggregated[v][1] for v in values]
        prepared.append((values, weights, items))

    options_per_station = []
    for values, weights, items in prepared:
        options = []
        for boundaries in combinations(range(len(values) - 1), n_classes - 1):
            starts = [0] + [b + 1 for b in boundaries] + [len(values)]
            labels = tuple(
                k for k in range(n_classes)
                for _ in range(starts[k + 1] - starts[k])
            )
            aggregates = []
            for k in range(n_classes):
                left, right = starts[k], starts[k + 1]
                w = sum(weights[left:right])
                s = sum(weights[i] * values[i] for i in range(left, right))
                q = sum(weights[i] * values[i] ** 2 for i in range(left, right))
                aggregates.append((w, s, q))
            options.append((boundaries, labels, tuple(values[b] for b in boundaries), aggregates))
        options_per_station.append(options)

    def item_label(labels, items, value_index, item):
        return labels[value_index] if item in items[value_index] else None

    best = None
    for combo in product(*options_per_station):
        if locked_breaks:
            if any(combo[station][2] != tuple(sorted(
                    locked_breaks[station] if isinstance(locked_breaks[station], (list, tuple))
                    else (locked_breaks[station],)))
                   for station in locked_breaks):
                continue
        shared_labels = {}
        ok = True
        for station, (_, labels, _, _) in enumerate(combo):
            for value_index, group in enumerate(prepared[station][2]):
                for item in group:
                    label = labels[value_index]
                    if item in shared_labels:
                        if shared_labels[item] != label:
                            ok = False
                            break
                    else:
                        shared_labels[item] = label
                if not ok:
                    break
            if not ok:
                break
        if not ok:
            continue
        cost = 0.0
        for k in range(n_classes):
            w = s = q = 0.0
            for _, _, _, aggregates in combo:
                wk, sk, qk = aggregates[k]
                w, s, q = w + wk, s + sk, q + qk
            cost += q - s * s / w
        if best is None or cost < best[0] - 1e-12:
            best = (cost, combo)
    if best is None:
        raise InconsistentConstraintsError("brute force found no feasible partition")
    return best[0], best[1]


class LinkedBreaksScenarioTestCase(unittest.TestCase):
    def setUp(self):
        self.station_a = [("P", 0), ("a2", 2), ("Q", 8), ("a10", 10)]
        self.station_b = [("P", 0), ("Q", 4), ("b6", 6), ("b10", 10)]
        self.stations = [self.station_a, self.station_b]

    def test_free_optimum_matches_narrative(self):
        result = linked_jenks_breaks(self.stations, 2)
        self.assertEqual(result.inner_breaks_[0], (2,))
        self.assertEqual(result.inner_breaks_[1], (0,))
        self.assertEqual(result.breaks_[0], [0, 2, 10])
        self.assertEqual(result.breaks_[1], [0, 0, 10])
        self.assertEqual(result.labels_[0]["P"], 0)
        self.assertEqual(result.labels_[1]["P"], 0)
        self.assertEqual(result.labels_[0]["Q"], 1)
        self.assertEqual(result.labels_[1]["Q"], 1)
        self.assertAlmostEqual(result.weights_[0], 3.0)
        self.assertAlmostEqual(result.weights_[1], 5.0)
        self.assertAlmostEqual(result.means_[0], 2.0 / 3.0)
        self.assertAlmostEqual(result.means_[1], 7.6)
        self.assertAlmostEqual(result.cost_, 29.86666666666666)
        self.assertEqual(result.class_items_[0], ["P", "a2"])
        self.assertEqual(set(result.class_items_[1]), {"Q", "a10", "b6", "b10"})

    def test_pooled_cost_is_not_sum_of_independent_jenks(self):
        result = linked_jenks_breaks(self.stations, 2)
        self.assertGreater(result.cost_ + 1e-9,
                           result.station_costs_[0] + result.station_costs_[1])

    def test_lock_b_forces_a_to_eight(self):
        result = linked_jenks_breaks(self.stations, 2, locked_breaks={1: 4})
        self.assertEqual(result.inner_breaks_[1], (4,))
        self.assertEqual(result.inner_breaks_[0], (8,))
        self.assertEqual(result.labels_[0]["Q"], 0)
        self.assertEqual(result.labels_[1]["Q"], 0)
        self.assertAlmostEqual(result.means_[0], 2.8)
        self.assertAlmostEqual(result.means_[1], 26.0 / 3.0)

    def test_conflicting_locks_report_both_conditions(self):
        with self.assertRaises(InconsistentConstraintsError) as context:
            linked_jenks_breaks(self.stations, 2, locked_breaks={0: 2, 1: 4})
        conflict = context.exception.conflicts[0]
        self.assertEqual(conflict.item, "Q")
        self.assertEqual(len(conflict.conditions), 2)
        by_station = {condition.station: condition for condition in conflict.conditions}
        self.assertEqual(by_station[0].locked_breaks, (2,))
        self.assertEqual(by_station[0].label, 1)
        self.assertEqual(by_station[1].locked_breaks, (4,))
        self.assertEqual(by_station[1].label, 0)
        self.assertIn("Q", str(context.exception))

    def test_locked_break_must_be_measured_value(self):
        with self.assertRaises(ValueError):
            linked_jenks_breaks(self.stations, 2, locked_breaks={1: 3})
        with self.assertRaises(ValueError):
            linked_jenks_breaks(self.stations, 2, locked_breaks={1: 10})

    def test_locked_partition_infeasible_on_shared_item(self):
        # Locking A at 8 (Q low) and B at 0 (Q high) has no common Q class.
        with self.assertRaises(InconsistentConstraintsError):
            linked_jenks_breaks(self.stations, 2, locked_breaks={0: 8, 1: 0})


class LinkedBreaksBruteForceTestCase(unittest.TestCase):
    def _check_against_brute_force(self, stations, n_classes, locked_breaks=None):
        result = linked_jenks_breaks(stations, n_classes, locked_breaks=locked_breaks)
        expected_cost, expected_combo = brute_force_linked(
            stations, n_classes, locked_breaks
        )
        self.assertAlmostEqual(result.cost_, expected_cost, places=9)
        for station, (boundaries, labels, inner_breaks, aggregates) in enumerate(expected_combo):
            self.assertEqual(result.inner_breaks_[station], inner_breaks)
        # Recompute the pooled cost straight from the raw weighted rows.
        pooled = {k: [0.0, 0.0, 0.0] for k in range(n_classes)}
        for station, rows in enumerate(stations):
            for item, value, *rest in rows:
                weight = rest[0] if rest else 1
                label = result.labels_[station][item]
                pooled[label][0] += weight
                pooled[label][1] += weight * value
                pooled[label][2] += weight * value ** 2
        recomputed = sum(q - s * s / w for w, s, q in pooled.values())
        self.assertAlmostEqual(result.cost_, recomputed, places=9)

    def test_two_stations_two_classes(self):
        stations = [
            [("P", 0), ("a", 2), ("Q", 8), ("r", 10)],
            [("P", 0), ("Q", 4), ("s", 6), ("t", 10)],
        ]
        self._check_against_brute_force(stations, 2)

    def test_weights_change_the_optimum(self):
        stations = [
            [("P", 0, 1), ("a", 2, 3), ("Q", 8, 1), ("r", 10, 2)],
            [("P", 0, 2), ("Q", 4, 1), ("s", 6, 4), ("t", 10, 1)],
        ]
        self._check_against_brute_force(stations, 2)

    def test_equal_values_are_never_split(self):
        stations = [
            [("P", 1), ("a", 1), ("b", 1), ("Q", 5), ("r", 9), ("s", 9)],
            [("P", 1), ("u", 2), ("Q", 5), ("v", 8), ("w", 9)],
        ]
        result = linked_jenks_breaks(stations, 2)
        labels_a = result.labels_[0]
        self.assertEqual(labels_a["P"], labels_a["a"])
        self.assertEqual(labels_a["a"], labels_a["b"])
        self.assertEqual(result.labels_[0]["P"], result.labels_[1]["P"])
        self._check_against_brute_force(stations, 2)

    def test_three_stations_partial_sharing(self):
        stations = [
            [("P", 1), ("a", 3), ("Q", 7), ("b", 12)],
            [("P", 2), ("c", 4), ("R", 8), ("d", 11)],
            [("g", 2), ("Q", 6), ("R", 9), ("e", 10), ("f", 15)],
        ]
        self._check_against_brute_force(stations, 2)
        self._check_against_brute_force(stations, 3)

    def test_three_classes_with_weights_and_locks(self):
        stations = [
            [("P", 0, 2), ("a", 1, 1), ("Q", 4, 1), ("b", 5, 3), ("R", 9, 1)],
            [("P", 1, 1), ("c", 3, 2), ("Q", 4, 1), ("d", 7, 1), ("R", 8, 2)],
        ]
        self._check_against_brute_force(stations, 3)
        self._check_against_brute_force(stations, 3, locked_breaks={0: (1, 5)})

    def test_one_class(self):
        stations = [
            [("P", 1), ("a", 2), ("Q", 8)],
            [("P", 2), ("Q", 4), ("b", 10)],
        ]
        result = linked_jenks_breaks(stations, 1)
        self.assertEqual(result.inner_breaks_, {0: (), 1: ()})
        total_weight = sum(rest[0] if rest else 1 for rows in stations for _, _, *rest in rows)
        weighted_mean = sum((rest[0] if rest else 1) * value
                            for rows in stations for _, value, *rest in rows) / total_weight
        self.assertEqual(result.means_, (weighted_mean,))
        self._check_against_brute_force(stations, 1)

    def test_item_seen_twice_on_one_station_must_share_class(self):
        stations = [
            [("P", 1), ("Q", 4), ("Q", 6), ("a", 9)],
            [("P", 2), ("b", 5), ("c", 10)],
        ]
        result = linked_jenks_breaks(stations, 2)
        self.assertEqual(result.labels_[0]["Q"], result.labels_[0]["Q"])
        self._check_against_brute_force(stations, 2)

    def test_single_station_matches_jenks_breaks(self):
        values = [132, 915, 312, 1424, 1240, 1370, 113, 1028, 416, 963]
        rows = [(f"x{i}", value) for i, value in enumerate(values)]
        result = linked_jenks_breaks([rows], 3)
        self.assertEqual(result.breaks_[0], jenks_breaks(values, 3))

    def test_too_many_classes_raises(self):
        stations = [[("a", 1), ("b", 1), ("c", 2)]]
        with self.assertRaises(ValueError):
            linked_jenks_breaks(stations, 3)

    def test_bad_inputs_raise(self):
        with self.assertRaises(TypeError):
            linked_jenks_breaks([[("a", "x")]], 2)
        with self.assertRaises(ValueError):
            linked_jenks_breaks([[("a", 1, 0)]], 2)
        with self.assertRaises(ValueError):
            linked_jenks_breaks([[("a", float("nan"), 1)]], 1)
        with self.assertRaises(TypeError):
            linked_jenks_breaks([[("a", 1)]], 2.5)
        with self.assertRaises(ValueError):
            linked_jenks_breaks([], 2)


class LinkedBreaksPerformanceTestCase(unittest.TestCase):
    def test_no_cross_station_cartesian_product(self):
        # 8 stations x 40 distinct values, K=2 -> 39 partitions per station
        # (a naive cross-product would consider 39**8 ~ 5e12 combinations).
        stations = []
        for station in range(8):
            rows = [(f"shared-{value}", value + station * 0.01) for value in range(0, 40, 8)]
            rows += [
                (f"s{station}-v{value}", value + station * 0.01)
                for value in range(40)
            ]
            stations.append(rows)
        started = time.perf_counter()
        result = linked_jenks_breaks(stations, 2)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5.0)
        self.assertEqual(len(result.inner_breaks_), 8)
        for station in range(8):
            self.assertEqual(len(result.inner_breaks_[station]), 1)

        cartesian = 1
        for n_states in result.n_candidate_states_.values():
            cartesian *= n_states
        self.assertGreater(cartesian, 10 ** 9)
        self.assertLess(result.n_search_nodes_, cartesian // 1000)

    def test_randomized_against_brute_force(self):
        import random
        rng = random.Random(20261201)
        for _ in range(25):
            n_stations = rng.randint(2, 3)
            n_classes = rng.randint(2, 3)
            shared_pool = [f"shared-{i}" for i in range(rng.randint(1, 4))]
            stations = []
            for _ in range(n_stations):
                rows = []
                for value in range(rng.randint(4, 7)):
                    if rng.random() < 0.4 and shared_pool:
                        item = rng.choice(shared_pool)
                    else:
                        item = f"local-{rng.randrange(10000)}"
                    weight = rng.randint(1, 4)
                    rows.append((item, value + rng.randint(0, 2), weight))
                stations.append(rows)
            try:
                result = linked_jenks_breaks(stations, n_classes)
            except InconsistentConstraintsError:
                with self.assertRaises(InconsistentConstraintsError):
                    brute_force_linked(stations, n_classes)
                continue
            expected_cost, _ = brute_force_linked(stations, n_classes)
            self.assertAlmostEqual(result.cost_, expected_cost, places=9)

    def test_larger_case_runs_without_enumerating_products(self):
        # 6 stations, 60 distinct values each, K=3 -> C(59, 2) = 1711 states/station.
        stations = []
        for station in range(6):
            rows = [(f"core-{value}", value + 0.05 * station) for value in range(0, 60, 6)]
            rows += [(f"s{station}-{value}", value + 0.05 * station) for value in range(60)]
            stations.append(rows)
        started = time.perf_counter()
        result = linked_jenks_breaks(stations, 3)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5.0)
        cartesian = 1
        for n_states in result.n_candidate_states_.values():
            cartesian *= n_states
        self.assertGreater(cartesian, 10 ** 15)
        self.assertLess(result.n_search_nodes_, 100000)
        self.assertEqual(len(result.means_), 3)
        self.assertAlmostEqual(sum(result.weights_),
                               sum(w for rows in stations for _, _, *r in rows
                                   for w in [r[0] if r else 1]))


if __name__ == "__main__":
    unittest.main()
