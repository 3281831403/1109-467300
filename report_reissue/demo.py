"""A small end-to-end example for the grouped report reissue planner.

Run ``python -m report_reissue.demo`` to print the old pages, the approved
parameter-table update, and the minimal plan.
"""

from __future__ import annotations

import json

from .model import Customer
from .model import ParameterTable
from .model import ReportParams
from .plan import approved_reissue
from .render import build_manifest

CUSTOMERS = (
    Customer("C1", "One", "North", "10.00", ("d1", "d2")),
    Customer("C2", "Two", "South", "20.00", ("d3", "d4")),
    Customer("C3", "Three", "East", "30.00", ("d5", "d6")),
)


def main():
    params = ReportParams(
        blank_filter="drop_blank",
        separator_print="blank",
        page_size=3,
    )
    old = build_manifest(CUSTOMERS, params)
    table = ParameterTable(CUSTOMERS, params)
    plan = approved_reissue(
        table,
        approved_regions={"C2": "Central"},
        approved_params={"separator_print": "mark"},
        old=old,
        allowed_sides=["prev", "next"],
    )
    print("old pages:")
    for page in old.pages:
        print("  page %d: %r" % (page.page_no, page.text))
    print("plan:")
    print(json.dumps(plan.to_mapping(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
