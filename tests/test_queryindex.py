"""Test online query index behavior."""

import multiprocessing as mp
import time

import pytest

import diskcache as dc
from diskcache.queryindex import QueryIndexIssues


class Event(object):
    """Event value object with collection fields."""

    def __init__(self, source=dc.ENOVAL, business_time=dc.ENOVAL):
        if source is not dc.ENOVAL:
            self.source = source
        if business_time is not dc.ENOVAL:
            self.business_time = business_time

    def __eq__(self, other):
        return vars(self) == vars(other)

    def __repr__(self):
        return 'Event(%r)' % (vars(self),)


def event(source=dc.ENOVAL, business_time=dc.ENOVAL):
    return Event(source, business_time)


@pytest.fixture
def cache(tmp_path):
    with dc.Cache(str(tmp_path / 'cache')) as cache:
        yield cache


def test_status_and_query_not_ready(cache):
    cache.set('e01', event('东站', 120))
    assert cache.query_index.status == 'disabled'
    assert not cache.query_index.ready
    assert cache.query_events('东站', 120, 122) is dc.NOT_READY
    assert dc.query_index(cache, '东站', 120, 122) is dc.NOT_READY


def test_validation_issues(cache):
    cache.set('e01', event('东站', 120))
    cache.set('e02', {'business_time': 120})
    cache.set('e03', event('东站'))
    cache.set('e04', event(123, 120))
    cache.set('e05', event(None, 120))
    cache.set('e06', {'source': '西站', 'business_time': '121'})
    cache.set('e07', 'not an event')

    issues = cache.check_query_index()
    assert issues['e02'] == 'missing source'
    assert issues['e03'] == 'missing business time'
    assert issues['e04'].startswith('invalid source')
    assert issues['e06'].startswith('invalid business time')
    assert issues['e07'].startswith('invalid value')
    assert 'e01' not in issues
    assert 'e05' not in issues

    with pytest.raises(dc.QueryIndexValidationError) as excinfo:
        cache.enable_query_index()

    assert excinfo.value.issues == issues
    assert cache.query_index.status == 'building'
    assert 'e02' in str(excinfo.value)

    cache.set('e02', event('东站', 120))
    cache.set('e03', event('东站', 120))
    cache.set('e04', event('东站', 120))
    cache.set('e06', event('西站', 121))
    cache.delete('e07')

    assert cache.check_query_index() == QueryIndexIssues()
    assert cache.enable_query_index()
    assert cache.query_index.ready


def test_expired_and_deleted_do_not_block(cache):
    cache.set('e01', event('东站', 120))
    cache.set('e04', event(123, 120), expire=0.01)
    cache.set('e05', event(None, 120), expire=60)
    cache.set('gone', event('西站', 121))
    cache.delete('gone')
    time.sleep(0.02)
    cache.expire()

    assert cache.check_query_index() == QueryIndexIssues()
    assert cache.enable_query_index()
    assert cache.query_events('东站', 120, 122) == ['e01']
    assert cache.query_events(None, 120, 122) == ['e05']


def test_query_ordering_and_none_source(cache):
    cache.set('e01', event('东站', 120))
    cache.set('e02', event('东站', 120))
    cache.set('e03', event('东站', 120))
    cache.set('e04', event('东站', 121), expire=-1)
    cache.set('e05', event(None, 120))
    cache.set('e06', event('西站', 121))

    assert cache.query_index.status == 'disabled'
    assert cache.enable_query_index()
    assert cache.query_index.ready

    assert cache.query_events('东站', 120, 122) == ['e01', 'e02', 'e03']
    assert cache.query_events('西站', 120, 122) == ['e06']
    assert cache.query_events(None, 120, 122) == ['e05']
    assert cache.query_events('东站', 120, 121) == ['e01', 'e02', 'e03']
    assert cache.query_events('东站', 121, 122) == []
    assert cache.query_events('东站', 121, 121) == []


def test_query_after_delete(cache):
    for key in ('e02', 'e03'):
        cache.set(key, event('东站', 120))
    cache.enable_query_index()
    assert cache.query_events('东站', 120, 122) == ['e02', 'e03']

    cache.delete('e02')
    assert cache.query_events('东站', 120, 122) == ['e03']

    cache.set('e02', event('东站', 120))
    assert cache.query_events('东站', 120, 122) == ['e02', 'e03']

    del cache['e03']
    assert cache.query_events('东站', 120, 122) == ['e02']


def test_invalid_write_after_enable_keeps_old_state(cache):
    cache.set('e01', event('东站', 120))
    cache.set('e02', event('东站', 120))
    cache.enable_query_index()

    with pytest.raises(dc.QueryIndexValueError) as excinfo:
        cache.set('e01', event('西站'))
    assert 'e01' in str(excinfo.value)
    assert cache.get('e01') == event('东站', 120)
    assert cache.query_events('东站', 120, 122) == ['e01', 'e02']
    assert cache.query_events('西站', 120, 122) == []

    with pytest.raises(dc.QueryIndexValueError):
        cache.add('e03', {'source': None})

    assert cache.get('e03') is None
    assert cache.query_events(None, 120, 122) == []

    cache.set('e01', event('西站', 120))
    assert cache.query_events('东站', 120, 122) == ['e02']
    assert cache.query_events('西站', 120, 122) == ['e01']


def _backfill_paused(cache_dir, conn):
    cache = dc.Cache(cache_dir)
    index = dc.QueryIndex(cache)

    def on_record(row, item):
        conn.send(('read', item[0]))
        conn.recv()

    count = index.backfill(limit=1, batch_size=1, on_record=on_record)
    conn.send(('partial', index.cursor, count))
    count = index.backfill(limit=2, batch_size=1)
    conn.send(('done', index.cursor, count))
    cache.close()


def _resume(cache_dir, conn):
    cache = dc.Cache(cache_dir)
    index = dc.QueryIndex(cache)
    count = index.backfill(batch_size=2)
    conn.send(('done', index.cursor, count, index.status))
    cache.close()


def test_backfill_resume_with_concurrent_import(tmp_path):
    cache_dir = str(tmp_path / 'cache')
    cache = dc.Cache(cache_dir)

    cache.set('e01', event('东站', 120))
    cache.set('e02', {'business_time': 120})
    cache.set('e03', {'source': '东站'})
    cache.set('e04', event(123, 120), expire=0.05)
    cache.set('e05', event(None, 120))
    cache.set('e06', {'source': '西站'})
    cache.query_index.start()
    cache.close()

    parent, child = mp.Pipe()
    process = mp.Process(target=_backfill_paused, args=(cache_dir, child))
    process.start()

    assert parent.recv() == ('read', 1)

    importer = dc.Cache(cache_dir)
    importer.set('e01', event('西站', 120))
    importer.set('e02', event('东站', 120))
    importer.set('e03', event('东站', 120), tag='drop-e03')
    importer.evict('drop-e03')
    importer.set('e03', event('东站', 120))
    importer.set('e04', event('东站', 120), expire=-1)
    assert importer.check_query_index()['e06'] == 'missing business time'
    importer.close()

    parent.send('continue')
    partial = parent.recv()
    assert partial[0] == 'partial'
    assert partial[2] == 1
    done = parent.recv()
    assert done[0] == 'done'
    assert done[2] == 2
    process.join(10)
    assert process.exitcode == 0

    other_parent, other_child = mp.Pipe()
    other = mp.Process(target=_resume, args=(cache_dir, other_child))
    other.start()
    done = other_parent.recv()
    other.join(10)
    assert other.exitcode == 0
    assert done[0] == 'done'
    assert done[2] > 0
    assert done[3] == 'building'

    cache = dc.Cache(cache_dir)
    issues = cache.check_query_index()
    assert [issue.key for issue in issues] == ['e06']
    assert issues['e06'] == 'missing business time'
    assert cache.query_index.status == 'building'
    assert cache.query_events('东站', 120, 122) is dc.NOT_READY

    cache.set('e06', event('西站', 121))
    assert cache.enable_query_index()
    assert cache.query_index.ready

    assert cache.query_events('东站', 120, 122) == ['e02', 'e03']
    assert cache.query_events('西站', 120, 122) == ['e01', 'e06']
    assert cache.query_events(None, 120, 122) == ['e05']

    cache.delete('e02')
    assert cache.query_events('东站', 120, 122) == ['e03']
    cache.close()


def test_two_process_resume_from_cursor(tmp_path):
    cache_dir = str(tmp_path / 'cache')
    cache = dc.Cache(cache_dir)

    for num in range(10):
        cache.set('e%02d' % num, event('东站', 120 + num))

    index = cache.query_index
    index.start()
    assert index.backfill(limit=3, batch_size=1) == 3
    cursor = index.cursor
    assert cursor > 0
    cache.close()

    cache = dc.Cache(cache_dir)
    index = dc.QueryIndex(cache)
    assert index.cursor == cursor
    assert index.backfill(limit=2, batch_size=1) == 2
    assert index.cursor > cursor
    cache.close()

    cache = dc.Cache(cache_dir)
    assert dc.QueryIndex(cache).enable()
    assert cache.query_events('东站', 120, 130) == [
        'e%02d' % num for num in range(10)
    ]
    cache.close()


def test_short_transactions_do_not_block_import(tmp_path):
    cache_dir = str(tmp_path / 'cache')
    cache = dc.Cache(cache_dir)

    for num in range(200):
        cache.set('e%03d' % num, event('东站', 120))

    index = dc.QueryIndex(cache)
    index.start()
    index.backfill(limit=1, batch_size=1)

    other = dc.Cache(cache_dir)
    other.set('late', event('西站', 121))
    assert other.get('late') == event('西站', 121)

    index.backfill(batch_size=50)
    assert other.query_index.status == 'building'
    assert other.enable_query_index()
    assert other.query_events('西站', 120, 122) == ['late']
    other.close()
    cache.close()


def test_partial_backfill_does_not_enable(cache):
    for num in range(5):
        cache.set('e%02d' % num, event('东站', 120))

    index = cache.query_index
    assert index.backfill(limit=2, batch_size=1) == 2
    assert index.status == 'building'
    assert index.cursor < 5
    assert cache.query_events('东站', 120, 121) is dc.NOT_READY

    issues = cache.check_query_index()
    assert issues == QueryIndexIssues()
    assert index.status == 'building'

    with pytest.raises(dc.QueryIndexNotReady):
        cache.require_query_index()

    assert cache.enable_query_index()
    assert cache.query_events('东站', 120, 121) == [
        'e%02d' % num for num in range(5)
    ]


def test_expired_uncleaned_not_returned(tmp_path):
    with dc.Cache(str(tmp_path / 'cache'), cull_limit=0) as cache:
        cache.set('e01', event('东站', 120), expire=-1)
        cache.set('e02', event('东站', 120))
        assert cache.enable_query_index()
        assert cache.query_events('东站', 120, 121) == ['e02']
        assert len(cache) == 2


def test_cursor_is_monotonic_across_processes(tmp_path):
    cache_dir = str(tmp_path / 'cache')
    cache = dc.Cache(cache_dir)

    for num in range(20):
        cache.set('e%02d' % num, event('东站', 120))

    cache.query_index.start()
    cache.close()

    queues = []

    for count in (5, 8, 20):
        parent, child = mp.Pipe()
        process = mp.Process(
            target=_worker_backfill, args=(cache_dir, count, child)
        )
        process.start()
        queues.append((process, parent))

    cursors = []

    for process, parent in queues:
        cursors.append(parent.recv())
        process.join(10)
        assert process.exitcode == 0

    cache = dc.Cache(cache_dir)
    index = dc.QueryIndex(cache)
    assert index.cursor == max(cursors)
    assert index.cursor > 0
    assert index.enable()
    assert cache.query_events('东站', 120, 121) == [
        'e%02d' % num for num in range(20)
    ]
    cache.close()


def _worker_backfill(cache_dir, limit, conn):
    cache = dc.Cache(cache_dir)
    index = dc.QueryIndex(cache)
    index.backfill(limit=limit, batch_size=1)
    conn.send(index.cursor)
    cache.close()


def test_new_rowid_reuse_is_not_skipped(tmp_path):
    cache_dir = str(tmp_path / 'cache')

    with dc.Cache(cache_dir) as cache:
        cache.set('e01', event('东站', 120))
        cache.set('e02', event('东站', 120))
        cache.query_index.start()
        cache.query_index.backfill()
        cursor = cache.query_index.cursor
        assert cache.enable_query_index()

    with dc.Cache(cache_dir) as cache:
        cache.clear()
        time.sleep(0.01)
        cache.set('e03', event('东站', 120))

        # SQLite may reuse the rowid covered by the old cursor. Progress is
        # ordered by (store_time, rowid), so the new record is still visited.
        assert cache.query_index.cursor >= cursor
        cache.query_index.backfill()
        assert cache.query_events('东站', 120, 121) == ['e03']


def test_write_contract_after_enable(cache):
    cache.set('e01', event('东站', 120))
    cache.set('e02', event('东站', 120))
    assert cache.enable_query_index()

    assert cache.add('e03', event('西站', 121))
    assert not cache.add('e03', event('东站', 120))
    assert cache.query_events('西站', 120, 122) == ['e03']

    with pytest.raises(dc.QueryIndexValueError):
        cache.add('e04', event(1.5, 120))
    assert 'e04' not in cache

    # An existing live key is not changed by add, so no validation applies.
    assert not cache.add('e03', event(1.5, 120))
    assert cache.query_events('西站', 120, 122) == ['e03']

    cache.touch('e01', expire=-1)
    assert cache.query_events('东站', 120, 122) == ['e02']
    cache.touch('e01', expire=60)
    assert cache.query_events('东站', 120, 122) == ['e02']
    cache.set('e01', event('东站', 120))
    assert cache.query_events('东站', 120, 122) == ['e01', 'e02']

    cache.evict('gone')
    cache.set('e02', event('东站', 120), tag='drop')
    cache.evict('drop')
    assert cache.query_events('东站', 120, 122) == ['e01']


def test_positional_query_compatibility(cache):
    cache.set('e02', event('东站', 120))
    cache.set('e05', event(None, 120))
    assert cache.enable_query_index()

    assert dc.query_index(cache, '东站', 120, 121) == ['e02']
    assert cache.query_events(120, 121) == ['e02', 'e05']
    assert cache.query_events('东站', 120, 121) == ['e02']
    index = cache.query_index
    assert index('东站', start=120, end=121) == ['e02']
    assert index.query(120, 121) == ['e02', 'e05']
    assert index.query('东站', start_time=120, end_time=121) == ['e02']
    assert index.query(
        business_time_start=120, business_time_end=121, source='东站'
    ) == ['e02']
    assert index.query_items('东站', 120, 121)[0][0] == 'e02'
