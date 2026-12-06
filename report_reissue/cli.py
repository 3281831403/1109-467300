"""Command-line interface for the grouped report reissue planner.

Usage::

    python -m report_reissue.cli plan INPUT.json
    python -m report_reissue.cli plan INPUT.json --out plan.json

The input document holds the old manifest, the new parameter table, and an
optional per-separator list of approved sides::

    {
      "old": <manifest mapping>,
      "table": {
        "customers": [...],
        "params": {...}
      },
      "approved_regions": {"C2": "Approved Region"},
      "approved_params": {"separator_print": "blank"},
      "allowed_sides": ["prev", "next"]
    }

The output is the plan mapping: feasibility, reprinted/reused/new page
numbers, per-item conflicts, ownership choices, and the delivered pages.
"""

from __future__ import annotations

import argparse
import json
import sys

from .model import Customer
from .model import Manifest
from .model import ParameterTable
from .model import ReportParams
from .plan import approved_reissue


def load_document(document):
    old = Manifest.from_mapping(document["old"])
    table = ParameterTable(
        customers=tuple(
            Customer.from_mapping(customer)
            for customer in document["table"]["customers"]
        ),
        params=ReportParams.from_mapping(document["table"]["params"]),
    )
    return old, table


def render_plan(document):
    old, table = load_document(document)
    plan = approved_reissue(
        table,
        approved_regions=document.get("approved_regions", {}),
        approved_params=document.get("approved_params", {}),
        old=old,
        allowed_sides=document.get("allowed_sides"),
    )
    return plan.to_mapping()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="report_reissue")
    parser.add_argument(
        "command",
        choices=["plan"],
        help="plan: compute the minimal reissue plan",
    )
    parser.add_argument("input", help="input JSON document")
    parser.add_argument("--out", default=None, help="write plan JSON here")
    options = parser.parse_args(argv)

    with open(options.input, encoding="utf-8") as handle:
        document = json.load(handle)

    plan = render_plan(document)
    output = json.dumps(plan, indent=2, sort_keys=True)
    if options.out:
        with open(options.out, "w", encoding="utf-8") as handle:
            handle.write(output + "\n")
    else:
        sys.stdout.write(output + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
