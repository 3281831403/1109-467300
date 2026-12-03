# -*- coding: utf-8 -*-
"""Seam-by-seam reconstruction tests for split LaTeX title blocks.

The original blocks are stamped bytes that may never be rewritten: the
only bytes an editor may add are the seams between consecutive blocks.
These tests search the approved seam list for the cheapest publishable
construction (fewest added bytes, ties broken by approval order from
left to right), feed block heads, seams and block tails separately to
the ordinary incremental decoder, and compare against a fresh decoder
reopened on the physically merged document.
"""

import codecs
import itertools

import latexcodec

# Stamped original blocks; B3 is a zero byte block.
BLOCKS = [rb"\ae", rb"on", b"", rb"on"]

# Approved seam bytes at each gap, in approval order.
SEAM_OPTIONS = [
    [b" ", rb"\ "],       # B1|B2: ordinary space vs control space
    [b"", b"\\"],         # B2|B3: empty vs lone backslash
    [b"", b" ", rb"\ "],  # B3|B4: empty, ordinary space or control space
]


def physical_merge(seams):
    parts = [BLOCKS[0]]
    for seam, block in zip(seams, BLOCKS[1:]):
        parts.extend([seam, block])
    merged = b"".join(parts)
    added = sum(len(seam) for seam in seams)
    assert added == len(merged) - sum(len(block) for block in BLOCKS)
    # every stamped block must survive byte-for-byte, in original order
    offset = 0
    for index, block in enumerate(BLOCKS):
        assert merged[offset:offset + len(block)] == block
        offset += len(block)
        if index < len(seams):
            offset += len(seams[index])
    return merged, added


def decode_split(seams):
    """Feed block head, block tail and each seam as separate calls."""
    decoder = codecs.getincrementaldecoder("latex")()
    chunks = []
    for index, block in enumerate(BLOCKS):
        chunks.append(block[:1])
        chunks.append(block[1:])
        if index < len(seams):
            chunks.append(seams[index])
    output = ""
    for position, chunk in enumerate(chunks):
        output += decoder.decode(chunk, final=(position == len(chunks) - 1))
    return output


def decode_reopened(merged):
    """Reopen the whole physical document with a fresh decoder."""
    decoder = codecs.getincrementaldecoder("latex")()
    return decoder.decode(merged, final=True)


def cheapest_seams(target):
    candidates = []
    for indices in itertools.product(
        *(range(len(options)) for options in SEAM_OPTIONS)
    ):
        seams = [SEAM_OPTIONS[i][index] for i, index in enumerate(indices)]
        merged, _ = physical_merge(seams)
        if merged.decode("latex") == target:
            candidates.append((sum(len(seam) for seam in seams), indices, seams))
    assert candidates, "no approved construction reaches target"
    _, _, seams = min(candidates, key=lambda item: (item[0], item[1]))
    return seams


def test_aeon_uses_one_eaten_ordinary_space():
    # target æon: the ordinary space terminates \ae and is itself eaten
    seams = [b" ", b"", b" "]
    merged, added = physical_merge(seams)
    assert merged == rb"\ae on on"
    assert added == 2
    output = decode_split(seams)
    assert output == "æon on"
    assert output == decode_reopened(merged)
    assert cheapest_seams("æon on") == seams


def test_explicit_space_requires_control_space():
    # target æ on: an ordinary space cannot deliver the visible space
    seams = [rb"\ ", b"", b" "]
    merged, added = physical_merge(seams)
    assert merged == rb"\ae\ on on"
    assert added == 3
    output = decode_split(seams)
    assert output == "æ on on"
    assert output == decode_reopened(merged)
    assert cheapest_seams("æ on on") == seams
    # the ordinary space construction is rejected for this target
    assert rb"\ae on on".decode("latex") != "æ on on"


def test_empty_block_carries_state_to_next_block():
    # a lone backslash before the empty block stays in the raw buffer
    # and joins the first byte of the block after it
    swallowed = [b" ", b"\\", b""]
    merged, added = physical_merge(swallowed)
    assert merged == rb"\ae on\on"
    assert added == 2
    assert decode_split(swallowed) == "æon\\on "
    assert decode_split(swallowed) == decode_reopened(merged)

    # adding an ordinary space on the other side of the empty block
    # only changes a non-emitting separator: the same æon on text results
    separated = [b" ", b"\\", b" "]
    merged, added = physical_merge(separated)
    assert merged == rb"\ae on\ on"
    assert added == 3
    assert decode_split(separated) == "æon on"
    assert decode_split(separated) == decode_reopened(merged)


def test_tie_break_prefers_leftmost_approval_order():
    # two constructions add three bytes and merge to the identical
    # document b'\\ae on\\ on': backslash left of the empty block with an
    # ordinary space on its right, or empty left seam with a control space
    # on its right; leftmost approval order prefers the empty choice at
    # the earlier gap
    tied = [
        [b" ", b"\\", b" "],
        [b" ", b"", rb"\ "],
    ]
    documents = {
        b"".join(
            [BLOCKS[0]]
            + [part for seam, block in zip(choice, BLOCKS[1:])
               for part in (seam, block)]
        )
        for choice in tied
    }
    assert documents == {rb"\ae on\ on"}
    assert all(decode_split(choice) == "æon on" for choice in tied)
    approval_indices = [
        tuple(SEAM_OPTIONS[i].index(seam) for i, seam in enumerate(choice))
        for choice in tied
    ]
    assert approval_indices == [(0, 1, 1), (0, 0, 2)]
    assert min(approval_indices) == (0, 0, 2)


def test_empty_only_seam_aeon_reports_first_mismatch():
    # separate item: only empty seams are permitted
    merged = BLOCKS[0] + b"" + BLOCKS[1]
    assert merged == rb"\aeon"
    actual = merged.decode("latex")
    target = "æon"
    assert actual != target
    position = next(i for i, char in enumerate(target) if actual[i] != char)
    assert position == 0
    assert actual[position] == "\\"
    assert target[position] == "æ"
    # the sealed catalog documents are independent and stay valid
    assert rb"\ae on on".decode("latex") == "æon on"
    assert rb"\ae\ on on".decode("latex") == "æ on on"
