import random

import pytest

from sortedcontainers import CountUnderflow
from sortedcontainers import SortedCount
from sortedcontainers import SortedCountView


def flatten(counts):
    result = []
    for value, count in enumerate(counts):
        result.extend([value] * count)
    return result


def test_init():
    temp = SortedCount(5)
    assert len(temp) == 0
    assert temp.limit == 5
    assert temp.size == 5
    assert temp.bound == 5
    assert temp.runs() == [(0, 5, 0)]
    temp._check()

    temp = SortedCount(0)
    assert len(temp) == 0
    assert temp.runs() == []
    temp._check()

    with pytest.raises(ValueError):
        SortedCount(-1)

    with pytest.raises(TypeError):
        SortedCount(5, unknown=1)

    temp = SortedCount(None, size=3)
    assert temp.limit == 3


def test_example():
    temp = SortedCount(1_000_000_000)
    temp.add(100, 104, 2)
    view = temp.view()
    temp.add(101, 104, 1)
    temp.overwrite(102, 105, view, 100)
    assert [temp.kth(index) for index in range(len(temp))] == [
        100, 100, 101, 101, 101, 102, 102, 103, 103, 104, 104
    ]
    assert temp.rank_interval(102) == (5, 7)
    assert view.rank_interval(102) == (4, 6)
    temp.subtract(101, 105, 2)
    assert list(temp) == [100, 100, 101]
    assert temp.rank_interval(102) == (3, 3)
    with pytest.raises(CountUnderflow) as caught:
        temp.subtract(101, 103, 1)
    assert caught.value.index == 102
    assert caught.value.args[0] == 102
    assert temp.rank_interval(101) == (2, 3)
    assert temp.count(101) == 1


def test_add():
    temp = SortedCount(10)
    temp.add(0, 10, 1)
    assert len(temp) == 10
    temp.add(2, 5, 3)
    assert len(temp) == 19
    temp.add(2, 5, -4)
    assert len(temp) == 7
    temp._check()


def test_add_keyword_amounts():
    temp = SortedCount(10)
    temp.add(0, 5, delta=2)
    temp.update(5, 10, amount=3)
    assert temp.runs() == [(0, 5, 2), (5, 10, 3)]


def test_subtract():
    temp = SortedCount(10)
    temp.add(0, 10, 4)
    temp.subtract(2, 8, 2)
    assert temp.runs() == [(0, 2, 4), (2, 8, 2), (8, 10, 4)]
    temp._check()


def test_subtract_underflow():
    temp = SortedCount(10)
    temp.add(0, 10, 2)
    temp.subtract(0, 3, 2)
    before = temp.runs()
    with pytest.raises(CountUnderflow) as caught:
        temp.subtract(2, 5, 1)
    assert caught.value.index == 2
    assert temp.runs() == before
    temp._check()


def test_subtract_underflow_first():
    temp = SortedCount(10)
    temp.add(0, 10, 5)
    temp.subtract(0, 4, 5)
    temp.subtract(5, 10, 4)
    with pytest.raises(CountUnderflow) as caught:
        temp.subtract(0, 10, 2)
    assert caught.value.index == 0
    assert temp.runs() == [(0, 4, 0), (4, 5, 5), (5, 10, 1)]


def test_subtract_negative_amount():
    temp = SortedCount(10)
    with pytest.raises(ValueError):
        temp.subtract(0, 10, -1)


def test_try_subtract():
    temp = SortedCount(10)
    temp.add(0, 5, 2)
    assert temp.try_subtract(0, 2, 1) is None
    assert temp.try_subtract(0, 5, 2) == 0
    assert temp.can_subtract(0, 2, 1)
    assert temp.can_subtract(3, 5, 1)
    temp.subtract(3, 5, 1)
    assert temp.can_subtract(3, 5, 1)
    temp.subtract(3, 5, 1)
    assert temp.try_subtract(3, 5, 1) == 3
    assert not temp.can_subtract(3, 5, 1)
    temp._check()


def test_view():
    temp = SortedCount(10)
    temp.add(0, 5, 2)
    view = temp.view()
    assert isinstance(view, SortedCountView)
    assert view.view() is view
    assert view.snapshot() is view
    temp.add(5, 10, 3)
    assert view.runs() == [(0, 5, 2), (5, 10, 0)]
    assert temp.runs() == [(0, 5, 2), (5, 10, 3)]
    assert view.count(0) == 2
    assert view.count(9) == 0
    assert view.rank_interval(6) == (10, 10)
    assert view.kth(9) == 4
    view._check()


def test_rank_interval_zero_count():
    temp = SortedCount(10)
    temp.add(3, 6, 2)
    assert temp.rank_interval(0) == (0, 0)
    assert temp.rank_interval(3) == (0, 2)
    assert temp.rank_interval(4) == (2, 4)
    assert temp.rank_interval(5) == (4, 6)
    assert temp.rank_interval(6) == (6, 6)
    assert temp.rank_interval(9) == (6, 6)


def test_rank_interval_range_comparison():
    temp = SortedCount(10)
    temp.add(0, 3, 2)
    interval = temp.rank_interval(2)
    assert interval == (4, 6)
    assert interval == [4, 6]
    assert interval == range(4, 6)
    assert interval.start == 4
    assert interval.stop == 6
    assert interval.length == 2


def test_kth_bounds():
    temp = SortedCount(10)
    with pytest.raises(IndexError):
        temp.kth(0)
    temp.add(0, 10, 1)
    assert temp.kth(0) == 0
    assert temp.kth(9) == 9
    with pytest.raises(IndexError):
        temp.kth(-1)
    with pytest.raises(IndexError):
        temp.kth(10)
    with pytest.raises(IndexError):
        temp.kth(-11)


def test_getitem_slice():
    temp = SortedCount(10)
    temp.add(5, 10, 1)
    assert temp[0] == 5
    assert temp[-1] == 9
    assert temp[0:3] == [5, 6, 7]
    assert temp[::3] == [5, 8]


def test_overwrite():
    temp = SortedCount(10)
    temp.add(0, 10, 3)
    view = temp.view()
    temp.add(0, 10, 1)
    temp.overwrite(2, 5, view, 7)
    assert temp.runs() == [(0, 2, 4), (2, 5, 3), (5, 10, 4)]
    temp._check()


def test_overwrite_zero():
    temp = SortedCount(10)
    temp.add(0, 10, 3)
    view = SortedCount(10).view()
    temp.overwrite(0, 10, view, 0)
    assert len(temp) == 0
    assert temp.runs() == [(0, 10, 0)]
    temp._check()


def test_overwrite_forms():
    def make():
        temp = SortedCount(20)
        temp.add(0, 10, 2)
        temp.add(10, 20, 3)
        return temp

    view = make().view()
    calls = [
        ((5, 10, view, 0, 5), {}),
        ((5, view, 0, 5), {}),
        ((view, 0, 5, 5), {}),
        ((5, 10, view, 0), {'length': 5}),
        ((), {
            'target_start': 5,
            'target_stop': 10,
            'view': view,
            'source_start': 0,
            'source_stop': 5,
        }),
    ]
    for args, kwargs in calls:
        temp = make()
        temp.overwrite(*args, **kwargs)
        assert temp.runs() == [(0, 10, 2), (10, 20, 3)]
        temp._check()


def test_overwrite_misaligned():
    temp = SortedCount(20)
    temp.add(0, 20, 1)
    view = temp.view()
    temp.overwrite(5, view, 0, 5)
    assert temp.runs() == [(0, 20, 1)]


def test_overwrite_errors():
    temp = SortedCount(10)
    view = temp.view()
    with pytest.raises(TypeError):
        temp.overwrite(0, 5, 0)
    with pytest.raises(ValueError):
        temp.overwrite(0, 5, view, 0, 4)
    with pytest.raises(ValueError):
        temp.overwrite(0, 5, view, 5, 0)
    with pytest.raises(IndexError):
        temp.overwrite(0, 5, view, 8, 13)
    with pytest.raises(IndexError):
        temp.overwrite(8, 13, view, 0, 5)
    with pytest.raises(ValueError):
        temp.overwrite(0, 5, view, 0, 5, 1)


def test_container_as_view():
    temp = SortedCount(10)
    temp.add(0, 5, 2)
    source = SortedCount(10)
    source.add(0, 5, 3)
    temp.overwrite(0, 5, source, 0)
    assert temp.runs() == [(0, 5, 3), (5, 10, 0)]


def test_runs_iter():
    temp = SortedCount(10)
    temp.add(1, 3, 2)
    temp.add(5, 6, 1)
    assert temp.runs() == [(0, 1, 0), (1, 3, 2), (3, 5, 0), (5, 6, 1), (6, 10, 0)]
    assert list(temp) == [1, 1, 2, 2, 5]
    assert temp.intervals() == temp.runs()


def test_repr():
    temp = SortedCount(3)
    temp.add(0, 1, 2)
    assert 'SortedCount' in repr(temp)
    assert 'SortedCountView' in repr(temp.view())


def test_snapshot_constant_nodes():
    temp = SortedCount(1_000_000_000)
    temp.add(0, 500_000, 3)
    temp.add(500_000, 1_000_000, 2)
    count = temp._node_count()
    views = [temp.view() for _ in range(1000)]
    assert temp._node_count() == count
    assert all(view._node_count() == count for view in views)


def test_randomized():
    random.seed(0)
    for _ in range(20):
        limit = random.randint(1, 30)
        temp = SortedCount(limit)
        model = [0] * limit
        views = []
        for _ in range(200):
            action = random.randrange(6)
            if action < 3:
                start = random.randint(0, limit)
                stop = random.randint(start, limit)
                delta = random.randint(-2, 3)
                bad = next(
                    (index for index in range(start, stop) if model[index] + delta < 0),
                    None,
                )
                if bad is None:
                    temp.add(start, stop, delta)
                    for index in range(start, stop):
                        model[index] += delta
                else:
                    before = temp.runs()
                    with pytest.raises(CountUnderflow) as caught:
                        temp.add(start, stop, delta)
                    assert caught.value.index == bad
                    assert temp.runs() == before
            elif action == 3:
                views.append((temp.view(), model[:]))
            elif action == 4 and views:
                view, old = random.choice(views)
                length = random.randint(0, limit)
                source = random.randint(0, limit - length)
                target = random.randint(0, limit - length)
                temp.overwrite(target, target + length, view, source)
                model[target:target + length] = old[source:source + length]
            else:
                flat = flatten(model)
                assert len(temp) == len(flat)
                for index in range(len(flat)):
                    assert temp.kth(index) == flat[index]
                identifier = random.randrange(limit)
                start = sum(model[:identifier])
                assert temp.rank_interval(identifier) == (
                    start, start + model[identifier]
                )
            temp._check()


def test_large_span():
    temp = SortedCount(1_000_000_000)
    temp.add(100_000_000, 900_000_000, 2)
    assert len(temp) == 1_600_000_000
    assert temp._node_count() <= 3
    assert temp.kth(0) == 100_000_000
    assert temp.kth(1_599_999_999) == 899_999_999
    assert temp.rank_interval(500_000_000) == (800_000_000, 800_000_002)
    temp.subtract(100_000_000, 900_000_000, 2)
    assert len(temp) == 0
    temp._check()


def test_node_growth():
    random.seed(1)
    temp = SortedCount(1_000_000_000)
    for _ in range(200):
        start = random.randrange(1_000_000_000)
        stop = min(1_000_000_000, start + 1_000_000)
        temp.add(start, stop, 1)
    runs = len(temp.runs())
    assert temp._node_count() <= 3 * runs + 1
    assert temp._height() <= 4 * max(1, runs.bit_length())
    temp._check()
