"""从留存轮询 JSON 装载核账输入。

JSON 结构（小数建议写成字符串，保证有理精确，例如 "5.25"）：

{
  "horizon": 4,
  "processes": [
    {"pid": 51, "start_time": -1, "name": "W"},
    {"pid": 52, "start_time": -1, "name": "V"}
  ],
  "readings": [
    {"pid": 51, "start_time": -1, "time": 0, "cumulative": 4, "kind": "initial"},
    {"pid": 52, "start_time": -1, "time": 0, "cumulative": 10, "kind": "initial"},
    {"pid": 51, "start_time": -1, "time": 4, "cumulative": 6},
    {"pid": 52, "start_time": -1, "time": 4, "cumulative": 12}
  ],
  "handoffs": [
    {"time": 0, "to_team": "A"},
    {"time": 2, "to_team": "B"}
  ],
  "capacity": [
    {"start": 0, "end": null, "rate": 1}
  ]
}

cumulative 也可以是 [下限, 上限] 两元素数组，表示留存快照本身只是
不确定带；后续核账会用共享容量把它夹到可实现范围。
"""

import json

from .model import CapacitySegment, Handoff, Process, Reading, frac


def load_audit(path):
    with open(path, encoding="utf-8") as handle:
        return audit_from_dict(json.load(handle))


def audit_from_dict(data):
    from .model import Audit

    processes = [
        Process(
            pid=int(item["pid"]),
            start_time=frac(item["start_time"]),
            name=item.get("name"),
        )
        for item in data["processes"]
    ]
    readings = []
    for item in data["readings"]:
        cumulative = item["cumulative"]
        if isinstance(cumulative, list):
            cumulative = (frac(cumulative[0]), frac(cumulative[1]))
        else:
            cumulative = frac(cumulative)
        readings.append(
            Reading(
                pid=int(item["pid"]),
                start_time=frac(item["start_time"]),
                time=frac(item["time"]),
                cumulative=cumulative,
                kind=item.get("kind", "poll"),
            )
        )
    handoffs = [
        Handoff(
            time=frac(item["time"]),
            to_team=str(item["to_team"]),
            pid=None if item.get("pid") is None else int(item["pid"]),
            start_time=(
                None if item.get("start_time") is None else frac(item["start_time"])
            ),
        )
        for item in data["handoffs"]
    ]
    capacity = [
        CapacitySegment(
            start=frac(item["start"]),
            end=None if item.get("end") is None else frac(item["end"]),
            rate=frac(item["rate"]),
        )
        for item in data["capacity"]
    ]
    return Audit(
        processes=processes,
        readings=readings,
        handoffs=handoffs,
        capacity_segments=capacity,
        horizon=frac(data["horizon"]),
    )
