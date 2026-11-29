"""Lazy basket sequences for stock-based sample issuing.

A *basket* is a fixed-size multiset of SKUs, represented as a tuple of SKU
strings sorted in ascending order.  Given an inventory (SKU -> piece count),
all baskets that can be assembled from it are ordered lexicographically as
tuples and numbered from 0.

Old work orders record, for earlier inventory snapshots, half-open index
ranges of baskets that were already issued.  :class:`RemainingBaskets`
presents the baskets of a new inventory with every previously issued basket
removed (a basket is removed only if it can still be assembled from the new
inventory, and duplicates across work orders are removed once).  The
remaining baskets keep their relative order and are renumbered from 0.

``len()`` and integer indexing are computed with combinatorial
ranking/unranking and inclusion-exclusion over the work orders, so neither
the old work orders nor the new basket list is ever enumerated basket by
basket.
"""

from bisect import bisect_left
from collections.abc import Sequence
from itertools import combinations

__all__ = ['RemainingBaskets', 'remaining_baskets']


def _tally(inventory):
    """Normalize an inventory into a {sku: count} dict.

    Accepts a mapping or an iterable of ``(sku, count)`` pairs.  Counts of
    repeated SKUs are summed; SKUs with a zero total are dropped.
    """
    items = inventory.items() if hasattr(inventory, 'items') else inventory
    counts = {}
    for sku, quantity in items:
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise TypeError(f'piece count must be an int, got {quantity!r}')
        if quantity < 0:
            raise ValueError(
                f'piece count must be non-negative, got {quantity}'
            )
        counts[sku] = counts.get(sku, 0) + quantity
    return {sku: quantity for sku, quantity in counts.items() if quantity}


def _range_bounds(entry):
    """Normalize a ``(start, stop)`` pair or ``range`` into a tuple."""
    if isinstance(entry, range):
        return entry.start, entry.stop
    start, stop = entry
    return start, stop


class _BasketSpace:
    """Counting and ranking for the baskets of one inventory."""

    def __init__(self, counts, size):
        self._skus = sorted(counts)
        self._limits = dict(counts)
        self._counts = [counts[sku] for sku in self._skus]
        self._size = size
        sku_count = len(self._skus)
        # suffix[p][s]: number of baskets of size s using skus[p:].
        suffix = [[0] * (size + 1) for _ in range(sku_count + 1)]
        suffix[sku_count][0] = 1
        for p in range(sku_count - 1, -1, -1):
            limit = self._counts[p]
            nxt = suffix[p + 1]
            cur = suffix[p]
            window = 0
            for s in range(size + 1):
                window += nxt[s]
                if s > limit:
                    window -= nxt[s - limit - 1]
                cur[s] = window
        # cum[p][s]: number of baskets of size <= s using skus[p:].
        self._cum = []
        for row in suffix:
            running = 0
            cum_row = []
            for value in row:
                running += value
                cum_row.append(running)
            self._cum.append(cum_row)
        self.total = suffix[0][size]

    def _completions(self, idx, cap, s):
        # Baskets of size s built from skus[idx:], the first SKU usable at
        # most cap times.
        take = min(cap, s)
        high = self._cum[idx + 1][s]
        low = self._cum[idx + 1][s - take - 1] if s > take else 0
        return high - low

    def count_upto(self, prefix, inclusive=False):
        """Number of baskets ``u`` with ``u[:len(prefix)] < prefix``.

        If *inclusive* is true, baskets starting with *prefix* itself are
        counted as well.  ``len(prefix)`` must not exceed the basket size.
        """
        size = self._size
        j = len(prefix)
        if j == 0:
            return self.total if inclusive else 0
        total = 0
        used = {}
        previous = None
        feasible = True
        for pos in range(j):
            sku_pos = prefix[pos]
            if previous is None:
                start = 0
            else:
                start = bisect_left(self._skus, previous)
            for idx in range(start, bisect_left(self._skus, sku_pos)):
                sku = self._skus[idx]
                cap = self._counts[idx] - used.get(sku, 0) - 1
                if cap >= 0:
                    total += self._completions(idx, cap, size - 1 - pos)
            if previous is not None and sku_pos < previous:
                feasible = False
                break
            used[sku_pos] = used.get(sku_pos, 0) + 1
            if used[sku_pos] > self._limits.get(sku_pos, 0):
                feasible = False
                break
            previous = sku_pos
        if inclusive and feasible:
            last = prefix[-1]
            idx = bisect_left(self._skus, last)
            cap = self._limits[last] - used[last]
            total += self._completions(idx, cap, size - j)
        return total

    def unrank(self, index):
        """The basket at position *index* in this inventory's list."""
        if not 0 <= index < self.total:
            raise IndexError(index)
        size = self._size
        basket = []
        used = {}
        start = 0
        rank = index
        for j in range(size):
            for idx in range(start, len(self._skus)):
                sku = self._skus[idx]
                cap = self._counts[idx] - used.get(sku, 0) - 1
                if cap < 0:
                    continue
                count = self._completions(idx, cap, size - 1 - j)
                if rank < count:
                    basket.append(sku)
                    used[sku] = used.get(sku, 0) + 1
                    start = idx
                    break
                rank -= count
        return tuple(basket)


def _merge_intervals(intervals):
    """Merge overlapping or touching ``(low, high, high_closed)`` intervals."""
    merged = []
    for low, high, closed in sorted(intervals):
        if merged and low <= merged[-1][1]:
            if (high, closed) > (merged[-1][1], merged[-1][2]):
                merged[-1] = (merged[-1][0], high, closed)
        else:
            merged.append((low, high, closed))
    return merged


def _intersect_intervals(first, second):
    """Intersect two lists of disjoint ``(low, high, closed)`` intervals."""
    result = []
    i = j = 0
    while i < len(first) and j < len(second):
        low = max(first[i][0], second[j][0])
        high, closed = min(
            (first[i][1], first[i][2]), (second[j][1], second[j][2])
        )
        if low < high or (low == high and closed):
            result.append((low, high, closed))
        if (first[i][1], first[i][2]) <= (second[j][1], second[j][2]):
            i += 1
        else:
            j += 1
    return result


class RemainingBaskets(Sequence):
    """Baskets of *inventory* minus every basket issued by *work_orders*.

    *inventory* is a mapping or an iterable of ``(sku, count)`` pairs;
    *size* is the number of pieces per basket.  Each work order is a
    ``(snapshot, ranges)`` pair where *snapshot* is an inventory in the
    same form and *ranges* is an iterable of half-open ``(start, stop)``
    index ranges (or ``range`` objects) into that snapshot's own basket
    list.  Ranges of one snapshot may overlap, and different snapshots may
    issue the same basket; each basket is removed at most once.
    """

    def __init__(self, inventory, size, work_orders=()):
        if isinstance(size, bool) or not isinstance(size, int):
            raise TypeError(f'basket size must be an int, got {size!r}')
        if size < 0:
            raise ValueError(f'basket size must be non-negative, got {size}')
        self._counts = _tally(inventory)
        self._space = _BasketSpace(self._counts, size)
        # Per snapshot: the issued index ranges as merged tuple intervals
        # (low, high, high_closed), all of basket length.
        interval_sets = []
        snapshots = []
        for snapshot, ranges in work_orders:
            counts = _tally(snapshot)
            space = _BasketSpace(counts, size)
            intervals = []
            for entry in ranges:
                start, stop = _range_bounds(entry)
                if not (0 <= start <= stop <= space.total):
                    raise ValueError(
                        f'invalid range ({start}, {stop}) for a list of '
                        f'{space.total} baskets'
                    )
                if start == stop:
                    continue
                low = space.unrank(start)
                if stop < space.total:
                    intervals.append((low, space.unrank(stop), False))
                else:
                    last = space.unrank(space.total - 1)
                    intervals.append((low, last, True))
            snapshots.append(counts)
            interval_sets.append(_merge_intervals(intervals))
        # Inclusion-exclusion over the snapshots: for every nonempty subset,
        # the baskets valid in every involved snapshot and in the new
        # inventory are exactly the baskets of the componentwise-minimum
        # inventory, and the involved interval sets intersect.
        self._terms = []  # (sign, space, intervals)
        version_count = len(interval_sets)
        for subset_size in range(1, version_count + 1):
            sign = 1 if subset_size % 2 else -1
            for subset in combinations(range(version_count), subset_size):
                counts = dict(self._counts)
                for version in subset:
                    for sku, quantity in snapshots[version].items():
                        if sku in counts:
                            counts[sku] = min(counts[sku], quantity)
                    for sku in list(counts):
                        if sku not in snapshots[version]:
                            del counts[sku]
                intervals = interval_sets[subset[0]]
                for version in subset[1:]:
                    intervals = _intersect_intervals(
                        intervals, interval_sets[version]
                    )
                if intervals:
                    self._terms.append(
                        (sign, _BasketSpace(counts, size), intervals)
                    )
        self._remaining = self._space.total - self._issued_below(None)

    def _issued_below(self, bound):
        """Issued baskets (valid in the new inventory) below *bound*.

        *bound* is ``None`` (no limit) or ``(basket, inclusive)`` restricting
        to baskets below *basket* (or at most *basket* when inclusive).
        """
        total = 0
        for sign, space, intervals in self._terms:
            for low, high, closed in intervals:
                if bound is not None:
                    prefix, inclusive = bound
                    if prefix < high or (prefix == high and not inclusive):
                        high, closed = prefix, inclusive
                # An empty intersection makes the difference non-positive:
                # {u <= high} is then contained in {u < low}.
                total += sign * max(
                    0,
                    space.count_upto(high, closed) - space.count_upto(low),
                )
        return total

    def __len__(self):
        return self._remaining

    @property
    def total(self):
        """Exact number of remaining baskets.

        Unlike ``len()``, this also works when the count exceeds
        ``sys.maxsize`` (``len()`` raises ``OverflowError`` then, exactly
        like ``len(range(10**20))``).
        """
        return self._remaining

    def __getitem__(self, index):
        if not isinstance(index, int):
            raise TypeError(f'basket index must be an int, got {index!r}')
        if index < 0 or index >= self._remaining:
            raise IndexError(index)
        # remaining_rank(r) = r - (issued baskets below rank r) is
        # non-decreasing; find the smallest rank whose remaining_rank
        # exceeds index, then step back one basket.
        space = self._space
        low, high = 0, space.total
        while high - low > 1:
            mid = (low + high) // 2
            below = mid - self._issued_below((space.unrank(mid), False))
            if below > index:
                high = mid
            else:
                low = mid
        return space.unrank(high - 1)

    def __repr__(self):
        return f'{type(self).__name__}({self._remaining} remaining baskets)'


def remaining_baskets(inventory, size, work_orders=()):
    """Return a :class:`RemainingBaskets` sequence; see its documentation."""
    return RemainingBaskets(inventory, size, work_orders)
