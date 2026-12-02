#!/usr/bin/env python3
"""
Runnable sample for the TTP line audit ticket (行查小单).

The sample data opens two ``CAB=A`` cabinets in one file:

* line 2 (first cabinet): one line matches both the slot start rule
  ``SLOT {{ slot | equal("OK") }}`` and the whole-line description capture
  ``{{ note | _line_ }}``; the start candidate looks like a slot but its
  captured value ``BAD`` fails the ``equal("OK")`` condition, so the real
  parser never creates that slot and the description is not stored.
* line 4 (second cabinet): the same ``CAB=A`` start is a second real cabinet
  instance; line 5 ``SLOT OK`` passes the condition and opens slot
  ``SLOT-OK``; line 7 ``SLOT_CLOSE done`` hits the ``_end_`` rule and closes
  it; line 8 repeats the line-6 description body and is blocked by the group
  boundary.

Run with the repository virtualenv::

    .venv/bin/python examples/line_audit/demo.py

The audit is a read-only record of the single real parse pass; querying a
line never re-runs template callbacks.
"""

import pprint
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from ttp import ttp
from ttp.ttp import render_line_audit_ticket

HERE = Path(__file__).resolve().parent


def main():
    parser = ttp(
        data=str(HERE / "inspection_data.txt"),
        template=str(HERE / "inspection_template.txt"),
        log_level="ERROR",
    )
    parser.parse()

    print("== normal TTP result (unchanged parser behaviour) ==")
    pprint.pprint(parser.result(structure="dictionary"), width=110)

    for line_number in (2, 8):
        ticket = parser.audit_line(line_number=line_number)
        print("\n" + render_line_audit_ticket(ticket))

    print("\n== formatter route: parser.result(format='line_audit', line_number=2) ==")
    rendered = parser.result(format="line_audit", line_number=2)
    print(rendered[0])


if __name__ == "__main__":
    main()
