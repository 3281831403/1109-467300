# -*- coding: utf-8 -*-
"""slotreview: interval-based batch placement review for GSB1109-62750.

Public entry points:

* :func:`slotreview.archive.canonical_scenario` — the prompt's scenario,
  with device facts read through pyfdt from ``scenarios/gsb1109-62750-device.dtb``.
* :func:`slotreview.planner.review_scenario` — per-state and robust review.
* :func:`slotreview.report.render_report` / :func:`render_json` — output.
"""

from . import intervals, model, planner, archive, report

__all__ = [
    "intervals",
    "model",
    "planner",
    "archive",
    "report",
]

__version__ = "1.0.0"
