"""Command line entry: ``python -m gsb62749.cli all [--out DIR]``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .pipeline import DEFAULT_OUT, run_pipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gsb62749.cli",
        description="GSB1109-PERSONAL-62749 acceptance-stream strategy pipeline",
    )
    parser.add_argument("command", choices=["all"], help="run the full pipeline and checks")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory")
    args = parser.parse_args(argv)

    result = run_pipeline(args.out)
    print(f"[gsb62749] pipeline OK -> {result.out_dir}")
    print(f"[gsb62749] optimal worst-case staging peak: {result.best_peak}")
    print(f"[gsb62749] adopted reserve cells: {result.adopted_reserves}")
    print(f"[gsb62749] master workbook: {result.master_path}")
    print(f"[gsb62749] plan json: {result.plan_path}")
    print(f"[gsb62749] report: {result.report_md_path}")
    print(f"[gsb62749] checks: {sum(1 for i in result.report.items if i.passed)}/"
          f"{len(result.report.items)} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
