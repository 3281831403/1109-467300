#!/usr/bin/env python3
"""Build the synthetic collection audit ledgers from ODM study data.

Two modes:

1. Synthetic fixture (default demo)::

       python scripts/collection_audit.py --build-synthetic --output-dir audit_out

   Writes the five-record ODM chain, then the read-only audit ledgers.
2. One or more real ODM 1.3.2 XML files, replayed in chain order::

       python scripts/collection_audit.py --odm f1.xml f2.xml f3.xml --output-dir audit_out

The source ODM documents are opened read-only; nothing is written back to them.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from audit.engine import CollectionAuditor, DisplayStatus, load_odm  # noqa: E402
from audit.fixture import build_study_files  # noqa: E402
from audit.report import render_markdown, write_csv_bundle  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--odm",
        nargs="+",
        help="ODM 1.3.2 XML files in publication order (PriorFileOID chain overrides order).",
    )
    parser.add_argument(
        "--build-synthetic",
        action="store_true",
        help="Generate the bundled deterministic synthetic study before auditing.",
    )
    parser.add_argument(
        "--output-dir",
        default="audit_out",
        help="Directory for generated ODM files, CSV ledgers and the Markdown report.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.build_synthetic:
        odm_paths = build_study_files(output_dir / "odm")
    elif args.odm:
        odm_paths = [Path(path) for path in args.odm]
    else:
        print("Provide --odm FILE ... or --build-synthetic.", file=sys.stderr)
        return 2

    roots = [load_odm(path) for path in odm_paths]
    reconstruction = CollectionAuditor(roots).audit()
    csv_paths = write_csv_bundle(reconstruction, output_dir / "ledgers")
    markdown_path = output_dir / "collection_audit_report.md"
    markdown_path.write_text(render_markdown(reconstruction), encoding="utf-8")

    displayable = sum(
        1 for finding in reconstruction.findings if finding.as_entered_status == DisplayStatus.DISPLAYABLE
    )
    hidden = sum(
        1 for finding in reconstruction.findings if finding.as_entered_status == DisplayStatus.HIDDEN
    )
    unprovable = sum(
        1
        for finding in reconstruction.findings
        if finding.as_entered_status == DisplayStatus.UNPROVABLE
    )
    print(f"Replayed {len(reconstruction.published_states)} ODM record(s) from {len(odm_paths)} file(s).")
    print(
        "As-entered judgments: "
        f"{displayable} displayable, {hidden} hidden, {unprovable} unprovable."
    )
    print(f"Unprovable form occurrences: {len(reconstruction.unprovable_rows)}.")
    print(f"CSV ledgers: {[str(path) for path in csv_paths]}")
    print(f"Markdown report: {markdown_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
