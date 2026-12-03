"""The collector oracle: parsedatetime's ``Calendar.nlp``.

The migration checker never reasons about relative-date arithmetic by hand.
Every original note is re-read by the real collector with its original anchor
and every candidate rewrite is re-read with the new anchor.  The ordered list
of NLP groups (resolved datetime plus real span and matched text) is the
ground truth for both the dates and the grouping that ``Calendar.nlp``
actually performs -- including cases where two adjacent parseable fragments
are fused into a single group.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import parsedatetime as pdt


@dataclass(frozen=True)
class GroupObservation:
    value: datetime
    flags_text: str
    accuracy: Optional[int]
    start: int
    end: int
    matched: str

    @property
    def span(self) -> Tuple[int, int]:
        return (self.start, self.end)

    def signature(self) -> Tuple[Tuple[int, int, int, int, int, int], int, int]:
        return (
            (
                self.value.year,
                self.value.month,
                self.value.day,
                self.value.hour,
                self.value.minute,
                self.value.second,
            ),
            self.start,
            self.end,
        )

    def to_dict(self) -> Dict[str, Any]:
        accuracy = self.accuracy
        return {
            "resolved": self.value.isoformat(sep=" ", timespec="minutes"),
            "year": self.value.year,
            "month": self.value.month,
            "day": self.value.day,
            "hour": self.value.hour,
            "minute": self.value.minute,
            "flags": self.flags_text,
            "accuracy": accuracy,
            "span": [self.start, self.end],
            "matched": self.matched,
        }


class Collector:
    """Thin, cacheable wrapper around :class:`parsedatetime.Calendar.nlp`."""

    def __init__(self, locale: Optional[str] = None, calendar: Any = None):
        if calendar is not None:
            self.calendar = calendar
        elif locale is None:
            self.calendar = pdt.Calendar()
        else:
            self.calendar = pdt.Calendar(locale)
        self._cache: Dict[Tuple[str, str], Tuple[GroupObservation, ...]] = {}

    def groups(
        self, text: str, anchor: datetime
    ) -> Tuple[GroupObservation, ...]:
        key = (text, anchor.isoformat())
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        raw_result = self.calendar.nlp(text, sourceTime=anchor.timetuple())
        observations: List[GroupObservation] = []
        if raw_result:
            for item in raw_result:
                when, flags, start, end, matched = item
                accuracy = getattr(flags, "accuracy", None)
                observations.append(
                    GroupObservation(
                        value=datetime(
                            when.year,
                            when.month,
                            when.day,
                            when.hour,
                            when.minute,
                            when.second,
                        ),
                        flags_text=str(flags),
                        accuracy=accuracy if isinstance(accuracy, int) else None,
                        start=int(start),
                        end=int(end),
                        matched=str(matched),
                    )
                )
        result = tuple(observations)
        self._cache[key] = result
        return result

    def reset_cache(self) -> None:
        self._cache.clear()


def group_values(groups: Tuple[GroupObservation, ...]) -> List[datetime]:
    return [group.value for group in groups]
