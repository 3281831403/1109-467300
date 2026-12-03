"""Command line entry point:

    python -m gtfs_audit.cli \
        --gtfs /path/to/gtfs-dir-or.zip \
        --rules travel_rules.csv \
        [--handover handover_rules.csv] \
        --out audit-output

Writes ``ranges.json``, ``conflicts.json``, ``stop_times_filled.csv``
and ``audit_summary.md``. Registered time strings are copied verbatim;
only blank arrival/departure cells are filled, with one globally
coherent assignment.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from typing import Any, Dict

from .audit import audit_feed, render_markdown


def _write_json(path: str, payload: Any) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=False)
        handle.write("\n")


def _partridge_check(gtfs_path: str) -> None:
    """Confirm the feed is readable by Partridge with its normal reader."""
    try:
        import partridge  # noqa: F401
        from partridge import load_feed

        feed = load_feed(gtfs_path)
        stop_times = feed.stop_times
        print(
            "[partridge] OK: {} rows in stop_times.txt (parsed with Partridge {})".format(
                len(stop_times), getattr(partridge, "__version__", "?")
            )
        )
    except Exception as exc:  # pragma: no cover - environment dependent
        print("[partridge] note: Partridge read-back skipped: {}".format(exc), file=sys.stderr)


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Audit blank GTFS times against timing/handover rules.")
    parser.add_argument("--gtfs", required=True, help="GTFS directory, zip, or stop_times.txt path")
    parser.add_argument("--rules", required=False, help="Travel/dwell rule CSV keyed by trip_id+stop_sequence")
    parser.add_argument("--handover", required=False, help="Handover rule CSV (prev/next trip + min gap)")
    parser.add_argument("--out", required=True, help="Directory for generated artifacts")
    parser.add_argument(
        "--rule-index",
        choices=("upstream", "downstream"),
        default="upstream",
        help="Whether a rule row at stop_sequence s governs the segment s->next (upstream, default) "
        "or prev->s (downstream).",
    )
    parser.add_argument("--handover-end", choices=("auto", "arrival", "departure"), default="auto")
    parser.add_argument("--handover-start", choices=("auto", "arrival", "departure"), default="auto")
    parser.add_argument("--no-partridge-check", action="store_true", help="Skip the Partridge read-back")
    args = parser.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)

    result = audit_feed(
        gtfs_path=args.gtfs,
        rules_path=args.rules,
        handover_path=args.handover,
        rule_index=args.rule_index,
        handover_end=args.handover_end,
        handover_start=args.handover_start,
    )

    _write_json(os.path.join(args.out, "ranges.json"), [item.to_dict() for item in result.ranges])
    _write_json(os.path.join(args.out, "conflicts.json"), [c.to_dict() for c in result.conflicts])
    _write_json(os.path.join(args.out, "audit_result.json"), result.to_dict())

    filled_path = os.path.join(args.out, "stop_times_filled.csv")
    fieldnames = result.fieldnames or list(result.filled_rows[0].keys()) if result.filled_rows else []
    with open(filled_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in result.filled_rows:
            writer.writerow(row)

    summary = render_markdown(result)
    with open(os.path.join(args.out, "audit_summary.md"), "w", encoding="utf-8") as handle:
        handle.write(summary)

    if not args.no_partridge_check:
        _partridge_check(args.gtfs)

    print("Wrote artifacts to {}".format(os.path.abspath(args.out)))
    print("Unknown fields: {}".format(len(result.ranges)))
    for item in result.ranges:
        print(
            "  {} seq={} {} {}: {} .. {}".format(
                item.trip_id,
                item.stop_sequence,
                item.stop_id,
                item.field,
                item.earliest,
                item.latest,
            )
        )
    print("Conflicts: {}".format(len(result.conflicts)))
    for conflict in result.conflicts:
        print("  [{}] {}".format(conflict.kind, conflict.title))
    if result.warnings:
        for warning in result.warnings:
            print("  warning: {}".format(warning))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
