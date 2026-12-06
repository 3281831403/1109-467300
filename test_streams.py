"""Tests for lazy forward-only streams and shared scrolls."""

import functools
import operator

import numpy
import pytest

import snuggs
from snuggs.streams import Retryable, Scroll, Stream


def test_shared_scroll_story():
    """The three-page / two-stream scenario from the specification."""
    scroll = Scroll(iter([10, 20, 30]), staging_limit=1)
    first = Stream(scroll, [1, 3, 2])
    second = Stream(scroll, [1, 2])

    assert first.pull() == 10
    assert scroll.read_count == 1
    assert scroll.position == 1

    # Page 2 would have to be retained while page 1 is still unclaimed
    # by the second stream: two old pages over a limit of one.
    with pytest.raises(Retryable):
        first.pull()
    assert scroll.read_count == 1
    assert scroll.position == 1
    assert first.pending == (3, 2)

    # The second stream replays the same physical page from staging.
    assert second.pull() == 10
    assert scroll.read_count == 1

    # With page 1 released, reading forward to page 3 now fits.
    assert first.pull() == 30
    assert scroll.read_count == 3

    # Later page-2 requests are replayed along the same original pages.
    assert second.pull() == 20
    assert first.pull() == 20
    assert scroll.read_count == 3
    assert list(first) == []
    assert list(second) == []


def test_retry_never_reads_or_claims():
    scroll = Scroll(iter([10, 20, 30]), staging_limit=1)
    first = Stream(scroll, [1, 3, 2])
    second = Stream(scroll, [1])
    first.pull()

    for _ in range(3):
        with pytest.raises(Retryable):
            first.pull()
    assert scroll.read_count == 1
    assert first.pending == (3, 2)

    assert second.pull() == 10
    assert first.pull() == 30
    assert scroll.read_count == 3


def test_distinct_scrolls_are_not_shared():
    pages = [10, 20, 30]
    scroll_one = Scroll(iter(pages), staging_limit=1)
    scroll_two = Scroll(iter(pages), staging_limit=1)
    first = Stream(scroll_one, [1, 2])
    second = Stream(scroll_two, [1])

    assert first.pull() == 10
    assert second.pull() == 10
    assert scroll_one.read_count == 1
    assert scroll_two.read_count == 1

    second.close()
    assert scroll_two.closed
    assert not scroll_one.closed
    assert first.pull() == 20


def test_close_keeps_pages_other_streams_await():
    scroll = Scroll(iter([10, 20]), staging_limit=1)
    first = Stream(scroll, [1, 2])
    second = Stream(scroll, [1])

    first.pull()
    second.close()
    assert not scroll.closed
    assert first.pull() == 20
    first.close()
    assert scroll.closed


def test_close_does_not_release_pages_still_needed():
    scroll = Scroll(iter([10, 20]), staging_limit=1)
    first = Stream(scroll, [1, 2])
    second = Stream(scroll, [2])

    first.pull()
    second.close()
    assert first.pull() == 20
    first.close()
    assert scroll.closed


def test_creation_order_is_recorded_and_fixed():
    stream = Stream(Scroll(iter([10, 20, 30]), staging_limit=1), [1, 3, 2])
    assert stream.pending == (1, 3, 2)
    assert list(stream) == [10, 30, 20]
    assert stream.pending == ()
    with pytest.raises(StopIteration):
        next(stream)


def test_map_over_stream_is_lazy_and_ordered():
    scroll = Scroll(iter([1, 2, 3, 4]), staging_limit=1)
    stream = Stream(scroll, [2, 4, 2])
    mapped = map(functools.partial(operator.mul, 2), stream)

    assert scroll.read_count == 0
    assert next(mapped) == 4
    assert scroll.read_count == 2
    assert next(mapped) == 8
    assert scroll.read_count == 4
    assert next(mapped) == 4
    assert scroll.read_count == 4


def test_snuggs_map_partial_over_stream():
    scroll = Scroll(iter([1, 2, 3]), staging_limit=1)
    stream = Stream(scroll, [3, 1])
    result = snuggs.eval(
        '(asarray (map (partial * 2) s))', s=stream)
    assert list(result) == [6, 2]
    assert scroll.read_count == 3


def test_duplicate_requests_keep_page_until_last_claim():
    scroll = Scroll(iter([10, 20]), staging_limit=1)
    stream = Stream(scroll, [1, 1])
    assert stream.pull() == 10
    assert 1 in scroll._buffer
    assert stream.pull() == 10
    assert 1 not in scroll._buffer
    assert scroll.read_count == 1


def test_zero_staging_limit_single_stream():
    scroll = Scroll(iter([1, 2, 3]), staging_limit=0)
    stream = Stream(scroll, [1, 3])
    assert list(stream) == [1, 3]
    assert scroll.read_count == 3


def test_context_manager_closes_stream():
    scroll = Scroll(iter([1]), staging_limit=1)
    with Stream(scroll, [1]) as stream:
        assert stream.pull() == 1
    assert stream.closed
    assert scroll.closed


def test_numpy_pages_pass_through():
    scroll = Scroll(
        iter([numpy.ones(2), numpy.zeros(2)]), staging_limit=1)
    stream = Stream(scroll, [2, 1])
    second_page, first_page = list(stream)
    assert list(second_page) == [0, 0]
    assert list(first_page) == [1, 1]
    assert scroll.read_count == 2
