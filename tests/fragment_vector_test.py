"""
Tests for assembling new PVector versions from contiguous fragments of
already stored PVectors.

The central scenario mirrors the inventory re-archiving flow: an old table of
200 rows is reordered through four half-open fragments (the source is read
twice), one duplicate position is marked as a loss, and two boundary items are
then corrected through the standard evolver.
"""

import time
from collections.abc import Sequence

import pytest

from pyrsistent import (
    PVector,
    Fragment,
    PFragmentVector,
    FragmentedPVector,
    PVectorView,
    pvector,
    pconcat,
    pvector_from_fragments,
    pfragments,
    pvector_fragments,
    concat_fragments,
    assemble_pvector,
    assemble,
    build_pvector_from_fragments,
    reassemble_pvector,
    pvector_concat,
    pvector_view,
    fragment,
    ny,
)
from pyrsistent._pvector import PythonPVector


FRAGMENT_SPECS = [(63, 129), (0, 63), (63, 65), (129, 200)]


@pytest.fixture
def old_table():
    return pvector(range(200))


@pytest.fixture
def reissued(old_table):
    return pvector_from_fragments(_specs_with_source(old_table))


def _specs_with_source(old_table):
    return [(old_table, start, stop) for start, stop in FRAGMENT_SPECS]


def test_reissue_layout_matches_receipt_order(reissued):
    assert len(reissued) == 202
    assert reissued[0] == 63
    assert reissued[129] == 63
    assert reissued[65] == 128          # last item of the front fragment
    assert reissued[66] == 0
    assert reissued[128] == 62
    assert reissued[130] == 64
    assert reissued[131] == 129        # first item of the back fragment
    assert reissued[201] == 199

    expected = (list(range(63, 129)) + list(range(0, 63))
                + list(range(63, 65)) + list(range(129, 200)))
    assert reissued.tolist() == expected
    assert list(reissued) == expected


def test_duplicate_source_fragments_are_independent_positions(old_table, reissued):
    assert reissued[0] is old_table[63] or reissued[0] == old_table[63]
    assert reissued[129] == old_table[63]
    assert reissued.segments[0].source is old_table
    assert reissued.segments[2].source is old_table
    assert reissued.segments[0].start == 63
    assert reissued.segments[0].stop == 129
    assert reissued.segments[2].start == 63
    assert reissued.segments[2].stop == 65


def test_marking_first_position_as_loss_is_local(old_table, reissued):
    marked = reissued.set(0, '报损')

    assert marked is not reissued
    assert marked[0] == '报损'
    # The other copy of original row 63 is untouched.
    assert marked[129] == 63
    assert marked[130] == 64
    # The previously issued version and the sealed old archive keep values.
    assert reissued[0] == 63
    assert reissued[129] == 63
    assert old_table[63] == 63
    assert old_table.tolist() == list(range(200))


def test_evolver_edits_front_tail_and_back_head_both_read_ports(old_table, reissued):
    marked = reissued.set(0, '报损')
    evolver = marked.evolver()

    evolver[65] = '前片末项修正'
    evolver[131] = '后片首项修正'

    # Evolver read port: index, negative index, slice and length.
    assert len(evolver) == 202
    assert evolver[0] == '报损'
    assert evolver[65] == '前片末项修正'
    assert evolver[131] == '后片首项修正'
    assert evolver[129] == 63
    assert evolver[-1] == 199
    assert evolver[-2] == 198
    assert evolver[64:67] == [127, '前片末项修正', 0]
    assert evolver[128:132] == [62, 63, 64, '后片首项修正']

    persisted = evolver.persistent()

    # Persisted vector read port: index, slice and length.
    assert isinstance(persisted, PVector)
    assert len(persisted) == 202
    assert persisted[0] == '报损'
    assert persisted[65] == '前片末项修正'
    assert persisted[131] == '后片首项修正'
    assert persisted[129] == 63
    assert persisted[130] == 64
    assert persisted[64:67] == pvector([127, '前片末项修正', 0])
    assert persisted[128:132] == [62, 63, 64, '后片首项修正']
    assert persisted[0:2] == ['报损', 64]
    assert persisted[-3:] == [197, 198, 199]

    expected = (['报损'] + list(range(64, 128)) + ['前片末项修正']
                + list(range(0, 63)) + [63, 64] + ['后片首项修正']
                + list(range(130, 200)))
    assert persisted == pvector(expected)
    assert persisted.tolist() == expected

    # Evolver stays usable and persistent() is idempotent.
    assert evolver.persistent() is persisted

    # Old archive content and positions remain verifiable.
    assert old_table[0] == 0
    assert old_table[63] == 63
    assert old_table[129] == 129
    assert old_table[199] == 199
    assert old_table.tolist() == list(range(200))

    # Intermediate versions were not mutated by the evolver.
    assert marked[0] == '报损'
    assert marked[65] == 128
    assert marked[131] == 129
    assert reissued[0] == 63
    assert reissued[65] == 128
    assert reissued[131] == 129


@pytest.mark.parametrize('factory', [
    pvector_from_fragments,
    pconcat,
    pfragments,
    pvector_fragments,
    concat_fragments,
    assemble_pvector,
    pvector_concat,
])
def test_factory_aliases_and_spec_forms_match(old_table, reissued, factory):
    specs = _specs_with_source(old_table)

    assert factory(specs) == reissued
    assert factory(*specs) == reissued
    assert factory(
        Fragment(old_table, 63, 129),
        Fragment(old_table, 0, 63),
        Fragment(old_table, 63, 65),
        Fragment(old_table, 129, 200)) == reissued
    assert factory([
        fragment(old_table, 63, 129),
        fragment(old_table, 0, 63),
        fragment(old_table, 63, 65),
        fragment(old_table, 129, 200),
    ]) == reissued
    assert factory(
        (old_table, slice(63, 129)),
        (old_table, slice(0, 63)),
        (old_table, slice(63, 65)),
        (old_table, slice(129, 200))) == reissued


def test_vector_methods_build_single_fragment_views(old_table):
    view = old_table.slice_view(63, 129)
    assert isinstance(view, PFragmentVector)
    assert len(view) == 66
    assert view[0] == 63
    assert view[-1] == 128
    assert view.tolist() == list(range(63, 129))
    assert old_table.fragment(63, 129).get(0) == 63
    assert old_table.subvector(0, 3).tolist() == [0, 1, 2]
    assert old_table.view(197, 200).tolist() == [197, 198, 199]


def test_reorder_method_and_view_aliases(old_table, reissued):
    ranges = [(63, 129), (0, 63), (63, 65), (129, 200)]
    reordered = old_table.reorder(ranges)
    assert reordered == reissued
    assert isinstance(reordered, FragmentedPVector)
    assert FragmentedPVector is PFragmentVector
    assert PVectorView is PFragmentVector

    with_new_rows = old_table.reorder(ranges, extra_rows=[9001, 9002])
    assert len(with_new_rows) == 204
    assert with_new_rows[-2:] == [9001, 9002]

    view = pvector_view(old_table, 63, 65)
    assert isinstance(view, PFragmentVector)
    assert view.tolist() == [63, 64]

    assert assemble is pvector_from_fragments
    assert build_pvector_from_fragments is pvector_from_fragments
    assert reassemble_pvector is pvector_from_fragments
    assert pvector_view(old_table).tolist() == list(range(200))


def test_slicing_assembled_vector_keeps_fragment_sharing(reissued):
    assert reissued[:] is reissued

    middle = reissued[60:70]
    assert isinstance(middle, PFragmentVector)
    assert len(middle) == 10
    assert middle.tolist() == list(range(123, 129)) + [0, 1, 2, 3]
    # The slice crosses the boundary between the first and second fragment.
    assert len(middle.segments) == 2
    assert middle.segments[0].source is reissued.segments[0].source
    assert middle.segments[1].source is reissued.segments[1].source

    single = reissued[129:130]
    assert len(single.segments) == 1
    assert single[0] == 63

    reversed_slice = reissued[10:5:-1]
    assert reversed_slice == pvector([73, 72, 71, 70, 69])
    assert reversed_slice.tolist() == reissued.tolist()[10:5:-1]


def test_negative_and_out_of_range_indexes(reissued):
    assert reissued[-1] == 199
    assert reissued[-202] == 63
    with pytest.raises(IndexError):
        reissued[202]
    with pytest.raises(IndexError):
        reissued[-203]
    with pytest.raises(TypeError):
        reissued[1.5]


def test_invalid_fragment_bounds(old_table):
    with pytest.raises(IndexError):
        Fragment(old_table, 10, 201)
    with pytest.raises(IndexError):
        Fragment(old_table, 129, 63)
    with pytest.raises(IndexError):
        Fragment(old_table, -1, 10)


def test_trailing_new_records_after_slicing(old_table, reissued):
    specs = _specs_with_source(old_table)

    assembled = pvector_from_fragments(specs, [1001, 1002, 1003])
    assert len(assembled) == 205
    assert assembled[202] == 1001
    assert assembled[-3:] == [1001, 1002, 1003]
    assert assembled.segments[-1]._values == (1001, 1002, 1003)

    extended = reissued.extend([1001, 1002])
    assert len(extended) == 204
    assert extended[-2:] == [1001, 1002]
    assert reissued[-1] == 199

    appended = reissued.append(42)
    assert appended[-1] == 42
    assert len(appended) == 203
    assert reissued[-1] == 199

    evolver = assembled.evolver()
    evolver.append(2004)
    evolver.extend([2005, 2006])
    persisted = evolver.persistent()
    assert len(persisted) == 208
    assert persisted[-6:] == [1001, 1002, 1003, 2004, 2005, 2006]
    assert assembled[-1] == 1003


def test_equality_hash_repr_and_sequence_protocol(reissued):
    expected_list = reissued.tolist()
    assert reissued == expected_list
    assert expected_list == reissued
    assert reissued == pvector(expected_list)
    assert reissued != pvector(expected_list[:-1])
    assert hash(reissued) == hash(pvector(expected_list))
    assert repr(reissued) == 'pvector({0})'.format(expected_list)
    assert len(list(reversed(reissued))) == 202
    assert 63 in reissued
    assert 999 not in reissued
    assert isinstance(reissued, Sequence)
    assert isinstance(reissued, PVector)


def test_mset_and_transform_use_evolver(reissued):
    updated = reissued.mset(0, 'a', 129, 'b')
    assert updated[0] == 'a'
    assert updated[129] == 'b'
    assert updated[1] == 64
    assert reissued[0] == 63

    doubled = reissued.transform([ny], lambda value: value * 2
                                 if isinstance(value, int) else value)
    assert doubled[0] == 126
    assert doubled[129] == 126
    assert doubled[65] == 256
    assert len(doubled) == 202
    assert reissued[0] == 63


def test_concatenation_and_repetition_share_fragments(old_table, reissued):
    combined = reissued + old_table.slice_view(0, 10)
    assert len(combined) == 212
    assert combined[-10:].tolist() == list(range(10))
    assert combined.segments[-1].source is old_table

    repeated = reissued * 2
    assert len(repeated) == 404
    assert repeated[0] == 63
    assert repeated[202] == 63
    assert repeated[403] == 199
    assert (reissued * 0).tolist() == []


def test_pickle_round_trip(reissued):
    import pickle
    restored = pickle.loads(pickle.dumps(reissued))
    assert restored == reissued


def test_assembly_does_not_materialize_or_copy_large_source():
    size = 400_000
    old = pvector(range(size))

    original_tolist = PythonPVector.tolist
    calls = []

    def guarded_tolist(self):
        calls.append(id(self))
        raise AssertionError('assembly must not call tolist() on a source')

    PythonPVector.tolist = guarded_tolist
    try:
        start = time.perf_counter()
        new = pvector_from_fragments(
            (old, 100, size // 2),
            (old, 0, 100),
            (old, size // 2, size),
        )
        elapsed = time.perf_counter() - start
    finally:
        PythonPVector.tolist = original_tolist

    assert calls == []
    assert elapsed < 2.0
    first_length = size // 2 - 100
    assert len(new) == first_length + 100 + (size - size // 2)
    assert new[0] == 100
    assert new[first_length] == 0
    assert new[-1] == size - 1
    assert new[new.segments[0].length] == 0

    # A point update touches only one fragment/source path.
    marked = new.set(0, -1)
    assert marked[0] == -1
    assert marked[1] == 101
    assert new[0] == 100
    assert old[100] == 100
    assert marked.segments[0].source is not old
    assert marked.segments[1].source is old
    assert marked.segments[2].source is old

    evolver = marked.evolver()
    evolver[len(marked) - 1] = -2
    persisted = evolver.persistent()
    assert persisted[-1] == -2
    assert old[size - 1] == size - 1
