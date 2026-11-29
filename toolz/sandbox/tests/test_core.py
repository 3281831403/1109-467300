import collections
import itertools

import pytest

from toolz import curry, unique, first, take, peekn
from toolz.sandbox.core import EqualityHashKey, unzip
from itertools import count, repeat

def test_EqualityHashKey_default_key():
    EqualityHashDefault = curry(EqualityHashKey, None)
    L1 = [1]
    L2 = [2]
    data1 = [L1, L1, L2, [], [], [1], [2], {}, ()]
    set1 = set(map(EqualityHashDefault, data1))
    set2 = set(map(EqualityHashDefault, [[], [1], [2], {}, ()]))
    assert set1 == set2
    assert len(set1) == 5

    # Test that ``EqualityHashDefault(item)`` is distinct from ``item``
    T0 = ()
    T1 = (1,)
    data2 = list(map(EqualityHashDefault, [T0, T0, T1, T1, (), (1,)]))
    data2.extend([T0, T1, (), (1,)])
    set3 = set(data2)
    assert set3 == {(), (1,), EqualityHashDefault(()),
                        EqualityHashDefault((1,))}
    assert len(set3) == 4
    assert EqualityHashDefault(()) in set3
    assert EqualityHashDefault((1,)) in set3

    # Miscellaneous
    E1 = EqualityHashDefault(L1)
    E2 = EqualityHashDefault(L2)
    assert str(E1) == '=[1]='
    assert repr(E1) == '=[1]='
    assert E1 != E2
    assert not (E1 == E2)
    assert E1 == EqualityHashDefault(L1)
    assert not (E1 != EqualityHashDefault(L1))
    assert E1 != L1
    assert not (E1 == L1)


def test_EqualityHashKey_callable_key():
    # Common simple hash key functions.
    EqualityHashLen = curry(EqualityHashKey, len)
    EqualityHashType = curry(EqualityHashKey, type)
    EqualityHashId = curry(EqualityHashKey, id)
    EqualityHashFirst = curry(EqualityHashKey, first)
    data1 = [[], [1], (), (1,), {}, {1: 2}]
    data2 = [[1, 2], (1, 2), (1, 3), [1, 3], [2, 1], {1: 2}]
    assert list(unique(data1*3, key=EqualityHashLen)) == data1
    assert list(unique(data2*3, key=EqualityHashLen)) == data2
    assert list(unique(data1*3, key=EqualityHashType)) == data1
    assert list(unique(data2*3, key=EqualityHashType)) == data2
    assert list(unique(data1*3, key=EqualityHashId)) == data1
    assert list(unique(data2*3, key=EqualityHashId)) == data2
    assert list(unique(data2*3, key=EqualityHashFirst)) == data2


def test_EqualityHashKey_index_key():
    d1 = {'firstname': 'Alice', 'age': 21, 'data': {}}
    d2 = {'firstname': 'Alice', 'age': 34, 'data': {}}
    d3a = {'firstname': 'Bob', 'age': 56, 'data': {}}
    d3b = {'firstname': 'Bob', 'age': 56, 'data': {}}
    EqualityHashFirstname = curry(EqualityHashKey, 'firstname')
    assert list(unique(3*[d1, d2, d3a, d3b],
                       key=EqualityHashFirstname)) == [d1, d2, d3a]
    EqualityHashFirstnameAge = curry(EqualityHashKey, ['firstname', 'age'])
    assert list(unique(3*[d1, d2, d3a, d3b],
                       key=EqualityHashFirstnameAge)) == [d1, d2, d3a]
    list1 = [0] * 10
    list2 = [0] * 100
    list3a = [1] * 10
    list3b = [1] * 10
    EqualityHash0 = curry(EqualityHashKey, 0)
    assert list(unique(3*[list1, list2, list3a, list3b],
                       key=EqualityHash0)) == [list1, list2, list3a]


def test_unzip():
    def _to_lists(seq, n=10):
        """iter of iters -> finite list of finite lists
        """
        def initial(s):
            return list(take(n, s))

        return initial(map(initial, seq))

    def _assert_initial_matches(a, b, n=10):
        assert list(take(n, a)) == list(take(n, b))

    # Unzips a simple list correctly
    assert _to_lists(unzip([('a', 1), ('b', 2), ('c', 3)])) \
        == [['a', 'b', 'c'], [1, 2, 3]]

    # Can handle a finite number of infinite iterators (the naive unzip
    # implementation `zip(*args)` implementation fails on this example).
    a, b, c = unzip(zip(count(1), repeat(0), repeat(1)))
    _assert_initial_matches(a, count(1))
    _assert_initial_matches(b, repeat(0))
    _assert_initial_matches(c, repeat(1))

    # Sensibly handles empty input
    assert list(unzip(zip([]))) == []


# ---------------------------------------------------------------------------
# Regression tests for a forward-only file split with ``unzip`` and handed
# over between stations through ``peekn`` continuations.
#
# A bookkeeping ("id") station and an amount station share one forward-only
# file through ``unzip``: two ``tee``-ed ``pluck`` maps over a single source.
# The amount station previews rows with ``peekn`` and hands the returned
# continuation stream to a successor.  The tests replay every interleaving
# that can occur during such a handover and check, independently from both the
# input rows and the handover actions:
#
#   * which station received which original row,
#   * at which operation the file was really read (and how often),
#   * where every station resumes after an error,
#   * which values were only pulled during a failed preview and lost.
#
# Three independent worlds run the exact same action script and must observe
# the same outcome and the same file-read log at every step:
#
#   * ``RealWorld``      - the actual ``unzip`` / ``peekn`` implementations;
#   * ``ReferenceWorld`` - local reimplementations of the tee/chain mechanics;
#   * ``OracleWorld``    - a pure row-index state machine with no itertools.
#
# Every action carries a readable label (operation, entry and target row) so a
# failure pinpoints the operation, entry and original record that disagree.
# ---------------------------------------------------------------------------


# The five input rows.  Row C is the "short row": it has an id but no amount,
# so its amount position raises a plain IndexError while its id is still 'C'.
ROWS = [('A', 10), ('B', 20), ('C',), ('D', 40), ('E', 50)]
N = len(ROWS)
SHORT = 2
FAULT_AFTER = 3   # row D: the recoverable fault after the short row
FAULT_BEFORE = 1  # row B: the recoverable fault before the short row
AMOUNT_ROWS = {index: row[1] for index, row in enumerate(ROWS)
               if len(row) > 1}
VALUE_ROW = {value: index for index, value in AMOUNT_ROWS.items()}
ID_ROW = {row[0]: index for index, row in enumerate(ROWS)}
ID_ENTRY = 'id'
AMOUNT_ENTRIES = ('orig', 'cur')
ALL_ENTRIES = ('orig', 'cur', 'id')


def amount_token(index):
    return ('amount', index, AMOUNT_ROWS[index])


class RecoverableIndexError(IndexError):
    """The one-shot, retryable failure raised by the forward-only file."""


class ForwardOnlyFile:
    """Forward-only file that raises one recoverable error and logs reads.

    A delivered row is logged as ``('read', row_index)``; the single raised
    error is logged as ``('raise', row_index)`` and does not consume the row.
    The next attempt re-reads the same row, so each row is delivered exactly
    once while the fault is observed separately, exactly once.
    """

    def __init__(self, fault_index):
        self.fault = fault_index
        self._pos = 0
        self._fault_spent = False
        self.log = []

    def __iter__(self):
        return self

    def __next__(self):
        if self._pos >= N:
            raise StopIteration
        index = self._pos
        if index == self.fault and not self._fault_spent:
            self._fault_spent = True
            self.log.append(('raise', index))
            raise RecoverableIndexError(
                'recoverable fault at row %r' % (ROWS[index],))
        self.log.append(('read', index))
        self._pos += 1
        return ROWS[index]


class Step:
    """One observed operation: its outcome and a snapshot of the read log."""

    __slots__ = ('label', 'outcome', 'reads')

    def __init__(self, label, outcome, log):
        self.label = label
        # ('id', idx) | ('amount', idx, value) | ('peek', tokens) |
        # ('error', kind, idx) | ('stop',) | ('zero',)
        self.outcome = outcome
        self.reads = tuple(log)

    def __repr__(self):
        return 'Step(label=%r, outcome=%r, reads=%r)' % (
            self.label, self.outcome, list(self.reads))


def _diag(params, label, steps):
    return ('\n  params=%r\n  operation=%r\n  ' % (params, label)
            + '\n  '.join(repr(step) for step in steps))


class _Driver:
    """Common action driver over a dictionary of named station entries."""

    def _decode_id(self, raw):
        # Toolz-style worlds hand back the row id string.
        return ID_ROW[raw]

    def _decode_amount(self, raw):
        # Toolz-style worlds hand back the amount value.
        return VALUE_ROW[raw], raw

    def take_one(self, name, label):
        try:
            raw = next(self.entries[name])
        except RecoverableIndexError:
            outcome = ('error', 'RecoverableIndexError', self.fault)
        except IndexError:
            # The short row has no amount position: a plain IndexError.
            outcome = ('error', 'IndexError', SHORT)
        except StopIteration:
            outcome = ('stop',)
        else:
            if name == ID_ENTRY:
                index = self._decode_id(raw)
                outcome = ('id', index)
                self.id_delivery.append(index)
            else:
                index, value = self._decode_amount(raw)
                outcome = ('amount', index, value)
                self.amount_delivery.append((name, index, value))
        return Step(label, outcome, self.log)

    def _peek_items(self, n, entry):
        """Return ``(amount_values, continuation)`` for a preview."""
        return self._peekn(n, entry)

    def peek(self, name, n, label):
        try:
            items, continuation = self._peek_items(n, self.entries[name])
        except RecoverableIndexError:
            return Step(label,
                        ('error', 'RecoverableIndexError', self.fault),
                        self.log)
        except IndexError:
            # A failed preview leaves the previously held entry in place;
            # the iterator has still advanced internally.
            return Step(label, ('error', 'IndexError', SHORT), self.log)
        self.entries['cur'] = continuation
        tokens = tuple(amount_token(VALUE_ROW[value]) for value in items)
        return Step(label, ('peek', tokens), self.log)

    def take_zero(self, name, label):
        assert list(take(0, self.entries[name])) == []
        return Step(label, ('zero',), self.log)


class RealWorld(_Driver):
    """Driven by the actual ``unzip`` / ``peekn`` implementations."""

    def __init__(self, fault_index):
        self.fault = fault_index
        self.file = ForwardOnlyFile(fault_index)
        id_iterator, amount_iterator = unzip(self.file)
        self.entries = {'orig': amount_iterator,
                        'cur': amount_iterator,
                        'id': id_iterator}
        self.amount_delivery = []
        self.id_delivery = []

    @property
    def log(self):
        return self.file.log

    def _peekn(self, n, iterator):
        return peekn(n, iterator)


class _TeeIterator:
    """One branch of the independent tee reimplementation.

    A stateful object (rather than a generator) is required so that, after a
    non-``StopIteration`` exception propagates out of the shared source, the
    branch stays alive and retries on the next ``next`` call -- matching
    ``itertools.tee`` semantics.
    """

    def __init__(self, source, buffers, branch):
        self._source = source
        self._buffers = buffers
        self._branch = branch

    def __iter__(self):
        return self

    def __next__(self):
        buffer = self._buffers[self._branch]
        if not buffer:
            value = next(self._source)  # may propagate; state stays intact
            for other in self._buffers:
                other.append(value)
        return buffer.popleft()


def _reference_tee(iterable, n=2):
    """Independent reimplementation of the ``itertools.tee`` buffer model."""
    source = iter(iterable)
    buffers = [collections.deque() for _ in range(n)]
    return tuple(_TeeIterator(source, buffers, branch)
                 for branch in range(n))


def _reference_peekn(n, iterator):
    """Independent reimplementation of the ``peekn`` snapshot/chain model."""
    iterator = iter(iterator)
    snapshot = tuple(itertools.islice(iterator, n))
    return snapshot, itertools.chain(iter(snapshot), iterator)


class ReferenceWorld(_Driver):
    """Driven by local tee/map/peekn reimplementations, not toolz."""

    def __init__(self, fault_index):
        self.fault = fault_index
        self.file = ForwardOnlyFile(fault_index)
        # Mirror ``unzip``: eagerly read the first row to learn the arity,
        # then feed ``cons(first, seq)`` to the tee.
        source = iter(self.file)
        first = tuple(next(source))
        prepared = itertools.chain([first], source)
        id_source, amount_source = _reference_tee(prepared, 2)
        id_iterator = map(lambda row: row[0], id_source)
        amount_iterator = map(lambda row: row[1], amount_source)
        self.entries = {'orig': amount_iterator,
                        'cur': amount_iterator,
                        'id': id_iterator}
        self.amount_delivery = []
        self.id_delivery = []

    @property
    def log(self):
        return self.file.log

    def _peekn(self, n, iterator):
        return _reference_peekn(n, iterator)


class _OracleEntry:
    """Iterator for the pure oracle: a primitive stream or a chained view."""

    def __init__(self, world, kind, snapshot=(), tail=None):
        self._world = world
        self._kind = kind            # 'id' | 'amt' | 'chain'
        self._snapshot = list(snapshot)
        self._tail = tail

    def __iter__(self):
        return self

    def __next__(self):
        if self._kind == 'chain':
            if self._snapshot:
                return self._snapshot.pop(0)
            return next(self._tail)
        if self._kind == 'id':
            return self._world._next_id()
        return self._world._next_amount()


class OracleWorld(_Driver):
    """Pure row-index state machine; independent of itertools and toolz."""

    def __init__(self, fault_index):
        self.fault = fault_index
        self._spent = False
        self._global = 0     # next physical row index
        self._id_at = 0      # next row the id branch will hand out
        self._amt_at = 0     # next row the amount branch will hand out
        self.log = []
        self.amount_delivery = []
        self.id_delivery = []
        self.lost_on_failed_peek = []
        self.entries = {
            'orig': _OracleEntry(self, 'amt'),
            'id': _OracleEntry(self, 'id'),
        }
        self.entries['cur'] = self.entries['orig']
        # Mirror the eager first read that ``unzip`` performs for arity.
        self._physical()

    def _decode_id(self, raw):
        # The oracle hands back the row index directly.
        return raw

    def _decode_amount(self, raw):
        # The oracle hands back the row index; the amount follows from it.
        return raw, AMOUNT_ROWS[raw]

    def _peek_items(self, n, entry):
        indexes, continuation = self._peek_amount(entry, n)
        return [AMOUNT_ROWS[index] for index in indexes], continuation

    def _physical(self):
        """Attempt the next physical row; propagate the one-shot fault."""
        if self._global >= N:
            raise StopIteration
        index = self._global
        if index == self.fault and not self._spent:
            self._spent = True
            self.log.append(('raise', index))
            raise RecoverableIndexError(index)
        self.log.append(('read', index))
        self._global += 1
        return index

    def _next_id(self):
        if self._id_at >= N:
            raise StopIteration
        if self._id_at >= self._global:
            index = self._physical()  # may raise the recoverable fault
        else:
            index = self._id_at
        self._id_at += 1
        return index

    def _next_amount(self):
        if self._amt_at >= N:
            raise StopIteration
        if self._amt_at >= self._global:
            index = self._physical()  # may raise the recoverable fault
        else:
            index = self._amt_at
        self._amt_at += 1
        if index == SHORT:
            raise IndexError         # short row: id exists, amount does not
        return index

    def _peek_amount(self, entry, n):
        pulled = []
        try:
            for _ in range(n):
                pulled.append(next(entry))
        except Exception:
            # Values already pulled out of the iterator are not handed back.
            self.lost_on_failed_peek.extend(pulled)
            raise
        return pulled, _OracleEntry(self, 'chain', snapshot=pulled,
                                    tail=entry)


def _run(worlds, params, method, *args, label):
    """Apply one action to every world and require identical observations."""
    steps = [getattr(world, method)(*args, label=label) for world in worlds]
    for step in steps[1:]:
        assert step.outcome == steps[0].outcome, _diag(params, label, steps)
        assert step.reads == steps[0].reads, _diag(params, label, steps)
    return steps[0]


def _take_zero_everywhere(worlds, params, expected_reads, when):
    for entry in ALL_ENTRIES:
        step = _run(worlds, params, 'take_zero', entry,
                    label='take(0) on %r %s' % (entry, when))
        assert step.outcome == ('zero',)
        assert step.reads == expected_reads, _diag(
            params, 'take(0) advanced the file', [step])


def _check_file_invariants(worlds, fault_index):
    for world in worlds:
        reads = [event for event in world.log if event[0] == 'read']
        raises = [event for event in world.log if event[0] == 'raise']
        assert reads == [('read', index) for index in range(N)]
        assert raises == [('raise', fault_index)]
        assert world.id_delivery == list(range(N))


def _check_amount_partition(worlds, oracle):
    lost = set(oracle.lost_on_failed_peek)
    expected_rows = set(AMOUNT_ROWS) - lost
    for world in worlds:
        rows = [index for _, index, _ in world.amount_delivery]
        # The short row is never delivered as an amount.
        assert SHORT not in rows
        # No row is delivered twice, and lost preview values never come back.
        assert sorted(rows) == sorted(expected_rows)
        assert len(rows) == len(set(rows))
        # Rows D and E, when present in the amount stream, are read once.
        assert rows.count(FAULT_AFTER) == 1
    assert worlds[0].amount_delivery == worlds[1].amount_delivery
    assert worlds[0].amount_delivery == worlds[2].amount_delivery
    return lost


def _probe_fault(worlds, params, prober, fault_index, observed_steps):
    """The chosen entry is the only one that sees the original fault."""
    while True:
        step = _run(worlds, params, 'take_one', prober,
                    label='prober %r advances toward row %d'
                          % (prober, fault_index))
        observed_steps.append(step)
        if step.outcome == ('error', 'RecoverableIndexError', fault_index):
            break
        assert step.outcome[0] != 'stop'
    recoveries = [step for step in observed_steps
                  if step.outcome
                  == ('error', 'RecoverableIndexError', fault_index)]
    assert len(recoveries) == 1
    step = _run(worlds, params, 'take_one', prober,
                label='prober %r retries row %d' % (prober, fault_index))
    if prober == ID_ENTRY:
        assert step.outcome == ('id', fault_index)
    else:
        assert step.outcome == ('amount', fault_index,
                                AMOUNT_ROWS[fault_index])
    return step


def _drain_amounts(worlds, params, first_taker, observed_steps, fault_index):
    other = 'cur' if first_taker == 'orig' else 'orig'
    pending = set(AMOUNT_ENTRIES)
    short_row_errors = 0
    while pending:
        for entry in (first_taker, other):
            if entry not in pending:
                continue
            step = _run(worlds, params, 'take_one', entry,
                        label='alternating amount take on %r' % entry)
            observed_steps.append(step)
            if step.outcome[0] == 'stop':
                pending.remove(entry)
            else:
                assert step.outcome != \
                    ('error', 'RecoverableIndexError', fault_index)
                if step.outcome == ('error', 'IndexError', SHORT):
                    short_row_errors += 1
    # The amount entries share one iterator: the short row can error at most
    # once across all of them.
    assert short_row_errors <= 1


def _drain_ids(worlds, params, observed_steps):
    while True:
        step = _run(worlds, params, 'take_one', ID_ENTRY,
                    label='id station drain')
        observed_steps.append(step)
        if step.outcome[0] == 'stop':
            break
        assert step.outcome[0] == 'id'


def _predict_peek(held, cursor, n, fault_index, fault_spent):
    """Pure row-index prediction of a ``peekn(n, amount_entry)`` outcome.

    ``held`` are the amount rows still buffered in the continuation snapshot;
    ``cursor`` is the next row index the underlying amount stream reaches
    after the snapshot.  Returns the same outcome tuple the worlds produce,
    the rows pulled (and therefore lost) when the preview fails, and the
    number of pulled values that had to come from the underlying tail rather
    than from the buffered snapshot.
    """
    buffered = list(held)
    next_row = cursor
    pulled = []
    tail_pulled = 0
    for _ in range(n):
        if buffered:
            row = buffered.pop(0)
        else:
            row = next_row
            next_row += 1
            tail_pulled += 1
        if row == fault_index and not fault_spent:
            return (('error', 'RecoverableIndexError', fault_index),
                    pulled, tail_pulled)
        if row == SHORT:
            return (('error', 'IndexError', SHORT), pulled, tail_pulled)
        pulled.append(row)
    return (('peek', tuple(amount_token(row) for row in pulled)),
            pulled, tail_pulled)


def _oracle_amount_view(oracle):
    """Rows buffered in the current continuation and the amount cursor."""
    entry = oracle.entries['cur']
    held = list(entry._snapshot) if entry._kind == 'chain' else []
    return held, oracle._amt_at


def _predict_amount_take(oracle, name):
    """Read-only prediction of one ``next`` on an amount entry."""
    entry = oracle.entries[name]
    if entry._kind == 'chain' and entry._snapshot:
        return ('amount', entry._snapshot[0],
                AMOUNT_ROWS[entry._snapshot[0]])
    if oracle._amt_at >= N:
        return ('stop',)
    row = oracle._amt_at
    if row == oracle.fault and not oracle._spent:
        return ('error', 'RecoverableIndexError', row)
    if row == SHORT:
        return ('error', 'IndexError', SHORT)
    return amount_token(row)


# Valid handover starting points: (first preview size, values still buffered
# when the re-preview starts).  ``leftover`` ranges over zero, one and two
# held values and never exceeds the size of the first preview.
AFTER_CASES = [(n1, leftover)
               for n1 in (1, 2)
               for leftover in range(n1 + 1)]


@pytest.mark.parametrize('n1, leftover', AFTER_CASES)
@pytest.mark.parametrize('n2', (1, 2))
@pytest.mark.parametrize('id_rows', (2, 3))
@pytest.mark.parametrize('prober', ALL_ENTRIES)
@pytest.mark.parametrize('first_taker', AMOUNT_ENTRIES)
def test_handover_fault_after_short_row(
        n1, leftover, n2, id_rows, prober, first_taker):
    """Fault at D: re-preview success/failure around the short row C."""
    t = n1 - leftover   # previewed values the successor already consumed
    params = ('fault=D', 'n1=%d' % n1, 'leftover=%d' % leftover,
              'n2=%d' % n2, 'id_rows=%d' % id_rows,
              'prober=%s' % prober, 'first_taker=%s' % first_taker)
    worlds = [RealWorld(FAULT_AFTER), ReferenceWorld(FAULT_AFTER),
              OracleWorld(FAULT_AFTER)]
    oracle = worlds[2]
    observed = []

    # First preview on the original amount entry: rows A (and B).
    step = _run(worlds, params, 'peek', 'orig', n1,
                label='first preview of %d amount(s)' % n1)
    expected_snapshot = tuple(amount_token(index) for index in range(n1))
    assert step.outcome == ('peek', expected_snapshot)
    _take_zero_everywhere(worlds, params, step.reads, 'after first preview')

    # The id station stops either before or after reading the short row.
    for index in range(id_rows):
        step = _run(worlds, params, 'take_one', ID_ENTRY,
                    label='id setup takes row %d (%s)'
                          % (index, ROWS[index][0]))
        assert step.outcome == ('id', index)
        observed.append(step)

    # The successor consumes t of the previewed values from the continuation,
    # leaving exactly ``leftover`` buffered for the re-preview.
    for index in range(t):
        step = _run(worlds, params, 'take_one', 'cur',
                    label='successor takes previewed row %d (%d)'
                          % (index, AMOUNT_ROWS[index]))
        assert step.outcome == amount_token(index)
        observed.append(step)
    reads_before_repeek = tuple(worlds[0].log)
    _take_zero_everywhere(worlds, params, reads_before_repeek,
                          'before re-preview')

    held, cursor = _oracle_amount_view(oracle)
    assert len(held) == leftover
    # The original entry is never replaced; the continuation is replaced only
    # by a successful preview.
    orig_objects = [world.entries['orig'] for world in worlds]
    cur_objects_before = [world.entries['cur'] for world in worlds]
    # The re-peek runs before any entry probes the fault, so it is not spent.
    predicted, pulled, _tail_pulled = _predict_peek(
        held, cursor, n2, FAULT_AFTER, fault_spent=False)
    step = _run(worlds, params, 'peek', 'cur', n2,
                label='re-preview of %d amount(s) with %d value(s) left'
                      % (n2, leftover))
    observed.append(step)
    assert step.outcome == predicted, _diag(params, 're-preview', [step])
    # The original entry stays available through the whole handover.
    for world, original in zip(worlds, orig_objects):
        assert world.entries['orig'] is original
    if step.outcome[0] == 'peek':
        # A successful preview hands over a fresh continuation and loses
        # nothing.  Whether it touches the file depends on whether the first
        # preview buffered enough rows; all three worlds already agree on the
        # exact read log via ``_run``.
        assert oracle.lost_on_failed_peek == []
        for world, previous in zip(worlds, cur_objects_before):
            assert world.entries['cur'] is not previous
    else:
        # A failed preview discards exactly the rows it had already pulled;
        # in this layout those are pre-short-row amount rows (A or B), and the
        # previously held continuation stays in place.
        assert step.outcome == ('error', 'IndexError', SHORT)
        assert pulled == oracle.lost_on_failed_peek
        assert all(index < SHORT for index in pulled)
        for world, previous in zip(worlds, cur_objects_before):
            assert world.entries['cur'] is previous
    _take_zero_everywhere(worlds, params, step.reads, 'after re-preview')

    # Whichever entry probes next is the only one that receives the original
    # recoverable exception at row D.
    _probe_fault(worlds, params, prober, FAULT_AFTER, observed)

    _drain_amounts(worlds, params, first_taker, observed, FAULT_AFTER)
    _drain_ids(worlds, params, observed)

    _check_file_invariants(worlds, FAULT_AFTER)
    lost = _check_amount_partition(worlds, oracle)

    # Values lost during a failed preview are never restored.
    deliveries = {index for _, index, _ in worlds[0].amount_delivery}
    for index in lost:
        assert index not in deliveries


@pytest.mark.parametrize('t', (0, 1))
@pytest.mark.parametrize('n2', (1, 2))
@pytest.mark.parametrize('prober', ALL_ENTRIES)
@pytest.mark.parametrize('first_taker', AMOUNT_ENTRIES)
def test_handover_fault_before_short_row(t, n2, prober, first_taker):
    """Fault at B: a one-item first preview lets any entry probe the fault."""
    params = ('fault=B', 'n1=1', 't=%d' % t, 'n2=%d' % n2,
              'prober=%s' % prober, 'first_taker=%s' % first_taker)
    worlds = [RealWorld(FAULT_BEFORE), ReferenceWorld(FAULT_BEFORE),
              OracleWorld(FAULT_BEFORE)]
    oracle = worlds[2]
    observed = []

    # unzip already eagerly read row A; take(0) must not change that.
    initial_reads = tuple(worlds[0].log)
    _take_zero_everywhere(worlds, params, initial_reads, 'at the start')

    # A one-item preview only reaches row A, so the fault at B is untouched.
    step = _run(worlds, params, 'peek', 'orig', 1,
                label='first preview of one amount')
    assert step.outcome == ('peek', (amount_token(0),))

    # The chosen entry is first to reach the fault at row B.
    _probe_fault(worlds, params, prober, FAULT_BEFORE, observed)
    _take_zero_everywhere(worlds, params, tuple(worlds[0].log),
                          'after fault recovery')

    # Re-preview around the now-recovered row B and the short row C.  Which
    # rows are still buffered depends on who probed the fault, so derive each
    # expectation from the oracle rather than assuming row A is held.
    for index in range(t):
        predicted_take = _predict_amount_take(oracle, 'cur')
        step = _run(worlds, params, 'take_one', 'cur',
                    label='successor takes held amount %d' % index)
        observed.append(step)
        assert step.outcome == predicted_take, _diag(
            params, 'held amount take %d' % index, [step])
    reads_before_repeek = tuple(worlds[0].log)
    held, cursor = _oracle_amount_view(oracle)
    predicted, pulled, tail_pulled = _predict_peek(
        held, cursor, n2, FAULT_BEFORE, fault_spent=oracle._spent)
    leftover = len(held)
    step = _run(worlds, params, 'peek', 'cur', n2,
                label='re-preview of %d amount(s) with %d value(s) left'
                      % (n2, leftover))
    observed.append(step)
    assert step.outcome == predicted, _diag(params, 're-preview', [step])
    if step.outcome[0] == 'peek':
        # Only a fully buffered preview can avoid touching the file.
        if tail_pulled == 0:
            assert step.reads == reads_before_repeek
        assert oracle.lost_on_failed_peek == []
    else:
        # The short row C is the only amount-side failure left after the
        # recoverable fault has been spent.
        assert step.outcome == ('error', 'IndexError', SHORT)
        assert pulled == oracle.lost_on_failed_peek
        # Row B (the recovered fault row) may itself have been pulled and
        # lost during this failed preview.
        assert all(row != FAULT_BEFORE or oracle._spent for row in pulled)
    _take_zero_everywhere(worlds, params, tuple(worlds[0].log),
                          'after re-preview')

    _drain_amounts(worlds, params, first_taker, observed, FAULT_BEFORE)
    _drain_ids(worlds, params, observed)

    _check_file_invariants(worlds, FAULT_BEFORE)
    _check_amount_partition(worlds, oracle)

    # The original fault was observed exactly once, by the chosen prober.
    fault_steps = [step for step in observed
                   if step.outcome
                   == ('error', 'RecoverableIndexError', FAULT_BEFORE)]
    assert len(fault_steps) == 1
    assert prober in fault_steps[0].label


@pytest.mark.parametrize('retryer', ALL_ENTRIES)
def test_two_item_preview_hits_fault_before_short_row(retryer):
    """A two-item first preview itself raises at B; the fault is one-shot."""
    params = ('fault=B', 'n1=2', 'retryer=%s' % retryer)
    worlds = [RealWorld(FAULT_BEFORE), ReferenceWorld(FAULT_BEFORE),
              OracleWorld(FAULT_BEFORE)]
    oracle = worlds[2]
    observed = []

    step = _run(worlds, params, 'peek', 'orig', 2,
                label='two-item first preview reaches the fault at B')
    assert step.outcome == ('error', 'RecoverableIndexError', FAULT_BEFORE)
    observed.append(step)
    # The preview pulled row A before failing; it is lost with the preview.
    assert oracle.lost_on_failed_peek == [0]
    # No continuation was handed over; every held entry still works.
    assert worlds[0].entries['cur'] is worlds[0].entries['orig']

    # Any entry can retry; the fault is spent and row B now reads normally.
    # The id branch still has row A buffered in its tee deque, so retrying
    # from the id station returns A first; an amount entry reaches B.
    if retryer == ID_ENTRY:
        predicted_retry = ('id', oracle._id_at)
        assert predicted_retry == ('id', 0)
    else:
        predicted_retry = _predict_amount_take(oracle, retryer)
        assert predicted_retry == amount_token(FAULT_BEFORE)
    step = _run(worlds, params, 'take_one', retryer,
                label='%r retries after the failed preview' % retryer)
    observed.append(step)
    assert step.outcome == predicted_retry, _diag(
        params, 'retry after failed first preview', [step])

    _drain_amounts(worlds, params, 'orig', observed, FAULT_BEFORE)
    _drain_ids(worlds, params, observed)
    _check_file_invariants(worlds, FAULT_BEFORE)
    _check_amount_partition(worlds, oracle)
    fault_steps = [step for step in observed
                   if step.outcome
                   == ('error', 'RecoverableIndexError', FAULT_BEFORE)]
    assert len(fault_steps) == 1


@pytest.mark.parametrize('prober', ALL_ENTRIES)
@pytest.mark.parametrize('first_taker', AMOUNT_ENTRIES)
def test_narrative_handover(prober, first_taker):
    """The exact handover described in the regression report."""
    params = ('narrative', 'prober=%s' % prober,
              'first_taker=%s' % first_taker)
    worlds = [RealWorld(FAULT_AFTER), ReferenceWorld(FAULT_AFTER),
              OracleWorld(FAULT_AFTER)]
    oracle = worlds[2]
    observed = []

    # The amount station previews the first two amounts: 10 then 20.
    step = _run(worlds, params, 'peek', 'orig', 2,
                label='amount station previews 10 and 20')
    assert step.outcome == ('peek', (amount_token(0), amount_token(1)))

    # The id station takes A, B and C; the short row still yields its id.
    for index in range(3):
        step = _run(worlds, params, 'take_one', ID_ENTRY,
                    label='id station takes %s' % ROWS[index][0])
        assert step.outcome == ('id', index)
        observed.append(step)

    # The successor takes 10 from the continuation, then previews two items.
    step = _run(worlds, params, 'take_one', 'cur',
                label='successor takes the 10 from row A')
    assert step.outcome == amount_token(0)
    observed.append(step)
    reads_before_failed_preview = tuple(worlds[0].log)
    # A failed preview must not replace the continuation already held.
    held_before = [world.entries['cur'] for world in worlds]

    step = _run(worlds, params, 'peek', 'cur', 2,
                label='successor re-previews two items')
    observed.append(step)
    # 20 is pulled but never handed over; C raises at its amount position;
    # the id station already read C, so no new file attempt occurs.
    assert step.outcome == ('error', 'IndexError', SHORT)
    assert step.reads == reads_before_failed_preview
    assert oracle.lost_on_failed_peek == [1]
    delivered_rows = [index for _, index, _ in worlds[0].amount_delivery]
    assert delivered_rows == [0]
    # Every world keeps the entry it already held; nothing is handed over.
    for world, previous in zip(worlds, held_before):
        assert world.entries['cur'] is previous

    # The chosen entry first probes the next physical row and alone receives
    # the file's original recoverable exception (at row D).
    _probe_fault(worlds, params, prober, FAULT_AFTER, observed)

    _drain_amounts(worlds, params, first_taker, observed, FAULT_AFTER)
    _drain_ids(worlds, params, observed)

    _check_file_invariants(worlds, FAULT_AFTER)
    _check_amount_partition(worlds, oracle)
    final_rows = [index for _, index, _ in worlds[0].amount_delivery]
    # 20 is not restored; D and E are each read/delivered on the amount side
    # exactly once, in file order (40 before 50).
    assert final_rows.count(1) == 0
    assert final_rows.count(FAULT_AFTER) == 1
    assert final_rows.count(4) == 1
    assert final_rows.index(FAULT_AFTER) < final_rows.index(4)
    holder = {index: entry
              for entry, index, _ in worlds[0].amount_delivery}
    other = 'cur' if first_taker == 'orig' else 'orig'
    if prober == ID_ENTRY:
        # With the id station owning the fault probe, the two amount entries
        # split the next rows by turn order: first taker gets D's 40, the
        # other gets E's 50.
        assert holder[FAULT_AFTER] == first_taker
        assert holder[4] == other
    else:
        # An amount entry that probed the fault keeps row D itself.
        assert holder[FAULT_AFTER] == prober
    assert worlds[0].id_delivery == [0, 1, 2, 3, 4]
    assert worlds[0].amount_delivery == worlds[1].amount_delivery


def test_take_zero_never_advances_or_removes_previewed_values():
    """take(0) neither reads the file nor consumes previewed values."""
    for fault_index in (FAULT_BEFORE, FAULT_AFTER):
        params = ('take-zero', 'fault=%d' % fault_index)
        worlds = [RealWorld(fault_index), ReferenceWorld(fault_index),
                  OracleWorld(fault_index)]

        before = tuple(worlds[0].log)
        _take_zero_everywhere(worlds, params, before, 'before any preview')

        preview = _run(worlds, params, 'peek', 'orig', 1,
                       label='preview one amount')
        assert preview.outcome == ('peek', (amount_token(0),))
        _take_zero_everywhere(worlds, params, preview.reads,
                              'after the preview')

        # The previewed value is still there, unchanged, after take(0).
        again = _run(worlds, params, 'peek', 'cur', 1,
                     label='re-preview after take(0)')
        assert again.outcome == ('peek', (amount_token(0),))
        first_take = _run(worlds, params, 'take_one', 'cur',
                          label='take the retained previewed value')
        assert first_take.outcome == amount_token(0)


class _DuplicateAmountFile:
    """File whose rows deliberately repeat the same amount value."""

    def __init__(self, rows, fault_id=None):
        self._rows = rows
        self._fault_id = fault_id
        self._fault_spent = False
        self.log = []

    def __iter__(self):
        return self

    def __next__(self):
        # Walk rows in order, logging the original row index of every read.
        for index, row in enumerate(self._rows):
            if any(event == ('read', index) for event in self.log):
                continue
            if row[0] == self._fault_id and not self._fault_spent:
                self._fault_spent = True
                self.log.append(('raise', index))
                raise RecoverableIndexError(row[0])
            self.log.append(('read', index))
            return row
        raise StopIteration


def test_equal_amounts_stay_traceable_to_their_rows():
    """Equal amounts must remain attributable to distinct original rows."""
    # Rows A and D both carry amount 10; B and E both carry 20.
    dup_rows = [('A', 10), ('B', 20), ('C',), ('D', 10), ('E', 20)]
    ids, amounts = unzip(_DuplicateAmountFile(dup_rows))

    peeked, continuation = peekn(2, amounts)
    # The two values are equal, but they are the first two distinct rows.
    assert peeked == (10, 20)
    assert list(take(3, ids)) == ['A', 'B', 'C']

    first = next(continuation)
    second = next(continuation)
    assert first == 10 and second == 20

    # The amount position of the short row C raises, while the id station
    # already consumed C; afterwards rows D and E stay in lock-step.
    with pytest.raises(IndexError):
        next(continuation)
    id_pairs = list(zip(take(2, ids), take(2, continuation)))
    assert id_pairs == [('D', 10), ('E', 20)]


def test_equal_amounts_fault_routes_to_the_correct_row():
    """A fault between equal-amount rows is attributed to its original row."""
    dup_rows = [('A', 10), ('B', 10), ('C',), ('D', 10), ('E', 10)]
    source = _DuplicateAmountFile(dup_rows, fault_id='D')
    ids, amounts = unzip(source)
    _peeked, continuation = peekn(2, amounts)
    list(take(3, ids))  # A, B and the short row C
    list(take(2, continuation))  # both equal 10 amounts (rows A and B)

    # The next amount reaches the short row C, then the fault at row D.
    with pytest.raises(IndexError):
        next(continuation)
    with pytest.raises(RecoverableIndexError):
        next(continuation)
    # The fault was logged exactly once, against row index 3 (D).
    assert source.log.count(('raise', 3)) == 1
    # Retrying recovers row D; its amount is 10 like the others, but the read
    # log distinguishes it as row index 3.
    assert next(continuation) == 10
    assert ('read', 3) in source.log
    assert next(ids) == 'D'
    assert next(ids) == 'E'
    # Every original row is read exactly once despite the repeated values.
    reads = [event for event in source.log if event[0] == 'read']
    assert reads == [('read', index) for index in range(len(dup_rows))]
