"""Property and unit tests for zfec_patch, checked against the real zfec build."""

import json
import os

import pytest
from hypothesis import given, assume, settings, HealthCheck
from hypothesis import strategies as st

from zfec_patch import (
    Edit,
    InMemoryColdStore,
    SegmentLayout,
    build_patch,
    encoding_matrix,
    gf_mul,
    matrix_matches_zfec,
    prefetch_ranges,
    reencode,
    verify_all_k_subsets,
)


def _padding_payload_positions(layout):
    """Payload offsets that are recorded padding, keyed by systematic share."""
    padding = {share: set() for share in range(layout.m)}
    if layout.data_len == 0:
        for seg in range(layout.num_segments):
            base = seg * layout.block_size
            for block in range(layout.k):
                padding[block].update(
                    range(base, base + layout.block_size))
        return padding
    last_seg = layout.num_segments - 1
    last_seg_real = layout.data_len - last_seg * layout.k * layout.block_size
    base = last_seg * layout.block_size
    for block in range(layout.k):
        real = min(layout.block_size,
                   max(0, last_seg_real - block * layout.block_size))
        padding[block].update(range(base + real,
                                    base + layout.block_size))
    return padding


@st.composite
def cases(draw):
    k = draw(st.integers(1, 6))
    m = draw(st.integers(k, min(k + 4, 8)))
    block_size = draw(st.integers(1, 5))
    nseg = draw(st.integers(1, 3))
    data_len = draw(st.integers(0, nseg * k * block_size))
    data = draw(st.binary(min_size=data_len, max_size=data_len))
    edits, modified = draw(_edits_via_strategy(data))
    return k, m, block_size, data, edits, modified


@st.composite
def _edits_via_strategy(draw, data):
    buf = bytearray(data)
    edits = []
    for _ in range(draw(st.integers(0, 6))):
        if not buf:
            break
        length = draw(st.integers(1, min(3, len(buf))))
        offset = draw(st.integers(0, len(buf) - length))
        old = bytes(buf[offset:offset + length])
        if draw(st.booleans()) and draw(st.integers(0, 3)) == 0:
            new = old
        else:
            new = draw(st.binary(min_size=length, max_size=length))
        edits.append(Edit(offset=offset, old=old, new=new))
        buf[offset:offset + length] = new
    return edits, bytes(buf)


@given(cases())
@settings(max_examples=300, deadline=None,
          suppress_health_check=[HealthCheck.too_slow])
def test_patch_matches_full_reencode_and_every_subset(case):
    k, m, block_size, data, edits, modified = case
    layout = SegmentLayout(k=k, m=m, data_len=len(data), block_size=block_size)
    original_shares = {i: s for i, s in enumerate(reencode(layout, data))}
    store = InMemoryColdStore(original_shares)

    plan = build_patch(layout, edits, store)
    patched = plan.apply(original_shares)
    expected = {i: s for i, s in enumerate(reencode(layout, modified))}
    assert {s: bytes(v) for s, v in patched.items()} == expected

    verify_all_k_subsets(layout, patched, modified)

    padding = _padding_payload_positions(layout)
    share_len = layout.share_payload_len
    for share, reps in plan.replacements.items():
        for rep in reps:
            covered = set(range(rep.start, rep.end))
            assert not (covered & padding[share])
            assert rep.end <= share_len
            assert len(rep.data) == rep.end - rep.start

    # Every cold read is a short range inside one segment (at most one
    # block long); no read spans segments or pulls the whole share object.
    prefetched = prefetch_ranges(layout, edits)
    for share, start, end in store.reads:
        assert end - start <= block_size
        assert start // block_size == (end - 1) // block_size
        assert end <= share_len
        assert any(a <= start and end <= b for a, b in prefetched[share])


@given(st.integers(1, 8), st.integers(1, 8))
@settings(max_examples=80, deadline=None)
def test_matrix_matches_compiled_zfec(k, m):
    assume(k <= m)
    assert matrix_matches_zfec(k, m)
    rows = encoding_matrix(k, m)
    for j in range(k):
        assert rows[j] == [1 if i == j else 0 for i in range(k)]


def test_reverted_edits_produce_no_writes_and_no_reads():
    layout = SegmentLayout(k=3, m=5, data_len=11, block_size=4)
    data = os.urandom(11)
    shares = {i: s for i, s in enumerate(reencode(layout, data))}
    store = InMemoryColdStore(shares)
    edits = [
        Edit(5, data[5:6], b"\xdd"),
        Edit(5, b"\xdd", data[5:6]),
        Edit(9, data[9:10], b"\xee"),
        Edit(9, b"\xee", data[9:10]),
    ]
    plan = build_patch(layout, edits, store)
    assert plan.noop_edit_bytes == 2
    assert all(not reps for reps in plan.replacements.values())
    assert store.reads == []
    assert plan.apply(shares) == {s: bytearray(v) for s, v in shares.items()}


def test_padding_is_never_editable():
    layout = SegmentLayout(k=3, m=5, data_len=11, block_size=4)
    store = InMemoryColdStore(
        {i: s for i, s in enumerate(reencode(layout, b"\x00" * 11))})
    with pytest.raises(IndexError):
        build_patch(layout, [Edit(11, b"\x00", b"\x01")], store)


def test_length_changing_edit_rejected():
    with pytest.raises(ValueError):
        Edit(0, b"ab", b"abc")


def test_chained_old_value_mismatch_rejected():
    layout = SegmentLayout(k=2, m=3, data_len=4, block_size=2)
    data = b"abcd"
    store = InMemoryColdStore(
        {i: s for i, s in enumerate(reencode(layout, data))})
    with pytest.raises(ValueError):
        build_patch(
            layout,
            [Edit(0, b"a", b"z"), Edit(0, b"a", b"y")],
            store)


def test_wrong_audited_bytes_rejected():
    layout = SegmentLayout(k=2, m=3, data_len=4, block_size=2)
    data = b"abcd"
    store = InMemoryColdStore(
        {i: s for i, s in enumerate(reencode(layout, data))})
    with pytest.raises(ValueError):
        build_patch(layout, [Edit(0, b"x", b"z")], store)


def test_multisegment_layout_and_spanning_edit():
    k, m, block_size = 3, 5, 2
    data = bytes(range(1, 13))  # two full segments, 12 = 2*k*block_size
    layout = SegmentLayout(k=k, m=m, data_len=len(data), block_size=block_size)
    assert layout.num_segments == 2
    shares = {i: s for i, s in enumerate(reencode(layout, data))}
    store = InMemoryColdStore(shares)

    edits = [Edit(offset=5, old=data[5:8], new=b"\xf0\xf1\xf2")]
    plan = build_patch(layout, edits, store)
    modified = bytearray(data)
    modified[5:8] = b"\xf0\xf1\xf2"
    modified = bytes(modified)

    patched = plan.apply(shares)
    assert {s: bytes(v) for s, v in patched.items()} == \
        {i: s for i, s in enumerate(reencode(layout, modified))}
    verify_all_k_subsets(layout, patched, modified)

    # all reads stay inside one block-sized range per affected segment
    for share, start, end in store.reads:
        assert end - start <= block_size


def test_combined_deltas_at_shared_parity_position():
    # Two deltas in different data blocks but at the same in-block position
    # must be XOR-merged into a single rewritten parity byte.
    layout = SegmentLayout(k=3, m=5, data_len=12, block_size=4)
    data = bytes(range(12))
    shares = {i: s for i, s in enumerate(reencode(layout, data))}
    store = InMemoryColdStore(shares)
    edits = [
        Edit(offset=0, old=data[0:1], new=b"\x11"),  # block 0 pos 0
        Edit(offset=4, old=data[4:5], new=b"\x22"),  # block 1 pos 0
    ]
    plan = build_patch(layout, edits, store)
    mat = encoding_matrix(3, 5)
    d0 = data[0] ^ 0x11
    d1 = data[4] ^ 0x22
    for parity in (3, 4):
        reps = plan.replacements[parity]
        assert len(reps) == 1
        rep = reps[0]
        assert (rep.start, rep.end) == (0, 1)
        expected = shares[parity][0] ^ gf_mul(mat[parity][0], d0) \
            ^ gf_mul(mat[parity][1], d1)
        assert rep.data[0] == expected


def test_k1_systematic_only_case():
    layout = SegmentLayout(k=1, m=2, data_len=3, block_size=3)
    data = b"abc"
    shares = {i: s for i, s in enumerate(reencode(layout, data))}
    store = InMemoryColdStore(shares)
    plan = build_patch(layout, [Edit(1, b"b", b"Z")], store)
    modified = b"aZc"
    patched = plan.apply(shares)
    verify_all_k_subsets(layout, patched, modified)


def test_prefetch_covers_every_actual_read():
    layout = SegmentLayout(k=3, m=5, data_len=20, block_size=3)
    data = os.urandom(20)
    edits = [Edit(offset=7, old=data[7:10], new=b"\x01\x02\x03"),
             Edit(offset=18, old=data[18:20], new=b"\xaa\xbb")]
    prefetched = prefetch_ranges(layout, edits)
    shares = {i: s for i, s in enumerate(reencode(layout, data))}
    store = InMemoryColdStore(shares)
    build_patch(layout, edits, store)
    for share, start, end in store.reads:
        assert any(a <= start and end <= b for a, b in prefetched[share])


def test_receipt_uses_absolute_offsets_with_share_file_header():
    from zfec.filefec import _build_header

    k, m = 3, 5
    header = _build_header(m, k, pad=1, sh=0)  # 2 bytes for these params
    assert len(header) == 2
    layout = SegmentLayout(k=k, m=m, data_len=11, block_size=4,
                           header_size=len(header))
    data = bytes(range(1, 12))
    full = {i: bytes(header) + s
            for i, s in enumerate(reencode(layout, data))}
    payload_shares = {i: s for i, s in enumerate(reencode(layout, data))}
    store = InMemoryColdStore(payload_shares)

    plan = build_patch(layout, [Edit(3, data[3:4], b"\xa0")], store)
    receipt = json.loads(json.dumps(plan.to_receipt()))
    assert receipt["layout"]["header_size"] == 2
    for entry in receipt["replacements"]:
        assert entry["start"] >= 2
        assert entry["length"] == entry["end"] - entry["start"]
        assert len(bytes.fromhex(entry["hex"])) == entry["length"]

    # Apply using absolute share-file offsets.
    patched = {s: bytearray(v) for s, v in full.items()}
    for entry in receipt["replacements"]:
        share = entry["share"]
        patched[share][entry["start"]:entry["end"]] = \
            bytes.fromhex(entry["hex"])
    modified = bytearray(data)
    modified[3] = 0xa0
    expected = {i: bytes(header) + s
                for i, s in enumerate(reencode(layout, bytes(modified)))}
    assert {s: bytes(v) for s, v in patched.items()} == expected
