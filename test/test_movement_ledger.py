import csv
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from gcodeparser import (
    CoordinateLedger,
    GcodeParser,
    LedgerEntry,
    MovementLedger,
    build_coordinate_ledger,
    build_ledger_from_file,
    build_movement_ledger,
    parse_gcode_lines,
)
from gcodeparser.ledger import parse_command_key

REPO_ROOT = Path(__file__).resolve().parent.parent

# The exact worked example from the task brief.
SCENARIO = """\
G0 X100
G92 X0 G91 G20 G1 X1
G90 G21 G1 X20
"""


def test_prompt_worked_example_machine_coordinates():
    ledger = build_movement_ledger(SCENARIO)

    assert isinstance(ledger, MovementLedger)
    assert not ledger.stopped
    assert ledger.stop is None
    movements = ledger.movements
    assert len(movements) == 3

    first, second, third = movements

    # G0 X100 from the all-zero start in mm/absolute mode.
    assert (first.line_number, first.command_number, first.command) == (1, 1, "G0")
    assert first.start == {"X": 0.0, "Y": 0.0, "Z": 0.0}
    assert first.end["X"] == 100.0
    assert first.end["Y"] == 0.0
    assert first.units == "mm"
    assert first.distance_mode == "absolute"
    assert first.work_end["X"] == 100.0

    # Same physical line as G92/G91/G20: the G1 is the 4th command on line 2.
    assert (second.line_number, second.command_number, second.command) == (2, 4, "G1")
    assert second.start["X"] == 100.0
    assert second.end["X"] == pytest.approx(125.4, abs=1e-9)
    assert second.end["Y"] == 0.0
    assert second.units == "inch"
    assert second.distance_mode == "relative"
    assert second.params == {"X": 1}
    # G92 X0 shifted the displayed origin by +100 mm on X only.
    assert second.work_start["X"] == 0.0
    assert second.work_end["X"] == pytest.approx(25.4, abs=1e-9)

    # Restore mm/absolute; workpiece X20 maps to machine X = 20 + 100.
    assert (third.line_number, third.command_number, third.command) == (3, 3, "G1")
    assert third.units == "mm"
    assert third.distance_mode == "absolute"
    assert third.start["X"] == pytest.approx(125.4, abs=1e-9)
    assert third.end["X"] == 120.0
    assert third.end["Y"] == 0.0
    assert third.work_end["X"] == 20.0


def test_g92_origin_event_records_per_axis_offset():
    ledger = build_movement_ledger(SCENARIO)
    origin_events = ledger.events_of("origin")
    assert len(origin_events) == 1
    event = origin_events[0]
    assert (event.line_number, event.command_number, event.command) == (2, 1, "G92")
    assert event.detail["axes"] == ["X"]
    assert event.detail["offset_after"] == {"X": 100.0, "Y": 0.0, "Z": 0.0}

    # Mode switches are timeline events, never movement segments.
    switch_events = [(e.line_number, e.command_number, e.kind) for e in ledger.events]
    assert (2, 2, "distance_mode") in switch_events  # G91
    assert (2, 3, "units") in switch_events  # G20
    assert (3, 1, "distance_mode") in switch_events  # G90
    assert (3, 2, "units") in switch_events  # G21
    assert len(ledger.events) == 5  # 1 origin + 2 mode on line 2 + 2 on line 3


def test_modal_switches_on_separate_lines_are_equivalent():
    gcode = """\
G0 X100
G92 X0
G91
G20
G1 X1
G90
G21
G1 X20
"""
    ledger = build_movement_ledger(gcode)
    assert not ledger.stopped
    xs = [m.end["X"] for m in ledger.movements]
    assert xs == [100.0, pytest.approx(125.4, abs=1e-9), 120.0]
    assert [(m.line_number, m.command_number) for m in ledger.movements] == [
        (1, 1),
        (5, 1),
        (8, 1),
    ]


def test_omitted_axes_keep_position_and_g92_is_per_axis():
    gcode = """\
G0 Y50
G0 X100
G92 X0
G1 X10
"""
    ledger = build_movement_ledger(gcode)
    assert not ledger.stopped
    first, second, third = ledger.movements

    assert first.end["Y"] == 50.0
    assert second.end["X"] == 100.0
    assert second.end["Y"] == 50.0  # X move without Y keeps the old Y

    offset = ledger.events_of("origin")[0].detail["offset_after"]
    assert offset == {"X": 100.0, "Y": 0.0, "Z": 0.0}  # resetting X does not move Y origin

    assert third.end["X"] == 110.0  # workpiece X10 + X offset 100
    assert third.end["Y"] == 50.0  # Y never rewritten and Y offset untouched
    assert third.work_end["Y"] == 50.0


def test_every_parsed_command_is_accounted_for():
    gcode = SCENARIO
    parsed = list(parse_gcode_lines(gcode))
    assert len(parsed) == 8  # 1 + 4 + 3 commands

    ledger = build_movement_ledger(gcode)
    motion_commands = len(ledger.movements)
    timeline_commands = len(ledger.events)
    assert motion_commands + timeline_commands == len(parsed)


def test_same_position_reached_by_two_actions_stays_two_rows():
    gcode = "G0 X10 G0 X20 G0 X10\n"
    ledger = build_movement_ledger(gcode)
    assert len(ledger.movements) == 3
    assert [m.seq for m in ledger.movements] == [1, 2, 3]
    assert [m.command_number for m in ledger.movements] == [1, 2, 3]
    assert [m.end["X"] for m in ledger.movements] == [10.0, 20.0, 10.0]
    # The two independent arrivals at X10 are distinct ledger rows.
    assert ledger.movements[0].seq != ledger.movements[2].seq
    assert ledger.movements[0].line_text == "G0 X10 G0 X20 G0 X10"


def test_unregistered_origin_device_command_stops_at_affected_field():
    gcode = """\
G0 X100
G92 X0
G1 X20
M900 X0 ; vendor zero-point command
G1 X50
"""
    ledger = build_movement_ledger(gcode)

    assert ledger.stopped is True
    stop = ledger.stop
    assert stop is not None
    assert stop.reason == "unregistered_origin_command"
    assert (stop.line_number, stop.command_number, stop.command) == (4, 1, "M900")
    assert stop.affected_fields == ["X"]
    assert stop.params == {"X": 0}
    assert stop.line_text.startswith("M900 X0")

    # Records before the stop remain valid; later absolute points are not guessed.
    assert [m.seq for m in ledger.movements] == [1, 2]
    assert ledger.movements[-1].end["X"] == 120.0
    assert all(m.line_number <= 3 for m in ledger.movements)
    assert any(event.kind == "stop" for event in ledger.events)

    data = ledger.to_dict()
    assert data["stopped"] is True
    assert data["stop"]["command"] == "M900"
    assert len(data["movements"]) == 2


def test_stop_at_field_mid_line_skips_later_commands_on_same_line():
    gcode = "G1 X5 M999 X2 G1 X10\n"
    ledger = build_movement_ledger(gcode)
    assert len(ledger.movements) == 1
    assert ledger.movements[0].end["X"] == 5.0
    assert ledger.stop is not None
    assert (ledger.stop.line_number, ledger.stop.command_number) == (1, 2)
    assert ledger.stop.command == "M999"
    assert ledger.stop.affected_fields == ["X"]


@pytest.mark.parametrize("command", ["G10 X0 Y0", "G28", "G30", "G54", "G59 X1", "M206 X-2"])
def test_known_frame_commands_always_stop(command):
    ledger = build_movement_ledger(f"G0 X10\n{command}\nG1 X20\n")
    assert ledger.stopped
    assert ledger.stop is not None
    assert ledger.stop.reason == "unregistered_origin_command"
    assert ledger.stop.command == command.split()[0]
    assert len(ledger.movements) == 1
    assert ledger.movements[0].end["X"] == 10.0


def test_harmless_device_commands_are_events_and_ledger_continues():
    gcode = """\
G21
M106 S255
M104 S200
G1 X10
T0
M116 ; wait
"""
    ledger = build_movement_ledger(gcode)
    assert not ledger.stopped
    assert len(ledger.movements) == 1
    assert ledger.movements[0].end["X"] == 10.0
    unhandled = [e.command for e in ledger.events if e.kind == "unhandled"]
    assert "M106" in unhandled
    assert "M104" in unhandled
    assert "T0" in unhandled
    assert "M116" in unhandled


def test_extra_origin_command_registry_and_strict_mode():
    gcode = "G0 X1\nM777 P1\nG1 X2\n"

    # Without registration, a param-less device command is treated as harmless.
    default = build_movement_ledger(gcode)
    assert not default.stopped
    assert len(default.movements) == 2

    # Caller registers the device zero command explicitly.
    registered = build_movement_ledger(gcode, origin_commands=["M777"])
    assert registered.stopped
    assert registered.stop.command == "M777"
    assert len(registered.movements) == 1

    # Strict mode stops on every unregistered command.
    strict = build_movement_ledger(gcode, strict_unhandled=True)
    assert strict.stopped
    assert strict.stop.reason == "strict_unhandled"
    assert strict.stop.command == "M777"


def test_build_from_gcodelines_and_file(tmp_path):
    lines = list(parse_gcode_lines(SCENARIO))
    ledger_from_lines = MovementLedger.from_lines(lines, raw_lines=SCENARIO.splitlines())
    assert len(ledger_from_lines.movements) == 3
    assert ledger_from_lines.movements[1].end["X"] == pytest.approx(125.4)

    gcode_file = tmp_path / "record.gcode"
    gcode_file.write_text(SCENARIO, encoding="utf-8")
    ledger_from_file = build_ledger_from_file(gcode_file)
    assert ledger_from_file.source == str(gcode_file)
    assert ledger_from_file.movements[2].end["X"] == 120.0

    # The facade also accepts a path string and plain gcode text.
    assert build_movement_ledger(str(gcode_file)).movements[0].end["X"] == 100.0
    assert build_movement_ledger(SCENARIO).movements[0].end["X"] == 100.0


def test_gcode_parser_still_reads_normally_and_feeds_ledger():
    with pytest.warns(DeprecationWarning):
        parser = GcodeParser(SCENARIO)
    assert len(parser.lines) == 8  # ordinary GcodeLine reading behaviour unchanged

    ledger = parser.movement_ledger()
    assert len(ledger.movements) == 3
    assert ledger.movements[1].end["X"] == pytest.approx(125.4)
    assert ledger.movements[2].end["X"] == 120.0


def test_public_aliases_and_entry_types():
    assert build_coordinate_ledger is build_movement_ledger
    assert CoordinateLedger is MovementLedger
    assert LedgerEntry.__name__ == "MovementRecord"
    ledger = build_coordinate_ledger(SCENARIO)
    assert isinstance(ledger.movements[0], LedgerEntry)
    assert parse_command_key("g92") == ("G", 92)
    assert parse_command_key("M206") == ("M", 206)
    with pytest.raises(ValueError):
        parse_command_key("X10")


def test_json_and_csv_serialization():
    ledger = build_movement_ledger(SCENARIO)

    payload = json.loads(ledger.to_json())
    assert payload["stopped"] is False
    assert payload["source"] is None
    assert payload["initial_state"]["units"] == "mm"
    assert payload["final_state"]["machine"]["X"] == 120.0
    assert payload["movements"][1]["end"]["X"] == pytest.approx(125.4)
    assert payload["events"][0]["command"] == "G92"

    rows = list(csv.DictReader(io.StringIO(ledger.to_csv())))
    assert len(rows) == 3
    assert rows[0]["command"] == "G0"
    assert float(rows[0]["end_x_mm"]) == 100.0
    assert float(rows[1]["end_x_mm"]) == pytest.approx(125.4)
    assert rows[1]["command_number"] == "4"
    assert rows[2]["work_end_x"] == "20.0"


def test_write_json_and_csv(tmp_path):
    ledger = build_movement_ledger(SCENARIO)
    json_path = tmp_path / "ledger.json"
    csv_path = tmp_path / "ledger.csv"
    ledger.write_json(json_path)
    ledger.write_csv(csv_path)
    assert json.loads(json_path.read_text(encoding="utf-8"))["movements"]
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    assert len(rows) == 3


def test_table_contains_key_facts():
    table = build_movement_ledger(SCENARIO).table()
    assert "Movement coordinate ledger" in table
    assert "1:1" in table and "2:4" in table and "3:3" in table
    assert "125.400" in table and "120.000" in table
    assert "G92 origin set for [X]" in table


def test_cli_json_and_csv(tmp_path):
    gcode_file = tmp_path / "bed.gcode"
    gcode_file.write_text(SCENARIO, encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, "-m", "gcodeparser.ledger", str(gcode_file), "--format", "json"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["stopped"] is False
    assert [m["end"]["X"] for m in payload["movements"]] == [100.0, pytest.approx(125.4), 120.0]
    assert payload["movements"][1]["command_number"] == 4

    csv_proc = subprocess.run(
        [sys.executable, "ledger.py", str(gcode_file), "--format", "csv"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert csv_proc.returncode == 0, csv_proc.stderr
    rows = list(csv.DictReader(io.StringIO(csv_proc.stdout)))
    assert len(rows) == 3

    out_csv = tmp_path / "out.csv"
    file_proc = subprocess.run(
        [sys.executable, "-m", "gcodeparser.ledger", str(gcode_file), "-o", str(out_csv)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert file_proc.returncode == 0, file_proc.stderr
    assert out_csv.exists()
    assert len(list(csv.DictReader(out_csv.open(encoding="utf-8")))) == 3


def test_cli_reports_stop_and_fail_flag(tmp_path):
    gcode_file = tmp_path / "trap.gcode"
    gcode_file.write_text("G0 X10\nM900 X0\nG1 X20\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, "-m", "gcodeparser.ledger", str(gcode_file), "--format", "json"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["stopped"] is True
    assert payload["stop"]["command"] == "M900"

    strict_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gcodeparser.ledger",
            str(gcode_file),
            "--fail-on-stop",
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert strict_proc.returncode == 3
    assert "STOPPED" in strict_proc.stdout
