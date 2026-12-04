"""Checks for the GSB1109-PERSONAL-59491 attribution model.

Run with the workspace virtualenv:
    .venv/bin/python -m pytest task_59491/ -v
"""

import os
import sys

import pytest
from thriftpy2.thrift import TMessageType

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import reconcile as rc  # noqa: E402


@pytest.fixture(scope="module")
def registry():
    return rc.ServiceRegistry()


@pytest.fixture(scope="module")
def rows(registry):
    return rc.build_canonical_rows(registry)


def test_service_definitions_drive_method_resolution(registry):
    assert set(registry.services) == {"StationTable", "TableCode"}
    assert registry.ref("StationTable", "fetch").oneway is False
    assert registry.ref("TableCode", "fetch").oneway is False
    assert registry.ref("StationTable", "notify").oneway is True

    assert {ref.key for ref in registry.resolve("fetch")} == {
        ("StationTable", "fetch"),
        ("TableCode", "fetch"),
    }
    assert {ref.key for ref in registry.resolve("站表:fetch")} == {
        ("StationTable", "fetch")}
    assert {ref.key for ref in registry.resolve("表码:fetch")} == {
        ("TableCode", "fetch")}


def test_canonical_rows_are_real_decoding_thrift_frames(rows):
    by_lineno = {row.lineno: row for row in rows}
    assert all(row.header_matches_transcript for row in rows)

    assert by_lineno[1].wire_header == {
        "api": "站表:fetch", "mtype": "CALL", "seqid": 0}
    assert by_lineno[2].wire_header["api"] == "表码:fetch"
    assert by_lineno[3].wire_header["mtype"] == "ONEWAY"
    assert "[oneway]" in by_lineno[3].payload_summary["resolved"]

    reply4 = by_lineno[4]
    assert reply4.wire_header["mtype"] == "REPLY"
    candidates = reply4.payload_summary["reply_candidates"]
    assert [entry["resolved"] for entry in candidates] == [
        "StationTable:fetch", "TableCode:fetch"]
    assert all("FetchData(lines=['line-1', 'line-2'])" in entry["success"]
               for entry in candidates)

    exception5 = by_lineno[5].payload_summary["exception"]
    assert exception5["type_name"] == "INTERNAL_ERROR"
    assert exception5["message"] == "fetch failed"


def _request_report(analysis, lineno):
    return next(item for item in analysis["requests"]
                if item["lineno"] == lineno)


def _receipt_report(analysis, lineno):
    return next(item for item in analysis["receipts"]
                if item["lineno"] == lineno)


def test_s0_cutoff_bare_reply_is_genuinely_ambiguous(registry, rows):
    analysis = rc.run_scenario(rc.SCENARIOS[0], rows, registry)["analysis"]

    assert analysis["solutions"] == [{4: 1}, {4: 2}]

    receipt4 = _receipt_report(analysis, 4)
    assert receipt4["candidate_request_linenos"] == [1, 2]
    assert receipt4["confirmed_request_lineno"] is None

    request1 = _request_report(analysis, 1)
    assert request1["status"] == rc.STATUS_AMBIGUOUS
    assert [edge["receipt_lineno"] for edge in request1["answers"]] == [4]
    assert request1["cutoff_unanswered_possible"] is True

    request2 = _request_report(analysis, 2)
    assert request2["status"] == rc.STATUS_AMBIGUOUS
    assert [edge["receipt_lineno"] for edge in request2["answers"]] == [4]
    assert request2["cutoff_unanswered_possible"] is True

    request3 = _request_report(analysis, 3)
    assert request3["status"] == rc.STATUS_NO_REPLY
    assert request3["answers"] == []


def test_s1_b_exception_pins_first_reply_to_a(registry, rows):
    analysis = rc.run_scenario(rc.SCENARIOS[1], rows, registry)["analysis"]

    assert analysis["solutions"] == [{4: 1, 5: 2}]

    receipt4 = _receipt_report(analysis, 4)
    assert receipt4["confirmed_request_lineno"] == 1
    receipt5 = _receipt_report(analysis, 5)
    assert receipt5["confirmed_request_lineno"] == 2

    request1 = _request_report(analysis, 1)
    assert request1["status"] == rc.STATUS_CONFIRMED
    assert len(request1["answers"]) == 1
    edge = request1["answers"][0]
    assert edge["receipt_lineno"] == 4
    assert edge["outcome"] == "success"

    request2 = _request_report(analysis, 2)
    assert request2["status"] == rc.STATUS_CONFIRMED
    edge = request2["answers"][0]
    assert edge["receipt_lineno"] == 5
    assert edge["outcome"] == "exception"

    assert _request_report(analysis, 3)["status"] == rc.STATUS_NO_REPLY


def test_s2_deleted_exception_recomputes_without_carryover(registry, rows):
    rc.run_scenario(rc.SCENARIOS[1], rows, registry)
    s2 = rc.run_scenario(rc.SCENARIOS[2], rows, registry)["analysis"]

    assert s2["solutions"] == [{4: 1}, {4: 2}]
    receipt4 = _receipt_report(s2, 4)
    assert receipt4["candidate_request_linenos"] == [1, 2]
    assert receipt4["confirmed_request_lineno"] is None
    assert _request_report(s2, 1)["status"] == rc.STATUS_AMBIGUOUS
    assert _request_report(s2, 2)["status"] == rc.STATUS_AMBIGUOUS
    assert _request_report(s2, 3)["status"] == rc.STATUS_NO_REPLY


def test_request_without_any_receipt_is_labeled_unanswered(registry):
    ref = registry.ref("StationTable", "fetch")
    wire_hex = rc.encode_message(
        "站表:fetch", TMessageType.CALL, 0, ref.args_cls())
    lone_request = rc.decode_row(
        rc.Row(lineno=1, conn="A", api="站表:fetch",
               mtype=TMessageType.CALL, seqid=0, wire_hex=wire_hex),
        registry)

    analysis = rc.enumerate_solutions([lone_request], registry)
    request1 = _request_report(analysis, 1)
    assert request1["status"] == rc.STATUS_UNANSWERED
    assert request1["answers"] == []


def test_full_report_serializes_and_covers_every_request():
    report = rc.analyze_all()
    assert report["question_id"] == "GSB1109-PERSONAL-59491"
    for scenario in report["scenarios"]:
        visible_requests = [row for row in scenario["rows"]
                            if row["mtype"] in ("CALL", "ONEWAY")]
        reported = {item["lineno"] for item in scenario["analysis"]["requests"]}
        assert reported == {row["lineno"] for row in visible_requests}
