# BSD 3-Clause License; see https://github.com/scikit-hep/awkward/blob/main/LICENSE

import numpy as np
import pytest

import awkward as ak


def _shared_alias_array():
    leaf = np.array([10, 20, 30, 40], dtype=np.int64)
    content = ak.contents.NumpyArray(leaf)
    index = ak.index.Index64(np.array([0, 1, 2, 0, 2, 1], dtype=np.int64))
    internal = ak.contents.IndexedArray(index, content)
    first = ak.contents.ListOffsetArray(
        ak.index.Index64(np.array([0, 3], dtype=np.int64)), internal
    )
    second = ak.contents.ListOffsetArray(
        ak.index.Index64(np.array([0, 3], dtype=np.int64)), internal
    )
    layout = ak.contents.RecordArray([first, second], ["a", "b"])
    return ak.Array(layout)


def test_edit_one_alias_leaves_the_other_alone():
    array = _shared_alias_array()
    form, length, container = ak.to_buffers(array)

    patch = ak.patch_buffers(
        form,
        length,
        container,
        {("a", 0, 1): 999},
        protect=[("b", 0, 1)],
    )

    patched = patch.apply(container)
    assert ak.to_list(patched) == [
        {"a": [10, 999, 30], "b": [10, 20, 30]},
    ]
    assert ak.to_list(array) == [
        {"a": [10, 20, 30], "b": [10, 20, 30]},
    ]

    # Only one value was appended, and only one selector entry was rewritten.
    assert patch.appended_nbytes == np.dtype(np.int64).itemsize
    assert sum(len(edit.positions) for edit in patch.indexes) == 1
    assert not np.shares_memory(
        np.asarray(patched.layout.content("b").content.content.data),
        np.asarray(patch.appended[0].values),
    )


def test_protected_alias_is_rejected_even_when_values_match():
    array = _shared_alias_array()
    form, length, container = ak.to_buffers(array)

    with pytest.raises(ValueError, match="protected logical position"):
        ak.patch_buffers(
            form,
            length,
            container,
            {("a", 0, 0): 7, ("b", 0, 0): 7},
            protect=[("b", 0, 0)],
        )


def test_same_new_value_on_two_paths_shares_one_appended_slot():
    leaf = ak.contents.NumpyArray(np.array([5, 6, 7], dtype=np.int64))
    shared_index = ak.index.Index64(np.array([0, 1, 2], dtype=np.int64))
    first = ak.contents.IndexedArray(shared_index, leaf)
    second = ak.contents.IndexedArray(shared_index, leaf)
    layout = ak.contents.RecordArray([first, second], ["a", "b"])
    array = ak.Array(layout)

    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(
        form,
        length,
        container,
        {("a", 1): 60, ("b", 1): 60},
    )

    assert len(patch.appended) == 1
    assert patch.appended_nbytes == np.dtype(np.int64).itemsize
    assert ak.to_list(patch.apply(container)) == [
        {"a": 5, "b": 5},
        {"a": 60, "b": 60},
        {"a": 7, "b": 7},
    ]


def test_equal_values_in_different_union_branches_do_not_share():
    left = ak.contents.NumpyArray(np.array([0], dtype=np.int64))
    right = ak.contents.NumpyArray(np.array([0], dtype=np.int64))
    layout = ak.contents.UnionArray(
        ak.index.Index8(np.array([0, 1], dtype=np.int8)),
        ak.index.Index64(np.array([0, 0], dtype=np.int64)),
        [left, right],
    )
    array = ak.Array(layout)

    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(form, length, container, {(0,): 9, (1,): 9})

    # Both edits land in distinct leaves, so neither can borrow the other's
    # appended slot even though the numeric value is the same.
    assert len(patch.appended) == 2
    assert patch.appended_nbytes == 2 * np.dtype(np.int64).itemsize
    assert ak.to_list(patch.apply(container)) == [9, 9]


def test_same_union_branch_shares_one_slot():
    shared = ak.contents.NumpyArray(np.array([0], dtype=np.int64))
    other = ak.contents.NumpyArray(np.array([0], dtype=np.int64))
    layout = ak.contents.UnionArray(
        ak.index.Index8(np.array([1, 1], dtype=np.int8)),
        ak.index.Index64(np.array([0, 0], dtype=np.int64)),
        [other, shared],
    )
    array = ak.Array(layout)

    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(form, length, container, {(0,): 8, (1,): 8})

    assert len(patch.appended) == 1
    assert ak.to_list(patch.apply(container)) == [8, 8]


def test_missing_option_gets_a_value_without_turning_existing_zeros_missing():
    array = ak.contents.IndexedOptionArray(
        ak.index.Index64(np.array([0, -1, 1], dtype=np.int64)),
        ak.contents.NumpyArray(np.array([0, 3], dtype=np.int64)),
    )
    highlevel = ak.Array(array)
    assert ak.to_list(highlevel) == [0, None, 3]

    form, length, container = ak.to_buffers(highlevel)
    patch = ak.patch_buffers(form, length, container, {(1,): 0})

    # The option is filled through its index; no content slot that already
    # existed is re-read as missing.
    assert patch.apply(container).to_list() == [0, 0, 3]
    assert ak.to_list(highlevel) == [0, None, 3]


def test_ordinary_buffer_keeps_unedited_bytes_in_both_versions():
    array = ak.Array([[1, 2], [3, 4]])
    form, length, container = ak.to_buffers(array)
    original_data = np.asarray(container["node1-data"]).copy()

    patch = ak.patch_buffers(form, length, container, {(0, 1): 88})

    assert patch.apply(container).to_list() == [[1, 88], [3, 4]]
    assert ak.to_list(array) == [[1, 2], [3, 4]]

    # The original buffer is untouched, and the retained range excludes only
    # the edited item.
    assert np.array_equal(container["node1-data"], original_data)
    start = 1 * np.dtype(np.int64).itemsize
    stop = start + np.dtype(np.int64).itemsize
    assert patch.retained["node1-data"] == ((0, start), (stop, original_data.nbytes))
    offsets_nbytes = np.asarray(container["node0-offsets"]).nbytes
    assert patch.retained_nbytes == offsets_nbytes + original_data.nbytes - (
        stop - start
    )


def test_patch_does_not_flatten_lists_into_one_reencoded_buffer():
    array = _shared_alias_array()
    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(form, length, container, {("a", 0, 1): 999})

    # Appending to the shared leaf keeps the two list structures separate;
    # there is no flattened replacement buffer in the patch.
    assert len(patch.replaced) == 0
    assert patch.appended_nbytes == np.dtype(np.int64).itemsize
    assert set(patch.retained).issubset(container.keys())


def test_patch_is_usable_directly_as_the_container():
    array = ak.Array([[1, 2], [3]])
    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(form, length, container, {(0, 1): 9})

    assert ak.from_buffers(form, length, patch).to_list() == [[1, 9], [3]]
    assert ak.from_buffers(form, length, container).to_list() == [[1, 2], [3]]
    assert form is patch.patched_form


def test_indexed_list_alias_edits_only_one_branch():
    inner = ak.contents.ListOffsetArray(
        ak.index.Index64(np.array([0, 2, 4], dtype=np.int64)),
        ak.contents.NumpyArray(np.array([10, 11, 20, 21], dtype=np.int64)),
    )
    shared_index = ak.index.Index64(np.array([0, 1], dtype=np.int64))
    first = ak.contents.IndexedArray(shared_index, inner)
    second = ak.contents.IndexedArray(shared_index, inner)
    layout = ak.contents.RecordArray([first, second], ["a", "b"])
    array = ak.Array(layout)

    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(
        form, length, container, {("a", 0, 1): 99}, protect=[("b", 0, 1)]
    )

    assert ak.to_list(patch.apply(container))[0] == {"a": [10, 99], "b": [10, 11]}


def test_masked_out_position_is_not_silently_ignored():
    layout = ak.contents.ByteMaskedArray(
        ak.index.Index8(np.array([1, 0, 1], dtype=np.int8)),
        ak.contents.NumpyArray(np.array([1, 2, 3], dtype=np.int64)),
        valid_when=True,
    )
    array = ak.Array(layout)
    form, length, container = ak.to_buffers(array)

    with pytest.raises(ValueError, match="masked out"):
        ak.patch_buffers(form, length, container, {(1,): 5})


def test_no_edit_patch_preserves_every_original_byte():
    array = ak.Array([[1, 2], [3]])
    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(form, length, container, {})

    assert patch.appended == ()
    assert patch.indexes == ()
    assert patch.replaced == ()
    assert patch.retained_nbytes == sum(
        np.asarray(value).nbytes for value in container.values()
    )


def test_patched_alias_keys_keep_sharing_one_buffer():
    leaf = ak.contents.NumpyArray(np.array([5, 6], dtype=np.int64))
    index = ak.index.Index64(np.array([0, 1], dtype=np.int64))
    first = ak.contents.IndexedArray(index, leaf)
    second = ak.contents.IndexedArray(index, leaf)
    layout = ak.contents.RecordArray([first, second], ["x", "y"])
    array = ak.Array(layout)

    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(form, length, container, {("x", 1): 9})
    out = patch.container(container)

    assert out["node2-data"] is out["node4-data"]
    assert np.shares_memory(out["node2-data"], out["node4-data"])


def test_multiple_copy_on_write_edits_accumulate():
    array = ak.Array([[1, 2], [3, 4]])
    form, length, container = ak.to_buffers(array)
    patch = ak.patch_buffers(form, length, container, {(0, 0): 10, (1, 1): 20})

    assert patch.apply(container).to_list() == [[10, 2], [3, 20]]
    (replaced,) = patch.replaced
    assert replaced.changed_bytes == ((0, 8), (24, 32))
