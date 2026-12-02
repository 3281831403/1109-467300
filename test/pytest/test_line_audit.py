import json
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from ttp import ttp
from ttp.ttp import render_line_audit_ticket

SAMPLE_DATA = """CAB=A
SLOT BAD
验机说明正文-第一柜卡槽说明
CAB=A
SLOT OK
验机说明正文-槽体条码
SLOT_CLOSE done
验机说明正文-槽体条码
"""

SAMPLE_TEMPLATE = """
<template name="inbound_check" results="per_template">
<group name="cabinets.CAB-{{ cab }}">
CAB={{ cab }}
<group name="slots.SLOT-{{ slot }}">
SLOT {{ slot | equal("OK") }}
{{ note | _line_ }}
SLOT_CLOSE {{ ignore }} {{ _end_ }}
</group>
</group>
</template>
"""

EXPECTED_NORMAL_RESULT = {
    "inbound_check": {
        "cabinets": {
            "CAB-A": {"slots": {"SLOT-OK": {"note": "验机说明正文-槽体条码"}}}
        }
    }
}


def build_parser(template=SAMPLE_TEMPLATE, data=SAMPLE_DATA):
    parser = ttp(data=data, template=template, log_level="ERROR")
    parser.parse()
    return parser


def test_normal_shipping_result_still_follows_current_parser():
    parser = build_parser()
    result = parser.result(structure="dictionary")
    assert result == EXPECTED_NORMAL_RESULT
    assert parser.result() == [EXPECTED_NORMAL_RESULT["inbound_check"]]


def test_line2_first_cabinet_ambiguous_start_is_rejected_by_its_own_condition():
    parser = build_parser()
    ticket = parser.audit_line(line_number=2)

    assert ticket is not None
    assert ticket["query"] == {"line_number": 2, "line_text": "SLOT BAD"}
    assert ticket["source"]["template"] == "inbound_check"
    assert ticket["touched_rules"] is True

    events = ticket["rule_events"]
    assert len(events) == 2

    start_event = next(event for event in events if event["rule"]["action"] == "start")
    line_event = next(event for event in events if event["rule"]["is_line_capture"])

    assert start_event["rule"]["group"].endswith("slots.SLOT-{{ slot }}")
    assert start_event["rule"]["template_line_no"] == 2
    assert start_event["rule"]["template_line"] == 'SLOT {{ slot | equal("OK") }}'
    assert start_event["captured"] == {"slot": "BAD"}
    assert start_event["status"] == "condition_rejected"
    assert start_event["rejection"] == {
        "variable": "slot",
        "function": "equal",
        "args": ["OK"],
        "kwargs": {},
        "value": "BAD",
    }
    equal_step = next(step for step in start_event["chain"] if step["function"] == "equal")
    assert equal_step["flag"] is False
    assert line_event["rule"]["template_line"] == "{{ note | _line_ }}"
    assert line_event["status"] == "accepted"
    assert line_event["captured"] == {"note": "SLOT BAD"}

    decision = ticket["decision"]
    assert decision["line"] == 2
    assert decision["outcome"] == "false_start_rejected"
    selected = next(candidate for candidate in decision["candidates"] if candidate["selected"])
    assert selected["rule"]["action"] == "start"
    assert selected["rule"]["template_line"].startswith("SLOT")
    assert selected["match_status"] == "condition_rejected"
    assert len(decision["candidates"]) == 2

    before = decision["state_before"]
    after = decision["state_after"]
    assert [item["group"] for item in before["started_groups"]] == [
        "cabinets.CAB-{{ cab }}"
    ]
    assert before["started_groups"][0]["current_instance_id"] == 1
    assert before["ended_groups"] == []
    assert after["ended_groups"] == [
        "cabinets.CAB-{{ cab }}.slots.SLOT-{{ slot }}"
    ]

    resolution = ticket["resolution"]
    assert resolution["verdict"] == "rejected_by_match_condition"
    assert resolution["record"] is None
    assert resolution["deciding_rule"]["template_line"] == 'SLOT {{ slot | equal("OK") }}'
    assert resolution["rejection"]["function"] == "equal"

    rendered = parser.audit_line(line_number=2, as_text=True)
    assert "查账小单" in rendered
    assert "原行 #2" in rendered
    assert "SLOT BAD" in rendered
    assert "equal" in rendered
    assert "条件拒绝" in rendered
    assert "false_start_rejected" in rendered


def test_instance_ledger_follows_real_starts_not_last_same_key():
    parser = build_parser()
    ticket = parser.audit_line(line_number=2)
    instances = ticket["instances"]

    cabinets = [
        instance
        for instance in instances
        if instance["group"] == "cabinets.CAB-{{ cab }}"
    ]
    assert [
        (instance["instance_id"], instance["start_line"], ".".join(instance["path_resolved"]))
        for instance in cabinets
    ] == [(1, 1, "cabinets.CAB-A"), (2, 4, "cabinets.CAB-A")]
    assert cabinets[0]["status"] == "superseded"
    assert cabinets[1]["status"] == "open"

    slot = next(
        instance
        for instance in instances
        if instance["group"].endswith("slots.SLOT-{{ slot }}")
    )
    assert slot["instance_id"] == 3
    assert slot["parent_instance_id"] == 2
    assert slot["path_resolved"] == ["cabinets", "CAB-A", "slots", "SLOT-OK"]
    assert slot["start_line"] == 5
    assert slot["start_text"] == "SLOT OK"
    assert slot["end_line"] == 7
    assert slot["end_text"] == "SLOT_CLOSE done"
    assert slot["end_rule_template_line"] == "SLOT_CLOSE {{ ignore }} {{ _end_ }}"
    assert slot["status"] == "ended"


def test_line6_body_merges_into_second_cabinet_slot_record():
    parser = build_parser()
    ticket = parser.audit_line(line_number=6)
    assert ticket["rule_events"][0]["rule"]["action"] == "join"
    decision = ticket["decision"]
    assert decision["outcome"] == "dispatched"
    assert decision["dispatched_action"] == "join"
    resolution = ticket["resolution"]
    assert resolution["verdict"] == "merged_into_record"
    assert resolution["record"]["instance_id"] == 3
    assert resolution["record"]["path"] == "cabinets.CAB-A.slots.SLOT-OK"
    assert resolution["record"]["start_line"] == 5


def test_line7_end_rule_closes_the_real_slot_instance():
    parser = build_parser()
    ticket = parser.audit_line(line_number=7)
    assert ticket["rule_events"][0]["rule"]["action"] == "end"
    assert ticket["resolution"]["verdict"] == "group_end_recorded"
    assert ticket["resolution"]["record"]["instance_id"] == 3
    assert ticket["resolution"]["record"]["end_line"] == 7


def test_line8_repeated_body_is_blocked_by_end_boundary_with_full_ledger():
    parser = build_parser()
    ticket = parser.audit_line(line_number=8)

    assert ticket["query"]["line_text"] == "验机说明正文-槽体条码"
    assert ticket["rule_events"] == []
    assert ticket["decision"] is None

    resolution = ticket["resolution"]
    assert resolution["verdict"] == "blocked_by_group_boundary"
    blocked = resolution["blocked_by"]
    assert blocked["kind"] == "end_window"
    assert blocked["end_line"] == 7
    assert blocked["end_text"] == "SLOT_CLOSE done"
    assert blocked["end_rule"] == "SLOT_CLOSE {{ ignore }} {{ _end_ }}"

    assert blocked["cabinet_instance"] == {
        "instance_id": 2,
        "group": "cabinets.CAB-{{ cab }}",
        "path": "cabinets.CAB-A",
        "start_line": 4,
        "start_text": "CAB=A",
        "status": "open",
        "end_line": None,
    }
    assert blocked["slot_instance"]["instance_id"] == 3
    assert blocked["slot_instance"]["path"] == "cabinets.CAB-A.slots.SLOT-OK"
    assert blocked["slot_instance"]["start_line"] == 5
    assert blocked["slot_instance"]["end_line"] == 7

    summary = ticket["summary"]
    assert "原行 #8" in summary
    assert "结束行 #7" in summary
    assert "原行 #4" in summary
    assert "第 2 次真实开始" in summary

    rendered = render_line_audit_ticket(ticket)
    assert "原行 #8" in rendered
    assert "SLOT_CLOSE done" in rendered
    assert "实例 #2" in rendered
    assert "实例 #3" in rendered
    assert "组窗口边界" in rendered


def test_audit_query_by_text_and_unknown_line():
    parser = build_parser()
    by_text = parser.audit_line(line_text="SLOT BAD")
    assert by_text is not None
    assert by_text["query"]["line_number"] == 2

    by_substring = parser.audit_line(line_text="SLOT_CLOSE")
    assert by_substring["query"]["line_number"] == 7

    assert parser.audit_line(line_number=99) is None
    assert parser.audit_line(line_text="no-such-line-xyz") is None


def test_audit_ticket_is_json_serializable():
    parser = build_parser()
    for line_number in (2, 3, 5, 6, 7, 8):
        ticket = parser.audit_line(line_number=line_number)
        encoded = json.dumps(ticket, ensure_ascii=False)
        assert isinstance(encoded, str) and encoded


def test_line_audit_formatter_route_returns_ticket_next_to_results():
    parser = build_parser()
    rendered_list = parser.result(format="line_audit", line_number=2)
    assert isinstance(rendered_list, list)
    assert len(rendered_list) == 1
    ticket_text = rendered_list[0]
    assert "查账小单" in ticket_text
    assert "原行 #2" in ticket_text
    assert "SLOT BAD" in ticket_text


def test_review_never_reinvokes_counting_match_and_group_callbacks():
    match_calls = {"count": 0}
    group_calls = {"count": 0}

    def counting_match(data):
        match_calls["count"] += 1
        return data, None

    def counting_group(data):
        group_calls["count"] += 1
        return data, None

    counter_template = """
<template name="counter_sample" results="per_template">
<group name="cabinets.CAB-{{ cab }}">
CAB={{ cab }}
<group name="slots.SLOT-{{ slot }}" chain="audit_group_tick">
SLOT {{ slot | audit_count | equal("OK") }}
{{ note | _line_ }}
SLOT_CLOSE {{ ignore }} {{ _end_ }}
</group>
</group>
</template>
"""

    parser = ttp(log_level="ERROR")
    parser.add_function(counting_match, scope="match", name="audit_count")
    parser.add_function(counting_group, scope="group", name="audit_group_tick")
    parser.add_template(counter_template)
    parser.add_input(data=SAMPLE_DATA, template_name="_all_")
    parser.parse()

    assert match_calls["count"] == 2
    assert group_calls["count"] == 1

    ticket_before = json.dumps(
        parser.audit_line(line_number=2), ensure_ascii=False, sort_keys=True
    )
    for _ in range(3):
        parser.audit_line(line_number=2)
        parser.audit_line(line_number=8)
        parser.audit_line(line_number=2, as_text=True)
        parser.audit_line(line_text="SLOT OK")
        parser.result(format="line_audit", line_number=2)
        render_line_audit_ticket(parser.audit_line(line_number=8))

    ticket_after = json.dumps(
        parser.audit_line(line_number=2), ensure_ascii=False, sort_keys=True
    )
    assert ticket_before == ticket_after
    assert match_calls["count"] == 2
    assert group_calls["count"] == 1


def test_audit_aliases_share_same_query_entrypoint():
    parser = build_parser()
    primary = parser.audit_line(line_number=8)
    for alias_name in ("line_audit", "trace_line", "line_trace", "get_line_audit"):
        alias = getattr(parser, alias_name)
        assert alias(line_number=8)["query"]["line_number"] == primary["query"]["line_number"]
