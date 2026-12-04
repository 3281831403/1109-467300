"""Approval sheets and recipient return notices for the reconciliation case."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class ApprovalRange:
    """One ordered, coarse edit range of a range-only approval sheet."""

    order: int
    label: str
    new_ordinal_range: tuple[int, int]
    original_occurrence_range: tuple[int, int]
    permitted_edits: list[str]
    signed_points: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ApprovalRange":
        return cls(
            order=int(data["order"]),
            label=str(data.get("label", "")),
            new_ordinal_range=tuple(data["new_ordinal_range"]),  # type: ignore[arg-type]
            original_occurrence_range=tuple(  # type: ignore[arg-type]
                data["original_occurrence_range"]
            ),
            permitted_edits=list(data.get("permitted_edits", [])),
            signed_points=list(data.get("signed_points", [])),
        )

    def covers_new_ordinal(self, ordinal: int) -> bool:
        low, high = self.new_ordinal_range
        return low <= ordinal <= high

    def covers_original_occurrence(self, occurrence: int) -> bool:
        low, high = self.original_occurrence_range
        return low <= occurrence <= high


@dataclass
class Approval:
    """The signed authorization governing how resend segments may be identified.

    ``regime == "occurrence"``: retained segments are recognizable by their
    original occurrence number (``identifiable_occurrences``), with the
    allowed resend edits declared explicitly.

    ``regime == "ordered_edit_ranges"``: only an ordered set of coarse edit
    ranges is signed; point identity inside the ranges is not authorized.
    """

    case_id: str
    regime: str
    identifiable_occurrences: list[int] = field(default_factory=list)
    allowed_edits: list[dict[str, Any]] = field(default_factory=list)
    signed_correspondences: list[dict[str, Any]] = field(default_factory=list)
    ranges: list[ApprovalRange] = field(default_factory=list)
    receipt_confirmations: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Approval":
        regime = str(data.get("regime", "occurrence"))
        return cls(
            case_id=str(data.get("case_id", "")),
            regime=regime,
            identifiable_occurrences=[
                int(value) for value in data.get("identifiable_occurrences", [])
            ],
            allowed_edits=list(data.get("allowed_edits", [])),
            signed_correspondences=list(data.get("signed_correspondences", [])),
            ranges=[ApprovalRange.from_dict(item) for item in data.get("ranges", [])],
            receipt_confirmations=list(data.get("receipt_confirmations", [])),
        )

    @classmethod
    def load(cls, path: str | Path) -> "Approval":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def declared_insertion_ordinals(self) -> dict[int, dict[str, Any]]:
        """Map resend ST ordinals that the approval signs as inserted segments."""

        declared: dict[int, dict[str, Any]] = {}
        for edit in self.allowed_edits:
            if edit.get("op") == "insert_segment" and "resend_st_ordinal" in edit:
                declared[int(edit["resend_st_ordinal"])] = edit
        return declared


@dataclass
class OrderConstraint:
    """Relative-order constraint between two returns in one group."""

    relation: str  # "before" or "after"
    target_return_id: str
    basis: str = "cited_new_ordinal"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OrderConstraint":
        return cls(
            relation=str(data.get("relation", "before")),
            target_return_id=str(data["target_return_id"]),
            basis=str(data.get("basis", "cited_new_ordinal")),
        )


@dataclass
class ReturnNotice:
    """A single recipient return (退件) against the resend it received."""

    id: str
    group: str
    claim_segment: str
    new_st_ordinal: int
    element_tag: Optional[str] = None
    component_no: Optional[int] = None
    quoted_text: Optional[str] = None
    arrival_order: int = 0
    names_original_occurrence: Optional[int] = None
    order_constraint: Optional[OrderConstraint] = None
    st_control: Optional[str] = None
    note: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReturnNotice":
        constraint = data.get("order_constraint")
        return cls(
            id=str(data["id"]),
            group=str(data.get("group", "")),
            claim_segment=str(data.get("claim_segment", "REF")),
            new_st_ordinal=int(data["new_st_ordinal"]),
            element_tag=data.get("element_tag"),
            component_no=(
                int(data["component_no"])
                if data.get("component_no") is not None
                else None
            ),
            quoted_text=data.get("quoted_text"),
            arrival_order=int(data.get("arrival_order", 0)),
            names_original_occurrence=(
                int(data["names_original_occurrence"])
                if data.get("names_original_occurrence") is not None
                else None
            ),
            order_constraint=(
                OrderConstraint.from_dict(constraint) if constraint else None
            ),
            st_control=data.get("st_control"),
            note=str(data.get("note", "")),
        )


def load_returns(path: str | Path) -> list[ReturnNotice]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and "returns" in data:
        data = data["returns"]
    return [ReturnNotice.from_dict(item) for item in data]
