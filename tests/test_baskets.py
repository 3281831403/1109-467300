import random
import unittest
from itertools import combinations_with_replacement
from math import comb

from baskets import RemainingBaskets, remaining_baskets


def naive_baskets(inventory, size):
    """Sorted list of all baskets for an inventory, built by enumeration."""
    counts = {}
    items = inventory.items() if hasattr(inventory, 'items') else inventory
    for sku, quantity in items:
        counts[sku] = counts.get(sku, 0) + quantity
    skus = sorted(sku for sku, quantity in counts.items() if quantity > 0)
    baskets = []
    for combo in combinations_with_replacement(skus, size):
        used = {}
        for sku in combo:
            used[sku] = used.get(sku, 0) + 1
        if all(used[sku] <= counts[sku] for sku in used):
            baskets.append(combo)
    return baskets


def naive_remaining(inventory, size, work_orders):
    issued = set()
    for snapshot, ranges in work_orders:
        snapshot_baskets = naive_baskets(snapshot, size)
        for entry in ranges:
            if isinstance(entry, range):
                start, stop = entry.start, entry.stop
            else:
                start, stop = entry
            issued.update(snapshot_baskets[start:stop])
    return [b for b in naive_baskets(inventory, size) if b not in issued]


class PromptExampleTests(unittest.TestCase):
    def test_small_example(self):
        remaining = RemainingBaskets(
            {'A': 2, 'B': 1, 'C': 2},
            2,
            [
                ({'A': 2, 'B': 2, 'C': 1}, [(2, 4)]),  # issued AC, BB
                ({'A': 1, 'B': 2, 'C': 2}, [(0, 2)]),  # issued AB, AC
            ],
        )
        self.assertEqual(len(remaining), 3)
        self.assertEqual(remaining[0], ('A', 'A'))
        self.assertEqual(remaining[1], ('B', 'C'))
        self.assertEqual(remaining[2], ('C', 'C'))
        self.assertEqual(list(remaining), [('A', 'A'), ('B', 'C'), ('C', 'C')])

    def test_large_example(self):
        skus = [f'S{i:02d}' for i in range(80)]
        inventory = {sku: 1 for sku in skus}
        size = 40
        old_total = comb(79, 40)
        self.assertEqual(old_total, 53753604366668088230810)
        work_orders = [
            ({sku: 1 for sku in skus if sku != 'S00'}, [(0, old_total)]),
            ({sku: 1 for sku in skus if sku != 'S79'}, [(0, old_total)]),
        ]
        remaining = RemainingBaskets(inventory, size, work_orders)
        self.assertEqual(remaining.total, comb(78, 38))
        self.assertEqual(remaining.total, 26536589497469056215210)
        with self.assertRaises(OverflowError):
            len(remaining)  # exceeds sys.maxsize, like len(range(10**20))
        first = ('S00',) + tuple(skus[1:39]) + ('S79',)
        last = ('S00',) + tuple(skus[41:80])
        self.assertEqual(remaining[0], first)
        self.assertEqual(remaining[remaining.total - 1], last)
        self.assertEqual(remaining[26536589497469056215210 - 1], last)
        with self.assertRaises(IndexError):
            remaining[remaining.total]


class EdgeCaseTests(unittest.TestCase):
    def test_zero_size_basket(self):
        remaining = RemainingBaskets({'A': 3}, 0)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0], ())

    def test_zero_size_basket_issued(self):
        remaining = RemainingBaskets({'A': 3}, 0, [({'A': 3}, [(0, 1)])])
        self.assertEqual(len(remaining), 0)
        with self.assertRaises(IndexError):
            remaining[0]

    def test_insufficient_stock(self):
        remaining = RemainingBaskets({'A': 1}, 2)
        self.assertEqual(len(remaining), 0)
        with self.assertRaises(IndexError):
            remaining[0]

    def test_zero_stock_produces_no_options(self):
        remaining = RemainingBaskets([('A', 2), ('B', 0), ('C', 1)], 2)
        self.assertEqual(list(remaining), [('A', 'A'), ('A', 'C')])

    def test_split_rows_and_order_do_not_matter(self):
        a = RemainingBaskets([('A', 1), ('B', 2), ('A', 1)], 2)
        b = RemainingBaskets({'B': 2, 'A': 2}, 2)
        self.assertEqual(list(a), list(b))
        self.assertEqual(list(a), [('A', 'A'), ('A', 'B'), ('B', 'B')])

    def test_negative_index_raises(self):
        remaining = RemainingBaskets({'A': 2}, 1)
        with self.assertRaises(IndexError):
            remaining[-1]

    def test_out_of_range_index_raises(self):
        remaining = RemainingBaskets({'A': 2}, 1)
        with self.assertRaises(IndexError):
            remaining[1]

    def test_non_integer_index_raises(self):
        remaining = RemainingBaskets({'A': 2}, 1)
        with self.assertRaises(TypeError):
            remaining['0']
        with self.assertRaises(TypeError):
            remaining[0:1]

    def test_overlapping_ranges_same_snapshot(self):
        remaining = RemainingBaskets(
            {'A': 2, 'B': 2}, 2, [({'A': 2, 'B': 2}, [(0, 2), (1, 3)])]
        )
        # Snapshot baskets: AA, AB, BB; ranges (0,2)+(1,3) remove all.
        self.assertEqual(len(remaining), 0)

    def test_empty_range_removes_nothing(self):
        remaining = RemainingBaskets(
            {'A': 2}, 1, [({'A': 2}, [(0, 0), (1, 1)])]
        )
        self.assertEqual(len(remaining), 1)

    def test_range_objects_accepted(self):
        remaining = RemainingBaskets(
            {'A': 2, 'B': 2}, 2, [({'A': 2, 'B': 2}, [range(0, 2)])]
        )
        self.assertEqual(list(remaining), [('B', 'B')])

    def test_issued_basket_no_longer_assemblable_is_ignored(self):
        # BB was issued, but the new inventory has only one B.
        remaining = RemainingBaskets(
            {'A': 2, 'B': 1}, 2, [({'B': 2}, [(0, 1)])]
        )
        self.assertEqual(list(remaining), [('A', 'A'), ('A', 'B')])

    def test_invalid_range_raises(self):
        with self.assertRaises(ValueError):
            RemainingBaskets({'A': 2}, 1, [({'A': 2}, [(0, 2)])])
        with self.assertRaises(ValueError):
            RemainingBaskets({'A': 2}, 1, [({'A': 2}, [(-1, 1)])])

    def test_invalid_inputs_raise(self):
        with self.assertRaises(ValueError):
            RemainingBaskets({'A': -1}, 1)
        with self.assertRaises(ValueError):
            RemainingBaskets({'A': 1}, -1)
        with self.assertRaises(TypeError):
            RemainingBaskets({'A': 1.5}, 1)

    def test_helper_function(self):
        remaining = remaining_baskets({'A': 2}, 1)
        self.assertIsInstance(remaining, RemainingBaskets)
        self.assertEqual(list(remaining), [('A',)])


class RandomizedCrossCheckTests(unittest.TestCase):
    def test_against_naive_enumeration(self):
        rng = random.Random(20261111)
        pool = ['A', 'B', 'C', 'D']
        for _ in range(500):
            size = rng.randrange(0, 5)
            inventory = [(sku, rng.randrange(0, 4)) for sku in pool]
            if rng.random() < 0.5:
                inventory = inventory + [
                    (sku, rng.randrange(0, 3)) for sku in rng.sample(pool, 2)
                ]
                rng.shuffle(inventory)
            work_orders = []
            for _ in range(rng.randrange(0, 4)):
                snapshot = [(sku, rng.randrange(0, 4)) for sku in pool]
                total = len(naive_baskets(snapshot, size))
                ranges = []
                for _ in range(rng.randrange(0, 4)):
                    start = rng.randrange(0, total + 1)
                    stop = rng.randrange(start, total + 1)
                    ranges.append((start, stop))
                work_orders.append((snapshot, ranges))
            expected = naive_remaining(inventory, size, work_orders)
            remaining = RemainingBaskets(inventory, size, work_orders)
            self.assertEqual(
                remaining.total, len(expected), (inventory, work_orders)
            )
            self.assertEqual(
                list(remaining), expected, (inventory, work_orders)
            )
            for index, basket in enumerate(expected):
                self.assertEqual(remaining[index], basket)
            with self.assertRaises(IndexError):
                remaining[len(expected)]
            with self.assertRaises(IndexError):
                remaining[-1]

    def test_wider_pool_against_naive(self):
        rng = random.Random(30)
        pool = [f'S{i}' for i in range(7)]
        for _ in range(100):
            size = rng.randrange(0, 8)
            inventory = {sku: rng.randrange(0, 5) for sku in pool}
            work_orders = []
            for _ in range(rng.randrange(0, 4)):
                snapshot = {sku: rng.randrange(0, 5) for sku in pool}
                total = len(naive_baskets(snapshot, size))
                ranges = []
                for _ in range(rng.randrange(0, 3)):
                    start = rng.randrange(0, total + 1)
                    stop = rng.randrange(start, total + 1)
                    ranges.append((start, stop))
                work_orders.append((snapshot, ranges))
            expected = naive_remaining(inventory, size, work_orders)
            remaining = RemainingBaskets(inventory, size, work_orders)
            self.assertEqual(remaining.total, len(expected))
            self.assertEqual(list(remaining), expected)


if __name__ == '__main__':
    unittest.main()
