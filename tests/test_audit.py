"""
    Tests for pyte.audit -- the 核单 (reconciliation) entry point for
    old terminal scrolls.

    These cases encode the concrete scenarios in the task statement:

    * the ``1b 25 40 e9 78`` packetization puzzle (zero-based Y columns
      1 vs 2 after save/clear/home/restore), and stamp-driven locking;
    * one shared packetization interpretation for every tag of a scroll;
    * point-in-time tag snapshots (an old tag is never replaced by the
      end-of-day screen);
    * combining accents split across packets (``a`` -> ``á``) with both
      original byte locations retained;
    * a wide character's tail cell following the same original character;
    * cell provenance down to block id and absolute byte spans.
"""
from __future__ import annotations

import json

import pytest

import pyte
from pyte import audit as audit_mod
from pyte.audit import (
    AuditByteStream,
    AuditScreen,
    Block,
    Handover,
    Origin,
    Seal,
    Tag,
    audit,
    canonical_audit,
    canonical_handover,
    canonical_packetizations,
    canonical_tags,
    combining_handover,
    packetization_from_blocks,
    packetization_from_cuts,
    replay,
    replay_blocks,
    wide_tail_handover,
)
from pyte.streams import ByteStream


HEAD = bytes.fromhex("1b2540e978")
NEXT = bytes.fromhex("1b371b5b324a1b5b48")   # DECSC + ED 2J + CUP home
TAIL = bytes.fromhex("1b3859")              # DECRC + Y
TAPE = HEAD + NEXT + TAIL


# ---------------------------------------------------------------------------
# The canonical column puzzle
# ---------------------------------------------------------------------------

def test_two_packetizations_put_y_in_columns_1_and_2() -> None:
    after_e9, after_40 = canonical_packetizations()
    tags = canonical_tags(y_column=1)

    report_e9 = replay(after_e9, tags)
    report_40 = replay(after_40, tags)

    y_e9 = report_e9.view("stamp-restore-y")
    y_40 = report_40.view("stamp-restore-y")

    assert y_e9.cell(0, 1).data == "Y"
    assert y_e9.cell(0, 2).data == " "
    assert y_40.cell(0, 2).data == "Y"
    assert y_40.cell(0, 1).data == " "

    # The saved cursor (taken before clear) is the hidden difference.
    clear_e9 = report_e9.view("stamp-clear-home")
    clear_40 = report_40.view("stamp-clear-home")
    assert clear_e9.cursor == (0, 0)
    assert clear_40.cursor == (0, 0)
    assert clear_e9.saved_cursor == (1, 0)
    assert clear_40.saved_cursor == (2, 0)
    assert clear_e9.seal_result is not None and clear_e9.seal_result.ok
    assert clear_40.seal_result is not None and clear_40.seal_result.ok


def test_later_stamp_at_column_1_locks_after_e9() -> None:
    result = canonical_audit(y_column=1)

    assert result.locked is not None
    assert result.locked.packetization.id == "after-e9"
    assert [r.packetization.id for r in result.survivors] == ["after-e9"]

    rejected = result.report("after-40")
    assert not rejected.compatible
    outcome = rejected.seal_results["stamp-restore-y"]
    assert not outcome.ok
    assert any("(0,1)" in mismatch for mismatch in outcome.mismatches)

    locked_view = result.view("stamp-restore-y")
    origin = locked_view.cell(0, 1).origins[0]
    assert origin == Origin(block="restore-y", start=16, end=17,
                            text="Y", raw=b"Y")


def test_later_stamp_at_column_2_locks_after_40() -> None:
    result = canonical_audit(y_column=2)

    assert result.locked is not None
    assert result.locked.packetization.id == "after-40"
    assert result.view("stamp-restore-y").cell(0, 2).data == "Y"
    assert not result.report("after-e9").compatible


def test_early_clear_stamp_alone_leaves_both_readings_alive() -> None:
    """The clear-and-home screen is identical; it cannot lock a reading."""
    after_e9, after_40 = canonical_packetizations()
    clear_only = Tag(
        id="clear",
        after=3,
        seal=Seal(cursor=(0, 0), expect_blank=True),
    )
    sheet = Handover(
        id="clear-only", tape=TAPE,
        candidates=(after_e9, after_40), tags=(clear_only,))

    result = audit(sheet)

    assert result.locked is None
    assert {r.packetization.id for r in result.survivors} == {"after-e9", "after-40"}
    assert all(r.views["clear"].seal_result.ok for r in result.reports)


def test_all_tags_of_one_scroll_share_one_packetization() -> None:
    """Each candidate is replayed once; tags are snapshots of that run."""
    result = canonical_audit(y_column=1)

    for report in result.reports:
        clear = report.view("stamp-clear-home")
        y_tag = report.view("stamp-restore-y")
        if report.packetization.id == "after-e9":
            assert clear.saved_cursor == (1, 0)
            assert y_tag.cell(0, 1).data == "Y"
        else:
            assert clear.saved_cursor == (2, 0)
            assert y_tag.cell(0, 2).data == "Y"

    # The reconciliation evaluated the same tag ids under every candidate.
    assert {v.id for v in result.reports[0].views.values()} == {
        "stamp-clear-home", "stamp-restore-y"}


# ---------------------------------------------------------------------------
# Decoder-entry semantics and provenance of the disputed byte
# ---------------------------------------------------------------------------

def test_cut_after_e9_discards_unfinished_e9_and_keeps_x() -> None:
    packetization = packetization_from_cuts(
        TAPE, (4, 5, 14, 17), "after-e9",
        block_ids=("head-e9", "tail-x", "save-clear-home", "restore-y"))
    head_tag = Tag(id="after-head", after=2)
    report = replay(packetization, [head_tag])

    view = report.view("after-head")
    assert view.cell(0, 0).data == "x"
    origins = view.cell(0, 0).origins
    assert len(origins) == 1
    assert origins[0].block == "tail-x"
    assert (origins[0].start, origins[0].end) == (4, 5)
    assert origins[0].raw == bytes.fromhex("78")
    # The unfinished e9 at absolute offset 3 never became an origin.
    all_origins = [origin for cell in view.cells.values() for origin in cell.origins]
    assert all(not (origin.start <= 3 < origin.end) for origin in all_origins)


def test_cut_after_40_reads_e9_as_e_accent_and_x() -> None:
    packetization = packetization_from_cuts(
        TAPE, (3, 5, 14, 17), "after-40",
        block_ids=("esc-pct-at", "e9-78", "save-clear-home", "restore-y"))
    head_tag = Tag(id="after-head", after=2)
    report = replay(packetization, [head_tag])

    view = report.view("after-head")
    assert view.cell(0, 0).data == "é"
    assert view.cell(0, 1).data == "x"
    e_origin = view.cell(0, 0).origins[0]
    assert e_origin.block == "e9-78"
    assert (e_origin.start, e_origin.end) == (3, 4)
    assert e_origin.raw == bytes.fromhex("e9")
    x_origin = view.cell(0, 1).origins[0]
    assert (x_origin.start, x_origin.end) == (4, 5)
    assert x_origin.raw == bytes.fromhex("78")


def test_clear_removes_old_cell_provenance() -> None:
    result = canonical_audit(1)
    clear_view = result.report("after-e9").view("stamp-clear-home")
    assert clear_view.cell(0, 0).origins == ()
    assert clear_view.cell(0, 0).role == "blank"


# ---------------------------------------------------------------------------
# Combining accents and wide characters
# ---------------------------------------------------------------------------

def test_combining_accent_split_keeps_both_original_bytes() -> None:
    result = audit(combining_handover())
    assert result.locked is not None
    assert result.locked.packetization.id == "combining-accent"

    before = result.view("stamp-before-sign")
    complete = result.view("stamp-complete")

    assert before.cell(0, 0).data == "a"
    assert before.cell(0, 0).origins == (
        Origin(block="base-a", start=0, end=1, text="a", raw=b"\x61"),)

    cell = complete.cell(0, 0)
    assert cell.data == "á"  # NFC(a + U+0301)
    blocks = [(o.block, o.start, o.end, o.raw) for o in cell.origins]
    assert blocks == [
        ("base-a", 0, 1, b"\x61"),
        ("acute-cc81", 1, 3, b"\xcc\x81"),
    ]
    # Both original byte locations are retained.
    assert b"".join(o.raw for o in cell.origins) == b"\x61\xcc\x81"


def test_combining_mark_split_across_three_packets() -> None:
    result = audit(combining_handover(finer_split=True))
    complete = result.view("stamp-complete")
    cell = complete.cell(0, 0)
    assert cell.data == "á"
    raw_chain = b"".join(o.raw for o in cell.origins)
    assert raw_chain == b"\x61\xcc\x81"
    mark_origin = cell.origins[-1]
    assert (mark_origin.start, mark_origin.end) == (1, 3)
    assert mark_origin.raw == b"\xcc\x81"


def test_wide_char_tail_cell_shares_original_origin() -> None:
    result = audit(wide_tail_handover())
    view = result.view("stamp-wide")

    head = view.cell(0, 0)
    tail = view.cell(0, 1)

    assert head.data == "中"
    assert head.role == "wide"
    assert head.width == 2
    assert tail.data == ""
    assert tail.role == "wide-tail"
    assert tail.origins == head.origins
    assert head.origins == (
        Origin(block="wide-zhong", start=0, end=3, text="中",
               raw=bytes.fromhex("e4b8ad")),)
    # The rendered row skips the stub cell.
    assert view.rows[0].startswith("中 ")


# ---------------------------------------------------------------------------
# Point-in-time tags vs end-of-day screenshots
# ---------------------------------------------------------------------------

def test_old_tag_keeps_its_own_cell_instead_of_final_screen() -> None:
    packets = [Block("first-a", b"a"), Block("cr-z", b"\rZ")]
    packetization = packetization_from_blocks(packets, "overwrite")
    tags = (
        Tag(id="old-slip", after=1, seal=Seal(cells={(0, 0): "a"})),
        Tag(id="final-slip", after=2, seal=Seal(cells={(0, 0): "Z"})),
    )
    report = replay(packetization, tags)

    assert report.compatible
    old = report.view("old-slip")
    final = report.view("final-slip")
    assert old.cell(0, 0).data == "a"
    assert old.cell(0, 0).origins[0].block == "first-a"
    assert final.cell(0, 0).data == "Z"
    assert final.cell(0, 0).origins[0].block == "cr-z"


# ---------------------------------------------------------------------------
# Entry points, specs and CLI
# ---------------------------------------------------------------------------

def test_entry_aliases_and_package_export() -> None:
    assert pyte.audit is audit_mod
    assert audit is audit_mod.audit is audit_mod.reconcile is audit_mod.audit_scroll
    assert pyte.audit_scroll is audit
    assert pyte.replay_scroll is replay
    assert "audit" in pyte.__all__
    assert "audit_scroll" in pyte.__all__
    assert pyte.audit_scroll(canonical_handover()).locked_packetization.id == "after-e9"


def test_replay_blocks_uses_confirmed_boundaries() -> None:
    report = replay_blocks(
        [b"\x1b[2J", b"Y"],
        [Tag(id="end", after=2, seal=Seal(cells={(0, 0): "Y"}))],
        packet_id="known")
    assert report.compatible
    origin = report.view("end").cell(0, 0).origins[0]
    assert origin.block == "known:b1"
    assert origin.raw == b"Y"


def test_mapping_spec_and_json_round_trip() -> None:
    spec = {
        "id": "json-scroll",
        "columns": 40,
        "lines": 10,
        "candidates": [
            {"id": "cut-a", "tape": "1b2540e978", "cuts": [4, 5]},
            {"id": "cut-b", "tape": "1b2540e978", "cuts": [3, 5]},
        ],
        "tags": [
            {"id": "head-a", "after": 2},
        ],
    }
    result = audit(spec)
    assert {r.packetization.id for r in result.reports} == {"cut-a", "cut-b"}
    payload = json.dumps(result.to_dict(), ensure_ascii=False)
    decoded = json.loads(payload)
    assert decoded["handover_id"] == "json-scroll"
    assert len(decoded["reports"]) == 2


def test_cli_main_reports_canonical_cases(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = audit_mod.main([])
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "核单" in output
    assert "after-e9" in output and "after-40" in output
    assert "combining-accent" in output
    assert "wide-tail-zhong" in output

    exit_json = audit_mod.main(["--json"])
    json_output = capsys.readouterr().out
    assert exit_json == 0
    data = json.loads(json_output)
    assert len(data) == 5
    assert all("reconciliation" in item for item in data)


def test_canonical_handover_default_locks_after_e9() -> None:
    sheet = canonical_handover()
    result = audit(sheet)
    assert result.locked_packetization is not None
    assert result.locked_packetization.id == "after-e9"


def test_locate_hands_back_packetization_and_original_position() -> None:
    result = canonical_audit(y_column=1)
    located = result.locate("stamp-restore-y", 0, 1)
    assert [(pid, cell.data) for pid, cell in located] == [
        ("after-e9", "Y"), ("after-40", " ")]
    winning = located[0][1]
    assert winning.origins[0].block == "restore-y"
    assert (winning.origins[0].start, winning.origins[0].end) == (16, 17)
    assert result.locked_cell("stamp-restore-y", 0, 1) is winning

    ambiguous = audit(Handover(
        id="ambiguous", tape=TAPE,
        candidates=canonical_packetizations(),
        tags=(Tag(id="clear", after=3, seal=Seal(cursor=(0, 0), expect_blank=True)),)))
    assert ambiguous.locked is None
    assert ambiguous.locked_cell("clear", 0, 0) is None
    assert len(ambiguous.locate("clear", 0, 0)) == 2


# ---------------------------------------------------------------------------
# Faithfulness: the audit engine drives the real pyte parser/screen
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("blocks", [
    [TAPE],
    [HEAD, NEXT, TAIL],
    [bytes.fromhex("1b2540e9"), b"x", NEXT, TAIL],
    [bytes.fromhex("1b2540"), bytes.fromhex("e978"), NEXT, TAIL],
    [b"a", bytes.fromhex("cc81")],
    [bytes.fromhex("61cc"), bytes.fromhex("81")],
    [bytes.fromhex("e4b8ad")],
    [b"\x1b[31m", b"x", b"\x1b[0m", b"y"],
])
def test_audit_replay_matches_vanilla_bytestream(blocks: list[bytes]) -> None:
    vanilla = pyte.Screen(80, 24)
    vanilla_stream = ByteStream(vanilla)
    for block in blocks:
        vanilla_stream.feed(block)

    audited_screen = AuditScreen(80, 24)
    audited_stream = AuditByteStream(audited_screen)
    offset = 0
    for index, block in enumerate(blocks):
        audited_stream.feed_block(block, f"b{index}", offset)
        offset += len(block)

    assert audited_screen.display == vanilla.display
    assert (audited_screen.cursor.x, audited_screen.cursor.y) == (
        vanilla.cursor.x, vanilla.cursor.y)
