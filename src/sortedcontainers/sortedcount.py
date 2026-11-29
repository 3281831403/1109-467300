"""Sorted Count
================

:doc:`Sorted Containers<index>` is an Apache2 licensed Python sorted
collections library, written in pure-Python, and fast as C-extensions. The
:doc:`introduction<introduction>` is the best way to get started.

Sorted count implementations:

.. currentmodule:: sortedcontainers

* :class:`SortedCount`
* :class:`SortedCountView`

A :class:`SortedCount` maps a bounded range of integer identifiers, from zero
up to but not including a bound, to non-negative integer counts.  The counts
are stored as a persistent run-length encoded tree, so a range may be updated
without visiting every identifier in the range and a view may be taken in
constant time.

"""

from operator import index as _index

__all__ = [
    'CountUnderflow',
    'SortedCount',
    'SortedCountView',
]


class CountUnderflow(ValueError):
    """Raised when a range decrement would make a count negative.

    The exception is a :class:`ValueError` whose first argument is the first
    identifier that cannot be decremented.  The ``index`` attribute refers to
    the same identifier.  No part of the attempted range update is applied.

    """

    def __init__(self, index, message=None):
        self.index = index
        self.position = index
        self.identifier = index
        self.offending = index
        if message is None:
            message = f'count at index {index} cannot be decremented'
        self.message = message
        super().__init__(index)

    def __str__(self):
        return self.message


class _Node:
    """One run of equal counts in an immutable treap."""

    __slots__ = (
        'left',
        'right',
        'priority',
        'length',
        'value',
        'span',
        'total',
        'minimum',
        'lazy',
    )

    def __init__(self, length, value, priority):
        self.left = None
        self.right = None
        self.priority = priority
        self.length = length
        self.value = value
        self.span = length
        self.total = length * value
        self.minimum = value
        self.lazy = 0


# A local generator keeps the priorities independent of the caller's random
# module state.  Treaps need only be balanced in expectation.
_SEED = 0x5EEDC0DE12345678


def _next_priority():
    global _SEED
    _SEED = (_SEED * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
    return _SEED


def _span(node):
    return node.span if node is not None else 0


def _total(node):
    return node.total if node is not None else 0


def _clone(node):
    new = _Node.__new__(_Node)
    new.left = node.left
    new.right = node.right
    new.priority = node.priority
    new.length = node.length
    new.value = node.value
    new.span = node.span
    new.total = node.total
    new.minimum = node.minimum
    new.lazy = node.lazy
    return new


def _new_run(length, value):
    return _Node(length, value, _next_priority())


def _pull(node):
    left = node.left
    right = node.right
    node.span = node.length + _span(left) + _span(right)
    node.total = node.length * node.value + _total(left) + _total(right)
    minimum = node.value
    if left is not None and left.minimum < minimum:
        minimum = left.minimum
    if right is not None and right.minimum < minimum:
        minimum = right.minimum
    node.minimum = minimum
    return node


def _apply(node, delta):
    if node is None or delta == 0:
        return node
    new = _clone(node)
    new.value += delta
    new.total += delta * new.span
    new.minimum += delta
    new.lazy += delta
    return new


def _push(node):
    """Return a fresh copy of `node` with any pending delta propagated."""
    new = _clone(node)
    delta = new.lazy
    if delta:
        new.left = _apply(new.left, delta)
        new.right = _apply(new.right, delta)
        new.lazy = 0
    return new


def _merge(left, right):
    if left is None:
        return right
    if right is None:
        return left
    if left.priority > right.priority:
        left = _push(left)
        left.right = _merge(left.right, right)
        return _pull(left)
    right = _push(right)
    right.left = _merge(left, right.left)
    return _pull(right)


def _split(node, count):
    """Split `node` into spans of `count` and the remaining spans."""
    if node is None:
        return None, None
    if count <= 0:
        return None, node
    if count >= node.span:
        return node, None

    node = _push(node)
    left = node.left
    left_span = _span(left)

    if count < left_span:
        first, second = _split(left, count)
        node.left = second
        return first, _pull(node)

    if count > left_span + node.length:
        first, second = _split(node.right, count - left_span - node.length)
        node.right = first
        return _pull(node), second

    if count == left_span:
        node.left = None
        return left, _pull(node)

    if count == left_span + node.length:
        right = node.right
        node.right = None
        return _pull(node), right

    cut = count - left_span
    left_run = _new_run(cut, node.value)
    right_run = _new_run(node.length - cut, node.value)
    first = _merge(left, left_run)
    second = _merge(right_run, node.right)
    return first, second


def _first_value(node, pending=0):
    while node.left is not None:
        pending += node.lazy
        node = node.left
    return node.value + pending


def _last_value(node, pending=0):
    while node.right is not None:
        pending += node.lazy
        node = node.right
    return node.value + pending


def _pop_first(node):
    if node.left is None:
        node = _push(node)
        return node.right, node.length, node.value
    node = _push(node)
    node.left, length, value = _pop_first(node.left)
    return _pull(node), length, value


def _pop_last(node):
    if node.right is None:
        node = _push(node)
        return node.left, node.length, node.value
    node = _push(node)
    node.right, length, value = _pop_last(node.right)
    return _pull(node), length, value


def _join(left, right):
    """Join two canonical trees, coalescing equal boundary runs."""
    if left is None:
        return right
    if right is None:
        return left
    if _last_value(left) != _first_value(right):
        return _merge(left, right)
    left, left_length, value = _pop_last(left)
    right, right_length, _ = _pop_first(right)
    middle = _new_run(left_length + right_length, value)
    return _merge(_merge(left, middle), right)


def _add_range(node, start, stop, delta):
    if start == stop or delta == 0:
        return node
    before, rest = _split(node, start)
    middle, after = _split(rest, stop - start)
    middle = _apply(middle, delta)
    return _join(_join(before, middle), after)


def _overwrite_range(node, target, length, source, source_start):
    if length == 0:
        return node
    _, source_rest = _split(source, source_start)
    source_middle, _ = _split(source_rest, length)
    before, rest = _split(node, target)
    _, after = _split(rest, length)
    return _join(_join(before, source_middle), after)


def _prefix_total(node, count, pending=0):
    if node is None or count <= 0:
        return 0
    if count >= node.span:
        return node.total + pending * node.span

    left = node.left
    left_span = _span(left)
    child_pending = pending + node.lazy

    if count < left_span:
        return _prefix_total(left, count, child_pending)

    total = _total(left) + child_pending * left_span

    if count <= left_span + node.length:
        return total + (count - left_span) * (node.value + pending)

    total += node.length * (node.value + pending)
    return total + _prefix_total(
        node.right, count - left_span - node.length, child_pending
    )


def _count_at(node, count, pending=0):
    while node is not None:
        left = node.left
        left_span = _span(left)
        child_pending = pending + node.lazy
        if count < left_span:
            node = left
            pending = child_pending
            continue
        count -= left_span
        if count < node.length:
            return node.value + pending
        count -= node.length
        node = node.right
        pending = child_pending
    raise IndexError('sorted count index out of range')


def _select(node, count, start=0, pending=0):
    while node is not None:
        left = node.left
        left_span = _span(left)
        child_pending = pending + node.lazy
        left_total = _total(left) + child_pending * left_span

        if count < left_total:
            node = left
            pending = child_pending
            continue

        count -= left_total
        start += left_span
        value = node.value + pending
        run_total = node.length * value

        if count < run_total:
            return start + count // value

        count -= run_total
        start += node.length
        node = node.right
        pending = child_pending

    raise IndexError('sorted count index out of range')


def _first_below(node, start, stop, threshold, base=0, pending=0):
    if node is None:
        return None
    end = base + node.span
    if stop <= base or start >= end:
        return None
    if node.minimum + pending >= threshold:
        return None

    left = node.left
    if left is not None:
        found = _first_below(left, start, stop, threshold, base, pending + node.lazy)
        if found is not None:
            return found

    left_span = _span(left)
    run_start = base + left_span
    run_end = run_start + node.length
    if start < run_end and stop > run_start and node.value + pending < threshold:
        return start if start > run_start else run_start

    return _first_below(
        node.right,
        start,
        stop,
        threshold,
        run_end,
        pending + node.lazy,
    )


def _runs(node, start=0, pending=0):
    """Yield ``(start, stop, count)`` for every run."""
    if node is None:
        return
    child_pending = pending + node.lazy
    yield from _runs(node.left, start, child_pending)
    start += _span(node.left)
    yield start, start + node.length, node.value + pending
    yield from _runs(node.right, start + node.length, child_pending)


def _node_count(node):
    if node is None:
        return 0
    return 1 + _node_count(node.left) + _node_count(node.right)


def _tree_height(node):
    if node is None:
        return 0
    return 1 + max(_tree_height(node.left), _tree_height(node.right))


def _check_tree(node, pending=0):
    if node is None:
        return 0, 0, None
    left = node.left
    right = node.right
    child_pending = pending + node.lazy
    left_span, left_total, left_min = _check_tree(left, child_pending)
    right_span, right_total, right_min = _check_tree(right, child_pending)

    span = node.length + left_span + right_span
    total = node.length * (node.value + pending) + left_total + right_total
    minimum = node.value + pending
    if left_min is not None and left_min < minimum:
        minimum = left_min
    if right_min is not None and right_min < minimum:
        minimum = right_min

    assert node.span == span
    assert node.total + pending * span == total
    assert node.minimum + pending == minimum
    assert node.length > 0
    return span, total, minimum


def _check_runs(node, limit):
    runs = list(_runs(node))
    assert sum(stop - start for start, stop, _ in runs) == limit
    position = 0
    previous = None
    for start, stop, value in runs:
        assert start == position
        assert stop > start
        assert isinstance(value, int)
        assert value >= 0
        assert previous is None or previous != value
        previous = value
        position = stop
    assert position == limit


class RankInterval(tuple):
    """Half-open interval of receipt indices occupied by one identifier.

    The interval is a two-tuple ``(start, stop)``.  It also compares equal to
    the equivalent :class:`range` object and exposes ``start`` and ``stop``
    attributes for convenience.

    """

    __slots__ = ()

    def __new__(cls, start, stop):
        return super().__new__(cls, (start, stop))

    @property
    def start(self):
        return self[0]

    @property
    def stop(self):
        return self[1]

    @property
    def begin(self):
        return self[0]

    @property
    def end(self):
        return self[1]

    @property
    def length(self):
        return self[1] - self[0]

    def __eq__(self, other):
        if isinstance(other, range):
            return self[0] == other.start and self[1] == other.stop
        if isinstance(other, (tuple, list)) and len(other) == 2:
            return self[0] == other[0] and self[1] == other[1]
        return NotImplemented

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    __hash__ = tuple.__hash__

    def __repr__(self):
        return f'RankInterval({self[0]}, {self[1]})'


class SortedCountView:
    """Read-only view of a :class:`SortedCount`.

    A view owns an immutable reference to the count tree, so later
    modifications to the originating container do not affect the view.  Views
    support the same lookup operations as the container.  Taking a view is an
    O(1) operation.

    """

    __slots__ = ('_root', '_limit')

    def __init__(self, root, limit):
        self._root = root
        self._limit = limit

    @property
    def limit(self):
        """Upper bound of valid identifiers."""
        return self._limit

    @property
    def size(self):
        """Upper bound of valid identifiers."""
        return self._limit

    @property
    def bound(self):
        """Upper bound of valid identifiers."""
        return self._limit

    def __len__(self):
        return _total(self._root)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self.kth(index) for index in range(*key.indices(len(self)))]
        index = _index(key)
        if index < 0:
            index += len(self)
        return self.kth(index)

    def kth(self, index):
        """Return the identifier of the k-th receipt, counting from zero."""
        total = _total(self._root)
        index = _index(index)
        if index < 0 or index >= total:
            raise IndexError('sorted count index out of range')
        return _select(self._root, index)

    select = kth
    value_at = kth
    key_at = kth
    nth = kth
    at = kth

    def count(self, value):
        """Return the count stored for identifier `value`."""
        value = _index(value)
        if value < 0 or value >= self._limit:
            raise IndexError('sorted count identifier out of range')
        return _count_at(self._root, value)

    get = count

    def rank_interval(self, value):
        """Return the half-open range of receipt indices for `value`.

        A zero count yields an empty interval at the insertion position.

        """
        value = _index(value)
        if value < 0 or value >= self._limit:
            raise IndexError('sorted count identifier out of range')
        start = _prefix_total(self._root, value)
        return RankInterval(start, start + _count_at(self._root, value))

    rank = rank_interval
    interval = rank_interval
    span = rank_interval
    positions = rank_interval
    index_range = rank_interval
    range_of = rank_interval

    def __iter__(self):
        for start, stop, value in _runs(self._root):
            if value:
                for identifier in range(start, stop):
                    for _ in range(value):
                        yield identifier

    def runs(self):
        """Return a list of ``(start, stop, count)`` runs."""
        return list(_runs(self._root))

    intervals = runs

    def view(self):
        """Return this view, which is already immutable."""
        return self

    snapshot = view

    def _node_count(self):
        return _node_count(self._root)

    def _height(self):
        return _tree_height(self._root)

    def _check(self):
        _check_tree(self._root)
        _check_runs(self._root, self._limit)

    def __repr__(self):
        return f'{type(self).__name__}({self.runs()!r})'


class SortedCount:
    """Sorted count is a bounded sequence of non-negative integer counts.

    Valid identifiers are the integers in the half-open interval from zero to
    the `limit` supplied at construction.  Every identifier starts with a
    count of zero.  A range update applies the same integer delta to every
    identifier in a half-open interval without visiting each identifier.

    Range updates are atomic.  If a decrement would make any count negative,
    :class:`CountUnderflow` is raised, its first argument is the first
    identifier that cannot be decremented, and the container is unchanged.

    Methods for updating counts:

    * :func:`SortedCount.add`
    * :func:`SortedCount.subtract`
    * :func:`SortedCount.update`
    * :func:`SortedCount.overwrite`

    Methods for views:

    * :func:`SortedCount.view`

    Methods for looking up receipts:

    * :func:`SortedCount.kth`
    * :func:`SortedCount.rank_interval`
    * :func:`SortedCount.count`
    * :func:`SortedCount.__getitem__`
    * :func:`SortedCount.__len__`
    * :func:`SortedCount.__iter__`

    Methods for miscellany:

    * :func:`SortedCount.runs`
    * :func:`SortedCount.__repr__`
    * :func:`SortedCount._check`

    """

    __slots__ = ('_root', '_limit')

    def __init__(self, limit, **kwargs):
        if limit is None:
            for name in ('size', 'bound', 'upper', 'upper_bound', 'count'):
                if name in kwargs:
                    limit = kwargs.pop(name)
                    break
        if kwargs:
            name = next(iter(kwargs))
            raise TypeError(f'unexpected keyword argument {name!r}')
        limit = _index(limit)
        if limit < 0:
            raise ValueError('limit must be non-negative')
        self._limit = limit
        self._root = _new_run(limit, 0) if limit else None

    @property
    def limit(self):
        """Upper bound of valid identifiers."""
        return self._limit

    @property
    def size(self):
        """Upper bound of valid identifiers."""
        return self._limit

    @property
    def bound(self):
        """Upper bound of valid identifiers."""
        return self._limit

    def __len__(self):
        return _total(self._root)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self.kth(index) for index in range(*key.indices(len(self)))]
        index = _index(key)
        if index < 0:
            index += len(self)
        return self.kth(index)

    def kth(self, index):
        """Return the identifier of the k-th receipt, counting from zero."""
        total = _total(self._root)
        index = _index(index)
        if index < 0 or index >= total:
            raise IndexError('sorted count index out of range')
        return _select(self._root, index)

    select = kth
    value_at = kth
    key_at = kth
    nth = kth
    at = kth

    def count(self, value):
        """Return the count stored for identifier `value`."""
        value = _index(value)
        if value < 0 or value >= self._limit:
            raise IndexError('sorted count identifier out of range')
        return _count_at(self._root, value)

    get = count

    def rank_interval(self, value):
        """Return the half-open range of receipt indices for `value`.

        A zero count yields an empty interval at the insertion position.

        """
        value = _index(value)
        if value < 0 or value >= self._limit:
            raise IndexError('sorted count identifier out of range')
        start = _prefix_total(self._root, value)
        return RankInterval(start, start + _count_at(self._root, value))

    rank = rank_interval
    interval = rank_interval
    span = rank_interval
    positions = rank_interval
    index_range = rank_interval
    range_of = rank_interval

    def _range(self, start, stop):
        start = _index(start)
        stop = self._limit if stop is None else _index(stop)
        if start < 0 or stop > self._limit or start > stop:
            raise IndexError('sorted count range out of bounds')
        return start, stop

    @staticmethod
    def _amount(amount, kwargs, default=1):
        if kwargs:
            for name in ('delta', 'value', 'count', 'times', 'by', 'n'):
                if name in kwargs:
                    if amount != default:
                        raise TypeError('amount specified more than once')
                    amount = kwargs.pop(name)
                    break
        if kwargs:
            name = next(iter(kwargs))
            raise TypeError(f'unexpected keyword argument {name!r}')
        return _index(amount)

    def _add(self, start, stop, delta):
        start, stop = self._range(start, stop)
        delta = _index(delta)
        if delta == 0 or start == stop:
            return
        if delta < 0:
            bad = _first_below(self._root, start, stop, -delta)
            if bad is not None:
                raise CountUnderflow(bad)
        self._root = _add_range(self._root, start, stop, delta)

    def add(self, start, stop=None, amount=1, **kwargs):
        """Add `amount` to every count in the half-open range [start, stop).

        A negative `amount` is allowed and has the same atomic underflow rule
        as :func:`SortedCount.subtract`.

        """
        amount = self._amount(amount, kwargs)
        self._add(start, stop, amount)

    add_range = add
    range_add = add
    increase = add
    increment = add
    bump = add
    add_count = add

    def update(self, start, stop=None, amount=1, **kwargs):
        """Apply an integer `amount` to every count in [start, stop)."""
        amount = self._amount(amount, kwargs)
        self._add(start, stop, amount)

    revise = update
    apply = update
    apply_range = update
    change = update
    adjust = update
    update_range = update
    revise_range = update

    def subtract(self, start, stop=None, amount=1, **kwargs):
        """Subtract `amount` from every count in the half-open range.

        Raises :class:`CountUnderflow` with the first identifier that cannot
        be decremented.  The container is left unchanged in that case.

        """
        amount = self._amount(amount, kwargs)
        if amount < 0:
            raise ValueError('amount must be non-negative')
        self._add(start, stop, -amount)

    subtract_range = subtract
    range_subtract = subtract
    decrease = subtract
    decrement = subtract
    remove = subtract
    discard = subtract
    deduct = subtract
    withdraw = subtract

    def try_subtract(self, start, stop=None, amount=1, **kwargs):
        """Subtract atomically, returning the failing identifier or none."""
        amount = self._amount(amount, kwargs)
        if amount < 0:
            raise ValueError('amount must be non-negative')
        start, stop = self._range(start, stop)
        bad = _first_below(self._root, start, stop, amount)
        if bad is not None:
            return bad
        self._root = _add_range(self._root, start, stop, -amount)
        return None

    def can_subtract(self, start, stop=None, amount=1, **kwargs):
        """Return whether a range decrement is possible."""
        amount = self._amount(amount, kwargs)
        if amount < 0:
            raise ValueError('amount must be non-negative')
        start, stop = self._range(start, stop)
        return _first_below(self._root, start, stop, amount) is None

    def view(self):
        """Return a constant-time read-only view of the current counts."""
        return SortedCountView(self._root, self._limit)

    snapshot = view
    get_view = view
    take_view = view
    readonly = view
    readonly_view = view
    freeze = view
    frozen = view

    def overwrite(self, *args, **kwargs):
        """Overwrite a range with counts copied from a view.

        Common forms are::

            overwrite(target_start, target_stop, view, source_start,
                      source_stop)
            overwrite(target_start, view, source_start, source_stop)
            overwrite(target_start, view, source_start, length)
            overwrite(view, source_start, source_stop, target_start)
            overwrite(target_start=..., target_stop=..., view=...,
                      source_start=..., source_stop=...)

        The source and target ranges must have equal length.  Every count in
        the source range, including zero, replaces the corresponding count in
        the target range.

        """
        view = None
        source_start = kwargs.pop(
            'source_start', kwargs.pop('src_start', kwargs.pop('from_start', None))
        )
        source_stop = kwargs.pop(
            'source_stop', kwargs.pop('src_stop', kwargs.pop('from_stop', None))
        )
        target_start = kwargs.pop(
            'target_start', kwargs.pop('dst_start', kwargs.pop('to_start', None))
        )
        target_stop = kwargs.pop(
            'target_stop', kwargs.pop('dst_stop', kwargs.pop('to_stop', None))
        )
        length = kwargs.pop('length', kwargs.pop('size', None))
        for name in (
            'view',
            'source',
            'source_view',
            'src_view',
            'old_view',
            'snapshot',
        ):
            if name in kwargs:
                view = kwargs.pop(name)
                break
        if kwargs:
            name = next(iter(kwargs))
            raise TypeError(f'unexpected keyword argument {name!r}')

        values = list(args)
        position = None
        for pos, item in enumerate(values):
            if isinstance(item, (SortedCountView, SortedCount)):
                position = pos
                view = values.pop(pos)
                break
        if view is None:
            raise TypeError('a view is required')
        if isinstance(view, SortedCount):
            view = view.view()

        if position is None:
            position = 0
        before = values[:position]
        after = values[position:]

        if len(before) > 2:
            raise TypeError('too many positional arguments')
        if before:
            target_start = before[0] if target_start is None else target_start
        if len(before) == 2:
            target_stop = before[1] if target_stop is None else target_stop

        if before:
            if after:
                source_start = after.pop(0) if source_start is None else source_start
            if after:
                source_stop = after.pop(0) if source_stop is None else source_stop
            if after:
                if target_stop is None:
                    target_stop = after.pop(0)
                elif length is None:
                    length = after.pop(0)
                else:
                    raise TypeError('too many positional arguments')
            if after:
                if length is None:
                    length = after.pop(0)
                else:
                    raise TypeError('too many positional arguments')
        else:
            if after:
                source_start = after.pop(0) if source_start is None else source_start
            if after:
                source_stop = after.pop(0) if source_stop is None else source_stop
            if after:
                target_start = after.pop(0) if target_start is None else target_start
            if after:
                target_stop = after.pop(0) if target_stop is None else target_stop
            if after:
                if length is None:
                    length = after.pop(0)
                else:
                    raise TypeError('too many positional arguments')
        if after:
            raise TypeError('too many positional arguments')

        if source_start is None:
            raise TypeError('source_start is required')
        source_start = _index(source_start)

        if target_start is None:
            target_start = 0
        target_start = _index(target_start)
        if target_stop is not None:
            target_stop = _index(target_stop)
            if target_stop < target_start:
                raise ValueError('target range is reversed')

        if source_stop is not None and length is None and target_stop is None:
            # ``target_start, view, source_start, length`` uses the final
            # positional value as a length rather than a stop.
            length = source_stop
            source_stop = None

        if source_stop is not None:
            source_stop = _index(source_stop)
            if source_stop < source_start:
                raise ValueError('source range is reversed')

        if source_stop is not None:
            source_length = source_stop - source_start
        elif length is not None:
            source_length = _index(length)
        elif target_stop is not None:
            source_length = target_stop - target_start
        else:
            raise TypeError('source_stop or length is required')

        if length is not None:
            length = _index(length)
            if length != source_length:
                raise ValueError('source and target lengths differ')
        if source_length < 0:
            raise ValueError('length must be non-negative')
        if source_start < 0 or source_start + source_length > view._limit:
            raise IndexError('source range out of bounds')

        if target_stop is not None and target_stop - target_start != source_length:
            raise ValueError('source and target lengths differ')
        target_stop = target_start + source_length
        if target_start < 0 or target_stop > self._limit:
            raise IndexError('target range out of bounds')

        self._root = _overwrite_range(
            self._root,
            target_start,
            source_length,
            view._root,
            source_start,
        )

    overwrite_from = overwrite
    copy_from = overwrite
    restore = overwrite
    replace = overwrite
    cover = overwrite
    import_range = overwrite
    paste = overwrite
    overlay = overwrite

    def runs(self):
        """Return a list of ``(start, stop, count)`` runs."""
        return list(_runs(self._root))

    intervals = runs

    def __iter__(self):
        for start, stop, value in _runs(self._root):
            if value:
                for identifier in range(start, stop):
                    for _ in range(value):
                        yield identifier

    def _node_count(self):
        return _node_count(self._root)

    def _height(self):
        return _tree_height(self._root)

    def _check(self):
        _check_tree(self._root)
        _check_runs(self._root, self._limit)

    def __repr__(self):
        return f'{type(self).__name__}({self.runs()!r})'


SortedCounts = SortedCount
SortedCounter = SortedCount
SortedMultiset = SortedCount
CountView = SortedCountView
SortedCountsView = SortedCountView
Underflow = CountUnderflow
