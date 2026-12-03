"""Shift-export handover check and rewrite pass.

Public entry points::

    from shift_handover import solve_table, load_table, Collector

    report = solve_table("handover_table.json")
    if report["status"] == "solved":
        for note in report["notes"]:
            print(note["note_id"], note["original"], "->", note["rewritten"])

The package uses the repository's own ``parsedatetime.Calendar.nlp`` as the
collector that decides the real parsed times and grouping.
"""

from __future__ import annotations

from .collector import Collector, GroupObservation
from .model import (
    SCHEMA,
    Candidate,
    HandoverTable,
    HandoverTableError,
    Note,
    Occurrence,
    build_table,
    load_table,
    parse_anchor,
)
from .report import render_markdown, write_json, write_markdown
from .rewrite import RewriteResult, assemble
from .solver import (
    DEFAULT_MAX_ASSIGNMENTS,
    ShiftHandoverError,
    evaluate_assignment,
    enumerate_assignments,
    solve_table,
)

__all__ = [
    "SCHEMA",
    "Candidate",
    "Collector",
    "GroupObservation",
    "HandoverTable",
    "HandoverTableError",
    "Note",
    "Occurrence",
    "RewriteResult",
    "ShiftHandoverError",
    "assemble",
    "build_table",
    "evaluate_assignment",
    "enumerate_assignments",
    "load_table",
    "parse_anchor",
    "render_markdown",
    "solve_table",
    "write_json",
    "write_markdown",
    "DEFAULT_MAX_ASSIGNMENTS",
]

__version__ = "1.0.0"
