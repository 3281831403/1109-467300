"""Scenario tests for the resumable ticket-wrapped archive reader.

These tests walk the hand-off narrative from the archive task:

* a read cut half-way through a UTF-8 character resumes from raw byte offsets;
* escaped marker headers inside stack traces are unescaped one layer only;
* indented look-alike closing lines are body text;
* a close carrying another ticket number is reported as a conflict while the
  previous segment stays unfinished and the next legal record is delivered;
* the same ticket number reopened physically is deduplicated by occurrence;
* checkpoint positions stay byte-accurate regardless of regex cast;
* truncated tails stay unfinished until a later release completes them;
* rotation generations with exact overlap replay idempotently by occurrence,
  keep same-ticket new occurrences, ack only advances after confirmation and
  pause on byte-different overlaps while confirmed segments are retained.
"""

import json
import re

import pytest

import loguru
from loguru import logger
from loguru._archive import (
    ArchiveBundle,
    ArchiveConflict,
    ArchiveReader,
    Checkpoint,
    DeliveryLedger,
    Generation,
    LineFeed,
    MarkerSyntax,
    Overlap,
    iter_byte_lines,
)

SYNTAX = MarkerSyntax.canonical()

LOG_PATTERN = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}) \| "
    r"(?P<level>[A-Z]+)\s*\| (?P<worker>\S+)\s*\| seq=(?P<seq>\d+) \| "
    r"(?P<msg>.*)",
    re.DOTALL,
)


def marker_start(ticket):
    return ("=== TICKET START: %s ===" % ticket).encode("utf-8")


def marker_end(ticket):
    return ("=== TICKET END: %s ===" % ticket).encode("utf-8")


def log_line(seq, level="INFO", worker="worker", message="ok"):
    return (
        "2026-12-04 03:%02d:00.000 | %-5s | %-12s | seq=%d | %s"
        % (seq, level, worker, seq, message)
    ).encode("utf-8")


def build_narrative_archive():
    """Full fixture covering the resume + conflict + reopen narrative."""
    lines = [
        b"=== TICKET START: T-001 ===",
        log_line(1, message="first ticket handled"),
        marker_end("T-001"),
        b"=== TICKET START: T-002 ===",
        log_line(2, level="ERROR", message="boom 工单🙂"),
        b"Traceback (most recent call last):",
        b'  File "worker.py", line 1, in handle',
        b"    raise RuntimeError('stack prints another ticket header')",
        b"\\=== TICKET START: T-OTHER ===",
        b"    === TICKET END: T-002 ===",
        marker_end("T-002"),
        b"=== TICKET START: T-003 ===",
        log_line(3, message="waiting for matching close"),
        marker_end("T-004"),
        b"=== TICKET START: T-005 ===",
        log_line(5, message="recovered after conflict"),
        marker_end("T-005"),
        b"=== TICKET START: T-007 ===",
        log_line(7, message="same ticket first physical occurrence"),
        marker_end("T-007"),
        b"=== TICKET START: T-007 ===",
        log_line(8, message="same ticket reopened as new occurrence"),
        marker_end("T-007"),
    ]
    return b"\n".join(lines) + b"\n"


@pytest.fixture
def narrative_data():
    return build_narrative_archive()


def test_public_import_surface():
    from loguru._resume import ResumableReader
    from loguru.archive import ArchiveReader as PublicReader
    from loguru.archive import parse_archive as public_parse

    assert PublicReader is ArchiveReader is loguru.ArchiveReader
    assert ResumableReader is ArchiveReader
    assert callable(public_parse)
    assert callable(logger.parse_archive)


def test_half_utf8_cut_then_resume_and_unescape(narrative_data, tmp_path):
    data = narrative_data
    cjk_first_byte = data.index("工".encode("utf-8")) + 1
    partial = data[:cjk_first_byte]

    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint = Checkpoint()
    first = ArchiveReader(partial, syntax=SYNTAX, checkpoint=checkpoint, generation="main").run()

    assert first.tickets() == ["T-001"]
    delivered = checkpoint.delivered[0]
    assert delivered.ticket == "T-001"
    expected_close_end = data.index(marker_end("T-001")) + len(marker_end("T-001")) + 1
    assert delivered.end == expected_close_end
    assert delivered.generation == "main"
    assert checkpoint.cursors["main"] == expected_close_end

    assert len(checkpoint.unfinished) == 1
    pending = checkpoint.unfinished[0]
    assert pending.ticket == "T-002"
    assert pending.header_start == data.index(marker_start("T-002"))
    assert pending.reason == "eof"

    checkpoint.save(checkpoint_path)
    restored = Checkpoint.load(checkpoint_path)
    assert restored.delivered[0].end == expected_close_end
    assert restored.unfinished[0].header_start == pending.header_start

    archive_path = tmp_path / "archive.log"
    archive_path.write_bytes(data)
    second = ArchiveReader(
        archive_path, syntax=SYNTAX, checkpoint=restored, generation="main"
    ).run()

    assert second.tickets() == ["T-002", "T-005", "T-007", "T-007"]

    t002 = next(record for record in second.records if record.ticket == "T-002")
    assert "=== TICKET START: T-OTHER ===" in t002.text
    assert "\\=== TICKET START: T-OTHER ===" not in t002.text
    assert "    === TICKET END: T-002 ===" in t002.text
    assert t002.text.count("=== TICKET START: T-OTHER ===") == 1

    fields = t002.parse_fields(LOG_PATTERN, cast={"seq": int})
    assert len(fields) == 1
    group = fields[0]
    assert group["seq"] == 2
    assert isinstance(group["seq"], int)
    assert group["level"] == "ERROR"
    assert "T-OTHER" in group["msg"]
    assert "工" in group["msg"] and "单" in group["msg"] and "🙂" in group["msg"]
    assert "    === TICKET END: T-002 ===" in group["msg"]


def test_close_ticket_conflict_marks_previous_unfinished_and_next_delivered(narrative_data):
    data = narrative_data
    checkpoint = Checkpoint()
    reader = ArchiveReader(data, syntax=SYNTAX, checkpoint=checkpoint, generation="main")
    result = reader.run()

    assert result.tickets() == ["T-001", "T-002", "T-005", "T-007", "T-007"]

    conflicts = result.conflicts
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.kind == "close_ticket_mismatch"
    assert conflict.ticket_expected == "T-003"
    assert conflict.ticket_actual == "T-004"
    t004_offset = data.index(marker_end("T-004"))
    assert conflict.offset == t004_offset
    assert data[conflict.offset : conflict.offset + len(marker_end("T-004"))] == marker_end("T-004")

    unfinished = checkpoint.unfinished
    assert len(unfinished) == 1
    segment = unfinished[0]
    assert segment.ticket == "T-003"
    assert segment.reason == "superseded_by_header"
    assert segment.header_start == data.index(marker_start("T-003"))
    assert segment.conflict_kinds == ["close_ticket_mismatch"]
    assert segment.conflicts[0].ticket_actual == "T-004"

    t005 = next(record for record in result.records if record.ticket == "T-005")
    assert t005.digest
    assert t005.start_offset == data.index(marker_start("T-005"))


def test_same_ticket_reopened_uses_physical_occurrence_identity(narrative_data):
    result = ArchiveReader(narrative_data, syntax=SYNTAX).run()
    reopened = [record for record in result.records if record.ticket == "T-007"]
    assert len(reopened) == 2
    first, second = reopened
    assert first.occurrence_id != second.occurrence_id
    assert first.start_offset != second.start_offset
    assert first.digest != second.digest or first.start_offset != second.start_offset
    assert first.spans[0].start == narrative_data.index(marker_start("T-007"))
    second_header = narrative_data.index(marker_start("T-007"), first.end_offset)
    assert second.spans[0].start == second_header


def test_offsets_are_raw_bytes_and_survive_cast(narrative_data):
    checkpoint = Checkpoint()
    reader = ArchiveReader(narrative_data, syntax=SYNTAX, checkpoint=checkpoint)
    result = reader.run()

    def cast_groups(groups):
        groups["seq"] = int(groups["seq"])
        groups["worker"] = groups["worker"].strip()

    for record in result.records:
        before = (record.start_offset, record.end_offset, record.close_offset)
        record.parse_fields(LOG_PATTERN, cast=cast_groups)
        after = (record.start_offset, record.end_offset, record.close_offset)
        assert before == after
        assert isinstance(record.start_offset, int)
        assert narrative_data[record.start_offset : record.start_offset + 3] == b"==="
        close_start = record.close_offset
        close_line = marker_end(record.ticket)
        assert narrative_data[close_start : close_start + len(close_line)] == close_line

    assert checkpoint.cursors["default"] == len(narrative_data)


def test_truncated_tail_stays_unfinished_until_next_release(tmp_path):
    full = b"\n".join(
        [
            marker_start("T-TAIL"),
            log_line(9, message="tail body with 中文"),
            marker_end("T-TAIL"),
        ]
    )
    cut = full.index("中".encode("utf-8")) + 1
    partial = full[:cut]

    checkpoint = Checkpoint()
    first = ArchiveReader(partial, syntax=SYNTAX, checkpoint=checkpoint, generation="tail").run()
    assert first.records == []
    assert len(checkpoint.unfinished) == 1
    assert checkpoint.unfinished[0].ticket == "T-TAIL"
    assert checkpoint.unfinished[0].header_start == 0

    state_path = tmp_path / "tail-checkpoint.json"
    checkpoint.save(state_path)

    release = tmp_path / "tail.log"
    release.write_bytes(full)
    restored = Checkpoint.load(state_path)
    second = ArchiveReader(release, syntax=SYNTAX, checkpoint=restored, generation="tail").run()
    assert second.tickets() == ["T-TAIL"]
    record = second.records[0]
    assert "中文" in record.text
    assert restored.unfinished == []
    handoff = json.loads(json.dumps(restored.handoff(), ensure_ascii=False))
    assert "delivered" in handoff and "unfinished" in handoff and "source_descriptors" in handoff
    assert handoff["delivered"][0]["ticket"] == "T-TAIL"


def test_line_feed_chunk_boundaries_split_utf8_safely(narrative_data):
    expected = list(iter_byte_lines(narrative_data))
    feed = LineFeed()
    collected = []
    for index in range(0, len(narrative_data), 7):
        collected.extend(feed.feed(narrative_data[index : index + 7]))
    assert len(collected) == len(expected)
    for actual, wanted in zip(collected, expected):
        assert actual.start == wanted.start
        assert actual.term_end == wanted.term_end
        assert actual.content == wanted.content
        assert "工" in actual.decode() or actual.decode().count("=") >= 0


@pytest.mark.parametrize(
    "text,expected_tickets",
    [
        (
            b"=== TICKET START: T-CANON ===\nbody\n=== TICKET END: T-CANON ===\n",
            ["T-CANON"],
        ),
        (
            b"[TICKET OPEN WO-77]\nstack\n[TICKET CLOSE WO-77]\n",
            ["WO-77"],
        ),
        (
            "【工单开始：GD-9】\n中文堆栈\n【工单结束：GD-9】\n".encode("utf-8"),
            ["GD-9"],
        ),
        (
            b"# TICKET START ALPHA-2 #\nmsg\n# TICKET END ALPHA-2 #\n",
            ["ALPHA-2"],
        ),
        (
            b"TICKET-START:T-10\nbody\nTICKET-END:T-10\n",
            ["T-10"],
        ),
        (
            "工单起始 WO/2026/001\n堆栈\n工单关闭 WO/2026/001\n".encode("utf-8"),
            ["WO/2026/001"],
        ),
        (
            b"[ARCHIVE TICKET OPEN 59402]\nbody\n[ARCHIVE TICKET CLOSE 59402]\n",
            ["59402"],
        ),
        (
            b"START OF TICKET T-77\nbody\nEND OF TICKET T-77\n",
            ["T-77"],
        ),
    ],
)
def test_default_heuristic_recognizes_dialects(text, expected_tickets):
    result = ArchiveReader(text, syntax=MarkerSyntax.default()).run()
    assert result.tickets() == expected_tickets
    assert result.conflicts == []


def test_logger_parse_archive_reuses_regex_and_cast(tmp_path):
    archive = tmp_path / "legacy.log"
    archive.write_bytes(
        b"\n".join(
            [
                marker_start("T-PARSE"),
                log_line(42, message="parsed through logger"),
                marker_end("T-PARSE"),
            ]
        )
        + b"\n"
    )

    groups = list(logger.parse_archive(archive, LOG_PATTERN, cast={"seq": int}, syntax=SYNTAX))
    assert len(groups) == 1
    assert groups[0]["seq"] == 42
    assert isinstance(groups[0]["seq"], int)
    assert groups[0]["worker"] == "worker"
    assert "parsed through logger" in groups[0]["msg"]

    records = list(logger.parse_archive(archive, syntax=SYNTAX))
    assert len(records) == 1
    assert isinstance(records[0], loguru.ArchiveRecord)
    assert records[0].ticket == "T-PARSE"


def test_delivery_ledger_idempotent_replay_and_persistent_ack(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    ledger = DeliveryLedger(path=ledger_path)

    first = ledger.offer("occ-1", "T-1", "digest-a")
    assert first.delivered
    replay = ledger.offer("occ-1", "T-1", "digest-a")
    assert replay.replayed
    assert ledger.receipts["occ-1"].replays == 1

    divergent = ledger.offer("occ-1", "T-1", "digest-changed")
    assert divergent.status == "conflict"
    assert divergent.conflict.kind == "occurrence_identity_mismatch"

    ledger.confirm("occ-1")
    reloaded = DeliveryLedger.load(ledger_path)
    assert reloaded.is_confirmed("occ-1")
    assert reloaded.receipts["occ-1"].digest == "digest-a"
    assert reloaded.receipts["occ-1"].replays == 1


def make_rotation_materials():
    overlap_record = (
        b"=== TICKET START: T-ROT ===\n"
        b"2026-12-04 04:00:00.000 | INFO     | worker      | seq=1 | overlap close record\n"
        b"=== TICKET END: T-ROT ===\n"
    )
    old_only = (
        b"=== TICKET START: T-OLD ===\n"
        b"2026-12-04 03:59:00.000 | INFO     | worker      | seq=0 | old generation only\n"
        b"=== TICKET END: T-OLD ===\n"
    )
    new_tail = (
        b"=== TICKET START: T-ROT ===\n"
        b"2026-12-04 04:01:00.000 | INFO     | worker      | seq=2 | same ticket new physical occurrence\n"
        b"=== TICKET END: T-ROT ===\n"
        b"=== TICKET START: T-NEW ===\n"
        b"2026-12-04 04:02:00.000 | INFO     | worker      | seq=3 | new generation only\n"
        b"=== TICKET END: T-NEW ===\n"
    )
    old_data = old_only + overlap_record
    new_data = overlap_record + new_tail
    overlap = Overlap(
        "gen-1",
        "gen-2",
        len(old_data) - len(overlap_record),
        len(old_data),
        0,
        len(overlap_record),
    )
    return old_data, new_data, overlap_record, overlap


def test_rotation_restart_replays_occurrence_and_keeps_same_ticket_new_record(tmp_path):
    old_data, new_data, overlap_record, overlap = make_rotation_materials()
    checkpoint_path = tmp_path / "cp.json"
    ledger_path = tmp_path / "ledger.json"

    checkpoint = Checkpoint(bundle_id="rot-bundle")
    ledger = DeliveryLedger(path=ledger_path)
    bundle = ArchiveBundle(
        [Generation("gen-1", data=old_data), Generation("gen-2", data=new_data)],
        overlaps=[overlap],
        bundle_id="rot-bundle",
        checkpoint=checkpoint,
        ledger=ledger,
    )
    first = ArchiveReader(
        bundle.generations[0], syntax=SYNTAX, checkpoint=checkpoint, ledger=ledger, bundle=bundle
    ).run()
    assert first.tickets() == ["T-OLD", "T-ROT"]
    overlap_identity = first.records[-1]
    assert overlap_identity.ticket == "T-ROT"

    checkpoint.save(checkpoint_path)
    ledger.save()

    restored_checkpoint = Checkpoint.load(checkpoint_path)
    restored_ledger = DeliveryLedger.load(ledger_path)
    restarted_bundle = ArchiveBundle(
        [Generation("gen-1", data=old_data), Generation("gen-2", data=new_data)],
        overlaps=[overlap],
        bundle_id="rot-bundle",
        checkpoint=restored_checkpoint,
        ledger=restored_ledger,
    )
    second = ArchiveReader(
        restarted_bundle.generations[1],
        syntax=SYNTAX,
        checkpoint=restored_checkpoint,
        ledger=restored_ledger,
        bundle=restarted_bundle,
    ).run()

    assert second.tickets() == ["T-ROT", "T-ROT", "T-NEW"]
    replayed_overlap = second.records[0]
    assert replayed_overlap.occurrence_id == overlap_identity.occurrence_id
    assert replayed_overlap.delivery == "replayed"
    assert restored_ledger.receipts[overlap_identity.occurrence_id].replays == 1

    reopened_same_ticket = second.records[1]
    assert reopened_same_ticket.ticket == "T-ROT"
    assert reopened_same_ticket.occurrence_id != overlap_identity.occurrence_id
    assert reopened_same_ticket.delivery == "delivered"

    assert second.records[2].ticket == "T-NEW"
    assert second.records[2].delivery == "delivered"

    handoff = restored_checkpoint.handoff()
    tickets = {item["ticket"] for item in handoff["delivered"]}
    assert {"T-OLD", "T-ROT", "T-NEW"} <= tickets
    overlap_descriptor = [
        section["overlaps"][0] for section in handoff["source_descriptors"] if "overlaps" in section
    ][0]
    assert overlap_descriptor["old_generation"] == "gen-1"
    assert overlap_descriptor["new_generation"] == "gen-2"
    assert overlap_descriptor["old_start"] == len(old_data) - len(overlap_record)
    assert overlap_descriptor["old_end"] == len(old_data)
    assert overlap_descriptor["new_start"] == 0
    assert overlap_descriptor["new_end"] == len(overlap_record)
    json.dumps(handoff, ensure_ascii=False)


def test_rotation_after_persistent_ack_only_continues_later_records(tmp_path):
    old_data, new_data, overlap_record, overlap = make_rotation_materials()
    checkpoint_path = tmp_path / "cp.json"
    ledger_path = tmp_path / "ledger.json"

    checkpoint = Checkpoint(bundle_id="rot-bundle")
    ledger = DeliveryLedger(path=ledger_path)
    bundle = ArchiveBundle(
        [Generation("gen-1", data=old_data), Generation("gen-2", data=new_data)],
        overlaps=[overlap],
        bundle_id="rot-bundle",
        checkpoint=checkpoint,
        ledger=ledger,
    )
    first = ArchiveReader(
        bundle.generations[0], syntax=SYNTAX, checkpoint=checkpoint, ledger=ledger, bundle=bundle
    ).run()
    overlap_id = first.records[-1].occurrence_id
    ledger.confirm(overlap_id)
    checkpoint.mark_confirmed(overlap_id)
    checkpoint.save(checkpoint_path)
    ledger.save()

    restored_checkpoint = Checkpoint.load(checkpoint_path)
    restored_ledger = DeliveryLedger.load(ledger_path)
    restarted_bundle = ArchiveBundle(
        [Generation("gen-1", data=old_data), Generation("gen-2", data=new_data)],
        overlaps=[overlap],
        bundle_id="rot-bundle",
        checkpoint=restored_checkpoint,
        ledger=restored_ledger,
    )
    second = ArchiveReader(
        restarted_bundle.generations[1],
        syntax=SYNTAX,
        checkpoint=restored_checkpoint,
        ledger=restored_ledger,
        bundle=restarted_bundle,
    ).run()

    assert second.records[0].occurrence_id == overlap_id
    assert second.records[0].delivery == "confirmed"
    assert [record.ticket for record in second.new_records] == ["T-ROT", "T-NEW"]
    assert restored_ledger.is_confirmed(overlap_id)


def test_overlap_byte_difference_pauses_segment_and_keeps_confirmed(tmp_path):
    old_data, new_data, overlap_record, overlap = make_rotation_materials()
    divergent_new = overlap_record.replace(b"overlap close record", b"DIFFERENT original bytes")
    bad_overlap = Overlap(
        "gen-1",
        "gen-2",
        len(old_data) - len(overlap_record),
        len(old_data),
        0,
        len(overlap_record),
    )

    checkpoint = Checkpoint(bundle_id="rot-bundle")
    ledger = DeliveryLedger()
    old_bundle = ArchiveBundle(
        [Generation("gen-1", data=old_data)],
        bundle_id="rot-bundle",
        checkpoint=checkpoint,
        ledger=ledger,
    )
    old_scan = ArchiveReader(
        old_bundle.generations[0], syntax=SYNTAX, checkpoint=checkpoint, ledger=ledger
    ).run()
    confirmed_old_id = old_scan.records[0].occurrence_id
    assert old_scan.records[0].ticket == "T-OLD"
    ledger.confirm(confirmed_old_id)
    checkpoint.mark_confirmed(confirmed_old_id)

    checkpoint_path = tmp_path / "cp.json"
    ledger_path = tmp_path / "ledger.json"
    checkpoint.save(checkpoint_path)
    ledger.save(ledger_path)

    restored_checkpoint = Checkpoint.load(checkpoint_path)
    restored_ledger = DeliveryLedger.load(ledger_path)
    bundle = ArchiveBundle(
        [Generation("gen-1", data=old_data), Generation("gen-2", data=divergent_new)],
        overlaps=[bad_overlap],
        bundle_id="rot-bundle",
        checkpoint=restored_checkpoint,
        ledger=restored_ledger,
    )
    result = bundle.run()

    assert result.paused is True
    assert result.records == []
    mismatch = [c for c in result.conflicts if c.kind == "overlap_bytes_mismatch"]
    assert len(mismatch) == 1
    conflict = mismatch[0]
    assert conflict.details["old_range"] == [len(old_data) - len(overlap_record), len(old_data)]
    assert conflict.details["new_range"] == [0, len(overlap_record)]
    assert conflict.details["old_digest"] != conflict.details["new_digest"]
    assert conflict.details["old_bytes_preview"]
    assert conflict.details["new_bytes_preview"]
    assert restored_ledger.is_confirmed(confirmed_old_id)
    confirmed = [
        item for item in restored_checkpoint.delivered if item.occurrence_id == confirmed_old_id
    ]
    assert len(confirmed) == 1 and confirmed[0].status == "confirmed"


def test_cross_generation_segment_stitched_without_duplicating_overlap():
    overlap_chunk = b"mid-line-1\nmid-line-2\n"
    cross_old = b"\n".join([marker_start("T-CROSS"), b"old-body-1"]) + b"\n" + overlap_chunk
    cross_new = overlap_chunk + b"new-body-after\n" + marker_end("T-CROSS") + b"\n"
    overlap = Overlap(
        "g1",
        "g2",
        len(cross_old) - len(overlap_chunk),
        len(cross_old),
        0,
        len(overlap_chunk),
    )

    bundle = ArchiveBundle(
        [Generation("g1", data=cross_old), Generation("g2", data=cross_new)],
        overlaps=[overlap],
        syntax=SYNTAX,
    )
    result = bundle.run()

    assert not result.paused
    assert result.tickets() == ["T-CROSS"]
    record = result.records[0]
    for needle in ("old-body-1", "mid-line-1", "mid-line-2", "new-body-after"):
        assert record.text.count(needle) == 1
    assert [span.generation for span in record.spans] == ["g1", "g2"]


def test_orphan_close_reported_and_strict_mode_raises():
    orphan = ArchiveReader(b"=== TICKET END: T-ORPHAN ===\n", syntax=SYNTAX).run()
    assert orphan.records == []
    assert len(orphan.conflicts) == 1
    assert orphan.conflicts[0].kind == "orphan_close"
    assert orphan.conflicts[0].ticket_actual == "T-ORPHAN"

    mismatched = ArchiveBundle(
        [Generation("g", data=b"=== TICKET START: T-A ===\nbody\n=== TICKET END: T-B ===\n")],
        syntax=SYNTAX,
    )
    with pytest.raises(ArchiveConflict) as excinfo:
        mismatched.run(strict=True)
    assert excinfo.value.conflict.kind == "close_ticket_mismatch"


def test_future_release_advances_cursor_and_keeps_conflicted_segment_reported(tmp_path):
    first_material = b"\n".join(
        [
            marker_start("T-A"),
            log_line(1, message="a"),
            marker_end("T-A"),
            marker_start("T-B"),
            log_line(2, message="b"),
            marker_end("T-C"),
            marker_start("T-D"),
            log_line(4, message="d"),
            marker_end("T-D"),
        ]
    ) + b"\n"

    checkpoint = Checkpoint()
    first = ArchiveReader(
        first_material, syntax=SYNTAX, checkpoint=checkpoint, generation="log"
    ).run()
    assert first.tickets() == ["T-A", "T-D"]
    assert [conflict.kind for conflict in first.conflicts] == ["close_ticket_mismatch"]
    assert [segment.ticket for segment in checkpoint.unfinished] == ["T-B"]
    assert checkpoint.unfinished[0].reason == "superseded_by_header"
    assert checkpoint.cursors["log"] == len(first_material)

    appended = b"\n".join(
        [marker_start("T-NEXT"), log_line(9, message="next release"), marker_end("T-NEXT")]
    ) + b"\n"
    release = tmp_path / "release.log"
    release.write_bytes(first_material + appended)

    next_scan = ArchiveReader(
        release, syntax=SYNTAX, checkpoint=checkpoint, generation="log"
    ).run()
    assert next_scan.tickets() == ["T-NEXT"]
    assert next_scan.conflicts == []
    assert checkpoint.cursors["log"] == len(first_material) + len(appended)
    assert [segment.ticket for segment in checkpoint.unfinished] == ["T-B"]
    assert checkpoint.unfinished[0].conflict_kinds == ["close_ticket_mismatch"]


def test_max_bytes_cut_marks_open_tail_as_cut_and_resumes_from_header():
    material = build_narrative_archive()
    checkpoint = Checkpoint()
    reader = ArchiveReader(material, syntax=SYNTAX, checkpoint=checkpoint, generation="cut")
    result = reader.run(max_bytes=300)
    assert result.tickets() == ["T-001"]
    cut_segments = [segment for segment in checkpoint.unfinished if segment.reason == "cut"]
    assert len(cut_segments) == 1
    assert cut_segments[0].ticket == "T-002"
    assert cut_segments[0].header_start == material.index(marker_start("T-002"))
    assert checkpoint.cursors["cut"] == material.index(marker_end("T-001")) + len(marker_end("T-001")) + 1

    resumed = ArchiveReader(
        material, syntax=SYNTAX, checkpoint=checkpoint, generation="cut"
    ).run()
    assert resumed.tickets() == ["T-002", "T-005", "T-007", "T-007"]
    assert [segment.ticket for segment in checkpoint.unfinished] == ["T-003"]
    assert checkpoint.resume_offset("cut") == len(material)
