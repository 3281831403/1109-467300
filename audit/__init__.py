# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""Offline page-billing audit toolkit.

The package turns archived psutil-style measurements (PSS / USS / per-mapping
page counts with read windows) into deterministic upper/lower bounds on the
number of distinct physical pages chargeable to a billing group.

Nothing in this package touches a live process: every input is an archived
record supplied as a JSON document (see ``audit/examples`` and ``audit/README``).
"""

from .schema import AuditInput
from .schema import load_input
from .engine import AuditEngine
from .lifecycle import LifecycleLedger
from .report import build_report

__all__ = [
    "AuditInput",
    "load_input",
    "AuditEngine",
    "LifecycleLedger",
    "build_report",
]
