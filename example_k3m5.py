"""
Worked example for the k=3, m=5 change order in the task statement.

One segment, three 4-byte data blocks; the last block holds three real bytes
and one recorded padding zero.  The batch contains:
  1. an edit spanning the end of block 0 and the start of block 1;
  2. an edit of the first real byte of block 2;
  3. two related edits, each later reverted to its audited original value
     (net no-op: nothing for the cold store to rewrite).

The receipt is printed as zero-based [start, end) ranges plus new bytes for
every share, then the patched shares are checked against a full re-encode and
decoded with every allowed set of k=3 shares.
"""

from pprint import pprint
import json

from zfec_patch import (
    Edit,
    InMemoryColdStore,
    SegmentLayout,
    build_patch,
    encoding_matrix,
    matrix_matches_zfec,
    reencode,
    verify_all_k_subsets,
)
import zfec_patch as zp


def main() -> None:
    k, m, block_size = 3, 5, 4
    original = bytes([
        10, 20, 30, 40,        # block 0 (share 0)
        50, 60, 70, 80,        # block 1 (share 1)
        90, 100, 110,          # block 2 (share 2), real bytes only
    ])
    assert len(original) == 11
    layout = SegmentLayout(k=k, m=m, data_len=len(original),
                           block_size=block_size)
    print("segments=%d share payload len=%d pad bytes=%d"
          % (layout.num_segments, layout.share_payload_len, layout.pad_len))

    assert matrix_matches_zfec(k, m)
    print("encoding matrix (pure python matches compiled zfec):")
    pprint(encoding_matrix(k, m))

    # Reference shares straight from the compiled zfec extension.
    full_shares = {i: chunk for i, chunk in enumerate(reencode(layout, original))}
    store = InMemoryColdStore(full_shares)

    edits = [
        # 1. spans block 0 tail (offset 3) and block 1 head (offset 4)
        Edit(offset=3, old=bytes([40, 50]), new=bytes([0xA0, 0xB0])),
        # 2. first real byte of block 2 (offset 8); padding at offset 11 stays
        Edit(offset=8, old=bytes([90]), new=bytes([0xC0])),
        # 3. same-batch related edits, both reverted to their originals
        Edit(offset=5, old=bytes([60]), new=bytes([0xDD])),
        Edit(offset=5, old=bytes([0xDD]), new=bytes([60])),
        Edit(offset=9, old=bytes([100]), new=bytes([0xEE])),
        Edit(offset=9, old=bytes([0xEE]), new=bytes([100])),
    ]

    plan = build_patch(layout, edits, store)

    print("\n-- cold-store range reads (share, start, end); no full reads --")
    for read in store.reads:
        print(read)

    print("\n-- replacement receipt per share (zero-based, payload coords) --")
    for share in range(m):
        reps = plan.replacements[share]
        if not reps:
            print("share %d: untouched" % share)
        for rep in reps:
            print("share %d: [%d, %d) -> %s"
                  % (rep.share, rep.start, rep.end, rep.data.hex()))
    print("no-op edit bytes folded back to originals: %d" % plan.noop_edit_bytes)

    # The padding position (block 2, in-block pos 3 -> payload offset 3 of
    # share 2) must never appear in a replacement.
    for rep in plan.replacements[2]:
        assert not (rep.start <= 3 < rep.end)
    assert all(r.start != 3 for r in plan.replacements[2])

    modified = bytearray(original)
    modified[3] = 0xA0
    modified[4] = 0xB0
    modified[8] = 0xC0
    modified = bytes(modified)

    patched = plan.apply(full_shares)
    expected = {i: chunk for i, chunk in enumerate(reencode(layout, modified))}
    for share in range(m):
        assert bytes(patched[share]) == expected[share], share
    print("\npatched shares byte-identical to full re-encode: OK")

    verify_all_k_subsets(layout, patched, modified)
    print("all C(5,3)=10 allowed k-share subsets decode the modified object: OK")

    # Reverted positions were never rewritten on any share.
    for share, reps in plan.replacements.items():
        for rep in reps:
            if share in (0, 1, 2):
                offsets = {5: 1, 9: 2}
                for data_off, data_share in offsets.items():
                    if share == data_share:
                        seg, block, pos = layout.locate(data_off)
                        payload_off = layout.payload_offset(seg, pos)
                        assert not (rep.start <= payload_off < rep.end)

    # Show the combined parity flips by hand, matching the receipt.
    d1 = 40 ^ 0xA0          # block 0, pos 3
    d2 = 50 ^ 0xB0          # block 1, pos 0
    d3 = 90 ^ 0xC0          # block 2, pos 0
    mat = encoding_matrix(k, m)
    print("\n-- hand-combined parity impacts (XOR-merged at shared positions) --")
    for share in (3, 4):
        flip_pos0 = zp.gf_mul(mat[share][1], d2) ^ zp.gf_mul(mat[share][2], d3)
        flip_pos3 = zp.gf_mul(mat[share][0], d1)
        print("share %d: pos0 flip=%02x  pos3 flip=%02x"
              % (share, flip_pos0, flip_pos3))

    print("\n-- JSON receipt --")
    print(json.dumps(plan.to_receipt(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
