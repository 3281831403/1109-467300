# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""Command line entry point: ``python -m audit ARCHIVE.json``."""

from __future__ import annotations

import argparse
import json
import sys

from .report import build_report
from .report import render_text
from .schema import SchemaError
from .schema import load_input


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline page-billing bounds from archived PSS/USS samples."
    )
    parser.add_argument("archive", help="path to the JSON measurement archive")
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="output format (default: text)",
    )
    args = parser.parse_args(argv)
    try:
        archive = load_input(args.archive)
    except (OSError, SchemaError, KeyError, ValueError) as exc:
        print(f"archive rejected: {exc}", file=sys.stderr)
        return 2
    report = build_report(archive)
    if args.format == "json":
        print(json.dumps(report, indent=2, default=str, sort_keys=False))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
