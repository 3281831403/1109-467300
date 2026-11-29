"""Test diskcache interval receipts."""

import io
import os
import shutil
import threading

import pytest

import diskcache as dc


@pytest.fixture
def cache():
    with dc.Cache() as cache:
        yield cache
    shutil.rmtree(cache.directory, ignore_errors=True)


def query(cache, start, stop, attachment='daily.zip', revision='R'):
    return cache.query_interval(attachment, revision, start, stop)


def read(result):
    return [(span.start, span.data) for span in result.read]


def gaps(result):
    return [(gap.start, gap.stop) for gap in result.missing]


def disputes(result):
    return [
        (
            dispute.start,
            dispute.stop,
            {group.data: set(group.receipts) for group in dispute.groups},
        )
        for dispute in result.conflicts
    ]


def add_mirrors(cache):
    cache.register_attachment('daily.zip', 'R', 12)
    assert cache.submit_receipt(
        'daily.zip', 'R', 'east', 'east-7', 0, b'ABCDEFGH'
    )
    assert cache.submit_receipt(
        'daily.zip', 'R', 'west', 'west-4', 2, io.BytesIO(b'CDxyGHIJ')
    )
    assert cache.submit_receipt(
        'daily.zip', 'R', 'backup', 'backup-2', 3, io.BytesIO(b'DEFGHk')
    )


def test_interval_example(cache):
    add_mirrors(cache)
    result = query(cache, 0, 12)

    assert read(result) == [(0, b'ABCD'), (6, b'GH'), (9, b'J')]
    assert gaps(result) == [(10, 12)]
    assert disputes(result) == [
        (4, 6, {b'EF': {'east-7', 'backup-2'}, b'xy': {'west-4'}}),
        (8, 9, {b'I': {'west-4'}, b'k': {'backup-2'}}),
    ]

    assert cache.submit_review(
        'daily.zip', 'R', 'vendor', 'review-1', 4, b'Q'
    )
    assert cache.revoke_receipt('daily.zip', 'R', 'east-7')

    cache.close()
    with dc.Cache(cache.directory) as other:
        result = query(other, 0, 12)
        assert read(result) == [(2, b'CDQ'), (6, b'GH'), (9, b'J')]
        assert gaps(result) == [(0, 2), (10, 12)]
        assert disputes(result) == [
            (5, 6, {b'y': {'west-4'}, b'F': {'backup-2'}}),
            (8, 9, {b'I': {'west-4'}, b'k': {'backup-2'}}),
        ]

        assert other.revoke_receipt('review-1')
        result = query(other, 0, 12)
        assert read(result) == [(2, b'CD'), (6, b'GH'), (9, b'J')]
        assert disputes(result) == [
            (4, 6, {b'xy': {'west-4'}, b'EF': {'backup-2'}}),
            (8, 9, {b'I': {'west-4'}, b'k': {'backup-2'}}),
        ]

        assert other.revoke_receipt('west-4')
        result = query(other, 0, 12)
        assert read(result) == [(3, b'DEFGHk')]
        assert gaps(result) == [(0, 3), (9, 12)]
        assert result.conflicts == []


def test_interval_receipt_rules(cache):
    cache.register_attachment('a', 'r', 10)
    assert cache.submit_receipt('a', 'r', 's', 'n1', 0, b'012345')
    assert not cache.submit_receipt('a', 'r', 's', 'n1', 0, b'012345')

    with pytest.raises(dc.ReceiptConflict):
        cache.submit_receipt('a', 'r', 's', 'n1', 0, b'012346')

    assert cache.submit_receipt('a', 'r', 't', 'n2', 0, b'012345')
    assert cache.revoke_receipt('n1')
    assert not cache.submit_receipt('a', 'r', 's', 'n1', 0, b'012345')

    result = query(cache, 0, 6, attachment='a', revision='r')
    assert read(result) == [(0, b'012345')]
    assert result.conflicts == []


def test_interval_bounds_and_empty(cache):
    cache.register_attachment('a', 'r', 10)
    assert not cache.submit_receipt('a', 'r', 's', 'n1', 7, b'4567')
    assert not cache.submit_receipt('a', 'r', 's', 'n2', 0, b'')
    assert not cache.submit_receipt('a', 'r', 's', 'n3', -1, b'0')

    result = query(cache, 0, 10, attachment='a', revision='r')
    assert gaps(result) == [(0, 10)]

    with pytest.raises(ValueError):
        cache.register_attachment('a', 'r', 11)


def test_interval_reviews(cache):
    cache.register_attachment('a', 'r', 10)
    cache.submit_receipt('a', 'r', 's', 'n', 0, b'012345')
    assert cache.submit_review('a', 'r', 'v', 'rv', 2, b'XY')

    result = query(cache, 0, 6, attachment='a', revision='r')
    assert read(result) == [(0, b'01XY45')]

    assert cache.submit_review('a', 'r', 'v', 'rv2', 2, b'ZZ')
    result = query(cache, 0, 6, attachment='a', revision='r')
    assert disputes(result) == [(2, 4, {b'XY': {'rv'}, b'ZZ': {'rv2'}})]

    assert cache.revoke_receipt('rv')
    result = query(cache, 0, 6, attachment='a', revision='r')
    assert read(result) == [(0, b'01ZZ45')]


def test_interval_stalled_stream(cache):
    cache.register_attachment('a', 'r', 4)
    cache.submit_receipt('a', 'r', 's', 'keep', 0, b'ab')

    started = threading.Event()
    release = threading.Event()

    class Stalled(io.RawIOBase):
        def __init__(self):
            self.count = 0

        def read(self, size=-1):
            del size
            if self.count == 0:
                self.count = 1
                started.set()
                release.wait(10)
                return b'cd'
            return b''

    thread = threading.Thread(
        target=cache.submit_receipt,
        args=('a', 'r', 's', 'slow', 2, Stalled()),
    )
    thread.start()
    assert started.wait(5)

    try:
        with dc.Cache(cache.directory) as other:
            result = query(other, 0, 2, attachment='a', revision='r')
            assert read(result) == [(0, b'ab')]
            assert other.revoke_receipt('keep')
    finally:
        release.set()
        thread.join(10)

    assert not thread.is_alive()


def test_interval_ordinary_keys(cache):
    cache.register_attachment('a', 'r', 4)
    cache.submit_receipt('a', 'r', 's', 'n', 0, b'abcd')

    cache['normal'] = b'value'
    assert cache.get('normal') == b'value'
    cache['large'] = b'value' * 2**15
    assert cache.read('large').read() == b'value' * 2**15
    assert len(cache) == 2


def test_interval_eviction(cache):
    cache.register_attachment('a', 'r', 4)
    cache.submit_receipt('a', 'r', 's', 'n', 0, b'abcd')

    ((body_name, body_size),) = cache._sql(
        'SELECT body_name, body_size FROM Interval'
    ).fetchall()
    assert body_size == 4
    assert cache.volume() >= body_size

    os.remove(os.path.join(cache.directory, body_name))
    assert query(cache, 0, 4, attachment='a', revision='r') is None
    assert cache.check() is not None


def test_interval_query_rejects_bad_ranges(cache):
    cache.register_attachment('a', 'r', 4)
    with pytest.raises(ValueError):
        query(cache, -1, 2, attachment='a', revision='r')
    with pytest.raises(ValueError):
        query(cache, 2, 1, attachment='a', revision='r')
    with pytest.raises(ValueError):
        query(cache, 0, 5, attachment='a', revision='r')
