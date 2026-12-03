"""GTFS blank-time feasibility audit for travel/dwell/handover rules."""

from .audit import AuditResult, audit_feed, render_markdown
from .timeutil import format_clock, parse_clock

__all__ = [
    "AuditResult",
    "audit_feed",
    "render_markdown",
    "format_clock",
    "parse_clock",
]
__version__ = "1.0.0"
