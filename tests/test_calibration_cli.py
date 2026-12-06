# coding=utf-8
from __future__ import unicode_literals

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(HERE, "srt_tools", "srt-calibrate")


def run(data, *args):
    env = dict(os.environ, PYTHONPATH=HERE)
    return subprocess.check_output(
        [sys.executable, TOOL, "-i", "-"] + list(args),
        input=json.dumps(data).encode("utf-8"),
        env=env,
    ).decode("utf-8")


def example_package():
    return {
        "lines": [
            {"cue": 1, "base": True, "content": "base",
             "start_us": 0, "end_us": 4000, "reel_order": 1},
            {"cue": 2, "content": "a", "start_us": 100, "end_us": 800,
             "supplier": 10, "reel_order": 1},
            {"cue": 3, "content": "b", "start_us": 200, "end_us": 2500,
             "supplier": 10, "reel_order": 2},
        ],
        "receipts": [{"index": 3, "start_us": 0, "end_us": 2000}],
    }


def test_cli_json_report():
    report = json.loads(
        run(example_package(), "--min-offset", "-3000", "--max-offset", "3000", "--json")
    )
    assert report["feasible"] is True
    assert [(item["low_us"], item["high_us"]) for item in report["ranges"]] == [
        (-100, -100),
        (-99, 199),
        (200, 499),
    ]


def test_cli_text_report_mentions_no_visible_difference():
    text = run(example_package(), "--min-offset", "-3000", "--max-offset", "3000")
    assert "FEASIBLE" in text
    assert "Authorisation by original line" in text
