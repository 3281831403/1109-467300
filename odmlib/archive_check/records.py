"""Manual record rows and triple-keyed correction merging.

A manual record is a tabular extraction of collected ODM data: rows are
identified by the ``(visit_oid, form_oid, repeat_key)`` triple and each row
holds registered field cells keyed by the canonical item OID (or by the
field token for the lightweight manual dialect).

Correction documents (补单/补正) are partial rows.  Applying a correction
replaces only the columns explicitly present in the correction for a matching
triple; every other column keeps the value from the original record.  Cell
and row provenance is retained so reports can cite the actual original rows
that a conclusion was based on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .tri import Cell, CellKind


@dataclass
class RowContribution:
    """One source document's contribution to a merged instance row."""

    source_id: str
    row: "InstanceRow"
    columns: tuple[str, ...]


@dataclass
class InstanceRow:
    """One actual form instance (one repeat) at one visit."""

    visit_oid: str
    form_oid: str
    repeat_key: str
    cells: dict[str, Cell] = field(default_factory=dict)
    subject_key: Optional[str] = None
    source_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    contributions: list[RowContribution] = field(default_factory=list)

    @property
    def triple(self) -> tuple[str, str, str]:
        return (self.visit_oid, self.form_oid, self.repeat_key)

    def cell(self, key: str) -> Cell:
        return self.cells.get(key, Cell.absent())

    def original_rows(self) -> list[dict[str, Any]]:
        """Serializable original rows actually supplied by source documents."""
        result: list[dict[str, Any]] = []
        for contribution in self.contributions:
            result.append(
                {
                    "source_id": contribution.source_id,
                    "visit_oid": contribution.row.visit_oid,
                    "form_oid": contribution.row.form_oid,
                    "repeat_key": contribution.row.repeat_key,
                    "subject_key": contribution.row.subject_key,
                    "columns": list(contribution.columns),
                    "values": contribution.row.raw,
                }
            )
        if not result and self.raw:
            result.append(
                {
                    "source_id": self.source_id,
                    "visit_oid": self.visit_oid,
                    "form_oid": self.form_oid,
                    "repeat_key": self.repeat_key,
                    "subject_key": self.subject_key,
                    "columns": list(self.cells.keys()),
                    "values": self.raw,
                }
            )
        return result


@dataclass
class ManualRecord:
    """A single read manual record document (base or correction revision)."""

    source_id: str
    rows: list[InstanceRow] = field(default_factory=list)
    kind: str = "manual"
    path: Optional[str] = None
    revision: Optional[str] = None

    def __iter__(self) -> Iterable[InstanceRow]:
        return iter(self.rows)


def normalize_repeat_key(key: Any) -> str:
    """Normalize a repeat key to a stable string; missing keys become ``"1"``."""
    if key is None or key == "":
        return "1"
    return str(key)


def repeat_sort_key(repeat_key: str) -> tuple[int, str]:
    """Sort numeric repeat keys by number, others lexicographically."""
    text = str(repeat_key)
    try:
        return (0, f"{int(text):012d}")
    except (TypeError, ValueError):
        return (1, text)


class RecordStore:
    """Merged view of all manual records with correction semantics."""

    def __init__(self, records: Optional[Iterable[ManualRecord]] = None) -> None:
        self._rows: dict[tuple[str, str, str], InstanceRow] = {}
        self.records: list[ManualRecord] = []
        if records:
            for record in records:
                self.apply_record(record)

    def apply_record(self, record: ManualRecord) -> InstanceRow | list[InstanceRow]:
        """Apply one document in arrival order.

        For each row keyed by ``(visit, form, repeat)``, columns present in
        the incoming row replace the merged columns; absent columns are
        untouched.  Returns the merged row (or list when several rows).
        """
        merged_rows: list[InstanceRow] = []
        self.records.append(record)
        for incoming in record.rows:
            triple = incoming.triple
            merged = self._rows.get(triple)
            supplied_columns = tuple(incoming.cells.keys())
            contribution = RowContribution(
                source_id=record.source_id,
                row=incoming,
                columns=supplied_columns,
            )
            if merged is None:
                incoming.source_id = record.source_id
                if not incoming.contributions:
                    incoming.contributions.append(contribution)
                self._rows[triple] = incoming
                merged = incoming
            else:
                for key, cell in incoming.cells.items():
                    merged.cells[key] = cell
                if not any(c.source_id == record.source_id and c.columns == supplied_columns
                           and c.row is incoming for c in merged.contributions):
                    merged.contributions.append(contribution)
                if incoming.subject_key and not merged.subject_key:
                    merged.subject_key = incoming.subject_key
            merged_rows.append(merged)
        return merged_rows[0] if len(merged_rows) == 1 else merged_rows

    def get_row(self, visit_oid: str, form_oid: str, repeat_key: Optional[str] = None) -> Optional[InstanceRow]:
        if repeat_key is None:
            return None
        return self._rows.get((visit_oid, form_oid, normalize_repeat_key(repeat_key)))

    def rows_for(self, visit_oid: str, form_oid: str) -> list[InstanceRow]:
        rows = [
            row
            for (visit, form, _repeat), row in self._rows.items()
            if visit == visit_oid and form == form_oid
        ]
        rows.sort(key=lambda row: repeat_sort_key(row.repeat_key))
        return rows

    def triples(self) -> list[tuple[str, str, str]]:
        return sorted(self._rows.keys(), key=lambda t: (t[0], t[1], repeat_sort_key(t[2])))

    def source_ids(self) -> list[str]:
        return [record.source_id for record in self.records]

    def cell_state_summary(self) -> dict[str, int]:
        summary = {kind.value: 0 for kind in CellKind}
        for row in self._rows.values():
            for cell in row.cells.values():
                summary[cell.kind.value] += 1
        return summary
