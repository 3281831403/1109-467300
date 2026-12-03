"""Assemble rewritten notes from approved-span choices and map positions.

Only the spans declared in the handover table may change.  The assembler
walks the original note left to right, emits literal segments for every
untouched character and one replacement segment per chosen candidate, and
records the old-span -> new-span correspondence needed by the report and by
the grouping check.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .model import Note, Occurrence


LITERAL = "literal"
REPLACEMENT = "replacement"


@dataclass(frozen=True)
class Segment:
    kind: str
    old_start: int
    old_end: int
    new_start: int
    new_end: int
    text: str
    old_text: str = ""
    occurrence_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "old_span": [self.old_start, self.old_end],
            "new_span": [self.new_start, self.new_end],
            "text": self.text,
            "old_text": self.old_text,
            "occurrence_id": self.occurrence_id,
        }


@dataclass
class RewriteResult:
    note_id: str
    text: str
    segments: Tuple[Segment, ...] = field(default_factory=tuple)
    edits: Tuple[Dict[str, Any], ...] = field(default_factory=tuple)
    choices: Mapping[str, str] = field(default_factory=dict)

    def map_old_position(self, position: int) -> int:
        """Map an offset in the original text to the corresponding offset
        in the rewritten text.  Boundaries of edited spans map to the
        replacement boundaries; positions inside untouched text map linearly.
        """
        return map_old_to_new(self.segments, position)

    def map_new_position(self, position: int) -> int:
        return map_new_to_old(self.segments, position)

    def map_old_span(self, span: Tuple[int, int]) -> Tuple[int, int]:
        start, end = span
        return (
            map_old_to_new(self.segments, start, endpoint="start"),
            map_old_to_new(self.segments, end, endpoint="end"),
        )

    def map_new_span(self, span: Tuple[int, int]) -> Tuple[int, int]:
        start, end = span
        return (
            map_new_to_old(self.segments, start, endpoint="start"),
            map_new_to_old(self.segments, end, endpoint="end"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "segments": [segment.to_dict() for segment in self.segments],
            "edits": list(self.edits),
        }


def map_old_to_new(
    segments: Tuple[Segment, ...], position: int, endpoint: str = "start"
) -> int:
    for segment in segments:
        if segment.kind == LITERAL:
            if segment.old_start <= position <= segment.old_end:
                offset = position - segment.old_start
                return segment.new_start + offset
        else:
            if position == segment.old_start:
                return segment.new_start
            if position == segment.old_end:
                return segment.new_end
            if segment.old_start < position < segment.old_end:
                return segment.new_start if endpoint == "start" else segment.new_end
    if segments and position >= segments[-1].old_end:
        return segments[-1].new_end
    return position


def map_new_to_old(
    segments: Tuple[Segment, ...], position: int, endpoint: str = "start"
) -> int:
    for segment in segments:
        if segment.new_start <= position <= segment.new_end:
            if segment.kind == LITERAL:
                offset = position - segment.new_start
                return segment.old_start + offset
            if position == segment.new_start:
                return segment.old_start
            if position == segment.new_end:
                return segment.old_end
            return segment.old_start if endpoint == "start" else segment.old_end
    if segments and position >= segments[-1].new_end:
        return segments[-1].old_end
    return position


def _cost_number(value: Optional[float]) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def assemble(
    note: Note, choices: Mapping[str, str]
) -> RewriteResult:
    """Build the rewritten note for ``choices`` (occurrence id -> candidate text).

    Every choice must name one of the occurrence's declared candidates.
    """
    ordered = sorted(note.occurrences, key=lambda occ: (occ.start, occ.end))
    chosen_by_id: Dict[str, str] = {}
    for occurrence in ordered:
        if occurrence.id not in choices:
            raise KeyError(
                f"note {note.id!r}: missing choice for occurrence {occurrence.id!r}"
            )
        text = choices[occurrence.id]
        if occurrence.cost_for(text) is None:
            raise ValueError(
                f"note {note.id!r}: occurrence {occurrence.id!r} has no "
                f"declared candidate writing {text!r}"
            )
        chosen_by_id[occurrence.id] = text

    segments: List[Segment] = []
    edits: List[Dict[str, Any]] = []
    new_parts: List[str] = []
    cursor_old = 0
    cursor_new = 0

    def add_literal(old_start: int, old_end: int) -> None:
        nonlocal cursor_new
        text = note.original[old_start:old_end]
        if not text:
            return
        segments.append(
            Segment(
                kind=LITERAL,
                old_start=old_start,
                old_end=old_end,
                new_start=cursor_new,
                new_end=cursor_new + len(text),
                text=text,
            )
        )
        new_parts.append(text)
        cursor_new += len(text)

    for occurrence in ordered:
        add_literal(cursor_old, occurrence.start)
        replacement = chosen_by_id[occurrence.id]
        segments.append(
            Segment(
                kind=REPLACEMENT,
                old_start=occurrence.start,
                old_end=occurrence.end,
                new_start=cursor_new,
                new_end=cursor_new + len(replacement),
                text=replacement,
                old_text=occurrence.text,
                occurrence_id=occurrence.id,
            )
        )
        new_parts.append(replacement)
        edits.append(
            {
                "occurrence_id": occurrence.id,
                "passphrase": occurrence.passphrase,
                "old_text": occurrence.text,
                "old_span": [occurrence.start, occurrence.end],
                "new_text": replacement,
                "new_span": [cursor_new, cursor_new + len(replacement)],
                "cost": _cost_number(occurrence.cost_for(replacement)),
            }
        )
        cursor_new += len(replacement)
        cursor_old = occurrence.end

    add_literal(cursor_old, len(note.original))

    return RewriteResult(
        note_id=note.id,
        text="".join(new_parts),
        segments=tuple(segments),
        edits=tuple(edits),
        choices=dict(chosen_by_id),
    )


def iter_occurrences(
    note: Note,
) -> Tuple[Occurrence, ...]:
    return tuple(sorted(note.occurrences, key=lambda occ: (occ.start, occ.end)))
