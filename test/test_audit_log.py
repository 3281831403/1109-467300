from gcodeparser import Commands, audit_log
from gcodeparser.audit import checksum


def packet(body):
    return f"{body}*{checksum(body)}"


def test_checksum_matches_sample_vectors():
    assert checksum("N7 G1 X1") == 102
    assert checksum("N8 M110 N6") == 115
    assert checksum("N8 M110 N9") == 124


def test_bad_checksum_packet_is_rejected():
    report = audit_log("\n".join(["N7 G1 X9*0", "N7 G1 X1*102", "ok N7"]))
    assert [p.raw for p in report.rejected] == ["N7 G1 X9*0"]
    assert report.ambiguous == []
    assert len(report.delivered) == 1
    delivered = report.delivered[0]
    assert delivered.line.command == ("G", 1)
    assert delivered.line.params == {"X": 1}
    assert delivered.line.type == Commands.MOVE
    assert delivered.packet.raw == "N7 G1 X1*102"
    assert delivered.segment == 0


STORY_LOG = "\n".join(
    [
        "N7 G1 X9*0",
        "N7 G1 X1*102",
        "ok N7",
        "N8 M110 N6*115",
        "N8 M110 N9*124",
        "ok N8",
        "record: incomplete",
        "N7 G1 X2*101",
        "N7 G1 X3*100",
        "ok N7",
        "record: complete",
    ]
)


def test_complete_record_pins_down_reset_but_not_new_segment_packet():
    report = audit_log(STORY_LOG)
    delivered = [(d.line.command_str, d.line.params, d.segment) for d in report.delivered]
    assert delivered == [
        ("G1", {"X": 1}, 0),
        ("M110", {"N": 6}, 0),
    ]
    assert len(report.ambiguous) == 1
    ambiguous = report.ambiguous[0]
    assert ambiguous.number == 7
    assert ambiguous.segment == 1
    assert {p.raw for p in ambiguous.candidates} == {"N7 G1 X2*101", "N7 G1 X3*100"}
    assert [r.number for r in ambiguous.receipts] == [7]
    assert [r.raw_ref for r in ambiguous.receipts] == [None]


def test_pointing_receipt_selects_the_received_raw_line():
    report = audit_log(STORY_LOG + "\nok N7 -> N7 G1 X2*101")
    assert report.ambiguous == []
    moves = [(d.segment, d.packet.number, d.line.params) for d in report.delivered if d.line.type == Commands.MOVE]
    assert moves == [(0, 7, {"X": 1}), (1, 7, {"X": 2})]


def test_incomplete_record_leaves_reset_ambiguous():
    log = STORY_LOG.replace("record: complete", "record: incomplete")
    report = audit_log(log)
    assert [(d.line.command_str, d.segment) for d in report.delivered] == [("G1", 0)]
    by_number = {(a.segment, a.number): a for a in report.ambiguous}
    assert set(by_number) == {(0, 8), (1, 7)}
    assert {p.raw for p in by_number[(0, 8)].candidates} == {"N8 M110 N6*115", "N8 M110 N9*124"}


def test_retransmitted_identical_packet_is_not_ambiguous():
    log = "\n".join([packet("N3 G1 X5"), packet("N3 G1 X5"), "ok N3"])
    report = audit_log(log)
    assert report.ambiguous == []
    assert len(report.delivered) == 1
    assert report.delivered[0].line.params == {"X": 5}


def test_duplicate_receipt_in_same_segment_delivers_once():
    log = "\n".join([packet("N3 G1 X5"), "ok N3", "ok N3"])
    report = audit_log(log)
    assert len(report.delivered) == 1
    assert report.ambiguous == []


def test_multi_command_packet_delivers_all_commands_from_same_packet():
    log = "\n".join([packet("N5 G1 X1 G1 X2"), "ok N5"])
    report = audit_log(log)
    assert len(report.delivered) == 2
    assert [d.line.params for d in report.delivered] == [{"X": 1}, {"X": 2}]
    assert report.delivered[0].packet is report.delivered[1].packet


def test_reset_segment_starts_at_target_plus_one():
    log = "\n".join(
        [
            packet("N1 M110 N4"),
            "ok N1",
            packet("N5 G1 X7"),
            "ok N5",
            "record: complete",
        ]
    )
    report = audit_log(log)
    assert report.ambiguous == []
    assert [(d.line.command_str, d.segment) for d in report.delivered] == [("M110", 0), ("G1", 1)]


def test_unrecognized_log_line_raises():
    try:
        audit_log("hello world")
    except ValueError as exc:
        assert "hello world" in str(exc)
    else:
        raise AssertionError("expected ValueError")
