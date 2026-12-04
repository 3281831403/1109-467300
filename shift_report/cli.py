"""Command line interface for the offline shift-report weighting engine.

Usage::

    python -m shift_report                         # run the GSB-62708 worked shift
    python -m shift_report report spec.json        # run a custom report spec
    python -m shift_report report spec.json -o result.json
    python -m shift_report trace records.jsonl    # resolve trace roots/links

The default invocation recomputes the whole GSB1109-PERSONAL-62708 class
instance (three roots, p=1/2 marginals, 1/4 pair joints, 1/5 triple cap;
entries 12h on any-root and 3h on exactly-two) and prints the tight joint
range together with both endpoint sampling distributions.
"""

import argparse
import json
import os
import sys
from typing import Optional

from .bounds import json_dumps, render_text, solve_report
from .model import load_spec
from .trace_link import load_records_jsonl, resolve_root_records

DEFAULT_SPEC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "shift_62708.json")


def _cmd_report(args: argparse.Namespace) -> int:
    spec_path = args.spec or DEFAULT_SPEC
    spec = load_spec(spec_path)
    result = solve_report(spec, load_trace=not args.no_traces)
    text = render_text(result)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(result.to_jsonable(), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        print("\n机器可读结果已写入: %s" % args.out)
    if result.conflicts():
        return 2
    return 0


def _cmd_trace(args: argparse.Namespace) -> int:
    records = load_records_jsonl(args.records)
    root_map = {}
    if args.root_map:
        with open(args.root_map, "r", encoding="utf-8") as handle:
            root_map = json.load(handle)
    resolution = resolve_root_records(records, root_map)
    print(resolution.summary())
    if args.out:
        from .bounds import _resolution_jsonable

        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(_resolution_jsonable(resolution), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shift_report",
        description="Weight offline shift work-hours by common-distribution inclusion probabilities.",
    )
    sub = parser.add_subparsers(dest="command")

    report = sub.add_parser("report", help="Solve a report specification (default: bundled GSB-62708).")
    report.add_argument("spec", nargs="?", help="Path to report JSON spec (default: bundled example).")
    report.add_argument("-o", "--out", help="Write machine-readable JSON result here.")
    report.add_argument("--no-traces", action="store_true", help="Skip trace-record provenance loading.")
    report.set_defaults(func=_cmd_report)

    trace = sub.add_parser("trace", help="Resolve traceparent/tracestate/links records to roots.")
    trace.add_argument("records", help="Path to JSONL trace records.")
    trace.add_argument("--root-map", help="Optional JSON mapping root labels to trace ids.")
    trace.add_argument("-o", "--out", help="Write resolution JSON here.")
    trace.set_defaults(func=_cmd_trace)
    return parser


def main(argv: Optional[list] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["report"] + (argv or []))
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
