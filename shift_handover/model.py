"""Handover table model for the shift-export date rewrite pass.

The migration export moves shifts to new anchor datetimes.  Relative date
words inside the old shift notes therefore resolve to different absolute
times unless the handover table authorizes a rewrite at the exact marked
positions.  This module defines the table schema used by the checker and
rewriter.

Schema version ``shift-handover/v1``::

    {
      "schema": "shift-handover/v1",
      "task_id": "GSB1109-PERSONAL-59412",
      "passphrases": {
          "P1": {"label": "same shift passphrase copies"}
      },
      "notes": [
        {
          "id": "shift-1",
          "title": "first shift",
          "original": "tomorrow at 8am",
          "old_anchor": "2026-05-04T12:00:00",
          "new_anchor": "2026-05-05T12:00:00",
          "occurrences": [
            {
              "id": "shift-1#tomorrow",
              "span": [0, 8],
              "text": "tomorrow",
              "passphrase": "P1",
              "candidates": [
                {"text": "tomorrow", "cost": 0},
                {"text": "today", "cost": 1},
                {"text": "May 5, 2026", "cost": 5}
              ]
            }
          ]
        }
      ]
    }

Every span is a half-open ``[start, end)`` character offset into
``note.original`` and ``note.original[start:end]`` must equal
``occurrence.text``.  Occurrences sharing a ``passphrase`` id are copies of
one signed shift passphrase: the final rewrite must give every copy the same
replacement writing.  Each candidate carries the per-position cost of using
that writing (keeping the original wording is a candidate with its own cost,
usually zero).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA = "shift-handover/v1"


class HandoverTableError(ValueError):
    """Raised when a handover table is malformed or internally inconsistent."""


@dataclass(frozen=True)
class Candidate:
    text: str
    cost: float

    def to_dict(self) -> Dict[str, Any]:
        return {"text": self.text, "cost": self.cost}


@dataclass(frozen=True)
class Occurrence:
    id: str
    note_id: str
    start: int
    end: int
    text: str
    candidates: Tuple[Candidate, ...]
    passphrase: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def span(self) -> Tuple[int, int]:
        return (self.start, self.end)

    def cost_for(self, text: str) -> Optional[float]:
        for candidate in self.candidates:
            if candidate.text == text:
                return candidate.cost
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "note_id": self.note_id,
            "span": [self.start, self.end],
            "text": self.text,
            "passphrase": self.passphrase,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
        }


@dataclass(frozen=True)
class Note:
    id: str
    original: str
    old_anchor: datetime
    new_anchor: datetime
    occurrences: Tuple[Occurrence, ...]
    title: str = ""
    extra: Dict[str, Any] = field(default_factory=dict, compare=False)

    def occurrence(self, occurrence_id: str) -> Occurrence:
        for occurrence in self.occurrences:
            if occurrence.id == occurrence_id:
                return occurrence
        raise KeyError(occurrence_id)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "original": self.original,
            "old_anchor": self.old_anchor.isoformat(),
            "new_anchor": self.new_anchor.isoformat(),
            "occurrences": [occurrence.to_dict() for occurrence in self.occurrences],
        }


@dataclass(frozen=True)
class HandoverTable:
    notes: Tuple[Note, ...]
    passphrases: Dict[str, Dict[str, Any]]
    raw: Dict[str, Any]
    schema_version: str = SCHEMA

    @property
    def all_occurrences(self) -> Tuple[Occurrence, ...]:
        return tuple(
            occurrence
            for note in self.notes
            for occurrence in note.occurrences
        )

    def note(self, note_id: str) -> Note:
        for note in self.notes:
            if note.id == note_id:
                return note
        raise KeyError(note_id)

    def passphrase_members(self, passphrase_id: str) -> Tuple[Occurrence, ...]:
        return tuple(
            occurrence
            for occurrence in self.all_occurrences
            if occurrence.passphrase == passphrase_id
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema_version,
            "passphrases": self.passphrases,
            "notes": [note.to_dict() for note in self.notes],
        }


def parse_anchor(value: Any, context: str) -> datetime:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        raise HandoverTableError(f"{context}: anchor must be an ISO-8601 datetime string")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise HandoverTableError(
            f"{context}: cannot parse anchor {value!r} as ISO-8601 datetime"
        ) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def _require_mapping(value: Any, context: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise HandoverTableError(f"{context}: expected an object")
    return value


def load_table(source: Any) -> HandoverTable:
    """Load a handover table from a path, file-like object, JSON string or dict."""
    if isinstance(source, HandoverTable):
        return source
    if isinstance(source, (str, Path)) and _looks_like_path(source):
        with Path(source).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    elif hasattr(source, "read"):
        data = json.load(source)
    elif isinstance(source, str):
        data = json.loads(source)
    elif isinstance(source, dict):
        data = source
    else:
        raise HandoverTableError(
            "load_table expects a path, file object, JSON string or mapping"
        )
    return build_table(data)


def _looks_like_path(source: Any) -> bool:
    if isinstance(source, Path):
        return True
    text = str(source)
    return "\n" not in text and (
        text.endswith(".json") or "/" in text or "\\" in text or Path(text).exists()
    )


def build_table(data: Dict[str, Any]) -> HandoverTable:
    data = _require_mapping(data, "table")
    schema_version = data.get("schema", SCHEMA)
    if schema_version != SCHEMA:
        raise HandoverTableError(
            f"unsupported schema {schema_version!r}; expected {SCHEMA!r}"
        )

    raw_passphrases = data.get("passphrases", {})
    if raw_passphrases is None:
        raw_passphrases = {}
    passphrases = _require_mapping(raw_passphrases, "table.passphrases")

    raw_notes = data.get("notes")
    if not isinstance(raw_notes, list) or not raw_notes:
        raise HandoverTableError("table.notes must be a non-empty list")

    notes: List[Note] = []
    note_ids: set = set()
    occurrence_ids: set = set()
    passphrase_refs: Dict[str, List[str]] = {}

    for note_index, raw_note in enumerate(raw_notes):
        note_context = f"notes[{note_index}]"
        raw_note = _require_mapping(raw_note, note_context)
        note_id = raw_note.get("id")
        if not isinstance(note_id, str) or not note_id:
            raise HandoverTableError(f"{note_context}.id is required")
        if note_id in note_ids:
            raise HandoverTableError(f"duplicate note id {note_id!r}")
        note_ids.add(note_id)

        original = raw_note.get("original")
        if not isinstance(original, str):
            raise HandoverTableError(f"{note_context}.original must be a string")

        old_anchor = parse_anchor(
            raw_note.get("old_anchor"), f"{note_context}.old_anchor"
        )
        new_anchor = parse_anchor(
            raw_note.get("new_anchor"), f"{note_context}.new_anchor"
        )

        raw_occurrences = raw_note.get("occurrences", [])
        if not isinstance(raw_occurrences, list):
            raise HandoverTableError(f"{note_context}.occurrences must be a list")

        occurrences: List[Occurrence] = []
        spans: List[Tuple[int, int]] = []
        for occ_index, raw_occ in enumerate(raw_occurrences):
            occ_context = f"{note_context}.occurrences[{occ_index}]"
            raw_occ = _require_mapping(raw_occ, occ_context)
            occ_id = raw_occ.get("id")
            if not isinstance(occ_id, str) or not occ_id:
                occ_id = f"{note_id}#{occ_index}"
            if occ_id in occurrence_ids:
                raise HandoverTableError(f"duplicate occurrence id {occ_id!r}")
            occurrence_ids.add(occ_id)

            span = raw_occ.get("span")
            if not (isinstance(span, list) and len(span) == 2 and all(isinstance(pos, int) for pos in span)):
                raise HandoverTableError(
                    f"{occ_context}.span must be a [start, end] pair of integers"
                )
            start, end = span
            if start < 0 or end <= start or end > len(original):
                raise HandoverTableError(
                    f"{occ_context}.span {span!r} is outside {note_id!r} "
                    f"of length {len(original)}"
                )
            text = raw_occ.get("text")
            if not isinstance(text, str):
                text = original[start:end]
            if original[start:end] != text:
                raise HandoverTableError(
                    f"{occ_context}: span {start}:{end} slices to "
                    f"{original[start:end]!r}, not declared text {text!r}"
                )

            raw_candidates = raw_occ.get("candidates")
            if not isinstance(raw_candidates, list) or not raw_candidates:
                raise HandoverTableError(
                    f"{occ_context}.candidates must be a non-empty list"
                )
            candidates: List[Candidate] = []
            candidate_texts: set = set()
            for cand_index, raw_cand in enumerate(raw_candidates):
                cand_context = f"{occ_context}.candidates[{cand_index}]"
                raw_cand = _require_mapping(raw_cand, cand_context)
                cand_text = raw_cand.get("text")
                if not isinstance(cand_text, str) or cand_text == "":
                    raise HandoverTableError(
                        f"{cand_context}.text must be a non-empty string"
                    )
                if cand_text in candidate_texts:
                    raise HandoverTableError(
                        f"{occ_context}: duplicate candidate writing {cand_text!r}"
                    )
                candidate_texts.add(cand_text)
                cost = raw_cand.get("cost", 0)
                if isinstance(cost, bool) or not isinstance(cost, (int, float)):
                    raise HandoverTableError(
                        f"{cand_context}.cost must be a number"
                    )
                if cost < 0:
                    raise HandoverTableError(
                        f"{cand_context}.cost must be non-negative"
                    )
                candidates.append(Candidate(text=cand_text, cost=float(cost)))

            passphrase = raw_occ.get("passphrase")
            if passphrase is not None and not isinstance(passphrase, str):
                raise HandoverTableError(
                    f"{occ_context}.passphrase must be a string id"
                )
            if passphrase is not None:
                passphrase_refs.setdefault(passphrase, []).append(occ_id)

            known_keys = {"id", "span", "text", "candidates", "passphrase"}
            extra = {
                key: value
                for key, value in raw_occ.items()
                if key not in known_keys
            }
            occurrences.append(
                Occurrence(
                    id=occ_id,
                    note_id=note_id,
                    start=start,
                    end=end,
                    text=text,
                    candidates=tuple(candidates),
                    passphrase=passphrase,
                    extra=extra,
                )
            )
            spans.append((start, end))

        ordered_spans = sorted(spans)
        for index in range(1, len(ordered_spans)):
            prev_start, prev_end = ordered_spans[index - 1]
            cur_start, cur_end = ordered_spans[index]
            if cur_start < prev_end:
                raise HandoverTableError(
                    f"{note_context}: approved spans overlap at "
                    f"[{prev_start},{prev_end}) and [{cur_start},{cur_end})"
                )

        known_note_keys = {"id", "title", "original", "old_anchor",
                           "new_anchor", "occurrences"}
        note_extra = {
            key: value
            for key, value in raw_note.items()
            if key not in known_note_keys
        }
        notes.append(
            Note(
                id=note_id,
                title=raw_note.get("title", "") or "",
                original=original,
                old_anchor=old_anchor,
                new_anchor=new_anchor,
                occurrences=tuple(occurrences),
                extra=note_extra,
            )
        )

    for passphrase_id, member_ids in passphrase_refs.items():
        if passphrase_id not in passphrases:
            passphrases[passphrase_id] = {"label": ""}
        if not isinstance(passphrases[passphrase_id], dict):
            raise HandoverTableError(
                f"table.passphrases[{passphrase_id!r}] must be an object"
            )
        passphrases[passphrase_id].setdefault("members", member_ids)

    return HandoverTable(
        notes=tuple(notes),
        passphrases=passphrases,
        raw=data,
        schema_version=schema_version,
    )
