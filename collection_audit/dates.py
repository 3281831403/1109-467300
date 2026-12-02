"""Crossref date-expression parsing with month/year uncertainty intervals.

Crossref ``works`` responses encode dates as ``{"date-parts": [[Y, M, D]]}``.
A record may give a full day, only a year-month, or only a year.  The audit
rules treat a coarse expression as *some day inside the whole stated period*:

* ``2026-05-09`` -> the single day 2026-05-09;
* ``2026-05``    -> any day in 2026-05, i.e. [2026-05-01, 2026-05-31];
* ``2026``        -> any day in 2026, i.e. [2026-01-01, 2026-12-31].

The effective date of a policy is always a precise day and the effective day
itself counts on the effective side (``first_publication >= effective_date``).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Sequence

DAY = "day"
MONTH = "month"
YEAR = "year"
PRECISIONS = (DAY, MONTH, YEAR)


class DateExpressionError(ValueError):
    """Raised when a Crossref date-parts value cannot be interpreted."""


@dataclass(frozen=True)
class DateExpression:
    """A single declared publication date with its uncertainty interval."""

    raw: str
    precision: str
    lo: date
    hi: date
    date_parts: tuple[int, ...]

    @property
    def interval(self) -> tuple[str, str]:
        """ISO ``(lower, upper)`` bounds used in reports."""

        return self.lo.isoformat(), self.hi.isoformat()

    def crosses(self, effective: date) -> bool:
        """True when the interval leaves the effective-day side unresolved.

        A coarse expression is unresolved exactly when it starts before the
        effective day and still reaches it (or later).  A precise date equal
        to the effective day does not cross: it is provably on the effective
        side.
        """

        return self.lo < effective <= self.hi

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw_expression": self.raw,
            "precision": self.precision,
            "interval_start": self.lo.isoformat(),
            "interval_end": self.hi.isoformat(),
        }


def _last_day_of_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def parse_date_parts(
    parts: Sequence[int], *, field: str = "date-parts"
) -> DateExpression:
    """Parse one Crossref ``date-parts`` inner list into a :class:`DateExpression`."""

    if not parts:
        raise DateExpressionError(f"{field}: empty date-parts")

    values = tuple(int(v) for v in parts)
    year = values[0]
    if not 1 <= year <= 9999:
        raise DateExpressionError(f"{field}: year out of range: {year!r}")

    if len(values) >= 3:
        year, month, day = values[0], values[1], values[2]
        if not 1 <= month <= 12:
            raise DateExpressionError(f"{field}: invalid month {month!r}")
        last = _last_day_of_month(year, month)
        if not 1 <= day <= last:
            raise DateExpressionError(
                f"{field}: invalid day {day!r} for {year:04d}-{month:02d}"
            )
        precise = date(year, month, day)
        return DateExpression(
            raw=precise.isoformat(),
            precision=DAY,
            lo=precise,
            hi=precise,
            date_parts=values[:3],
        )

    if len(values) == 2:
        year, month = values
        if not 1 <= month <= 12:
            raise DateExpressionError(f"{field}: invalid month {month!r}")
        lo = date(year, month, 1)
        hi = date(year, month, _last_day_of_month(year, month))
        return DateExpression(
            raw=f"{year:04d}-{month:02d}",
            precision=MONTH,
            lo=lo,
            hi=hi,
            date_parts=values,
        )

    year = values[0]
    return DateExpression(
        raw=f"{year:04d}",
        precision=YEAR,
        lo=date(year, 1, 1),
        hi=date(year, 12, 31),
        date_parts=values,
    )


def parse_crossref_date(value: Any, *, field: str) -> DateExpression | None:
    """Extract a :class:`DateExpression` from a Crossref date object.

    Accepts ``{"date-parts": [[2026, 5, 9]]}`` and returns ``None`` when the
    field is absent or carries no usable date-parts.
    """

    if not isinstance(value, dict):
        return None
    date_parts = value.get("date-parts")
    if not isinstance(date_parts, list) or not date_parts:
        return None
    first = date_parts[0]
    if not isinstance(first, (list, tuple)) or not first:
        return None
    return parse_date_parts(first, field=field)


def parse_iso_expression(text: str) -> DateExpression:
    """Parse a display expression (``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD``).

    Used for the CLI effective date and for hand-written fixtures/reports.
    """

    text = text.strip()
    pieces = text.split("-")
    try:
        if len(pieces) == 1:
            return parse_date_parts([int(pieces[0])], field="iso")
        if len(pieces) == 2:
            return parse_date_parts([int(pieces[0]), int(pieces[1])], field="iso")
        if len(pieces) == 3:
            return parse_date_parts(
                [int(pieces[0]), int(pieces[1]), int(pieces[2])], field="iso"
            )
    except DateExpressionError:
        raise
    except ValueError as exc:
        raise DateExpressionError(f"cannot parse date expression {text!r}") from exc
    raise DateExpressionError(f"cannot parse date expression {text!r}")


def parse_effective_date(text: str) -> date:
    """Parse the policy effective date; it must be a precise day."""

    expression = parse_iso_expression(text)
    if expression.precision != DAY:
        raise DateExpressionError(
            f"effective date must be a full YYYY-MM-DD day, got {text!r}"
        )
    return expression.lo


def deposit_version_ms(deposited: Any) -> int | None:
    """Return the Crossref ``deposited`` version as epoch milliseconds.

    Crossref deposits carry a millisecond ``timestamp``; ``date-time`` is the
    fallback.  ``None`` means the response does not provide deposit time.
    """

    if isinstance(deposited, dict):
        timestamp = deposited.get("timestamp")
        if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool):
            return int(timestamp)
        date_time = deposited.get("date-time")
        if isinstance(date_time, str) and date_time:
            try:
                parsed = datetime.fromisoformat(date_time.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
                return int(parsed.timestamp() * 1000)
            except ValueError:
                return None
        parts = deposited.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list):
            try:
                expr = parse_date_parts(parts[0], field="deposited")
            except DateExpressionError:
                return None
            return int(
                datetime(
                    expr.lo.year,
                    expr.lo.month,
                    expr.lo.day,
                    tzinfo=datetime.now().astimezone().tzinfo,
                ).timestamp()
                * 1000
            )
    return None


def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
