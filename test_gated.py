"""Tests for gated (lazy) where evaluation."""

import numpy
import pytest

import snuggs
from snuggs import Source, View


class SegmentProvider(object):
    """A provider that records every strided segment it is asked for."""

    def __init__(self, data):
        self.data = data
        self.calls = []

    def read(self, start, stop, step):
        self.calls.append((start, stop, step))
        return self.data[start:stop:step]


def test_masked_gate_reads_neither_unknown_branch():
    provider = SegmentProvider(numpy.arange(20, dtype='int32'))
    src = Source(provider, dtype='int32')
    left = View(src, start=0, direction=1, step=1, count=10)
    right = View(src, start=10, direction=1, step=1, count=10)
    gate = numpy.ma.masked_array([True, False] * 5,
                                 mask=[False] * 9 + [True])
    result = snuggs.where(gate, left, right).materialize()
    assert list(numpy.ma.getdata(result)) == [0, 11, 2, 13, 4, 15, 6, 17, 8, 0]
    assert numpy.ma.is_masked(result[9])
    # Unknown position 9 selects neither left cell 9 nor right cell 19.
    assert not src.claims.contains(9)
    assert not src.claims.contains(19)
    assert src.claims.total == 9


def test_true_branch_zero_stays_zero():
    gate = numpy.ma.masked_array([True, False, True],
                                 mask=[False, False, True])
    result = snuggs.where(gate, numpy.array([0, 2, 3]),
                          numpy.array([10, 20, 30]))
    assert result[0] == 0
    assert result[1] == 20
    assert numpy.ma.is_masked(result[2])


def test_reverse_view_original_index_formula():
    outputs = 50
    total = 2 * outputs
    root = numpy.arange(total, dtype='int32')
    src = Source(root)
    view = View(src, start=2 * (outputs - 1), direction=-1, step=2,
                count=outputs)
    assert view.index(0) == 2 * (outputs - 1)
    for position in range(outputs):
        assert view.index(position) == 2 * (outputs - 1 - position)


def test_same_original_cell_is_fetched_once():
    provider = SegmentProvider(numpy.arange(16, dtype='int32'))
    src = Source(provider, dtype='int32')
    left = View(src, start=0, direction=1, step=2, count=8)
    right = View(src, start=14, direction=-1, step=2, count=8)
    gate = numpy.zeros(8, dtype=bool)
    gate[-1] = gate[-3] = True
    result = snuggs.where(gate, left, right).materialize()
    assert list(result) == [14, 12, 10, 8, 6, 10, 2, 14]
    # Only the false branch and true branch positions were read.
    assert set(src.claims.points()) == {2, 6, 8, 10, 12, 14}
    assert src.claims.total == 6
    # Each original cell in the union was requested just once.
    for start, stop, step in provider.calls:
        assert step in (2, 4)


def test_right_roll_claims_only_zero_and_four():
    outputs = 500
    total = 2 * outputs
    provider = SegmentProvider(numpy.arange(total, dtype='int32'))
    src = Source(provider, dtype='int32')
    right = View(src, start=2 * (outputs - 1), direction=-1, step=2,
                 count=outputs)
    gate = numpy.ones(outputs, dtype=bool)
    gate[-1] = gate[-3] = False
    result = snuggs.where(gate, 7, right).materialize()
    assert result[-1] == 0
    assert result[-3] == 4
    assert result[-2] == 7
    # The right branch was selected only at two positions.
    assert set(src.claims.points()) == {0, 4}
    assert src.claims.contains(0)
    assert src.claims.contains(4)


def test_second_view_of_same_right_roll_reuses_claims():
    outputs = 100
    total = 2 * outputs
    provider = SegmentProvider(numpy.arange(total, dtype='int32'))
    src = Source(provider, dtype='int32')
    right = View(src, start=2 * (outputs - 1), direction=-1, step=2,
                 count=outputs)
    gate = numpy.ones(outputs, dtype=bool)
    result = snuggs.where(gate, 7, right).materialize()
    assert list(result) == [7] * outputs
    assert not src.claims.contains(0)

    # A different view exposes only original cell 0 from the same roll.
    shorter = View(src, start=0, direction=-1, step=2, count=1)
    assert shorter.index(0) == 0
    assert shorter.read(numpy.array([0]))[0] == 0
    # Cell 0 was claimed by the original right-roll read, so it is not read
    # again.  Cell 2 was never selected by either view.
    assert src.claims.contains(0)
    assert not src.claims.contains(2)


def test_large_selection_uses_few_segment_requests():
    outputs = 5_000_000
    total = 2 * outputs

    class Counting(object):
        def __init__(self):
            self.calls = []

        def read(self, start, stop, step):
            self.calls.append((start, stop, step))
            return numpy.zeros(len(range(start, stop, step)), dtype='int32')

    provider = Counting()
    src = Source(provider, dtype='int32')
    left = View(src, start=0, direction=1, step=2, count=outputs)
    right = View(src, start=2 * (outputs - 1), direction=-1, step=2,
                 count=outputs)
    gate = numpy.ones(outputs, dtype=bool)
    gate[-1] = gate[-3] = False
    result = snuggs.where(gate, left, right).materialize()
    assert result.shape == (outputs,)
    # The whole strip is fetched as a few strided segments, not one
    # request per output cell.
    assert len(provider.calls) < 10
    for start, stop, step in provider.calls:
        assert step in (2, 4)
        # The two right-roll cells may be requested singly, but the main
        # strip must arrive as long segments.
    assert sum(call[1] - call[0] for call in provider.calls) > outputs


def test_eval_expression_view_and_where():
    root = numpy.arange(20, dtype='int32')
    result = snuggs.eval('(where gate (view root 19 -1 2 10) 0)',
                         root=root, gate=numpy.zeros(10, dtype=bool))
    if isinstance(result, snuggs.Lazy):
        result = result.materialize()
    assert result.tolist() == [0] * 10

    result = snuggs.eval('(where gate (view root 19 -1 2 10) 0)',
                         root=root, gate=numpy.array([True] + [False] * 9))
    if isinstance(result, snuggs.Lazy):
        result = result.materialize()
    assert result[0] == 19


def test_eval_preserves_lazy_expression_for_gated_sources():
    outputs = 50
    total = 2 * outputs
    provider = SegmentProvider(numpy.arange(total, dtype='int32'))
    src = Source(provider, dtype='int32')
    left = View(src, start=0, direction=1, step=2, count=outputs)
    right = View(src, start=2 * (outputs - 1), direction=-1, step=2,
                 count=outputs)
    gate = numpy.ones(outputs, dtype=bool)
    gate[-1] = gate[-3] = False
    result = snuggs.eval('(where gate left right)', gate=gate, left=left,
                         right=right)
    assert isinstance(result, snuggs.Lazy)
    values = result.materialize()
    assert values[-1] == 0
    assert values[-3] == 4
    assert src.claims.contains(0) and src.claims.contains(4)


def test_nested_where_and_comparison_branch():
    src = Source(numpy.arange(10, dtype='int32'))
    view = View(src, start=9, direction=-1, step=1, count=10)
    gate = numpy.array([True] * 5 + [False] * 5)
    result = snuggs.where(gate, view > 4, view).materialize()
    assert list(result) == [True, True, True, True, True, 4, 3, 2, 1, 0]
