"""JSON 装载层测试。"""

import json

from cpu_audit.io import audit_from_dict


def test_load_two_shifts_payload(tmp_path):
    payload = {
        "horizon": 4,
        "processes": [
            {"pid": 51, "start_time": -1, "name": "W"},
            {"pid": 52, "start_time": -1, "name": "V"},
        ],
        "readings": [
            {
                "pid": 51,
                "start_time": -1,
                "time": 0,
                "cumulative": 4,
                "kind": "initial",
            },
            {
                "pid": 52,
                "start_time": -1,
                "time": 0,
                "cumulative": 10,
                "kind": "initial",
            },
            {"pid": 51, "start_time": -1, "time": 4, "cumulative": 6},
            {"pid": 52, "start_time": -1, "time": 4, "cumulative": 12},
        ],
        "handoffs": [
            {"time": 0, "to_team": "A"},
            {"time": 2, "to_team": "B"},
        ],
        "capacity": [{"start": 0, "end": None, "rate": 1}],
    }
    path = tmp_path / "audit.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    from cpu_audit.io import load_audit

    audit = load_audit(path)
    ledger = audit.ledger()
    assert ledger["teams"]["A"].exact
    assert ledger["teams"]["A"].low == 2


def test_range_cumulative_loaded_as_band():
    audit = audit_from_dict(
        {
            "horizon": 2,
            "processes": [{"pid": 1, "start_time": 0}],
            "readings": [{"pid": 1, "start_time": 0, "time": 2, "cumulative": [2, 4]}],
            "handoffs": [{"time": 0, "to_team": "A"}],
            "capacity": [{"start": 0, "end": None, "rate": 1}],
        }
    )
    item = audit.ledger()["items"][0]
    assert item["per_team"]["A"] == (2, 2)


def test_decimal_string_stays_exact(tmp_path):
    payload = {
        "horizon": 4,
        "processes": [{"pid": 51, "start_time": -1, "name": "W"}],
        "readings": [
            {
                "pid": 51,
                "start_time": -1,
                "time": 0,
                "cumulative": 4,
                "kind": "initial",
            },
            {"pid": 51, "start_time": -1, "time": 2, "cumulative": "5.25"},
            {"pid": 51, "start_time": -1, "time": 4, "cumulative": 6},
        ],
        "handoffs": [
            {"time": 0, "to_team": "A"},
            {"time": 2, "to_team": "B"},
        ],
        "capacity": [{"start": 0, "end": None, "rate": 1}],
    }
    audit = audit_from_dict(payload)
    item = audit.ledger()["items"][0]
    assert item["per_team"]["A"].low == 1.25
    assert item["per_team"]["B"].low == 0.75
