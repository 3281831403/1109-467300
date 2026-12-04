#!/usr/bin/env python3
"""Run the X12 return-to-original-field reconciliation cabinet.

Usage:
    python reconcile_returns.py reconcile_case
    python reconcile_returns.py reconcile_case/case_a_occurrence
    python reconcile_returns.py <case_dir> --out <output_dir>

A case directory contains:
    original.x12   original send archive (real physical bytes)
    resend.x12     resend archive
    approval.json  approval sheet (occurrence regime or ordered edit ranges)
    returns.json   recipient return notices ({"returns": [...]} or a list)

The ordinary x12.parser.parse output is run unchanged as a baseline; the
reconciliation decisions come from the physical segment/loop evidence and
the signed approval correspondences.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from x12.reconcile.mapper import Reconciler, write_json
from x12.reconcile.report import render_markdown, render_suite_markdown


def discover_case_dirs(target: Path) -> list[Path]:
    if (target / "approval.json").exists() and (target / "returns.json").exists():
        return [target]
    manifest = target / "cases.json"
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        names = data.get("cases", []) if isinstance(data, dict) else data
        return [target / name for name in names]
    candidates = sorted(
        child
        for child in target.iterdir()
        if child.is_dir()
        and (child / "approval.json").exists()
        and (child / "returns.json").exists()
    )
    return candidates


def run_case(case_dir: Path, out_dir: Path | None) -> Path:
    result = Reconciler(case_dir).reconcile()
    output_dir = out_dir or case_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = write_json(result, output_dir / "mapping_results.json")
    report_path = output_dir / "RECONCILIATION_REPORT.md"
    report_path.write_text(render_markdown(result), encoding="utf-8")

    print(f"[case] {result.case_id} regime={result.approval_regime}")
    for item in result.returns:
        attributed = (
            f"原发生#{item.attributed_occurrence}"
            if item.attributed_occurrence is not None
            else "-"
        )
        candidates = [c.original_occurrence for c in item.candidates]
        print(
            f"  - {item.notice_id}: status={item.status} "
            f"attributed={attributed} candidates={candidates}"
        )
    for conflict in result.conflicts:
        print(
            f"  ! conflict {conflict.return_id}: claimed {conflict.claimed_segment} "
            f"@#{conflict.cited_ordinal} vs actual {conflict.actual_segment_id}"
        )
    print(f"  wrote {json_path}")
    print(f"  wrote {report_path}")
    return report_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "target",
        type=Path,
        default=Path("reconcile_case"),
        nargs="?",
        help="case directory or suite directory (default: reconcile_case)",
    )
    parser.add_argument("--out", type=Path, default=None, help="output directory")
    args = parser.parse_args(argv)

    target = args.target
    if not target.exists():
        print(f"target not found: {target}", file=sys.stderr)
        return 2

    case_dirs = discover_case_dirs(target)
    if not case_dirs:
        print(f"no case directories found under {target}", file=sys.stderr)
        return 2

    results = []
    for case_dir in case_dirs:
        results.append(run_case(case_dir, args.out))

    if len(case_dirs) > 1 and args.out is None:
        from x12.reconcile.mapper import Reconciler as _Reconciler

        case_results = [_Reconciler(case_dir).reconcile() for case_dir in case_dirs]
        suite_report = target / "RECONCILIATION_SUITE_REPORT.md"
        suite_report.write_text(render_suite_markdown(case_results), encoding="utf-8")
        print(f"wrote {suite_report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
