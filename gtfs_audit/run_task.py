"""One-command entry point for the actual GSB question package.

Auto-discovers the task GTFS (``stop_times.txt`` or a GTFS zip) and the
rule/handover tables inside the question directory, deliberately skipping
``workspace/`` (the Partridge checkout with its many test fixtures),
``attempt-1/``, ``review-engine-*`` and ``verification/``.

Usage (normally run by a full-access reviewer/verifier)::

    python -m gtfs_audit.run_task \
        --question-dir /.../control/questions/GSB1109-PERSONAL-59413 \
        --out gtfs_audit/output/task

Inside the agent sandbox the question control tree is read-denied, so the
discovery step reports the permission boundary instead of guessing.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import zipfile
from typing import List, Optional, Tuple

from .audit import audit_feed, render_markdown
from .cli import _write_json

DEFAULT_QUESTION_DIR = (
    "/Users/guo/Documents/GSB/1109/batches/personal-116-20261204/"
    "control/questions/GSB1109-PERSONAL-59413"
)
EXCLUDED_DIR_PARTS = {
    "workspace",
    "attempt-1",
    "attempt-2",
    "verification",
    "review-engine-1",
    "review-engine-2",
}
RULE_NAME_HINTS = ("rule", "rules", "constraint", "timing", "duration", "speed", "规则")
HANDOVER_NAME_HINTS = ("handover", "hand_over", "turnover", "turnaround", "transfer", "交班", "交接")
GTFS_NAME_HINTS = ("gtfs", "feed", "schedule", "timetable", "时刻表")


def _accessible(path: str) -> bool:
    try:
        os.listdir(path)
        return True
    except OSError:
        return False


def _walk_data_files(question_dir: str) -> List[str]:
    found: List[str] = []
    for root, dirnames, filenames in os.walk(question_dir):
        dirnames[:] = [
            d for d in dirnames
            if d not in EXCLUDED_DIR_PARTS and not d.startswith("review-engine")
        ]
        for name in filenames:
            full = os.path.join(root, name)
            rel = os.path.relpath(full, question_dir)
            if any(part in EXCLUDED_DIR_PARTS for part in rel.split(os.sep)):
                continue
            found.append(full)
    return found


def _header_has(path: str, required: Tuple[str, ...], optional: Tuple[str, ...] = ()) -> bool:
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                member = next(
                    (n for n in archive.namelist() if os.path.basename(n).endswith(".csv")
                     or os.path.basename(n) == "stop_times.txt"),
                    None,
                )
                if member is None:
                    return False
                text = archive.read(member).decode("utf-8-sig", errors="replace")
        else:
            with open(path, "r", encoding="utf-8-sig", newline="") as handle:
                text = handle.read(4096)
        header = next(csv.reader(text.splitlines()), [])
        normalized = {"".join(h.strip().lower().split()).replace("_", "") for h in header}
        for token in required:
            token_norm = "".join(token.lower().split()).replace("_", "")
            if not any(token_norm in h for h in normalized):
                return False
        return True
    except Exception:
        return False


def _discover(files: List[str]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    gtfs_path: Optional[str] = None
    rules_path: Optional[str] = None
    handover_path: Optional[str] = None

    stop_times = [p for p in files if os.path.basename(p) == "stop_times.txt"]
    zips = [p for p in files if p.lower().endswith(".zip")]
    for candidate in stop_times + zips:
        if os.path.basename(candidate) == "stop_times.txt" or _header_has(
            candidate, ("trip_id",), ("arrival_time",)
        ) or zipfile.is_zipfile(candidate):
            gtfs_path = candidate
            break
    if gtfs_path is None and zips:
        gtfs_path = zips[0]

    csvs = [p for p in files if p.lower().endswith((".csv", ".txt")) and p != gtfs_path]
    for path in csvs:
        name = os.path.basename(path).lower()
        is_handover_name = any(hint in name for hint in HANDOVER_NAME_HINTS)
        is_rule_name = any(hint in name for hint in RULE_NAME_HINTS)
        has_trip_seq = _header_has(path, ("trip_id", "stop_sequence")) or _header_has(
            path, ("tripid", "stopsequence")
        )
        has_gap = _header_has(path, ("min_handover",)) or _header_has(path, ("min_turnaround",)) \
            or _header_has(path, ("min_gap",)) or _header_has(path, ("交班",))
        has_travel = _header_has(path, ("min_travel",)) or _header_has(path, ("max_travel",)) \
            or _header_has(path, ("min_dwell",)) or _header_has(path, ("max_dwell",)) \
            or _header_has(path, ("行驶",)) or _header_has(path, ("停留",))
        if has_gap and (is_handover_name or not has_travel):
            handover_path = handover_path or path
        if has_travel and has_trip_seq:
            rules_path = rules_path or path
        elif is_rule_name and has_trip_seq and rules_path is None:
            rules_path = path
        if is_handover_name and has_gap and handover_path is None:
            handover_path = path
    return gtfs_path, rules_path, handover_path


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Discover and audit the GSB question package data.")
    parser.add_argument("--question-dir", default=DEFAULT_QUESTION_DIR)
    parser.add_argument("--out", default="gtfs_audit/output/task")
    args = parser.parse_args(argv)

    if not _accessible(args.question_dir):
        print(
            "BLOCKED: the question directory is not readable from this execution context "
            "(sandbox file-read denial): {path}\n"
            "Run this module from the full-access review/verification context (or a shell with "
            "read permission on the control tree); the solver itself is stdlib-only and tested.".format(
                path=args.question_dir
            ),
            file=sys.stderr,
        )
        return 2

    files = _walk_data_files(args.question_dir)
    gtfs_path, rules_path, handover_path = _discover(files)
    print("Discovered files under {} (excluding workspace/run artifacts):".format(args.question_dir))
    for path in files:
        print("  ", path)
    print("GTFS   :", gtfs_path)
    print("RULES  :", rules_path)
    print("HANDOVER:", handover_path)
    if not gtfs_path or not rules_path:
        print("ERROR: could not locate GTFS and/or travel-rule table.", file=sys.stderr)
        return 3

    os.makedirs(args.out, exist_ok=True)
    result = audit_feed(gtfs_path, rules_path, handover_path)
    _write_json(os.path.join(args.out, "ranges.json"), [i.to_dict() for i in result.ranges])
    _write_json(os.path.join(args.out, "conflicts.json"), [c.to_dict() for c in result.conflicts])
    _write_json(os.path.join(args.out, "audit_result.json"), result.to_dict())
    with open(os.path.join(args.out, "stop_times_filled.csv"), "w", encoding="utf-8", newline="") as h:
        import csv as _csv
        writer = _csv.DictWriter(h, fieldnames=result.fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in result.filled_rows:
            writer.writerow(row)
    with open(os.path.join(args.out, "audit_summary.md"), "w", encoding="utf-8") as h:
        h.write(render_markdown(result))
    print(render_markdown(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
