"""Operational-day clock helpers.

GTFS allows hours greater than 23 for trips that run past midnight
(``24:13:00`` means 1440 + 13 minutes after the operational midnight).
Partridge's own ``partridge.parsers.parse_time`` uses exactly this
``h*3600 + m*60 + s`` convention; this module keeps the same semantics
without requiring pandas.
"""

from __future__ import annotations

import math
from typing import Optional


def parse_clock(value: object) -> Optional[int]:
    """Parse ``H:MM`` or ``H:MM:SS`` into seconds since operational midnight.

    Returns ``None`` for empty / missing values. Hours are not reduced
    modulo 24, so ``24:13:00`` -> 87180.
    """
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    text = str(value).strip()
    if text == "" or text.lower() in {"nan", "none", "null", "na"}:
        return None
    parts = text.split(":")
    if len(parts) == 2:
        hour_text, minute_text = parts
        second_text = "0"
    elif len(parts) == 3:
        hour_text, minute_text, second_text = parts
    else:
        raise ValueError("Unrecognised clock value: {!r}".format(value))
    return (
        int(hour_text) * 3600
        + int(minute_text) * 60
        + int(second_text)
    )


def format_clock(seconds: Optional[int]) -> str:
    """Format seconds since operational midnight as ``H:MM:SS``.

    Hours may exceed 23 (e.g. 87180 -> ``24:13:00``), matching GTFS
    past-midnight notation.
    """
    if seconds is None:
        return ""
    total = int(seconds)
    sign = "-" if total < 0 else ""
    total = abs(total)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return "{}{:02d}:{:02d}:{:02d}".format(sign, hours, minutes, secs)


def parse_seconds_value(value: object) -> Optional[int]:
    """Parse a rule bound expressed in whole seconds.

    Accepts plain numbers (``240``, ``240.0``), strings with a trailing
    ``s``/``秒``, and clock-like ``M:SS`` / ``H:MM:SS`` values.
    """
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).strip()
    if text == "" or text.lower() in {"nan", "none", "null", "na"}:
        return None
    lowered = text.lower()
    for suffix in ("seconds", "second", "secs", "sec", "s", "秒"):
        if lowered.endswith(suffix):
            text = text[: -len(suffix)].strip()
            break
    if ":" in text:
        return parse_clock(text)
    return int(round(float(text)))
