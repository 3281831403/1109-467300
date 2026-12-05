"""Core domain model for the GSB62749 acceptance-stream case.

The vocabulary mirrors the procedure statement:

* :class:`Cell` is a physical cell coordinate in one acceptance workbook page.
* :class:`FixedRow` is an already-shipped receipt whose 格号 is business-fixed
  and may be cited by the external audit table.
* :class:`ReceiptRow` is one original row of the one-pass 流水; it carries the
  candidate departments and candidate 备选格.
* :class:`ReviewBatch` lists the finite approved outcomes from the 来件交接表
  and the exact stream position of its review row.  An outcome is only
  readable when that review row is reached.
* :class:`StreamEvent` is one position of the single-pass stream.
* :class:`AuditRef` is one old reference in the external audit workbook.
* :class:`DossierClaim` is one side of the contradictory signature dossier.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple


def col_letter(col: int) -> str:
    """1-based column number -> Excel column letter (A, B, ..., Z, AA)."""
    letters = ""
    while col:
        col, rem = divmod(col - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def parse_a1(coord: str) -> Tuple[int, int]:
    """Parse ``A12`` / ``AA3`` into ``(row, col)`` 1-based."""
    text = coord.strip().upper().replace("$", "")
    cut = 0
    while cut < len(text) and text[cut].isalpha():
        cut += 1
    col_text, row_text = text[:cut], text[cut:]
    col = 0
    for char in col_text:
        col = col * 26 + (ord(char) - ord("A") + 1)
    return int(row_text), col


@dataclass(frozen=True)
class Cell:
    """A cell inside a workbook page (sheet)."""

    book: str
    sheet: str
    row: int
    col: int = 1

    @property
    def a1(self) -> str:
        return f"{col_letter(self.col)}{self.row}"

    @property
    def page_ref(self) -> str:
        return f"{self.sheet}!{self.a1}"

    @property
    def key(self) -> str:
        return f"{self.book}|{self.sheet}|{self.a1}"

    def cross_book_formula(self) -> str:
        return f"='[{self.book}.xlsx]{self.sheet}'!{self.a1}"

    @classmethod
    def parse(cls, book: str, sheet: str, coord: str) -> "Cell":
        row, col = parse_a1(coord)
        return cls(book=book, sheet=sheet, row=row, col=col)


@dataclass(frozen=True)
class RouteOption:
    """One candidate destination carried by an original receipt row."""

    dept: str
    cell: Cell


@dataclass(frozen=True)
class FixedRow:
    """A business-fixed already-shipped receipt at an exact 格号."""

    fid: str
    receipt_no: str
    cargo: str
    dept: str
    cell: Cell
    signed: bool = True


@dataclass(frozen=True)
class ReceiptRow:
    """An original 流水 row (a raw receipt)."""

    rid: str
    receipt_no: str
    cargo: str
    pos: int
    batch: Optional[str]
    candidates: Tuple[RouteOption, ...]
    note: str = ""

    def candidate_cells(self) -> Tuple[Cell, ...]:
        return tuple(option.cell for option in self.candidates)

    def options_for_dept(self, dept: str) -> Tuple[Cell, ...]:
        return tuple(option.cell for option in self.candidates if option.dept == dept)


@dataclass(frozen=True)
class Outcome:
    """One finite approved result of a review batch.

    ``assign`` maps receipt id -> approved department.  The concrete cell is
    chosen atomically by the planner's matcher from the row's carried candidate
    cells in that department page.

    ``revokes`` lists departments revoked by this result.  ``defer`` maps a
    receipt id (usually from an earlier batch) to the batch id of the next
    actually-approved table where its necessary review continues.
    """

    oid: str
    label: str
    assign: Dict[str, str] = field(default_factory=dict)
    revokes: FrozenSet[str] = frozenset()
    defer: Dict[str, str] = field(default_factory=dict)
    approved_page: Optional[str] = None


@dataclass(frozen=True)
class ReviewBatch:
    bid: str
    title: str
    review_pos: int
    outcomes: Tuple[Outcome, ...]

    def outcome(self, oid: str) -> Outcome:
        for outcome in self.outcomes:
            if outcome.oid == oid:
                return outcome
        raise KeyError(f"unknown outcome {oid} in batch {self.bid}")


@dataclass(frozen=True)
class StreamEvent:
    pos: int
    kind: str  # "fixed" | "row" | "review"
    ref: str  # FixedRow.fid / ReceiptRow.rid / ReviewBatch.bid
    actual_oid: Optional[str] = None  # only for review events in the realized run


@dataclass(frozen=True)
class AuditRef:
    aid: str
    audit_cell: str
    target: Cell
    expected_receipt_no: str
    assessment_batch: str
    formula: str


@dataclass(frozen=True)
class DossierClaim:
    side: str
    batch: str
    signature_page: str
    signature_book: str
    signature_sheet: str
    signature_coord: str
    claimed_pos: int
    claimed_oid: str
    text: str


@dataclass
class Case:
    cid: str
    title: str
    quota: int
    departments: Dict[str, str]  # dept id -> display name
    cargo_names: Dict[str, str]
    books: Dict[str, str]  # book id -> file name stem
    sheets: Dict[str, str]  # page id -> sheet name
    fixed: List[FixedRow]
    rows: List[ReceiptRow]
    batches: Dict[str, ReviewBatch]
    events: List[StreamEvent]
    audit_refs: List[AuditRef]
    dossier: List[DossierClaim]
    realized: Dict[str, str]  # batch id -> actual outcome id
    shelved_signature_page: str
    preserved_signature_page: str

    def row_by_id(self, rid: str) -> ReceiptRow:
        for row in self.rows:
            if row.rid == rid:
                return row
        raise KeyError(rid)

    def fixed_by_id(self, fid: str) -> FixedRow:
        for fixed in self.fixed:
            if fixed.fid == fid:
                return fixed
        raise KeyError(fid)

    def review_pos(self, batch_id: str) -> int:
        return self.batches[batch_id].review_pos

    def scenario_ids(self) -> List[Dict[str, str]]:
        """All combinations of one outcome per review batch."""
        batch_ids = list(self.batches.keys())
        choices = [
            [(bid, outcome.oid) for outcome in self.batches[bid].outcomes]
            for bid in batch_ids
        ]
        return [dict(combo) for combo in product(*choices)]

    def realized_scenario(self) -> Dict[str, str]:
        return dict(self.realized)
