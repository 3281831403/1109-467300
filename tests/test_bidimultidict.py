import random

import pytest

from boltons.dictutils import OMD
from boltons.bidimultidict import (
    BOMD,
    BiDirectionalOrderedMultiDict,
    CorrectionError,
    CorrectionOrder,
    MultiDictSide,
    RelationEntry,
)


def _pairs(entries):
    return [(entry.key, entry.value) for entry in entries]


def _check_treap(bomd, bucket_map, fields):
    left_attr, right_attr, parent_attr, prio_attr = fields
    for index_key, bucket in bucket_map.items():
        root, head, tail, size = bucket
        seen = []
        labels = []

        def walk(node, parent, low, high):
            if node is None:
                return
            assert getattr(node, parent_attr) is parent
            assert low < node.label < high
            left = getattr(node, left_attr)
            right = getattr(node, right_attr)
            if left is not None:
                assert getattr(left, prio_attr) <= getattr(node, prio_attr)
                walk(left, node, low, node.label)
            labels.append(node.label)
            seen.append(node)
            if right is not None:
                assert getattr(right, prio_attr) <= getattr(node, prio_attr)
                walk(right, node, node.label, high)

        walk(root, None, float('-inf'), float('inf'))
        assert len(seen) == size
        assert labels == sorted(labels)
        assert head is seen[0] and tail is seen[-1]


def _assert_invariants(bomd, ref):
    # ref is the authoritative list of (eid, key, value) tuples.
    assert len(bomd) == len(ref)
    assert bomd.entry_ids() == [eid for eid, _, _ in ref]
    # both views show the same entries, order, and ids
    assert bomd.forward.entry_ids() == bomd.reverse.entry_ids()
    assert _pairs(bomd.forward.iterentries()) == [(k, v) for _, k, v in ref]

    _check_treap(bomd, bomd._fmap, ('fl', 'fr', 'fp', 'fprio'))
    _check_treap(bomd, bomd._rmap, ('rl', 'rr', 'rp', 'rprio'))

    forward_keys = {}
    reverse_values = {}
    for eid, key, value in ref:
        forward_keys.setdefault(key, []).append((eid, value))
        reverse_values.setdefault(value, []).append((eid, key))

    for key, expected in forward_keys.items():
        bucket = bomd._fmap[key]
        assert bucket[3] == len(expected)
        assert bomd.forward.entry_ids(key) == [eid for eid, _ in expected]
        assert bomd.forward.getlist(key) == [value for _, value in expected]
        assert bomd.forward.count(key) == len(expected)
        assert bomd.forward[key] == expected[-1][1]
        assert bucket[1].eid == expected[0][0]
        assert bucket[2].eid == expected[-1][0]

    for value, expected in reverse_values.items():
        bucket = bomd._rmap[value]
        assert bucket[3] == len(expected)
        assert bomd.reverse.entry_ids(value) == [eid for eid, _ in expected]
        assert bomd.reverse.getlist(value) == [key for _, key in expected]
        assert bomd.reverse[value] == expected[-1][1]
        assert bucket[1].eid == expected[0][0]
        assert bucket[2].eid == expected[-1][0]

    assert set(bomd.forward.keys()) == set(forward_keys)
    assert set(bomd.reverse.keys()) == set(reverse_values)
    assert set(bomd._emap) == {eid for eid, _, _ in ref}


def test_prompt_scenario():
    bomd = BiDirectionalOrderedMultiDict()
    r1 = bomd.add('甲', 'X')
    r2 = bomd.add('乙', 'X')
    r3 = bomd.add('乙', 'X')
    r4 = bomd.add('乙', 'Y')
    assert [r1.eid, r2.eid, r3.eid, r4.eid] == [1, 2, 3, 4]

    order_a = bomd.correction_order()
    order_a.select(r1.eid)
    order_a.select(r3.eid)
    order_a.update(r1.eid, value='W')
    order_a.delete(r3.eid)

    order_b = bomd.correction_order()
    order_b.select(r2.eid)
    order_b.update(r2.eid, value='Z')
    order_b.insert_before(r2.eid, '甲', 'Z')

    # concurrent edits while both orders are still open
    removed = bomd.reverse.poplast('X')
    assert removed == '乙'
    assert r3.eid not in bomd._emap
    assert bomd.entry_ids() == [r1.eid, r2.eid, r4.eid]
    r5 = bomd.forward.add('乙', 'X')

    # order A must fail atomically: r3 is stale, W never lands anywhere
    with pytest.raises(CorrectionError) as excinfo:
        order_a.commit()
    assert excinfo.value.entry_id == r3.eid
    assert bomd.entry_ids() == [r1.eid, r2.eid, r4.eid, r5.eid]
    assert 'W' not in bomd.reverse
    assert bomd.entry(r1.eid).value == 'X'
    assert _pairs(bomd.iterentries()) == [
        ('甲', 'X'), ('乙', 'X'), ('乙', 'Y'), ('乙', 'X')]

    # order B only references r2, which is untouched: it commits
    new_entries = order_b.commit()
    assert len(new_entries) == 1
    new_entry = new_entries[0]
    assert new_entry.pair() == ('甲', 'Z')

    assert _pairs(bomd.iterentries()) == [
        ('甲', 'X'), ('甲', 'Z'), ('乙', 'Z'), ('乙', 'Y'), ('乙', 'X')]
    assert bomd.entry_ids() == [
        r1.eid, new_entry.eid, r2.eid, r4.eid, r5.eid]

    # code-side lookup of Z, in display order, last one is r2
    z_entries = bomd.reverse.iterentries('Z')
    assert [(entry.key, entry.eid) for entry in z_entries] == [
        ('甲', new_entry.eid), ('乙', r2.eid)]
    assert bomd.reverse.getlist('Z') == ['甲', '乙']
    assert bomd._rmap['Z'][2].eid == r2.eid

    # alias-side lookup under 乙: Z, Y, X with the matching ids
    assert bomd.forward.getlist('乙') == ['Z', 'Y', 'X']
    assert bomd.forward.entry_ids('乙') == [r2.eid, r4.eid, r5.eid]


def test_views_share_entries_and_ids():
    bomd = BOMD([('a', 1), ('b', 1), ('b', 2)])
    assert isinstance(bomd.forward, MultiDictSide)
    assert bomd.forward.inv is bomd.reverse
    assert bomd.reverse.inv is bomd.forward

    assert bomd.forward.entry_ids() == bomd.reverse.entry_ids()
    assert bomd.forward.items(multi=True) == [('a', 1), ('b', 1), ('b', 2)]
    assert bomd.reverse.items(multi=True) == [(1, 'a'), (1, 'b'), (2, 'b')]

    # write through the reverse side, read through the forward side
    added = bomd.reverse.add(2, 'c')
    assert isinstance(added, RelationEntry)
    assert bomd.forward.getlist('c') == [2]
    assert added.eid in bomd.forward.entry_ids('c')
    assert bomd.forward.entry_ids() == bomd.reverse.entry_ids()


def test_entry_id_not_reused():
    bomd = BOMD()
    first = bomd.add('a', 1)
    second = bomd.add('a', 1)
    bomd.forward.poplast('a')
    assert bomd.entry_ids() == [first.eid]
    bomd.forward.poplast('a')
    again = bomd.add('a', 1)
    assert again.eid > second.eid
    assert again.eid not in (first.eid, second.eid)
    assert bomd.entry_ids() == [again.eid]


def test_poplast_versus_popall():
    bomd = BOMD([('a', 1), ('a', 2), ('a', 3), ('b', 9)])
    # last entry only, judged by current display order
    assert bomd.forward.poplast('a') == 3
    assert bomd.forward.getlist('a') == [1, 2]
    assert bomd.reverse.getlist(3) == []

    # whole side of the key
    assert bomd.forward.popall('a') == [1, 2]
    assert 'a' not in bomd.forward
    assert bomd.forward.entry_ids() == [4]

    # reverse side gets the same distinction
    bomd.reverse.add(9, 'c')
    assert bomd.reverse.getlist(9) == ['b', 'c']
    assert bomd.reverse.poplast(9) == 'c'
    assert bomd.reverse.getlist(9) == ['b']
    assert bomd.reverse.popall(9) == ['b']
    assert 9 not in bomd.reverse
    assert not bomd

    # poplast with no key removes the global tail
    bomd.add('b', 9)
    assert bomd.forward.poplast() == 9
    assert not bomd


def test_poplast_missing_key():
    bomd = BOMD([('a', 1)])
    with pytest.raises(KeyError):
        bomd.forward.poplast('missing')
    assert bomd.forward.poplast('missing', 'default') == 'default'
    with pytest.raises(KeyError):
        BOMD().forward.poplast()


def test_setitem_replaces_bucket_and_syncs_reverse():
    bomd = BOMD([('a', 1), ('a', 2), ('b', 3)])
    bomd.forward['a'] = 5
    assert bomd.forward.getlist('a') == [5]
    assert bomd.reverse.getlist(1) == []
    assert bomd.reverse.getlist(2) == []
    assert bomd.reverse.getlist(5) == ['a']
    del bomd.forward['b']
    assert 3 not in bomd.reverse
    assert bomd.entry_ids() == bomd.forward.entry_ids()


def test_in_place_update_keeps_position():
    bomd = BOMD([('a', 1), ('b', 2), ('c', 3)])
    target = bomd.entry(2)
    order = bomd.correction_order()
    order.select(2)
    order.update(2, key='B', value='TWO')
    order.commit()

    assert bomd.entry_ids() == [1, 2, 3]
    updated = bomd.entry(2)
    assert updated is target
    assert updated.pair() == ('B', 'TWO')
    assert _pairs(bomd.iterentries()) == [('a', 1), ('B', 'TWO'), ('c', 3)]
    assert bomd.reverse.getlist('TWO') == ['B']
    assert bomd.forward.getlist('b') == []


def test_insert_before_anchoring():
    bomd = BOMD([('a', 1), ('b', 2)])
    order = bomd.correction_order()
    order.select(2)
    order.insert_before(2, 'z', 9)
    new_entries = order.commit()
    assert _pairs(bomd.iterentries()) == [('a', 1), ('z', 9), ('b', 2)]
    assert new_entries[0].eid == 3
    # the inserted entry is the head of both buckets it joined
    assert bomd._fmap['z'][1].eid == 3
    assert bomd._rmap[9][1].eid == 3


def test_failed_commit_is_atomic():
    bomd = BOMD([('a', 1), ('b', 2)])
    before = _pairs(bomd.iterentries())
    order = bomd.correction_order()
    order.select(1)
    order.select(2)
    order.update(1, value=['unhashable'])
    order.delete(2)
    with pytest.raises(CorrectionError) as excinfo:
        order.commit()
    assert excinfo.value.entry_id == 1
    assert _pairs(bomd.iterentries()) == before
    assert bomd.forward.items(multi=True) == before
    assert bomd.reverse.items(multi=True) == [(1, 'a'), (2, 'b')]
    assert len(order) == 2  # the order is still open for correction


def test_stale_reference_rejected_but_other_changes_allowed():
    bomd = BOMD([('a', 1), ('b', 2), ('c', 3)])
    order = bomd.correction_order()
    order.select(1)
    order.update(1, value=9)

    # an unrelated entry changing out from under the order is fine
    bomd.forward.poplast('b')
    assert 2 not in bomd._emap
    replacement = bomd.add('b', 2)  # new id, even though the pair is identical
    assert replacement.eid != 2
    assert bomd.entry(replacement.eid).pair() == ('b', 2)

    # but touching the referenced entry invalidates it
    bomd.forward.poplast('a')
    bomd.add('a', 1)  # new entry, new id, same relationship text
    with pytest.raises(CorrectionError) as excinfo:
        order.commit()
    assert excinfo.value.entry_id == 1
    assert bomd.forward.getlist('a') == [1]  # the staged value 9 never landed


def test_deleted_entry_reference_rejected():
    bomd = BOMD([('a', 1), ('b', 2)])
    order = bomd.correction_order()
    order.select(1)
    order.delete(1)
    bomd.forward.popall('a')
    with pytest.raises(CorrectionError):
        order.commit()
    assert bomd.forward.getlist('a') == []


def test_anchor_deleted_in_same_order_rejected():
    bomd = BOMD([('a', 1), ('b', 2)])
    order = bomd.correction_order()
    order.select(2)
    order.delete(2)
    order.insert_before(2, 'z', 9)
    with pytest.raises(CorrectionError):
        order.commit()
    assert _pairs(bomd.iterentries()) == [('a', 1), ('b', 2)]


def test_unselected_reference_rejected():
    bomd = BOMD([('a', 1)])
    order = bomd.correction_order()
    order.delete(1)
    with pytest.raises(CorrectionError) as excinfo:
        order.commit()
    assert excinfo.value.entry_id == 1
    assert bomd.entry_ids() == [1]


def test_select_unknown_entry():
    bomd = BOMD()
    with pytest.raises(KeyError):
        bomd.correction_order().select(99)


def test_multiple_problems_all_reported():
    bomd = BOMD([('a', 1), ('b', 2), ('c', 3)])
    order = bomd.correction_order()
    order.select(1)
    order.select(2)
    order.update(1, value=['bad'])
    order.update(2, value=['also-bad'])
    with pytest.raises(CorrectionError) as excinfo:
        order.commit()
    problem_ids = {eid for _, eid, _, _ in excinfo.value.problems}
    assert problem_ids == {1, 2}
    assert {reason for _, _, reason, _ in excinfo.value.problems} == {'unhashable'}
    # nothing was applied
    assert bomd.entry(1).value == 1 and bomd.entry(2).value == 2


def test_two_inserts_before_same_anchor_keep_order():
    bomd = BOMD([('a', 1), ('b', 2)])
    order = bomd.correction_order()
    order.select(2)
    order.insert_before(2, 'x', 1)
    order.insert_before(2, 'y', 1)
    order.commit()
    assert _pairs(bomd.iterentries()) == [
        ('a', 1), ('x', 1), ('y', 1), ('b', 2)]
    # midpoint labels stay strictly ordered in both new buckets
    labels = [entry.label for entry in bomd.reverse.iterentries(1)]
    assert labels == sorted(labels) and len(set(labels)) == 3


def test_update_with_identical_value_does_not_invalidate():
    bomd = BOMD([('a', 1)])
    order = bomd.correction_order()
    order.select(1)
    order.update(1, key='a', value=1)  # no actual change
    order.commit()
    assert bomd.entry(1).pair() == ('a', 1)


def test_duplicate_edit_conflict():
    bomd = BOMD([('a', 1), ('b', 2)])
    order = bomd.correction_order()
    order.select(1)
    order.update(1, value=8)
    order.delete(1)
    with pytest.raises(CorrectionError):
        order.commit()
    assert bomd.entry(1).value == 1


def test_pagination_is_range_walk():
    bomd = BOMD(('k', index) for index in range(100))
    page = bomd.forward.entries('k', offset=10, limit=5)
    assert [entry.value for entry in page] == [10, 11, 12, 13, 14]
    assert [entry.eid for entry in page] == [11, 12, 13, 14, 15]

    tail_page = bomd.entries(limit=3)
    assert [entry.eid for entry in tail_page] == [1, 2, 3]
    assert bomd.entries(offset=98) == [bomd.entry(99), bomd.entry(100)]
    assert bomd.entries(offset=500) == []


def test_to_omd_is_independent():
    bomd = BOMD([('a', 1), ('b', 1), ('b', 2)])
    forward_omd = bomd.forward.to_omd()
    reverse_omd = bomd.reverse.to_omd()
    assert isinstance(forward_omd, OMD)
    assert forward_omd.items(multi=True) == [('a', 1), ('b', 1), ('b', 2)]
    assert reverse_omd.items(multi=True) == [(1, 'a'), (1, 'b'), (2, 'b')]

    forward_omd.add('a', 9)
    assert bomd.forward.getlist('a') == [1]


def test_plain_omd_and_inverted_unchanged():
    omd = OMD([('a', 1), ('b', 1), ('b', 2)])
    inverted = omd.inverted()
    assert isinstance(inverted, OMD)
    assert inverted.items(multi=True) == [(1, 'a'), (1, 'b'), (2, 'b')]
    inverted.add(2, 'c')
    assert omd.getlist('b') == [1, 2]  # inverted() stays an independent copy
    omd.add('a', 3)
    assert inverted.getlist(3) == []


def test_no_bucket_or_table_scan_for_small_edits():
    bomd = BOMD()
    watched = []
    original_iter = BiDirectionalOrderedMultiDict._treap_iter

    def counting_iter(root, fields):
        for node in original_iter(root, fields):
            watched.append(node.eid)
            yield node

    hot_entries = [bomd.add('HOT', index) for index in range(20000)]
    for index in range(30000):
        bomd.add('cold%05d' % index, 'SHARED')

    BiDirectionalOrderedMultiDict._treap_iter = staticmethod(counting_iter)
    try:
        # removing the last entry on either hot side walks no treap at all
        watched.clear()
        bomd.forward.poplast('HOT')
        bomd.reverse.poplast('SHARED')
        assert watched == []

        # a small correction order never traverses a bucket or the table
        watched.clear()
        picked = [hot_entries[0], hot_entries[123], bomd.entry(20001)]
        order = bomd.correction_order()
        for entry in picked:
            order.select(entry.eid)
        order.update(picked[0].eid, value='MOVED')
        order.delete(picked[1].eid)
        order.insert_before(picked[2].eid, 'HOT', 777)
        order.commit()
        assert watched == []

        # browsing pulls only the requested range, not the whole 20k bucket
        watched.clear()
        page = bomd.forward.entries('HOT', offset=100, limit=10)
        assert len(page) == 10
        assert len(watched) == 110
    finally:
        BiDirectionalOrderedMultiDict._treap_iter = staticmethod(original_iter)


def test_randomized_invariants():
    rng = random.Random(20261130)
    bomd = BOMD()
    ref = []  # (eid, key, value)
    keys = ['k%d' % i for i in range(8)]
    values = ['v%d' % i for i in range(6)]

    def random_pair():
        return rng.choice(keys), rng.choice(values)

    for step in range(3000):
        action = rng.randrange(8)
        if action < 3 or not ref:
            key, value = random_pair()
            entry = bomd.add(key, value)
            ref.append((entry.eid, key, value))
        elif action == 3:
            eid, key, value = ref[rng.randrange(len(ref))]
            popped = bomd.forward.poplast(key)
            # poplast removes the current tail under that key; mirror that
            tail = max(i for i, item in enumerate(ref) if item[1] == key)
            assert popped == ref[tail][2]
            ref.pop(tail)
        elif action == 4:
            eid, key, value = rng.choice(ref)
            bomd.forward.popall(key)
            ref = [item for item in ref if item[1] != key]
        elif action == 5:
            eid, key, value = rng.choice(ref)
            popped = bomd.reverse.poplast(value)
            tail = max(i for i, item in enumerate(ref) if item[2] == value)
            assert popped == ref[tail][1]
            ref.pop(tail)
        else:
            chosen = rng.sample(ref, rng.randrange(1, min(4, len(ref)) + 1))
            snapshots = {eid: (key, value) for eid, key, value in chosen}
            order = bomd.correction_order()
            for eid, _, _ in chosen:
                order.select(eid)

            plan = []
            for eid, key, value in chosen:
                kind = rng.randrange(3)
                if kind == 0:
                    order.delete(eid)
                    plan.append(('delete', eid))
                elif kind == 1:
                    new_key = rng.choice(keys)
                    new_value = rng.choice(values)
                    order.update(eid, new_key, new_value)
                    plan.append(('update', eid, new_key, new_value))
                else:
                    new_key, new_value = random_pair()
                    order.insert_before(eid, new_key, new_value)
                    plan.append(('insert', eid, new_key, new_value))

            # optional concurrent churn before commit
            interference = rng.randrange(3)
            if interference == 0:
                # re-enter the current tail under a key, unless it is selected
                tail_indices = {}
                for index, item in enumerate(ref):
                    tail_indices[item[1]] = index
                candidates = [index for index in tail_indices.values()
                              if ref[index][0] not in snapshots]
                if candidates:
                    index = rng.choice(candidates)
                    _, key, value = ref.pop(index)
                    bomd.forward.poplast(key)
                    new_entry = bomd.add(key, value)
                    ref.append((new_entry.eid, key, value))
            elif interference == 1:
                # churn a selected entry itself when it is its key's tail
                eid, key, value = chosen[rng.randrange(len(chosen))]
                tail_index = max(i for i, item in enumerate(ref)
                                 if item[1] == key)
                if ref[tail_index][0] == eid:
                    ref.pop(tail_index)
                    bomd.forward.poplast(key)
                    new_entry = bomd.add(key, value)
                    ref.append((new_entry.eid, key, value))

            current = {eid: (k, v) for eid, k, v in ref}
            stale = any(current.get(eid) != pair
                        for eid, pair in snapshots.items())
            deleted = {op[1] for op in plan if op[0] == 'delete'}
            anchor_bad = any(op[1] in deleted for op in plan
                             if op[0] == 'insert')
            if stale or anchor_bad:
                with pytest.raises(CorrectionError):
                    order.commit()
            else:
                created = order.commit()
                created_iter = iter(created)
                for op in plan:
                    if op[0] == 'delete':
                        ref = [item for item in ref if item[0] != op[1]]
                    elif op[0] == 'update':
                        _, eid, new_key, new_value = op
                        ref = [(eid, new_key, new_value)
                               if item[0] == eid else item for item in ref]
                    else:
                        _, anchor_eid, new_key, new_value = op
                        anchor_index = next(
                            i for i, item in enumerate(ref)
                            if item[0] == anchor_eid)
                        new_eid = next(created_iter).eid
                        ref.insert(anchor_index,
                                   (new_eid, new_key, new_value))
                assert list(created_iter) == []
        _assert_invariants(bomd, ref)


def test_repr_and_contains():
    bomd = BOMD([('a', 1), ('b', 2)])
    assert repr(bomd) == (
        "BiDirectionalOrderedMultiDict([('a', 1), ('b', 2)])")
    assert ('a', 1) in bomd
    assert ('a', 2) not in bomd
    assert bool(bomd) and not bool(BOMD())
    assert repr(bomd.entry(1)).startswith('RelationEntry(')


def test_clear_keeps_id_counter():
    bomd = BOMD([('a', 1), ('b', 2)])
    bomd.clear()
    assert not bomd
    entry = bomd.add('a', 1)
    assert entry.eid == 3


def test_side_clear_and_reverse_setitem():
    bomd = BOMD([('a', 1), ('b', 1), ('b', 2)])
    bomd.reverse[1] = 'z'
    assert bomd.reverse.getlist(1) == ['z']
    assert bomd.forward.getlist('z') == [1]
    assert bomd.forward.getlist('a') == []
    assert bomd.forward.getlist('b') == [2]

    del bomd.reverse[2]
    assert bomd.forward.getlist('b') == []

    bomd.forward.clear()
    assert not bomd and not bomd.reverse
    assert bomd.forward.entry_ids() == bomd.reverse.entry_ids() == []
