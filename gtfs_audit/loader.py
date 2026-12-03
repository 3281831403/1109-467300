"""Loading of the GTFS stop_times table and the constraint rule tables.

The GTFS is read as raw strings first (so registered time strings are
preserved verbatim for output) and time fields are converted with the
same operational-day convention as Partridge's ``parse_time``.
"""

from __future__ import annotations

import csv
import io
import os
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .timeutil import parse_clock, parse_seconds_value


TRIP_ALIASES = (
    "trip_id", "tripid", "trip", "trip_no", "trip number", "车次", "车次id",
)
SEQ_ALIASES = (
    "stop_sequence", "stopsequence", "stop_seq", "stopseq", "sequence", "seq",
    "stop_sequence_number", "站序", "站点顺序",
)
STOP_ALIASES = ("stop_id", "stopid", "stop", "站点id", "车站id")
ARR_ALIASES = ("arrival_time", "arrival", "arr_time", "到达时间", "到点")
DEP_ALIASES = ("departure_time", "departure", "dep_time", "depart", "离开时间", "发车时间", "离站时间")

MIN_TRAVEL_ALIASES = (
    "min_travel_seconds", "min_travel", "min_run_seconds", "min_runtime_seconds",
    "min_travel_time_seconds", "travel_min_seconds", "travel_min", "min_drive_seconds",
    "min_segment_seconds", "最短行驶秒数", "行驶最短秒数", "运行最短秒数", "min_travel_sec",
)
MAX_TRAVEL_ALIASES = (
    "max_travel_seconds", "max_travel", "max_run_seconds", "max_runtime_seconds",
    "max_travel_time_seconds", "travel_max_seconds", "travel_max", "max_drive_seconds",
    "max_segment_seconds", "最长行驶秒数", "行驶最长秒数", "运行最长秒数", "max_travel_sec",
)
MIN_DWELL_ALIASES = (
    "min_dwell_seconds", "min_dwell", "dwell_min_seconds", "dwell_min",
    "min_stop_seconds", "min_stay_seconds", "min_dwell_time_seconds",
    "min_stop_time_seconds", "停留最短秒数", "站内停留最短秒数", "min_wait_seconds",
)
MAX_DWELL_ALIASES = (
    "max_dwell_seconds", "max_dwell", "dwell_max_seconds", "dwell_max",
    "max_stop_seconds", "max_stay_seconds", "max_dwell_time_seconds",
    "max_stop_time_seconds", "停留最长秒数", "站内停留最长秒数", "max_wait_seconds",
)

PREV_TRIP_ALIASES = (
    "prev_trip_id", "previous_trip_id", "prior_trip_id", "from_trip_id",
    "prev_trip", "prev_tripid", "previous_trip", "上一趟trip_id", "上一车次",
    "前一趟车次", "prev_trip_number",
)
NEXT_TRIP_ALIASES = (
    "next_trip_id", "following_trip_id", "to_trip_id", "next_trip", "next_tripid",
    "following_trip", "下一趟trip_id", "下一车次", "后一趟车次", "next_trip_number",
)
MIN_GAP_ALIASES = (
    "min_handover_seconds", "min_turnaround_seconds", "min_gap_seconds",
    "handover_min_seconds", "min_handover_gap_seconds", "min_handover_time_seconds",
    "min_transfer_seconds", "min_handover", "min_turnaround", "minimum_handover_seconds",
    "交班最少秒数", "最小交班秒数", "交班最短秒数", "min_handover_sec",
)
MAX_GAP_ALIASES = (
    "max_handover_seconds", "max_turnaround_seconds", "max_gap_seconds",
    "handover_max_seconds", "max_handover_gap_seconds", "max_handover_time_seconds",
    "max_transfer_seconds", "max_handover", "max_turnaround", "maximum_handover_seconds",
    "交班最多秒数", "最大交班秒数", "交班最长秒数", "max_handover_sec",
)
HANDOVER_ID_ALIASES = ("handover_id", "handover_rule_id", "rule_id", "id", "交班id", "规则id")


@dataclass
class StopRow:
    file_line: int
    trip_id: str
    seq: int
    stop_id: str
    arr_raw: str
    dep_raw: str
    arr: Optional[int]
    dep: Optional[int]
    raw: Dict[str, str] = field(default_factory=dict)


@dataclass
class TravelRule:
    file_line: int
    source: str
    trip_id: str
    seq: int
    min_travel: Optional[int]
    max_travel: Optional[int]
    min_dwell: Optional[int]
    max_dwell: Optional[int]
    raw: Dict[str, str] = field(default_factory=dict)


@dataclass
class HandoverRule:
    file_line: int
    source: str
    handover_id: str
    prev_trip: str
    next_trip: str
    min_gap: Optional[int]
    max_gap: Optional[int]
    raw: Dict[str, str] = field(default_factory=dict)


def _norm(header: str) -> str:
    return "".join(str(header).strip().lower().split()).replace("_", "")


def _column(row: Dict[str, str], aliases: Tuple[str, ...]) -> Optional[str]:
    normalized = {_norm(key): key for key in row.keys()}
    for alias in aliases:
        key = normalized.get(_norm(alias))
        if key is not None:
            value = row.get(key)
            if value is not None and str(value).strip() != "":
                return str(value).strip()
    return None


def _read_csv_text(text: str) -> Tuple[List[str], List[Dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(text))
    fieldnames = [name.strip() for name in (reader.fieldnames or [])]
    rows: List[Dict[str, str]] = []
    for raw in reader:
        cleaned: Dict[str, str] = {}
        for key, value in raw.items():
            if key is None:
                continue
            cleaned[key.strip()] = ("" if value is None else str(value).strip())
        cleaned["__line__"] = str(reader.line_num)
        rows.append(cleaned)
    return fieldnames, rows


def _find_stop_times_text(gtfs_path: str) -> Tuple[str, str]:
    """Return ``(label, csv_text)`` for the stop_times table."""
    if os.path.isdir(gtfs_path):
        candidates: List[str] = []
        for root, _dirs, files in os.walk(gtfs_path):
            for name in files:
                if name == "stop_times.txt":
                    candidates.append(os.path.join(root, name))
        if not candidates:
            raise FileNotFoundError("stop_times.txt not found under {}".format(gtfs_path))
        candidates.sort(key=lambda p: (p != os.path.join(gtfs_path, "stop_times.txt"), len(p)))
        path = candidates[0]
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            return path, handle.read()
    if zipfile.is_zipfile(gtfs_path):
        with zipfile.ZipFile(gtfs_path) as archive:
            members = [n for n in archive.namelist() if os.path.basename(n) == "stop_times.txt"]
            if not members:
                raise FileNotFoundError("stop_times.txt not found in zip {}".format(gtfs_path))
            member = sorted(members, key=lambda n: (n.count("/"), n))[0]
            return "{}!{}".format(gtfs_path, member), archive.read(member).decode("utf-8-sig")
    if os.path.isfile(gtfs_path):
        with open(gtfs_path, "r", encoding="utf-8-sig", newline="") as handle:
            return gtfs_path, handle.read()
    raise FileNotFoundError("GTFS path not found: {}".format(gtfs_path))


def load_stop_times(gtfs_path: str) -> Tuple[List[StopRow], List[str], str]:
    source, text = _find_stop_times_text(gtfs_path)
    _headers, rows = _read_csv_text(text)
    stop_rows: List[StopRow] = []
    for row in rows:
        trip_id = _column(row, TRIP_ALIASES)
        seq_text = _column(row, SEQ_ALIASES)
        if trip_id is None or seq_text is None:
            continue
        seq = int(float(seq_text))
        stop_id = _column(row, STOP_ALIASES) or ""
        arr_raw = _column(row, ARR_ALIASES) or ""
        dep_raw = _column(row, DEP_ALIASES) or ""
        line = int(row.get("__line__", "0") or 0)
        stop_rows.append(
            StopRow(
                file_line=line,
                trip_id=trip_id,
                seq=seq,
                stop_id=stop_id,
                arr_raw=arr_raw,
                dep_raw=dep_raw,
                arr=parse_clock(arr_raw) if arr_raw else None,
                dep=parse_clock(dep_raw) if dep_raw else None,
                raw={k: v for k, v in row.items() if k != "__line__"},
            )
        )
    if not stop_rows:
        raise ValueError("No stop_times rows could be read from {}".format(source))
    return stop_rows, _headers, source


def _rule_rows(path: str) -> Tuple[List[Dict[str, str]], str]:
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        text = handle.read()
    _headers, rows = _read_csv_text(text)
    return rows, path


def load_travel_rules(path: str) -> List[TravelRule]:
    rows, source = _rule_rows(path)
    rules: List[TravelRule] = []
    for row in rows:
        trip_id = _column(row, TRIP_ALIASES)
        seq_text = _column(row, SEQ_ALIASES)
        if trip_id is None or seq_text is None:
            continue
        line = int(row.get("__line__", "0") or 0)
        rules.append(
            TravelRule(
                file_line=line,
                source=source,
                trip_id=trip_id,
                seq=int(float(seq_text)),
                min_travel=parse_seconds_value(_column(row, MIN_TRAVEL_ALIASES)),
                max_travel=parse_seconds_value(_column(row, MAX_TRAVEL_ALIASES)),
                min_dwell=parse_seconds_value(_column(row, MIN_DWELL_ALIASES)),
                max_dwell=parse_seconds_value(_column(row, MAX_DWELL_ALIASES)),
                raw={k: v for k, v in row.items() if k != "__line__"},
            )
        )
    return rules


def load_handover_rules(path: str) -> List[HandoverRule]:
    if not path or not os.path.exists(path):
        return []
    rows, source = _rule_rows(path)
    rules: List[HandoverRule] = []
    for row in rows:
        prev_trip = _column(row, PREV_TRIP_ALIASES)
        next_trip = _column(row, NEXT_TRIP_ALIASES)
        if prev_trip is None or next_trip is None:
            continue
        line = int(row.get("__line__", "0") or 0)
        handover_id = _column(row, HANDOVER_ID_ALIASES) or "H{}".format(line)
        rules.append(
            HandoverRule(
                file_line=line,
                source=source,
                handover_id=handover_id,
                prev_trip=prev_trip,
                next_trip=next_trip,
                min_gap=parse_seconds_value(_column(row, MIN_GAP_ALIASES)),
                max_gap=parse_seconds_value(_column(row, MAX_GAP_ALIASES)),
                raw={k: v for k, v in row.items() if k != "__line__"},
            )
        )
    return rules


def handover_rules_from_rule_table(path: str) -> List[HandoverRule]:
    """Handover rows may live inside the same rule table as travel rules."""
    if not path or not os.path.exists(path):
        return []
    rows, source = _rule_rows(path)
    rules: List[HandoverRule] = []
    for row in rows:
        prev_trip = _column(row, PREV_TRIP_ALIASES)
        next_trip = _column(row, NEXT_TRIP_ALIASES)
        if prev_trip is None or next_trip is None:
            continue
        line = int(row.get("__line__", "0") or 0)
        handover_id = _column(row, HANDOVER_ID_ALIASES) or "H{}".format(line)
        rules.append(
            HandoverRule(
                file_line=line,
                source=source,
                handover_id=handover_id,
                prev_trip=prev_trip,
                next_trip=next_trip,
                min_gap=parse_seconds_value(_column(row, MIN_GAP_ALIASES)),
                max_gap=parse_seconds_value(_column(row, MAX_GAP_ALIASES)),
                raw={k: v for k, v in row.items() if k != "__line__"},
            )
        )
    return rules
