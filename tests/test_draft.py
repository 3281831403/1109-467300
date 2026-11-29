"""
Tests for previewable drafts.
"""

import threading
import time

import pytest

from tinydb import TinyDB, where
from tinydb.draft import (
    DraftConflict,
    DraftConflictError,
    DraftPreviewConflict,
    DraftRowReplacementConflict,
)
from tinydb.storages import MemoryStorage
from tinydb.table import Document


CANDIDATE = (
    (where('store') == 'north')
    & (where('sellable') == True)  # noqa: E712
    & (where('on_shelf') == False)  # noqa: E712
)


def north_store():
    db = TinyDB(storage=MemoryStorage)
    table = db.table('north')
    table.insert_multiple([
        Document({
            'sku': 'SKU-12', 'store': 'north', 'on_shelf': True,
            'sellable': True, 'price': 50,
        }, 12),
        Document({
            'sku': 'SKU-19', 'store': 'north', 'on_shelf': False,
            'sellable': True, 'price': 80,
        }, 19),
        Document({
            'sku': 'SKU-31', 'store': 'north', 'on_shelf': True,
            'sellable': True, 'price': 150,
        }, 31),
    ])
    return db, table


def skus(preview):
    return [row['sku'] for row in preview]


def test_draft_starts_from_committed_documents():
    _, table = north_store()
    draft = table.draft()

    assert skus(draft.preview(CANDIDATE, ['sku'])) == ['SKU-19']

    # Nothing is visible outside the draft before committing.
    assert table.get(doc_id=12)['on_shelf'] is True
    assert table.get(doc_id=19)['on_shelf'] is False


def test_edits_are_staged_by_doc_id():
    _, table = north_store()
    draft = table.draft()

    draft.set(12, {'on_shelf': False, 'sellable': False})
    assert skus(draft.preview(CANDIDATE, ['sku'])) == ['SKU-19']

    draft.set(19, {'on_shelf': True})
    assert skus(draft.preview(CANDIDATE, ['sku'])) == []

    # The first preview is unaffected by later edits.
    assert skus(draft.preview(CANDIDATE, ['sku'])) == []


def test_preview_sees_only_earlier_edits():
    _, table = north_store()
    draft = table.draft()

    draft.set(12, {'on_shelf': False, 'sellable': False})
    first = draft.preview(CANDIDATE, ['sku'])

    draft.set(19, {'on_shelf': True})
    second = draft.preview(CANDIDATE, ['sku'])

    assert skus(first) == ['SKU-19']
    assert skus(second) == []


def test_same_condition_twice_uses_content_at_each_preview():
    _, table = north_store()
    draft = table.draft()

    draft.set(12, {'on_shelf': False, 'sellable': False})
    first = draft.preview(CANDIDATE, ['sku'])

    draft.set(19, {'on_shelf': True})
    second = draft.preview(CANDIDATE, ['sku'])

    assert skus(first) == ['SKU-19']
    assert skus(second) == []


def test_preview_rows_are_independent_copies():
    _, table = north_store()
    draft = table.draft()
    draft.set(12, {'nested': {'tags': ['a', 'b']}})

    preview = draft.preview(where('sku') == 'SKU-12', None)
    preview[0]['nested']['tags'].append('mutated')
    preview[0]['sku'] = 'mutated'

    # Mutating the preview must not touch the draft ...
    assert draft.preview(where('sku') == 'SKU-12', None)[0]['nested'] == {
        'tags': ['a', 'b'],
    }

    draft.commit()

    # ... nor the committed data.
    assert table.get(doc_id=12)['nested'] == {'tags': ['a', 'b']}
    assert table.get(doc_id=12)['sku'] == 'SKU-12'


def test_missing_field_is_different_from_null():
    db = TinyDB(storage=MemoryStorage)
    table = db.table('t')
    table.insert(Document({'sku': 'a', 'note': None}, 1))
    table.insert(Document({'sku': 'b'}, 2))

    draft = table.draft()
    first = draft.preview(where('sku') == 'a', ['note'])
    second = draft.preview(where('sku') == 'b', ['note'])

    assert first[0] == {'note': None}
    assert 'note' in first[0]
    assert second[0] == {}
    assert 'note' not in second[0]

    draft.set(2, {})
    draft.delete_field(2, 'note')
    third = draft.preview(where('sku') == 'b', ['note'])
    assert 'note' not in third[0]
    draft.commit()


def test_preview_fields_single_string():
    _, table = north_store()
    draft = table.draft()

    preview = draft.preview(where('sku') == 'SKU-12', 'sku')
    assert dict(preview[0]) == {'sku': 'SKU-12'}
    assert preview[0].doc_id == 12


def test_commit_applies_edits_and_refreshes_query_cache():
    _, table = north_store()

    # Warm the cache with the old result.
    on_shelf = where('on_shelf') == True  # noqa: E712
    assert skus(table.search(on_shelf)) == [
        'SKU-12', 'SKU-31',
    ]
    assert skus(table.search(CANDIDATE)) == ['SKU-19']

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(CANDIDATE, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])
    draft.commit()

    assert table.get(doc_id=12)['sellable'] is False
    assert table.get(doc_id=19)['on_shelf'] is True

    # Previously cached queries reflect the commit immediately.
    assert skus(table.search(on_shelf)) == [
        'SKU-19', 'SKU-31',
    ]
    assert skus(table.search(CANDIDATE)) == []


def test_unrelated_import_change_keeps_draft():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(CANDIDATE, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])

    # Price is not part of the previewed fields or condition.
    table.update({'price': 140}, doc_ids=[31])
    draft.commit()

    assert table.get(doc_id=31)['price'] == 140
    assert table.get(doc_id=12)['sellable'] is False
    assert table.get(doc_id=19)['on_shelf'] is True


def test_unshown_field_update_is_preserved():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(CANDIDATE, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])

    table.update({'note': 'imported'}, doc_ids=[19])
    draft.commit()

    assert table.get(doc_id=12)['sellable'] is False
    assert table.get(doc_id=19)['on_shelf'] is True
    assert table.get(doc_id=19)['note'] == 'imported'


def test_remove_and_reinsert_same_id_is_a_conflict():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(CANDIDATE, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])

    old = dict(table.get(doc_id=19))
    table.remove(doc_ids=[19])
    table.insert(Document(old, 19))

    with pytest.raises(DraftRowReplacementConflict) as excinfo:
        draft.commit()

    assert excinfo.value.kind == 'replaced'
    assert 19 in excinfo.value.doc_ids

    # Neither the draft edits nor the import's new row are lost.
    assert table.get(doc_id=12)['sellable'] is True
    assert table.get(doc_id=19)['on_shelf'] is False


def test_remove_and_reinsert_other_document_without_draft_edit():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(CANDIDATE, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])

    old = dict(table.get(doc_id=31))
    table.remove(doc_ids=[31])
    table.insert(Document(old, 31))
    draft.commit()

    assert table.get(doc_id=12)['sellable'] is False
    assert table.get(doc_id=19)['on_shelf'] is True


def test_new_candidate_after_preview_reports_first_preview():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    first = draft.preview(CANDIDATE, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])

    table.insert(Document({
        'sku': 'SKU-27', 'store': 'north', 'on_shelf': False,
        'sellable': True, 'price': 99,
    }, 27))

    with pytest.raises(DraftPreviewConflict) as excinfo:
        draft.commit()

    error = excinfo.value
    assert error.preview is first
    assert error.preview_index == 0
    assert error.preview_number == 1
    assert error.added == [27]

    # The draft was not partially applied and the imported row survives.
    assert table.get(doc_id=12)['sellable'] is True
    assert table.get(doc_id=19)['on_shelf'] is False
    assert table.get(doc_id=27)['sku'] == 'SKU-27'


def test_removed_candidate_is_reported():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    first = draft.preview(CANDIDATE, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])

    table.remove(doc_ids=[19])

    with pytest.raises(DraftPreviewConflict) as excinfo:
        draft.commit()

    assert excinfo.value.preview is first
    assert excinfo.value.removed == [19]
    assert table.get(doc_id=12)['sellable'] is True


def test_changed_overwritten_field_is_a_conflict():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(CANDIDATE, ['sku'])

    table.update({'on_shelf': False}, doc_ids=[12])

    with pytest.raises(DraftConflict) as excinfo:
        draft.commit()

    assert excinfo.value.kind in ('field_changed', 'preview')
    assert table.get(doc_id=12)['sellable'] is True
    assert table.get(doc_id=12)['on_shelf'] is False


def test_condition_is_not_rerun_for_unchanged_documents():
    _, table = north_store()
    calls = []

    def condition(doc):
        calls.append(doc['sku'])
        return doc.get('price', 0) < 100

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(condition, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(condition, ['sku'])

    calls.clear()

    # Only document 31 changes.  Every other document is unchanged and must
    # not run the (potentially slow) condition again.
    table.update({'price': 140}, doc_ids=[31])
    draft.commit()

    assert 'SKU-12' not in calls
    assert 'SKU-19' not in calls


def test_slow_condition_does_not_block_normal_writes():
    _, table = north_store()
    paused = threading.Event()
    release = threading.Event()

    def condition(doc):
        if doc.get('sku') == 'SKU-31' and doc.get('price') == 140:
            paused.set()
            assert release.wait(5)
        return doc.get('price', 0) < 100

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(condition, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(condition, ['sku'])

    table.update({'price': 140}, doc_ids=[31])

    outcome = {}

    def commit():
        try:
            draft.commit()
            outcome['ok'] = True
        except Exception as error:  # pragma: no cover - surfaced below
            outcome['error'] = error

    thread = threading.Thread(target=commit)
    thread.start()
    assert paused.wait(5)

    # Normal writes and reads must proceed while the condition is paused.
    start = time.monotonic()
    table.update({'note': 'imported'}, doc_ids=[19])
    table.insert(Document({
        'sku': 'SKU-27', 'store': 'north', 'on_shelf': False,
        'sellable': True, 'price': 99,
    }, 27))
    assert table.get(doc_id=27)['sku'] == 'SKU-27'
    assert time.monotonic() - start < 2

    release.set()
    thread.join(10)

    # The late insert is an additional row in the first preview.
    assert isinstance(outcome.get('error'), DraftPreviewConflict)
    assert table.get(doc_id=12)['sellable'] is True
    assert table.get(doc_id=19)['on_shelf'] is False
    assert table.get(doc_id=27)['sku'] == 'SKU-27'


def test_commit_merges_concurrent_inserts():
    db = TinyDB(storage=MemoryStorage)
    table = db.table('north')

    table.insert(Document({
        'sku': 'SKU-12', 'store': 'north', 'on_shelf': True,
        'sellable': True, 'price': 50,
    }, 12))

    draft = table.draft()
    draft.set(12, {'on_shelf': False})

    table.insert(Document({
        'sku': 'SKU-99', 'store': 'north', 'on_shelf': True,
        'sellable': True, 'price': 10,
    }, 99))

    draft.commit()

    assert table.get(doc_id=12)['on_shelf'] is False
    assert table.get(doc_id=99)['sku'] == 'SKU-99'


def test_non_matching_document_changes_do_not_conflict():
    _, table = north_store()

    draft = table.draft()
    draft.preview(CANDIDATE, ['sku'])

    # The preview contains only document 19.  Updating document 31's price
    # still keeps it out of the candidate list.
    table.update({'price': 140}, doc_ids=[31])
    draft.commit()


def test_draft_context_manager_commits():
    _, table = north_store()

    with table.draft() as draft:
        draft.set(12, {'on_shelf': False, 'sellable': False})
        draft.preview(CANDIDATE, ['sku'])
        draft.set(19, {'on_shelf': True})
        draft.preview(CANDIDATE, ['sku'])

    assert table.get(doc_id=12)['sellable'] is False
    assert table.get(doc_id=19)['on_shelf'] is True


def test_draft_context_manager_discards_on_error():
    _, table = north_store()

    with pytest.raises(RuntimeError):
        with table.draft() as draft:
            draft.set(12, {'on_shelf': False})
            raise RuntimeError('boom')

    assert table.get(doc_id=12)['on_shelf'] is True


def test_draft_insert_and_remove_are_previewable():
    db = TinyDB(storage=MemoryStorage)
    table = db.table('t')
    table.insert(Document({'name': 'a'}, 1))
    table.insert(Document({'name': 'b'}, 2))

    draft = table.draft()
    draft.insert(Document({'name': 'c'}, 3))
    draft.remove(doc_id=1)

    preview = draft.preview(where('name').exists(), None)
    assert [row['name'] for row in preview] == ['b', 'c']
    draft.commit()

    assert table.get(doc_id=1) is None
    assert table.get(doc_id=3)['name'] == 'c'


def test_draft_update_with_callable():
    _, table = north_store()
    draft = table.draft()

    def bump(doc):
        doc['price'] += 5

    draft.update(bump, doc_id=12)
    draft.commit()

    assert table.get(doc_id=12)['price'] == 55


def test_draft_is_not_visible_to_ordinary_queries():
    _, table = north_store()
    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})

    assert skus(table.search(CANDIDATE)) == ['SKU-19']
    assert table.get(doc_id=12)['on_shelf'] is True


def test_changed_row_order_is_a_conflict():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    first = draft.preview(CANDIDATE, ['sku'])
    assert [row['sku'] for row in first] == ['SKU-19']

    # Insert a second candidate before document 19 in storage order.  The
    # previewed row 19 now occupies a different row number.
    table.remove(doc_ids=[19])
    table.insert(Document({
        'sku': 'SKU-27', 'store': 'north', 'on_shelf': False,
        'sellable': True, 'price': 99,
    }, 27))
    table.insert(Document({
        'sku': 'SKU-19', 'store': 'north', 'on_shelf': False,
        'sellable': True, 'price': 80,
    }, 19))

    with pytest.raises(DraftPreviewConflict):
        draft.commit()

    # Nothing was written.
    assert table.get(doc_id=12)['sellable'] is True


def test_update_of_concurrently_removed_document_is_a_conflict():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False})
    draft.preview(CANDIDATE, ['sku'])

    table.remove(doc_ids=[12])

    with pytest.raises(DraftConflict) as excinfo:
        draft.commit()

    assert excinfo.value.kind == 'missing'
    assert excinfo.value.doc_id == 12


def test_write_between_last_condition_and_save_is_included():
    db = TinyDB(storage=MemoryStorage)
    table = db.table('north')
    table.insert_multiple([
        Document({
            'sku': 'SKU-12', 'store': 'north', 'on_shelf': True,
            'sellable': True, 'price': 50,
        }, 12),
        Document({
            'sku': 'SKU-19', 'store': 'north', 'on_shelf': False,
            'sellable': True, 'price': 80,
        }, 19),
        Document({
            'sku': 'SKU-31', 'store': 'north', 'on_shelf': True,
            'sellable': True, 'price': 150,
        }, 31),
    ] + [
        Document({
            'sku': 'SKU-{}'.format(i), 'store': 'north', 'on_shelf': True,
            'sellable': True, 'price': 200,
        }, i)
        for i in range(40, 50)
    ])

    armed = threading.Event()
    paused = threading.Event()
    release = threading.Event()
    calls = []

    def condition(doc):
        calls.append(doc['sku'])
        if armed.is_set() and doc['sku'] == 'SKU-31':
            paused.set()
            assert release.wait(5)
        return (
            doc.get('store') == 'north'
            and doc.get('sellable')
            and not doc.get('on_shelf')
            and doc.get('price', 0) < 100
        )

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(condition, ['sku'])
    draft.set(19, {'on_shelf': True})
    draft.preview(condition, ['sku'])

    # This changes a condition input (price) but not the previewed result:
    # 140 is still too expensive to be a candidate.
    table.update({'price': 140}, doc_ids=[31])

    armed.set()
    calls.clear()
    outcome = {}

    def commit():
        try:
            draft.commit()
            outcome['ok'] = True
        except Exception as error:  # pragma: no cover - surfaced below
            outcome['error'] = error

    thread = threading.Thread(target=commit)
    thread.start()
    assert paused.wait(5)

    # A second normal write happens while the commit is still deciding.
    table.update({'note': 'late import'}, doc_ids=[19])
    calls_at_write = len(calls)

    release.set()
    thread.join(10)

    assert outcome.get('ok') is True, outcome.get('error')

    # Both late writes are part of the committed data ...
    assert table.get(doc_id=31)['price'] == 140
    assert table.get(doc_id=19)['note'] == 'late import'
    assert table.get(doc_id=12)['sellable'] is False
    assert table.get(doc_id=19)['on_shelf'] is True

    # ... and the retry did not re-run conditions for every document.
    assert len(calls) < 20
    assert calls_at_write >= 1


def test_conflict_does_not_modify_the_draft_state():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.preview(CANDIDATE, ['sku'])

    table.insert(Document({
        'sku': 'SKU-27', 'store': 'north', 'on_shelf': False,
        'sellable': True, 'price': 99,
    }, 27))

    with pytest.raises(DraftPreviewConflict):
        draft.commit()

    # The draft was not partially written and still holds its staged edit.
    assert table.get(doc_id=12)['sellable'] is True
    assert draft.preview(where('sku') == 'SKU-12', ['sellable']) == [
        {'sellable': False},
    ]


def test_preview_conflict_reports_expected_and_actual_rows():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    first = draft.preview(CANDIDATE, ['sku'])

    table.insert(Document({
        'sku': 'SKU-27', 'store': 'north', 'on_shelf': False,
        'sellable': True, 'price': 99,
    }, 27))

    with pytest.raises(DraftPreviewConflict) as excinfo:
        draft.commit()

    error = excinfo.value
    assert error.expected_rows[19] == {'sku': 'SKU-19'}
    assert error.actual_rows[19] == {'sku': 'SKU-19'}
    assert error.actual_rows[27] == {'sku': 'SKU-27'}
    assert error.rows[27] == 'added'


def test_draft_cannot_be_used_after_commit():
    _, table = north_store()
    draft = table.draft()
    draft.commit()

    with pytest.raises(RuntimeError):
        draft.preview(CANDIDATE, ['sku'])


def test_preview_is_list_of_documents_with_doc_id():
    _, table = north_store()
    draft = table.draft()

    preview = draft.preview(where('sku') == 'SKU-19', ['sku'])
    assert len(preview) == 1
    row = preview[0]
    assert row.doc_id == 19
    assert dict(row) == {'sku': 'SKU-19'}
    assert preview.doc_ids == [19]
    assert preview.result[19] == {'sku': 'SKU-19'}


def test_conflict_aliases():
    assert DraftConflictError is DraftConflict
    _, table = north_store()
    draft = table.draft()
    draft.set(12, {'on_shelf': False})
    draft.preview(CANDIDATE, ['sku'])

    table.remove(doc_ids=[12])

    with pytest.raises(DraftConflictError):
        draft.commit()


def test_conflict_leaves_no_partial_draft_changes():
    _, table = north_store()

    draft = table.draft()
    draft.set(12, {'on_shelf': False, 'sellable': False})
    draft.set(19, {'on_shelf': True})
    draft.preview(CANDIDATE, ['sku'])

    # Make the preview stale.
    table.insert(Document({
        'sku': 'SKU-27', 'store': 'north', 'on_shelf': False,
        'sellable': True, 'price': 99,
    }, 27))

    with pytest.raises(DraftPreviewConflict):
        draft.commit()

    assert table.get(doc_id=12)['on_shelf'] is True
    assert table.get(doc_id=12)['sellable'] is True
    assert table.get(doc_id=19)['on_shelf'] is False
