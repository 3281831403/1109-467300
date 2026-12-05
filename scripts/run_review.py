#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run the GSB1109-PERSONAL-62750 slot review and print the process table.

Usage:
  .venv/bin/python scripts/run_review.py            # human-readable report
  .venv/bin/python scripts/run_review.py --json    # machine-readable result
  .venv/bin/python scripts/run_review.py --archive PATH.dtb

The device facts (header memreserve + tree regions) are read via pyfdt;
the review engine then answers, for every permission state, whether the
batch can be placed and whether one fixed address tuple survives all states.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from slotreview.archive import (  # noqa: E402
    DEFAULT_DTB,
    load_canonical_archive,
    read_device_archive,
    canonical_scenario,
)
from slotreview.report import render_json, render_report  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="GSB1109-62750 batch slot review")
    parser.add_argument("--archive", default=str(DEFAULT_DTB),
                        help="DTB device archive read through pyfdt")
    parser.add_argument("--json", action="store_true",
                        help="emit machine-readable JSON instead of the text report")
    args = parser.parse_args(argv)

    archive_path = Path(args.archive)
    if archive_path.exists():
        archive = read_device_archive(archive_path)
    else:
        print("note: archive %s not found; building archive in memory" % archive_path,
              file=sys.stderr)
        archive = load_canonical_archive()

    scenario = canonical_scenario()
    # canonical_scenario() loads the default archive itself; when an explicit
    # --archive is given, rebuild the scenario facts from that archive.
    if archive_path.exists() and archive_path != DEFAULT_DTB:
        from slotreview.archive import scenario_from_archive
        scenario = scenario_from_archive(archive)

    if args.json:
        print(render_json(archive, scenario))
    else:
        print(render_report(archive, scenario))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
