"""Command line entry point: ``python -m shift_handover TABLE.json``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from .model import HandoverTableError
from .report import render_markdown, write_json, write_markdown
from .solver import ShiftHandoverError, solve_table


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m shift_handover",
        description=(
            "Check a shift-export handover table and rewrite approved date "
            "positions so the collector (parsedatetime.Calendar.nlp) still "
            "resolves every originally parsed time/group under the new anchors."
        ),
    )
    parser.add_argument("table", help="path to the handover table JSON file")
    parser.add_argument(
        "--out",
        help="JSON report path (default: <table>.report.json next to the table)",
    )
    parser.add_argument(
        "--markdown",
        dest="markdown",
        help="also write a Markdown memo to this path "
        "(default: <table>.report.md next to the table)",
    )
    parser.add_argument(
        "--no-markdown",
        action="store_true",
        help="do not write the Markdown memo",
    )
    parser.add_argument(
        "--max-assignments",
        type=int,
        default=200_000,
        help="safety cap on enumerated candidate assignments (default 200000)",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="only print the final status line",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    table_path = Path(args.table)
    if not table_path.exists():
        print(f"error: handover table not found: {table_path}", file=sys.stderr)
        return 1

    out_path = Path(args.out) if args.out else table_path.with_suffix(".report.json")
    md_path: Optional[Path]
    if args.markdown:
        md_path = Path(args.markdown)
    elif args.no_markdown:
        md_path = None
    else:
        md_path = table_path.with_suffix(".report.md")

    try:
        report = solve_table(
            str(table_path),
            max_assignments=args.max_assignments,
            table_source=str(table_path),
        )
    except (HandoverTableError, ShiftHandoverError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    json_path = write_json(report, out_path)
    md_written: Optional[Path] = None
    if md_path is not None:
        md_written = write_markdown(report, md_path)

    if not args.quiet:
        print(render_markdown(report))
    print(
        f"[{report['status']}] assignments={report['summary']['assignment_count']} "
        f"legal={report['summary']['legal_assignment_count']} "
        f"best_cost={report['summary']['best_total_cost']}"
    )
    print(f"JSON report: {json_path}")
    if md_written is not None:
        print(f"Markdown memo: {md_written}")

    return 0 if report["status"] == "solved" else 3


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
