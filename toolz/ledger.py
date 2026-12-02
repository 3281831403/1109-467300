"""Order-preserving, capacity-bounded adjustment ledgers.

An adjustment ledger folds a stream of per-key deltas while keeping each key
independent.  After every delta the running quantity is clamped into the
key's ``[lower, upper]`` capacity; anything clipped off is spilled and does
not affect later deltas.

The :func:`build_ledger` function preprocesses a stream once and returns a
:class:`Ledger` that can answer window/opening queries without replaying the
whole window.  :func:`replay_bin` is the straightforward sequential
reference implementation, useful for cross-checking small streams.
"""
import bisect
import math
from collections import namedtuple
from collections.abc import Mapping

from .itertoolz import getter


__all__ = ('Outcome', 'Ledger', 'build_ledger', 'query_ledger',
           'safe_openings', 'replay_bin')


Outcome = namedtuple('Outcome', (
    'final',
    'first_position',
    'first_bound',
    'first_clipped',
    'total_upper',
    'total_lower',
))
Outcome.__doc__ = """ Result of folding one opening through a window

    ``final`` is the remaining quantity after the last adjustment.
    ``first_position`` is the original stream position of the first
    adjustment that crossed a bound, or ``None`` if none did.
    ``first_bound`` is ``'upper'`` or ``'lower'`` for that adjustment.
    ``first_clipped`` is the amount spilled at that first crossing.
    ``total_upper`` and ``total_lower`` are the total amounts spilled at the
    upper and lower bounds over the whole window.
"""


_DEFAULT_CAPACITY = (0, math.inf)
_BLOCK_SIZE = 1024


def _final_apply(final, x):
    if final[0] == 'const':
        return final[1]
    _, shift, lower, upper = final
    return min(max(x + shift, lower), upper)


def _compose_final(left, right):
    if left[0] == 'const':
        if right[0] == 'const':
            return right
        return ('const', _final_apply(right, left[1]))
    if right[0] == 'const':
        return right
    _, c1, p1, q1 = left
    _, c2, p2, q2 = right
    shift = c1 + c2
    lower = max(p1 + c2, p2)
    upper = min(q1 + c2, q2)
    if lower <= upper:
        return ('clamp', shift, lower, upper)
    if p1 + c2 > q2:
        return ('const', q2)
    return ('const', p2)


def _up_eval(up, lower, upper, x):
    low_value, high_value = up
    rise = high_value - low_value
    if rise == 0:
        return low_value
    return low_value + max(0, x - (upper - rise))


def _down_eval(down, lower, upper, x):
    low_value, high_value = down
    fall = low_value - high_value
    if fall == 0:
        return low_value
    return high_value + max(0, (lower + fall) - x)


def _leaf(delta, lower, upper):
    final = ('clamp', delta, lower, upper)
    up = (max(0, lower + delta - upper),
          max(0, delta))
    down = (max(0, -delta),
            max(0, lower - upper - delta))
    return final, up, down


def _merge(left, right, lower, upper):
    left_final, left_up, left_down = left
    right_final, right_up, right_down = right
    if left_final[0] == 'const':
        low_state = high_state = left_final[1]
    else:
        low_state = _final_apply(left_final, lower)
        high_state = _final_apply(left_final, upper)
    return (
        _compose_final(left_final, right_final),
        (_up_eval(left_up, lower, upper, lower) +
         _up_eval(right_up, lower, upper, low_state),
         _up_eval(left_up, lower, upper, upper) +
         _up_eval(right_up, lower, upper, high_state)),
        (_down_eval(left_down, lower, upper, lower) +
         _down_eval(right_down, lower, upper, low_state),
         _down_eval(left_down, lower, upper, upper) +
         _down_eval(right_down, lower, upper, high_state)),
    )


def _identity(lower, upper):
    return (('clamp', 0, lower, upper), (0, 0), (0, 0))


def _validate_opening(opening, lower, upper):
    if opening > upper:
        raise ValueError('opening %r is above upper bound %r'
                         % (opening, upper))
    if opening < lower:
        raise ValueError('opening %r is below lower bound %r'
                         % (opening, lower))


def _make_outcome(final, first, up, down, lower, upper, opening,
                  validated=False):
    if not validated:
        _validate_opening(opening, lower, upper)
    return Outcome(
        _final_apply(final, opening),
        None if first is None else first[0],
        None if first is None else first[1],
        0 if first is None else first[2],
        _up_eval(up, lower, upper, opening),
        _down_eval(down, lower, upper, opening),
    )


def _capacity_resolver(capacity):
    if capacity is None:
        capacity = _DEFAULT_CAPACITY
    if callable(capacity):
        return capacity
    if isinstance(capacity, Mapping):
        def resolve(key):
            try:
                return capacity[key]
            except KeyError:
                raise KeyError('no capacity configured for key %r' % (key,))
        return resolve
    if isinstance(capacity, (tuple, list)) and len(capacity) == 2:
        return lambda key: capacity
    raise TypeError('capacity must be a callable, a mapping, or a '
                    '(lower, upper) pair')


def _check_capacity(bounds):
    try:
        lower, upper = bounds
    except (TypeError, ValueError):
        raise TypeError('capacity must be a (lower, upper) pair')
    if lower > upper:
        raise ValueError('lower capacity %r exceeds upper capacity %r'
                         % (lower, upper))
    return lower, upper


class _Bin(object):
    __slots__ = ('positions', 'deltas', 'lower', 'upper', 'block_size',
                 'tree', 'tree_size', 'block_count')

    def __init__(self, lower, upper, block_size):
        self.positions = []
        self.deltas = []
        self.lower = lower
        self.upper = upper
        self.block_size = block_size
        self.tree = None
        self.tree_size = 0
        self.block_count = 0

    def add(self, position, delta):
        self.positions.append(position)
        self.deltas.append(delta)

    def finish(self):
        lower = self.lower
        upper = self.upper
        block_size = self.block_size
        block_count = (len(self.deltas) + block_size - 1) // block_size
        self.block_count = block_count
        size = 1
        while size < block_count:
            size *= 2
        self.tree_size = size
        identity = _identity(lower, upper)
        tree = [identity] * (2 * size)
        for block in range(block_count):
            start = block * block_size
            stop = min(start + block_size, len(self.deltas))
            summary = identity
            for index in range(start, stop):
                summary = _merge(summary,
                                 _leaf(self.deltas[index], lower, upper),
                                 lower, upper)
            tree[size + block] = summary
        for index in range(size - 1, 0, -1):
            tree[index] = _merge(tree[2 * index], tree[2 * index + 1],
                                 lower, upper)
        self.tree = tree


class Ledger(object):
    """ A reusable index of capacity-bounded, per-key adjustments

    Build one with :func:`build_ledger`.  Stream positions are zero-based and
    follow the original arrival order of the whole input; each key keeps only
    its own adjustments, in that order.
    """
    __slots__ = ('_bins', '_block_size')

    def __init__(self, bins, block_size):
        self._bins = bins
        self._block_size = block_size

    def __contains__(self, key):
        return key in self._bins

    def __iter__(self):
        return iter(self._bins)

    def __len__(self):
        return len(self._bins)

    def keys(self):
        return self._bins.keys()

    def bounds(self, key):
        """ Return the ``(lower, upper)`` capacity configured for *key* """
        bin_ = self._bins[key]
        return bin_.lower, bin_.upper

    def _slice(self, bin_, start, end):
        positions = bin_.positions
        if start is None:
            first = 0
        else:
            first = bisect.bisect_left(positions, start)
        if end is None:
            last = len(positions)
        else:
            last = bisect.bisect_left(positions, end)
        if last < first:
            last = first
        return first, last

    def _block_summary(self, bin_, block):
        lower = bin_.lower
        upper = bin_.upper
        start = block * bin_.block_size
        stop = min(start + bin_.block_size, len(bin_.deltas))
        summary = _identity(lower, upper)
        for index in range(start, stop):
            summary = _merge(summary, _leaf(bin_.deltas[index], lower, upper),
                             lower, upper)
        return summary

    def _range_summary(self, bin_, first, last):
        lower = bin_.lower
        upper = bin_.upper
        identity = _identity(lower, upper)
        if first == last:
            return identity
        block_size = bin_.block_size
        first_block = first // block_size
        last_block = (last - 1) // block_size
        if first_block == last_block:
            summary = identity
            for index in range(first, last):
                summary = _merge(summary,
                                 _leaf(bin_.deltas[index], lower, upper),
                                 lower, upper)
            return summary
        summary = identity
        first_stop = (first_block + 1) * block_size
        for index in range(first, min(first_stop, last)):
            summary = _merge(summary, _leaf(bin_.deltas[index], lower, upper),
                             lower, upper)
        if first_block + 1 < last_block:
            summary = _merge(summary,
                             self._query_blocks(bin_, first_block + 1,
                                                last_block),
                             lower, upper)
        last_start = last_block * block_size
        for index in range(last_start, last):
            summary = _merge(summary, _leaf(bin_.deltas[index], lower, upper),
                             lower, upper)
        return summary

    def _query_blocks(self, bin_, first_block, last_block):
        lower = bin_.lower
        upper = bin_.upper
        identity = _identity(lower, upper)
        left = identity
        right = identity
        first_block += bin_.tree_size
        last_block += bin_.tree_size
        tree = bin_.tree
        while first_block < last_block:
            if first_block & 1:
                left = _merge(left, tree[first_block], lower, upper)
                first_block += 1
            if last_block & 1:
                last_block -= 1
                right = _merge(tree[last_block], right, lower, upper)
            first_block //= 2
            last_block //= 2
        return _merge(left, right, lower, upper)

    def _scan(self, bin_, first, last, summary, opening):
        lower = bin_.lower
        upper = bin_.upper
        state = _final_apply(summary[0], opening)
        for index in range(first, last):
            delta = bin_.deltas[index]
            candidate = state + delta
            if candidate > upper:
                return ((bin_.positions[index], 'upper', candidate - upper),
                        summary)
            if candidate < lower:
                return ((bin_.positions[index], 'lower', lower - candidate),
                        summary)
            state = candidate
            summary = _merge(summary, _leaf(delta, lower, upper),
                             lower, upper)
        return None, summary

    def _descend(self, bin_, node, node_first, node_last, first, last,
                 summary, opening):
        if node_last <= first or last <= node_first:
            return None, summary
        lower = bin_.lower
        upper = bin_.upper
        tree = bin_.tree
        fully_inside = first <= node_first and node_last <= last
        if fully_inside:
            candidate = _merge(summary, tree[node], lower, upper)
            if (_up_eval(candidate[1], lower, upper, opening) == 0 and
                    _down_eval(candidate[2], lower, upper, opening) == 0):
                return None, candidate
            if node_last - node_first == 1:
                return node_first, summary
        middle = (node_first + node_last) // 2
        found, entry = self._descend(bin_, 2 * node, node_first, middle,
                                     first, last, summary, opening)
        if found is not None:
            return found, entry
        return self._descend(bin_, 2 * node + 1, middle, node_last,
                             first, last, entry, opening)

    def _first_block(self, bin_, first_block, last_block, summary, opening):
        if first_block >= last_block:
            return None, summary
        return self._descend(bin_, 1, 0, bin_.tree_size,
                             first_block, last_block, summary, opening)

    def _first_breach(self, bin_, first, last, opening):
        if first == last:
            return None
        lower = bin_.lower
        upper = bin_.upper
        summary = _identity(lower, upper)
        block_size = bin_.block_size
        first_block = first // block_size
        last_block = (last - 1) // block_size
        if first_block == last_block:
            return self._scan(bin_, first, last, summary, opening)[0]
        first_stop = (first_block + 1) * block_size
        breach, summary = self._scan(bin_, first, first_stop,
                                     summary, opening)
        if breach is not None:
            return breach
        block, summary = self._first_block(bin_, first_block + 1, last_block,
                                           summary, opening)
        if block is not None:
            start = block * block_size
            stop = min(start + block_size, last)
            return self._scan(bin_, start, stop, summary, opening)[0]
        last_start = last_block * block_size
        return self._scan(bin_, last_start, last, summary, opening)[0]

    def _safe(self, summary, lower, upper):
        up = summary[1]
        down = summary[2]
        if up[0] > 0 or down[1] > 0:
            return None
        safe_lower = lower
        safe_upper = upper
        rise = up[1] - up[0]
        if rise:
            safe_upper = min(safe_upper, upper - rise)
        fall = down[0] - down[1]
        if fall:
            safe_lower = max(safe_lower, lower + fall)
        if safe_lower > safe_upper:
            return None
        return safe_lower, safe_upper

    def query(self, key, openings, start=None, end=None):
        """ Query one key over the stream positions ``[start, end)``

        ``openings`` is an iterable of candidate starting quantities.  A
        mapping from each opening to its :class:`Outcome` is returned.
        """
        bin_ = self._bins[key]
        first, last = self._slice(bin_, start, end)
        summary = self._range_summary(bin_, first, last)
        lower = bin_.lower
        upper = bin_.upper
        results = {}
        for opening in openings:
            _validate_opening(opening, lower, upper)
            upper_spill = _up_eval(summary[1], lower, upper, opening)
            lower_spill = _down_eval(summary[2], lower, upper, opening)
            breach = None
            if upper_spill or lower_spill:
                breach = self._first_breach(bin_, first, last, opening)
            results[opening] = _make_outcome(summary[0], breach,
                                             summary[1], summary[2],
                                             lower, upper, opening,
                                             validated=True)
        return results

    def safe_openings(self, key, start=None, end=None):
        """ Return the inclusive range of openings that never cross a bound

        ``None`` is returned when no opening in the configured capacity is
        safe.
        """
        bin_ = self._bins[key]
        first, last = self._slice(bin_, start, end)
        summary = self._range_summary(bin_, first, last)
        return self._safe(summary, bin_.lower, bin_.upper)


def build_ledger(seq, key=0, delta=1, capacity=None, block_size=_BLOCK_SIZE):
    """ Build a reusable ledger from adjustments in arrival order

    Each item in ``seq`` contributes ``delta`` to the bin named by ``key``.
    Both may be callables or ordinary indexing keys (``0`` and ``1`` by
    default, so ``(bin, delta)`` pairs work out of the box).

    ``capacity`` may be a callable mapping a bin to its ``(lower, upper)``
    pair, a mapping of bins to pairs, or one pair shared by every bin.
    The default is ``(0, infinity)``.

    >>> from toolz import build_ledger, query_ledger
    >>> ledger = build_ledger([('a', 5), ('a', -5)], capacity=(0, 10))
    >>> query_ledger(ledger, 'a', [5, 8])
    {5: Outcome(final=5, first_position=None, first_bound=None, \
first_clipped=0, total_upper=0, total_lower=0), \
8: Outcome(final=5, first_position=0, first_bound='upper', \
first_clipped=3, total_upper=3, total_lower=0)}
    """
    if not callable(key):
        key = getter(key)
    if not callable(delta):
        delta = getter(delta)
    if (not isinstance(block_size, int) or isinstance(block_size, bool)
            or block_size < 1):
        raise ValueError('block_size must be a positive integer')
    resolve_capacity = _capacity_resolver(capacity)
    bins = {}
    for position, item in enumerate(seq):
        k = key(item)
        if k in bins:
            bin_ = bins[k]
        else:
            lower, upper = _check_capacity(resolve_capacity(k))
            bin_ = _Bin(lower, upper, block_size)
            bins[k] = bin_
        bin_.add(position, delta(item))
    for bin_ in bins.values():
        bin_.finish()
    return Ledger(bins, block_size)


def query_ledger(ledger, key, openings, start=None, end=None):
    """ Query a :func:`build_ledger` ledger for one key and many openings

    See :meth:`Ledger.query`.
    """
    return ledger.query(key, openings, start=start, end=end)


def safe_openings(ledger, key, start=None, end=None):
    """ Query the safe opening range from a :func:`build_ledger` ledger

    See :meth:`Ledger.safe_openings`.
    """
    return ledger.safe_openings(key, start=start, end=end)


def replay_bin(seq, key, openings, start=None, end=None, capacity=None,
               keyfunc=0, delta=1):
    """ Sequentially replay one bin, as a reference implementation

    Items are read in arrival order, items for other bins are ignored, and
    every delta is applied in turn.  This is the straightforward
    cross-check for :func:`build_ledger` and its window queries.  ``keyfunc``
    and ``delta`` have the same meaning as ``key`` and ``delta`` in
    :func:`build_ledger`.

    >>> from toolz import replay_bin
    >>> replay_bin([('a', 5), ('b', -9), ('a', -5)], 'a', [5, 8],
    ...            capacity=(0, 10))
    {5: Outcome(final=5, first_position=None, first_bound=None, \
first_clipped=0, total_upper=0, total_lower=0), \
8: Outcome(final=5, first_position=0, first_bound='upper', \
first_clipped=3, total_upper=3, total_lower=0)}
    """
    if not callable(keyfunc):
        keyfunc = getter(keyfunc)
    if not callable(delta):
        delta = getter(delta)
    resolve = _capacity_resolver(capacity)
    lower, upper = _check_capacity(resolve(key))
    items = list(seq)
    results = {}
    for opening in openings:
        _validate_opening(opening, lower, upper)
        state = opening
        upper_total = 0
        lower_total = 0
        first = None
        for position, item in enumerate(items):
            if start is not None or end is not None:
                if start is not None and position < start:
                    continue
                if end is not None and position >= end:
                    continue
            if keyfunc(item) != key:
                continue
            candidate = state + delta(item)
            if candidate > upper:
                clipped = candidate - upper
                upper_total += clipped
                state = upper
                if first is None:
                    first = (position, 'upper', clipped)
            elif candidate < lower:
                clipped = lower - candidate
                lower_total += clipped
                state = lower
                if first is None:
                    first = (position, 'lower', clipped)
            else:
                state = candidate
        results[opening] = Outcome(
            state,
            None if first is None else first[0],
            None if first is None else first[1],
            0 if first is None else first[2],
            upper_total,
            lower_total,
        )
    return results
