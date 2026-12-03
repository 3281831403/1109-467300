"""Tests for the GTFS blank-time audit engine.

The A/B fixture under ``gtfs_audit/example`` encodes the fully specified
instance from the task statement (A: 23:58 departure at stop 1, blank
middle stop, 24:13 arrival at the terminal; 4-6 min runs, 2-4 min dwell;
A->B handover >= 4 min; B departs 24:16).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from gtfs_audit.audit import audit_feed
from gtfs_audit.cli import main as cli_main
from gtfs_audit.timeutil import format_clock, parse_clock

EXAMPLE = Path(__file__).parent / "example"
EXAMPLE_GTFS = EXAMPLE / "gtfs" / "stop_times.txt"
EXAMPLE_RULES = EXAMPLE / "travel_rules.csv"
EXAMPLE_HANDOVER = EXAMPLE / "handover_rules.csv"

D_A1 = 23 * 3600 + 58 * 60   # 23:58:00
A_A3 = 24 * 3600 + 13 * 60   # 24:13:00
D_B1 = 24 * 3600 + 16 * 60   # 24:16:00


def test_past_midnight_clock_semantics():
    assert parse_clock("23:58:00") == D_A1
    assert parse_clock("24:13:00") == A_A3
    assert parse_clock("24:16:00") == D_B1
    assert parse_clock("") is None
    assert format_clock(86580) == "24:03:00"
    assert format_clock(A_A3) == "24:13:00"


def test_example_ranges_match_hand_calculation():
    result = audit_feed(str(EXAMPLE_GTFS.parent), str(EXAMPLE_RULES), str(EXAMPLE_HANDOVER))
    by_key = {
        (item.trip_id, item.stop_sequence, item.field): item
        for item in result.ranges
    }
    arrival = by_key[("A", 2, "arrival_time")]
    departure = by_key[("A", 2, "departure_time")]

    assert (arrival.earliest_seconds, arrival.latest_seconds) == (86580, 86640)
    assert (arrival.earliest, arrival.latest) == ("24:03:00", "24:04:00")
    assert (departure.earliest_seconds, departure.latest_seconds) == (86820, 86880)
    assert (departure.earliest, departure.latest) == ("24:07:00", "24:08:00")


def test_brute_force_feasible_set_confirms_bounds_and_excludes_24_02():
    feasible_pairs = []
    for arrival in range(D_A1, A_A3 + 1):
        for departure in range(arrival, A_A3 + 1):
            run_one = arrival - D_A1
            dwell = departure - arrival
            run_two = A_A3 - departure
            if 240 <= run_one <= 360 and 120 <= dwell <= 240 and 240 <= run_two <= 360:
                feasible_pairs.append((arrival, departure))

    arrivals = {pair[0] for pair in feasible_pairs}
    departures = {pair[1] for pair in feasible_pairs}

    assert min(arrivals) == 86580 and max(arrivals) == 86640
    assert min(departures) == 86820 and max(departures) == 86880
    assert 86520 not in arrivals  # 24:02 cannot reach 24:13 even with max dwell+run

    result = audit_feed(str(EXAMPLE_GTFS.parent), str(EXAMPLE_RULES), str(EXAMPLE_HANDOVER))
    filled_arrival = result.assignment["A|2|arr"]
    filled_departure = result.assignment["A|2|dep"]
    assert (filled_arrival, filled_departure) in feasible_pairs


def test_filled_table_preserves_registered_strings_and_is_coherent():
    result = audit_feed(str(EXAMPLE_GTFS.parent), str(EXAMPLE_RULES), str(EXAMPLE_HANDOVER))
    rows = {(row["trip_id"], row["stop_sequence"]): row for row in result.filled_rows}

    assert rows[("A", "1")]["arrival_time"] == "23:58:00"
    assert rows[("A", "1")]["departure_time"] == "23:58:00"
    assert rows[("A", "3")]["arrival_time"] == "24:13:00"
    assert rows[("A", "3")]["departure_time"] == "24:13:00"
    assert rows[("B", "1")]["departure_time"] == "24:16:00"
    assert rows[("A", "2")]["arrival_time"] == "24:04:00"
    assert rows[("A", "2")]["departure_time"] == "24:08:00"

    # Directly re-check every timing/dwell rule against the emitted table.
    a2_arr = parse_clock(rows[("A", "2")]["arrival_time"])
    a2_dep = parse_clock(rows[("A", "2")]["departure_time"])
    a1_dep = parse_clock(rows[("A", "1")]["departure_time"])
    a3_arr = parse_clock(rows[("A", "3")]["arrival_time"])
    assert 240 <= a2_arr - a1_dep <= 360
    assert 120 <= a2_dep - a2_arr <= 240
    assert 240 <= a3_arr - a2_dep <= 360


def test_handover_conflict_carries_rule_and_both_original_rows():
    result = audit_feed(str(EXAMPLE_GTFS.parent), str(EXAMPLE_RULES), str(EXAMPLE_HANDOVER))
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]

    assert conflict.kind == "handover"
    assert conflict.gap_seconds == 180
    assert conflict.required_min_seconds == 240
    assert conflict.deficit_seconds == 60

    assert conflict.rule["source"].endswith("handover_rules.csv")
    assert conflict.rule["file_line"] == 2
    assert conflict.rule["raw_row"]["handover_id"] == "H-AB"
    assert conflict.rule["raw_row"]["min_handover_seconds"] == "240"

    refs = {
        (ref["trip_id"], ref["stop_sequence"], ref["field"]): ref
        for ref in conflict.gtfs_rows
    }
    assert ("A", 3, "arrival_time") in refs
    assert ("B", 1, "departure_time") in refs
    assert refs[("A", 3, "arrival_time")]["file_line"] == 4
    assert refs[("B", 1, "departure_time")]["file_line"] == 5
    assert refs[("A", 3, "arrival_time")]["raw_row"]["stop_id"] == "HANDOFF"
    assert refs[("B", 1, "departure_time")]["raw_row"]["stop_id"] == "HANDOFF"

    breach_kinds = {(v["kind"], v["breach_seconds"]) for v in result.validator_violations}
    assert ("handover_min", 60) in breach_kinds
    assert not any(
        kind.startswith(("travel", "dwell", "pin")) for kind, _ in breach_kinds
    )


def _write_mini_feed(base: Path, *, handover_min: str) -> tuple[Path, Path, Path]:
    gtfs_dir = base / "gtfs"
    gtfs_dir.mkdir(parents=True)
    (gtfs_dir / "agency.txt").write_text(
        "agency_id,agency_name,agency_url,agency_timezone\n"
        "D,Demo,https://example.invalid,Asia/Shanghai\n",
        encoding="utf-8",
    )
    (gtfs_dir / "stops.txt").write_text(
        "stop_id,stop_name,stop_lat,stop_lon\n"
        "S1,One,1,1\nS2,Two,2,2\nH,Hand,3,3\n",
        encoding="utf-8",
    )
    (gtfs_dir / "routes.txt").write_text(
        "route_id,agency_id,route_short_name,route_long_name,route_type\n"
        "R,D,T,Line,3\n",
        encoding="utf-8",
    )
    (gtfs_dir / "trips.txt").write_text(
        "route_id,service_id,trip_id,trip_headsign,direction_id\n"
        "R,SVC,A,Ahead,0\nR,SVC,B,Bhead,1\n",
        encoding="utf-8",
    )
    (gtfs_dir / "calendar.txt").write_text(
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        "SVC,1,1,1,1,1,1,1,20261204,20261205\n",
        encoding="utf-8",
    )
    (gtfs_dir / "stop_times.txt").write_text(
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "A,23:58:00,23:58:00,S1,1\n"
        "A,,,S2,2\n"
        "A,24:13:00,24:13:00,H,3\n"
        "B,24:16:00,24:16:00,H,1\n",
        encoding="utf-8",
    )
    rules = base / "rules.csv"
    rules.write_text(
        "trip_id,stop_sequence,min_travel_seconds,max_travel_seconds,min_dwell_seconds,max_dwell_seconds\n"
        "A,1,240,360,,\n"
        "A,2,240,360,120,240\n",
        encoding="utf-8",
    )
    handover = base / "handover.csv"
    handover.write_text(
        "handover_id,prev_trip_id,next_trip_id,min_handover_seconds\n"
        f"H1,A,B,{handover_min}\n",
        encoding="utf-8",
    )
    return gtfs_dir, rules, handover


def test_feasible_handover_gap_produces_no_conflict(tmp_path):
    gtfs, rules, handover = _write_mini_feed(tmp_path, handover_min="120")
    result = audit_feed(str(gtfs), str(rules), str(handover))
    assert result.conflicts == []
    assert result.core_consistent is True
    assert result.validator_violations == []


def test_cli_writes_all_artifacts(tmp_path):
    out = tmp_path / "out"
    exit_code = cli_main(
        [
            "--gtfs", str(EXAMPLE_GTFS.parent),
            "--rules", str(EXAMPLE_RULES),
            "--handover", str(EXAMPLE_HANDOVER),
            "--out", str(out),
            "--no-partridge-check",
        ]
    )
    assert exit_code == 0
    assert (out / "ranges.json").exists()
    assert (out / "conflicts.json").exists()
    assert (out / "stop_times_filled.csv").exists()
    assert (out / "audit_summary.md").exists()
    ranges = json.loads((out / "ranges.json").read_text(encoding="utf-8"))
    assert len(ranges) == 2
    with open(out / "stop_times_filled.csv", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 4
    assert rows[2]["arrival_time"] == "24:13:00"


def test_handover_with_blank_endpoint_propagates_and_stays_coherent(tmp_path):
    """A handover may attach to a blank terminal time; bounds must propagate."""
    base = tmp_path / "chain"
    gtfs_dir = base / "gtfs"
    gtfs_dir.mkdir(parents=True)
    (gtfs_dir / "agency.txt").write_text(
        "agency_id,agency_name,agency_url,agency_timezone\nD,Demo,https://x,Asia/Shanghai\n",
        encoding="utf-8",
    )
    (gtfs_dir / "stops.txt").write_text(
        "stop_id,stop_name,stop_lat,stop_lon\nS1,One,1,1\nS2,Two,2,2\nH,Hand,3,3\n",
        encoding="utf-8",
    )
    (gtfs_dir / "routes.txt").write_text(
        "route_id,agency_id,route_short_name,route_long_name,route_type\nR,D,T,Line,3\n",
        encoding="utf-8",
    )
    (gtfs_dir / "trips.txt").write_text(
        "route_id,service_id,trip_id,trip_headsign,direction_id\n"
        "R,SVC,C,Chead,0\nR,SVC,D,Dhead,1\n",
        encoding="utf-8",
    )
    (gtfs_dir / "calendar.txt").write_text(
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        "SVC,1,1,1,1,1,1,1,20261204,20261205\n",
        encoding="utf-8",
    )
    # C: first departure fixed 23:50; middle fully blank; terminal arrival BLANK
    # (the handover endpoint). D: first departure fixed 24:20.
    (gtfs_dir / "stop_times.txt").write_text(
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "C,23:50:00,23:50:00,S1,1\n"
        "C,,,S2,2\n"
        "C,,,H,3\n"
        "D,24:20:00,24:20:00,H,1\n",
        encoding="utf-8",
    )
    rules = base / "rules.csv"
    rules.write_text(
        "trip_id,stop_sequence,min_travel_seconds,max_travel_seconds,min_dwell_seconds,max_dwell_seconds\n"
        "C,1,240,360,,\n"
        "C,2,240,360,120,240\n"
        "C,3,,,0,120\n",
        encoding="utf-8",
    )
    handover = base / "handover.csv"
    handover.write_text(
        "handover_id,prev_trip_id,next_trip_id,min_handover_seconds\n"
        "HC,C,D,240\n",
        encoding="utf-8",
    )

    result = audit_feed(str(gtfs_dir), str(rules), str(handover))
    assert result.conflicts == []
    assert result.core_consistent is True
    assert result.validator_violations == []

    # Every reported bound must contain the solver's own filled value.
    fill = result.assignment
    for item in result.ranges:
        key = "{}|{}|{}".format(
            item.trip_id, item.stop_sequence,
            "arr" if item.field == "arrival_time" else "dep",
        )
        assert item.constrained is True
        assert item.earliest_seconds <= fill[key] <= item.latest_seconds

    # The emitted timetable must satisfy the handover with the filled terminal.
    rows = {(r["trip_id"], r["stop_sequence"]): r for r in result.filled_rows}
    c_end = parse_clock(rows[("C", "3")]["arrival_time"])
    d_start = parse_clock(rows[("D", "1")]["departure_time"])
    assert d_start - c_end >= 240

    # And every C timing rule holds on the emitted table.
    c1_dep = parse_clock(rows[("C", "1")]["departure_time"])
    c2_arr = parse_clock(rows[("C", "2")]["arrival_time"])
    c2_dep = parse_clock(rows[("C", "2")]["departure_time"])
    assert 240 <= c2_arr - c1_dep <= 360
    assert 120 <= c2_dep - c2_arr <= 240
    assert 240 <= c_end - c2_dep <= 360

