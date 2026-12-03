"""Tests for vcd.window: logical-bit acquisition windows and archive checkpoints.

These tests encode the scenario from the task brief: two declarations
``word[2:-1]`` and ``alias[-1:2]`` share one identifier code, short vector
changes at t=9 exercise VCD-style high-bit padding, a separate roll carries
``$dumpoff``/``$dumpon`` recovery snapshots, and a head-first read must agree
with a checkpoint-resumed read over byte blocks that may split tokens.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from vcd import query_window as top_query_window
from vcd.reader import TokenKind, tokenize
from vcd.window import (
    BitEvent,
    BitNotFound,
    Checkpoint,
    VcdArchive,
    parse_bit_ref,
    query_windows,
)

MAIN_VCD = b"""\
$timescale 1ns $end
$scope module tb $end
$var wire 4 ! word[2:-1] $end
$var wire 4 ! alias[-1:2] $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
b0000 !
$end
#8
b0001 !
#9
bX1 !
b00 !
#10
b01 !
#11
b1000 !
"""

DUMP_VCD = b"""\
$timescale 1ns $end
$scope module tb $end
$var wire 4 ! word[2:-1] $end
$var wire 4 ! alias[-1:2] $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
b0000 !
$end
#8
b0001 !
$dumpoff
bxxxx !
$end
#10
$dumpon
b0001 !
$end
#11
b01 !
"""

# A discriminating padding case: the t=8 frame has high bits set, and the
# t=9 short descriptor only drives the low (right-aligned) positions.
PADDING_VCD = b"""\
$var wire 4 ! word[2:-1] $end
$enddefinitions $end
#8
b1111 !
#9
b0 !
#10
b0000 !
"""


def _token_offset(data: bytes, lexeme: bytes, occurrence: int = 0) -> int:
    """Start byte of a change token whose descriptor begins with *lexeme*."""
    index = -1
    for _ in range(occurrence + 1):
        index = data.index(lexeme, index + 1)
    return index


def test_declarations_share_identifier_with_opposite_index_order() -> None:
    vars_ = [
        token.var
        for token in tokenize(io.BytesIO(MAIN_VCD))
        if token.kind is TokenKind.VAR
    ]
    assert vars_[0].id_code == vars_[1].id_code == "!"
    assert vars_[0].reference == "word"
    assert vars_[0].bit_index == (2, -1)
    assert vars_[1].reference == "alias"
    assert vars_[1].bit_index == (-1, 2)


def test_parse_bit_ref_forms() -> None:
    assert parse_bit_ref("word[-1]") == ("word", -1)
    assert parse_bit_ref("alias[2]") == ("alias", 2)
    assert parse_bit_ref(("word", -1)) == ("word", -1)


def test_main_window_word_minus_one() -> None:
    archive = VcdArchive(MAIN_VCD, block_size=64)
    window = archive.query_window("word[-1]", 9, 10)

    offset_t8 = _token_offset(MAIN_VCD, b"b0001 !")
    offset_bx1 = _token_offset(MAIN_VCD, b"bX1 !")
    offset_b00 = _token_offset(MAIN_VCD, b"b00 !")

    assert window.t_start == 9
    assert window.t_end == 10
    # Starting state is the last t=8 vector b0001: word[-1] is its last char.
    assert window.start is not None
    assert window.start.value == "1"
    assert window.start.time == 8
    assert window.start.offset == offset_t8
    # Every actual t=9 change is reported, in file order, with the raw
    # token start byte as the original change number.
    assert window.events == (
        BitEvent(9, "1", offset_bx1),
        BitEvent(9, "0", offset_b00),
    )
    assert window.values() == ("1", "0")
    assert window.offsets() == (offset_bx1, offset_b00)
    # Final value of the [9,10) window is the second t=9 change b00.
    assert window.end is not None
    assert window.end.value == "0"
    assert window.end.offset == offset_b00
    # The t=10 b01 token is outside the half-open range.
    assert all(event.time < 10 for event in window.events)


def test_main_window_alias_two_matches_same_physical_bit() -> None:
    archive = VcdArchive(MAIN_VCD, block_size=64)
    word = archive.query_window("word[-1]", 9, 10)
    alias = archive.query_window("alias[2]", 9, 10)

    assert alias.start == word.start
    assert alias.events == word.events
    assert alias.end == word.end
    # Both logical names select the right-most character of every vector,
    # so the original change numbers are identical token offsets.
    assert alias.offsets() == word.offsets()


@pytest.mark.parametrize("selector", ["word[2]", "word[1]", "alias[-1]", "alias[0]"])
def test_high_bits_are_padded_not_carried_from_previous_frame(selector: str) -> None:
    archive = VcdArchive(MAIN_VCD, block_size=64)
    window = archive.query_window(selector, 9, 10)
    # Short bX1/b00 descriptors are right-aligned; missing high positions
    # are padded with VCD binary zero rather than reused from t=8.
    assert window.events[0].value == "0"
    assert window.events[1].value == "0"


def test_received_x_character_survives_short_vector() -> None:
    archive = VcdArchive(MAIN_VCD, block_size=64)
    # word[0] maps to the first (high) character of the two-char bX1, which
    # is the received 'X'; alias[1] is the same physical position.
    word_zero = archive.query_window("word[0]", 9, 10)
    alias_one = archive.query_window("alias[1]", 9, 10)
    assert word_zero.events[0].value == "X"
    assert alias_one.events[0].value == "X"
    assert word_zero.events == alias_one.events


def test_padding_is_stateless_across_frames() -> None:
    # t=8 is b1111 (high bits 1); the t=9 short b0 is right-aligned and the
    # missing high bits must be padded '0', not retained as the previous 1.
    window = VcdArchive(PADDING_VCD).query_window("word[2]", 9, 10)
    assert window.start.value == "1"
    assert window.start.offset == PADDING_VCD.index(b"b1111 !")
    assert window.events[0].value == "0"
    assert window.events[0].offset == PADDING_VCD.index(b"b0 !")
    assert window.end.value == "0"


def test_dumpoff_dumpon_roll_unknown_then_real_recovery_snapshot() -> None:
    archive = VcdArchive(DUMP_VCD, block_size=64)
    window = archive.query_window("word[-1]", 9, 11)
    alias = archive.query_window("alias[2]", 9, 11)

    offset_pre_off = DUMP_VCD.index(b"b0001 !")
    offset_dumpoff = DUMP_VCD.index(b"bxxxx !")
    offset_dumpon = DUMP_VCD.index(b"b0001 !", DUMP_VCD.index(b"$dumpon"))

    assert offset_pre_off != offset_dumpon
    # The window opens on the $dumpoff snapshot bxxxx: the selected bit is
    # unknown 'x' carrying the dumpoff vector's own change number.
    assert window.start is not None
    assert window.start.value == "x"
    assert window.start.offset == offset_dumpoff
    # [9,11) contains only the $dumpon recovery snapshot at t=10.
    assert window.events == (BitEvent(10, "1", offset_dumpon),)
    # The recovery value equals the pre-off value, but the change number is
    # that of the genuinely received dumpon token.
    assert window.end is not None
    assert window.end.value == "1"
    assert window.end.offset == offset_dumpon
    assert window.end.offset != offset_pre_off
    assert alias.events == window.events
    assert alias.start == window.start


@pytest.mark.parametrize("block_size", list(range(1, 49)) + [64, 128, 4096])
def test_head_and_checkpoint_reads_agree_for_main_roll(block_size: int) -> None:
    archive = VcdArchive(MAIN_VCD, block_size=block_size)
    checkpoint = archive.checkpoint_at_time(8)
    # Checkpoint sits at the first byte of the next original token (#9).
    assert MAIN_VCD[checkpoint.next_offset :].startswith(b"#9")

    head = archive.query_window("word[-1]", 9, 10)
    resumed = archive.query_window("word[-1]", 9, 10, checkpoint=checkpoint)
    assert resumed == head

    head_alias = archive.query_window("alias[2]", 9, 10)
    resumed_alias = archive.query_window("alias[2]", 9, 10, checkpoint=checkpoint)
    assert resumed_alias == head_alias
    assert head_alias.events == head.events


@pytest.mark.parametrize("block_size", list(range(1, 49)) + [64, 128, 4096])
def test_head_and_checkpoint_reads_agree_for_dump_roll(block_size: int) -> None:
    archive = VcdArchive(DUMP_VCD, block_size=block_size)
    checkpoint = archive.checkpoint_at_time(8)
    # The dumpoff control block is folded into the saved state; the next
    # original token is the #10 time change.
    assert DUMP_VCD[checkpoint.next_offset :].startswith(b"#10")

    head = archive.query_window("word[-1]", 9, 11)
    resumed = archive.query_window("word[-1]", 9, 11, checkpoint=checkpoint)
    assert resumed == head
    assert resumed.start.value == "x"
    assert resumed.events[0].offset == DUMP_VCD.index(
        b"b0001 !", DUMP_VCD.index(b"$dumpon")
    )


def test_explicit_cuts_may_split_tokens_and_control_blocks() -> None:
    # Cut positions deliberately land inside the key change tokens and the
    # $dumpoff/$dumpon control words.
    cuts = [
        MAIN_VCD.index(b"bX1 !") + 1,
        MAIN_VCD.index(b"b00 !") + 2,
        MAIN_VCD.index(b"b01 !") + 1,
    ]
    archive = VcdArchive(MAIN_VCD, block_cuts=cuts)
    assert all(block.length > 0 for block in archive.blocks)
    head, resumed, checkpoint = archive.query_pair("word[-1]", 9, 10, checkpoint_time=8)
    assert MAIN_VCD[checkpoint.next_offset :].startswith(b"#9")
    assert resumed == head
    assert head.events == (
        BitEvent(9, "1", MAIN_VCD.index(b"bX1 !")),
        BitEvent(9, "0", MAIN_VCD.index(b"b00 !")),
    )

    dump_cuts = [
        DUMP_VCD.index(b"$dumpoff") + 2,
        DUMP_VCD.index(b"bxxxx !") + 1,
        DUMP_VCD.index(b"$dumpon") + 3,
        DUMP_VCD.index(b"b0001 !", DUMP_VCD.index(b"$dumpon")) + 2,
    ]
    dump_archive = VcdArchive(DUMP_VCD, block_cuts=dump_cuts)
    dump_head, dump_resumed, dump_cp = dump_archive.query_pair(
        "alias[2]", 9, 11, checkpoint_time=8
    )
    assert dump_resumed == dump_head
    assert dump_head.start.offset == DUMP_VCD.index(b"bxxxx !")
    assert dump_head.events[0].offset == DUMP_VCD.index(
        b"b0001 !", DUMP_VCD.index(b"$dumpon")
    )


def test_checkpoint_json_roundtrip_preserves_result() -> None:
    archive = VcdArchive(MAIN_VCD, block_size=4)
    checkpoint = archive.checkpoint_at_time(8)
    encoded = checkpoint.to_dict()
    restored = Checkpoint.from_dict(encoded)
    assert restored.next_offset == checkpoint.next_offset
    assert restored.state.time == 8
    assert [decl.ref_str for decl in restored.state.declarations] == [
        "word[2:-1]",
        "alias[-1:2]",
    ]
    assert restored.state.latest["!"].chars == "0001"
    assert restored.state.latest["!"].offset == MAIN_VCD.index(b"b0001 !")

    resumed = archive.query_window("word[-1]", 9, 10, checkpoint=restored)
    head = archive.query_window("word[-1]", 9, 10)
    assert resumed == head


def test_checkpoint_save_load_json_file(tmp_path: Path) -> None:
    archive = VcdArchive(DUMP_VCD, block_size=8)
    checkpoint = archive.checkpoint_at_time(8)
    path = tmp_path / "checkpoint.json"
    checkpoint.save_json(path)
    loaded = Checkpoint.load_json(path)
    assert loaded.next_offset == checkpoint.next_offset
    window = archive.query_window("word[-1]", 9, 11, checkpoint=loaded)
    assert window == archive.query_window("word[-1]", 9, 11)


@pytest.mark.parametrize("source_kind", ["bytes", "path", "filelike"])
def test_supported_sources(tmp_path: Path, source_kind: str) -> None:
    if source_kind == "bytes":
        source: object = MAIN_VCD
    elif source_kind == "path":
        path = tmp_path / "main.vcd"
        path.write_bytes(MAIN_VCD)
        source = path
    else:
        source = io.BytesIO(MAIN_VCD)
    window = VcdArchive(source, block_size=7).query_window("word[-1]", 9, 10)
    assert window.events == (
        BitEvent(9, "1", MAIN_VCD.index(b"bX1 !")),
        BitEvent(9, "0", MAIN_VCD.index(b"b00 !")),
    )
    top = top_query_window(source, "alias[2]", 9, 10, block_size=7)
    assert top.events == window.events


def test_query_windows_multiple_selectors() -> None:
    archive = VcdArchive(MAIN_VCD, block_size=16)
    results = archive.query_bits(["word[-1]", "alias[2]"], 9, 10)
    assert set(results) == {parse_bit_ref("word[-1]"), parse_bit_ref("alias[2]")}
    assert (
        results[parse_bit_ref("word[-1]")].events
        == results[parse_bit_ref("alias[2]")].events
    )

    top_results = query_windows(
        MAIN_VCD, ["word[-1]", "alias[2]"], (9, 10), block_size=16
    )
    assert top_results[parse_bit_ref("word[-1]")] == results[parse_bit_ref("word[-1]")]


def test_unknown_bit_raises() -> None:
    archive = VcdArchive(MAIN_VCD)
    with pytest.raises(BitNotFound):
        archive.query_window("nope[3]", 9, 10)


def test_block_index_covers_file_contiguously() -> None:
    archive = VcdArchive(MAIN_VCD, block_size=13)
    blocks = archive.blocks
    assert blocks[0].offset == 0
    for previous, block in zip(blocks, blocks[1:]):
        assert previous.offset + previous.length == block.offset
    assert blocks[-1].offset + blocks[-1].length == len(MAIN_VCD)
    assert archive.block_index.containing(
        MAIN_VCD.index(b"bX1 !")
    ).offset <= MAIN_VCD.index(b"bX1 !")


def test_default_tokenize_usage_unchanged() -> None:
    # The streaming tokenize entry point remains the default and yields
    # location spans; the archive feature is additive.
    tokens = tokenize(io.BytesIO(MAIN_VCD), buf_size=3)
    kinds = [token.kind for token in tokens]
    assert TokenKind.VAR in kinds
    assert TokenKind.CHANGE_VECTOR in kinds
    assert TokenKind.DUMPOFF not in kinds  # main roll has no dump controls
    dump_tokens = list(tokenize(io.BytesIO(DUMP_VCD), buf_size=5))
    assert TokenKind.DUMPOFF in [token.kind for token in dump_tokens]
    assert TokenKind.DUMPON in [token.kind for token in dump_tokens]
