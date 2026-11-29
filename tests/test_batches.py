"""Test settlement batches for Cache and FanoutCache."""

import io
import os
import os.path as op
import shutil
import sqlite3
import tempfile

import pytest

import diskcache as dc


BIG = b'detail-payload-' + b'z' * 40000


@pytest.fixture
def cache():
    with dc.Cache() as cache:
        yield cache
    shutil.rmtree(cache.directory, ignore_errors=True)


@pytest.fixture
def fanout():
    with dc.FanoutCache(shards=4, timeout=5) as cache:
        yield cache
    shutil.rmtree(cache.directory, ignore_errors=True)


@pytest.fixture(params=['cache', 'fanout'])
def store(request):
    if request.param == 'cache':
        cache = dc.Cache()
    else:
        cache = dc.FanoutCache(shards=4, timeout=5)
    yield cache
    directory = cache.directory
    cache.close()
    shutil.rmtree(directory, ignore_errors=True)


def blob_rows(store):
    """Return (filename, refs, status) rows from every backing shard."""
    shards = getattr(store, '_shards', (store,))
    rows = []

    for shard in shards:
        con = sqlite3.connect(op.join(shard.directory, 'cache.db'))
        try:
            rows.extend(
                con.execute(
                    'SELECT filename, refs, status FROM Blobs'
                ).fetchall()
            )
        except sqlite3.OperationalError:
            pass
        finally:
            con.close()

    return rows


def blob_path(store, filename):
    shards = getattr(store, '_shards', (store,))

    for shard in shards:
        path = op.join(shard.directory, filename)

        if op.exists(path):
            return path

    return op.join(store.directory, filename)


def publish(store, batch_id, point, items, **kwargs):
    with store.open_batch(batch_id, point, **kwargs) as draft:
        for key, value in items.items():
            if isinstance(value, tuple):
                value, extra = value
                draft.set(key, value, **extra)
            else:
                draft.set(key, value)
        draft.publish()


# ---------------------------------------------------------------------
# Basic draft and ticket behavior
# ---------------------------------------------------------------------


def test_open_publish_and_ticket(store):
    publish(store, 1, 100, {'a': 1, 'b': 'two', 'c': None})
    ticket = store.ticket(1)

    assert ticket.batch_id == 1
    assert ticket.get('a') == 1
    assert ticket.get('b') == 'two'
    assert ticket.get('c') is None
    assert ticket.get('missing') is dc.BATCH_MISSING


def test_latest_ticket_prefers_newest_published(store):
    publish(store, 1, 100, {'a': 1})
    publish(store, 2, 110, {'a': 2})

    assert store.ticket().batch_id == 2
    assert store.ticket(batch=1).batch_id == 1


def test_no_batch_available_on_empty_store(store):
    with pytest.raises(dc.NoBatchAvailable):
        store.ticket()

    with pytest.raises(dc.NoBatchAvailable):
        store.ticket(batch=99)


def test_publish_requires_entries(store):
    draft = store.open_batch(1, 100)

    with pytest.raises(RuntimeError):
        draft.publish()

    draft.discard()


def test_draft_operations_reject_wrong_state(store):
    publish(store, 1, 100, {'a': 1})

    with pytest.raises(ValueError):
        store.batch_set(1, 'a', 2)

    with pytest.raises(ValueError):
        store.batch_remove(1, 'a')

    with pytest.raises(ValueError):
        store.publish_batch(1)

    store.retire_batch(1)

    with pytest.raises(ValueError):
        store.retire_batch(1)


def test_duplicate_batch_id_rejected(store):
    store.open_batch(1, 100)

    with pytest.raises(ValueError):
        store.open_batch(1, 110)


def test_discard_releases_entries(store):
    draft = store.open_batch(1, 100)
    draft.set('big', BIG)
    draft.discard()

    # The body waits for the physical reclamation phase, then is removed.
    assert blob_rows(store)[0][2] == dc.core.BLOB_PENDING
    assert store.reclaim_delete() == 1
    assert blob_rows(store) == []


def test_context_manager_discards_unpublished(store):
    draft = store.open_batch(1, 100)
    draft.set('a', 1)

    with draft:
        pass

    with pytest.raises(dc.NoBatchAvailable):
        store.ticket(1)


def test_explicit_remove(store):
    publish(store, 1, 100, {'a': 1, 'b': 2})

    with store.open_batch(2, 110, parent=1, inherit=['a', 'b']) as draft:
        draft.remove('a')
        draft.publish()

    ticket = store.ticket(2)
    assert ticket.get('a') is dc.BATCH_MISSING
    assert ticket.get('b') == 2


def test_remove_unknown_key_raises(store):
    with store.open_batch(1, 100) as draft:
        with pytest.raises(KeyError):
            draft.remove('ghost')


# ---------------------------------------------------------------------
# Expiry semantics
# ---------------------------------------------------------------------


def test_expiry_boundary_is_inclusive(store):
    with store.open_batch(1, 100) as draft:
        draft.set('exact', 1, expire_at=100)
        draft.set('later', 2, expire_at=100.5)
        draft.set('forever', 3)
        draft.publish()

    ticket = store.ticket(1)
    assert ticket.get('exact') is dc.BATCH_EXPIRED
    assert ticket.get('later') == 2
    assert ticket.get('forever') == 3


def test_inherited_expiry_uses_new_batch_point(store):
    with store.open_batch(1, 100) as draft:
        draft.set('rate', 0.9, expire_at=120)
        draft.publish()

    old_ticket = store.ticket(1)
    assert old_ticket.get('rate') == 0.9

    with store.open_batch(
        2, 120, parent=1, inherit=['rate']
    ) as draft:
        draft.publish()

    new_ticket = store.ticket(2)
    assert new_ticket.get('rate') is dc.BATCH_EXPIRED
    # The older batch keeps judging against its own point.
    assert old_ticket.get('rate') == 0.9


def test_relative_expire_still_supported(store):
    with store.open_batch(1, 100) as draft:
        draft.set('soon', 1, expire=0.01)
        draft.publish()

    ticket = store.ticket(1)
    assert ticket.get('soon') == 1


# ---------------------------------------------------------------------
# Inheritance and parent retirement
# ---------------------------------------------------------------------


def test_inherit_missing_key_raises_and_cleans_draft(store):
    publish(store, 1, 100, {'a': 1})

    with pytest.raises(KeyError):
        store.open_batch(2, 110, parent=1, inherit=['nope'])

    # The failed draft is fully removed, so no ticket can be issued.
    with pytest.raises(dc.NoBatchAvailable):
        store.ticket(batch=2)


def test_inherit_from_unpublished_parent_raises(store):
    store.open_batch(1, 100)

    with pytest.raises(dc.NoBatchAvailable):
        store.open_batch(2, 110, parent=1, inherit=[])


def test_inherited_blob_survives_parent_retirement(store):
    with store.open_batch(1, 100) as draft:
        draft.set('detail', BIG)
        draft.publish()

    parent_ticket = store.ticket(1)

    with store.open_batch(
        2, 110, parent=1, inherit=['detail']
    ) as draft:
        draft.set('tax', 18)
        draft.publish()

    parent_entry = blob_rows(store)
    assert len(parent_entry) == 1
    filename = parent_entry[0][0]

    store.retire_batch(1)

    # No new tickets for the retired batch ...
    with pytest.raises(dc.NoBatchAvailable):
        store.ticket(batch=1)

    # ... but the outstanding ticket and the child still read the value.
    assert parent_ticket.get('detail') == BIG
    parent_ticket.close()

    child_ticket = store.ticket(2)
    assert child_ticket.get('detail') == BIG
    assert child_ticket.get('tax') == 18

    assert op.exists(blob_path(store, filename))


def test_latest_unavailable_between_retire_and_new_publish(store):
    publish(store, 1, 100, {'a': 1})
    store.retire_batch(1)

    with pytest.raises(dc.NoBatchAvailable):
        store.ticket()

    publish(store, 2, 110, {'a': 2})
    assert store.ticket().batch_id == 2


def test_inheritance_does_not_rewrite_payload(store):
    with store.open_batch(1, 100) as draft:
        draft.set('detail', BIG)
        draft.publish()

    rows_before = blob_rows(store)

    with store.open_batch(
        2, 110, parent=1, inherit=['detail']
    ) as draft:
        draft.publish()

    rows_after = blob_rows(store)
    assert len(rows_after) == 1
    assert rows_after[0][0] == rows_before[0][0]
    assert rows_after[0][1] == 2


# ---------------------------------------------------------------------
# Ticket continuity and settlement
# ---------------------------------------------------------------------


def test_ticket_reopen_after_process_exit(cache):
    with cache.open_batch(1, 100) as draft:
        draft.set('a', 1)
        draft.publish()

    ticket_id = cache.ticket(1).id
    directory = cache.directory
    cache.close()

    reopened = dc.Cache(directory)
    ticket = reopened.open_ticket(ticket_id)

    assert ticket.batch_id == 1
    assert ticket.get('a') == 1
    ticket.close()
    reopened.close()


def test_closed_ticket_is_done(cache):
    publish(cache, 1, 100, {'a': 1})
    ticket = cache.ticket(1)
    ticket.close()

    with pytest.raises(KeyError):
        cache.open_ticket(ticket.id)

    with pytest.raises(KeyError):
        ticket.get('a')

    with pytest.raises(KeyError):
        ticket.close()


def test_open_unknown_ticket_raises(store):
    with pytest.raises(KeyError):
        store.open_ticket(12345)


def test_ticket_context_manager_closes(store):
    publish(store, 1, 100, {'a': 1})

    with store.ticket(1) as ticket:
        assert ticket.get('a') == 1

    with pytest.raises(KeyError):
        store.open_ticket(ticket.id)


# ---------------------------------------------------------------------
# Deduplication and two-phase reclamation
# ---------------------------------------------------------------------


def test_identical_payloads_share_one_file(store):
    with store.open_batch(1, 100) as draft:
        draft.set('detail', BIG)
        draft.publish()

    with store.open_batch(2, 110) as draft:
        draft.set('detail', b'detail-payload-' + b'z' * 40000)
        draft.publish()

    rows = blob_rows(store)
    assert len(rows) == 1
    assert rows[0][1] == 2


def test_distinct_payloads_get_distinct_files(store):
    with store.open_batch(1, 100) as draft:
        draft.set('a', BIG)
        draft.set('b', BIG + b'q')
        draft.publish()

    assert len(blob_rows(store)) == 2


def test_reclaim_two_phase_keeps_file_until_delete(store):
    with store.open_batch(1, 100) as draft:
        draft.set('detail', BIG)
        draft.publish()

    ticket = store.ticket(1)
    filename = blob_rows(store)[0][0]
    store.retire_batch(1)

    # An open ticket blocks reclamation entirely.
    assert store.reclaim_mark() == 0
    assert op.exists(blob_path(store, filename))

    ticket.close()
    assert store.reclaim_mark() == 1

    rows = blob_rows(store)
    assert rows[0][1] == 0 and rows[0][2] == dc.core.BLOB_PENDING
    assert op.exists(blob_path(store, filename))

    assert store.reclaim_delete() == 1
    assert blob_rows(store) == []
    assert not op.exists(blob_path(store, filename))


def test_pending_blob_revived_by_identical_resubmission(store):
    with store.open_batch(1, 100) as draft:
        draft.set('detail', BIG)
        draft.set('tax', 18)
        draft.publish()

    ticket = store.ticket(1)
    store.retire_batch(1)
    ticket.close()

    # Reclaimer stops after marking, before deleting the body.
    assert store.reclaim_mark() == 1
    filename = blob_rows(store)[0][0]
    assert op.exists(blob_path(store, filename))

    # Supplier resends the identical detail into a new batch.
    with store.open_batch(2, 120) as draft:
        draft.set('detail', b'detail-payload-' + b'z' * 40000)
        draft.set('tax', 19)
        draft.publish()

    rows = blob_rows(store)
    assert len(rows) == 1
    assert rows[0][0] == filename
    assert rows[0][1] == 1 and rows[0][2] == dc.core.BLOB_LIVE

    # The backlogged physical cleanup must not remove the revived file.
    assert store.reclaim_delete() == 0
    assert op.exists(blob_path(store, filename))

    new_ticket = store.ticket(2)
    assert new_ticket.get('detail') == BIG
    assert new_ticket.get('tax') == 19

    # Later cleanups leave it alone until the last holder disappears.
    assert store.reclaim_batches() == (0, 0)
    assert op.exists(blob_path(store, filename))

    store.retire_batch(2)
    new_ticket.close()
    batches, files = store.reclaim_batches()
    assert (batches, files) == (1, 1)
    assert not op.exists(blob_path(store, filename))


def test_overwrite_in_draft_replaces_blob(store):
    with store.open_batch(1, 100) as draft:
        draft.set('k', BIG)
        draft.set('k', BIG + b'q')
        draft.publish()

    # The superseded body is pending; finishing reclamation leaves only the
    # current value's file.
    assert store.reclaim_delete() == 1
    rows = blob_rows(store)
    assert len(rows) == 1 and rows[0][1] == 1

    ticket = store.ticket(1)
    assert ticket.get('k') == BIG + b'q'


def test_streamed_large_value_roundtrip(cache):
    payload = io.BytesIO(b'stream-' + b's' * 40000)

    with cache.open_batch(1, 100) as draft:
        draft.set('blob', payload, read=True)
        draft.publish()

    ticket = cache.ticket(1)
    handle = ticket.read('blob')
    try:
        assert handle.read() == b'stream-' + b's' * 40000
    finally:
        handle.close()


# ---------------------------------------------------------------------
# Coexistence with ordinary cache operations
# ---------------------------------------------------------------------


def test_ordinary_operations_unaffected(store):
    publish(store, 1, 100, {'big': BIG})

    for key in range(50):
        store.set('ordinary-%d' % key, key)

    for key in range(50):
        assert store.get('ordinary-%d' % key) == key

    assert store.expire() == 0
    assert store.clear() == 50
    assert store.ticket(1).get('big') == BIG
    assert store.check(fix=True) == []


def test_lazy_schema_keeps_plain_cache_clean(cache):
    # No batch tables exist before the first batch operation.
    con = sqlite3.connect(op.join(cache.directory, 'cache.db'))
    names = {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    con.close()

    assert 'Batches' not in names
    assert 'Blobs' not in names
    assert cache.reclaim_batches() == (0, 0)


def test_other_shard_writable_while_reclaim_paused(fanout):
    with fanout.open_batch(1, 100) as draft:
        draft.set('detail', BIG)
        draft.publish()

    ticket = fanout.ticket(1)
    fanout.retire_batch(1)
    ticket.close()
    fanout.reclaim_mark()

    # The body is pending deletion; ordinary writes must still land.
    blob_shard = fanout._hash('detail') % fanout._count
    other_key = 'ordinary-other'

    if fanout._hash(other_key) % fanout._count == blob_shard:
        other_key = 'ordinary-other-xyz'

    fanout.set(other_key, 1234)
    assert fanout.get(other_key) == 1234
    assert fanout.check(fix=True) == []


# ---------------------------------------------------------------------
# Edge cases and error paths
# ---------------------------------------------------------------------


def test_handle_properties_and_reuse_guards(store):
    draft = store.open_batch(1, 100)
    assert draft.id == 1
    assert draft.point == 100
    draft.set('a', 1)
    draft.publish()

    with pytest.raises(ValueError):
        draft.set('a', 2)

    # Discarding a closed handle is a no-op.
    assert draft.discard() is False

    ticket = store.ticket(1)
    assert ticket.id == ticket.id
    assert ticket.batch_id == 1
    assert 'BatchTicket' in repr(ticket)


def test_discard_published_batch_rejected(store):
    publish(store, 1, 100, {'a': 1})

    with pytest.raises(ValueError):
        store.discard_batch(1)


def test_set_on_published_batch_cleans_up_stored_blob(store):
    publish(store, 1, 100, {'a': 1})

    with pytest.raises(ValueError):
        store.batch_set(1, 'big', BIG)

    # Any blob stored before the rejection is reclaimed rather than leaked.
    store.reclaim_delete()
    assert blob_rows(store) == []


def test_remove_blob_valued_key(store):
    with store.open_batch(1, 100) as draft:
        draft.set('big', BIG)
        draft.remove('big')
        draft.set('keep', 1)
        draft.publish()

    assert store.reclaim_delete() == 1
    assert blob_rows(store) == []
    ticket = store.ticket(1)
    assert ticket.get('big') is dc.BATCH_MISSING
    assert ticket.get('keep') == 1


def test_unknown_ticket_errors(store):
    publish(store, 1, 100, {'a': 1})

    with pytest.raises(KeyError):
        store.ticket_get(999, 'a')

    with pytest.raises(KeyError):
        store.ticket_close(999)


def test_ticket_read_missing_key_raises(store):
    publish(store, 1, 100, {'a': 1})

    with store.ticket(1) as ticket:
        with pytest.raises(KeyError):
            ticket.read('missing')


def test_fanout_ticket_reopen(fanout):
    publish(fanout, 1, 100, {'a': 1})
    ticket_id = fanout.ticket(1).id
    reopened = fanout.open_ticket(ticket_id)

    assert reopened.batch_id == 1
    assert reopened.get('a') == 1


def test_fanout_mutation_requires_draft(fanout):
    publish(fanout, 1, 100, {'a': 1})

    with pytest.raises(ValueError):
        fanout.batch_set(1, 'a', 2)

    with pytest.raises(ValueError):
        fanout.batch_remove(1, 'a')

    with pytest.raises(ValueError):
        fanout.publish_batch(1)

    with pytest.raises(ValueError):
        fanout.discard_batch(1)


def test_fanout_unknown_ticket_errors(fanout):
    publish(fanout, 1, 100, {'a': 1})

    with pytest.raises(KeyError):
        fanout.ticket_get(999, 'a')

    with pytest.raises(KeyError):
        fanout.ticket_close(999)

    with pytest.raises(KeyError):
        fanout.open_ticket(999)


def test_fanout_batch_set_failure_releases_blob(fanout, monkeypatch):
    fanout.open_batch(1, 100)
    index, shard = fanout._batch_owner('big')

    def fail(*args, **kwargs):
        raise RuntimeError('shard locked')

    monkeypatch.setattr(shard, '_batch_shard_upsert', fail)

    with pytest.raises(RuntimeError):
        fanout.batch_set(1, 'big', BIG)

    # The stored blob is released and removed by the cleanup phase.
    assert fanout.reclaim_delete() == 1
    assert blob_rows(fanout) == []


def test_reclaim_without_batch_tables(fanout):
    assert fanout.reclaim_mark() == 0
    assert fanout.reclaim_delete() == 0
    assert fanout.reclaim_batches() == (0, 0)

    with pytest.raises(KeyError):
        fanout.ticket_close(999)

    with pytest.raises(KeyError):
        fanout.ticket_get(999, 'a')

    with pytest.raises(KeyError):
        fanout.open_ticket(999)


def test_cache_ticket_paths_without_tables(cache):
    with pytest.raises(KeyError):
        cache.ticket_get(999, 'a')

    with pytest.raises(KeyError):
        cache.ticket_close(999)

    with pytest.raises(KeyError):
        cache.open_ticket(999)


def test_check_reports_missing_blob_file(cache):
    with cache.open_batch(1, 100) as draft:
        draft.set('big', BIG)
        draft.publish()

    filename = blob_rows(cache)[0][0]
    os.remove(op.join(cache.directory, filename))

    warns = cache.check(fix=True)
    assert any('batch blob file not found' in str(w.message) for w in warns)
    assert blob_rows(cache) == []


# ---------------------------------------------------------------------
# End-to-end scenario from the specification
# ---------------------------------------------------------------------


def test_full_settlement_story(fanout):
    big = b'cross-shard-detail-' + b'd' * 50000

    # Batch 50 settled at point 100: detail file and rate expiring at 120.
    with fanout.open_batch(50, 100) as draft:
        draft.set('detail', big)
        draft.set('rate', 0.9, expire_at=120)
        draft.publish()

    ticket_50 = fanout.ticket(50)

    # Batch 51 at point 120 inherits detail and rate, adds tax 18.
    with fanout.open_batch(
        51, 120, parent=50, inherit=['detail', 'rate']
    ) as draft:
        draft.set('tax', 18)
        draft.publish()

    fanout.retire_batch(50)

    with pytest.raises(dc.NoBatchAvailable):
        fanout.ticket(50)

    # Latest published is 51, while the old ticket keeps its own snapshot.
    latest = fanout.ticket()
    assert latest.batch_id == 51
    latest.close()
    assert ticket_50.get('detail') == big
    assert ticket_50.get('rate') == 0.9
    ticket_50.close()

    directory = fanout.directory
    fanout.close()

    # Reopen the directory and finish publishing / reading 51.
    reopened = dc.FanoutCache(directory, shards=4, timeout=5)
    ticket_51 = reopened.ticket(51)
    assert ticket_51.get('detail') == big
    assert ticket_51.get('rate') is dc.BATCH_EXPIRED
    assert ticket_51.get('tax') == 18
    assert ticket_51.get('absent') is dc.BATCH_MISSING

    detail_files = [
        op.join(shard.directory, row[0])
        for shard in reopened._shards
        for row in blob_rows(shard)
    ]
    assert len(detail_files) == 1
    detail_path = detail_files[0]

    # 51 retires and its last ticket settles; reclaimer pauses before
    # physically deleting the body.
    ticket_51.close()
    reopened.retire_batch(51)
    assert reopened.reclaim_mark() == 2
    assert op.exists(detail_path)

    # Identical detail independently arrives for batch 52 with tax 19.
    with reopened.open_batch(52, 130) as draft:
        draft.set('detail', b'cross-shard-detail-' + b'd' * 50000)
        draft.set('tax', 19)
        draft.publish()

    ticket_52 = reopened.ticket(52)

    # End the paused reclaimer and complete backlogged cleanup.
    assert reopened.reclaim_delete() == 0
    assert op.exists(detail_path)
    assert ticket_52.get('detail') == big
    assert ticket_52.get('tax') == 19
    assert reopened.reclaim_batches() == (0, 0)

    # Only after 52 retires and its ticket settles is the body reclaimed.
    reopened.retire_batch(52)
    ticket_52.close()
    batches, files = reopened.reclaim_batches()
    assert (batches, files) == (1, 1)
    assert not op.exists(detail_path)
    reopened.close()
