"""Append-only receipts and correction diffing for the report filing cycle."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from xbrl.acceptance.engine import Assignment, EvaluationResult


@dataclass
class Receipt:
    receipt_id: str
    round: int
    issued_at: str
    source_kind: str
    source_id: str
    occurrence_id: str
    fact_order: int
    concept: str
    context_id: str
    item_type: str  # release | quarantine | rejection | revocation | grant | historical
    decision: str
    table: str | None = None
    row_id: str | None = None
    correction_id: str | None = None
    action: str | None = None  # accept | reject | quarantine | revoke | grant | historical-signoff
    supersedes: str | None = None
    basis: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "round": self.round,
            "issued_at": self.issued_at,
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "occurrence_id": self.occurrence_id,
            "fact_order": self.fact_order,
            "concept": self.concept,
            "context_id": self.context_id,
            "item_type": self.item_type,
            "decision": self.decision,
            "action": self.action,
            "table": self.table,
            "adopted_row": self.row_id,
            "correction_id": self.correction_id,
            "supersedes": self.supersedes,
            "basis": self.basis,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Receipt":
        return cls(
            receipt_id=payload["receipt_id"],
            round=int(payload["round"]),
            issued_at=payload["issued_at"],
            source_kind=payload["source_kind"],
            source_id=payload["source_id"],
            occurrence_id=payload["occurrence_id"],
            fact_order=int(payload["fact_order"]),
            concept=payload["concept"],
            context_id=payload["context_id"],
            item_type=payload["item_type"],
            decision=payload["decision"],
            table=payload.get("table"),
            row_id=payload.get("adopted_row", payload.get("row_id")),
            correction_id=payload.get("correction_id"),
            action=payload.get("action"),
            supersedes=payload.get("supersedes"),
            basis=payload.get("basis", {}),
        )


@dataclass
class CorrectionEvent:
    sequence: int
    correction_id: str
    source_kind: str
    source_id: str
    occurrence_id: str
    original_occurrence_id: str
    fact_order: int
    concept: str
    context_id: str
    action: str  # revoke | grant | reaffirm
    table: str
    old_row_id: str | None
    new_row_id: str | None
    round: int = 2
    is_new_occurrence: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "correction_id": self.correction_id,
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "occurrence_id": self.occurrence_id,
            "original_occurrence_id": self.original_occurrence_id,
            "fact_order": self.fact_order,
            "concept": self.concept,
            "context_id": self.context_id,
            "action": self.action,
            "table": self.table,
            "old_row": self.old_row_id,
            "new_row": self.new_row_id,
            "round": self.round,
            "is_new_occurrence": self.is_new_occurrence,
            "reported_as_period_new": False,
            "reason": self.reason,
        }


@dataclass
class CorrectionPlan:
    correction_id: str
    scope_concepts: list[str]
    reason: str
    events: list[CorrectionEvent] = field(default_factory=list)
    resent_receipt_ids: list[str] = field(default_factory=list)
    untouched_concepts: list[str] = field(default_factory=list)
    new_in_period_occurrences: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "correction_id": self.correction_id,
            "scope_concepts": self.scope_concepts,
            "reason": self.reason,
            "events": [event.to_dict() for event in self.events],
            "resent_receipt_ids": self.resent_receipt_ids,
            "untouched_concepts": self.untouched_concepts,
            "new_in_period_occurrences": self.new_in_period_occurrences,
            "order_preserved": all(
                event.fact_order <= next_event.fact_order
                for event, next_event in zip(self.events, self.events[1:])
                if event.source_kind == next_event.source_kind
            ),
        }


class SubmissionLedger:
    """Append-only receipt store.

    Receipts are never mutated or deleted: a correction adds new receipts
    (revocations and grants) that reference the original receipt ids, so an
    old receipt such as the second account's rejection stays queryable.
    """

    def __init__(self, receipts: list[Receipt] | None = None) -> None:
        self._receipts: dict[str, Receipt] = {}
        for receipt in receipts or []:
            self.add(receipt)

    def add(self, receipt: Receipt) -> Receipt:
        if receipt.receipt_id in self._receipts:
            raise ValueError(f"duplicate receipt id {receipt.receipt_id}")
        self._receipts[receipt.receipt_id] = receipt
        return receipt

    def get(self, receipt_id: str) -> Receipt | None:
        return self._receipts.get(receipt_id)

    def all(self) -> list[Receipt]:
        return [self._receipts[receipt_id] for receipt_id in sorted(self._receipts)]

    def for_occurrence(self, occurrence_id: str) -> list[Receipt]:
        return [receipt for receipt in self.all() if receipt.occurrence_id == occurrence_id]

    def release_receipt_for(self, occurrence_id: str, table: str, round_: int | None = None) -> Receipt | None:
        for receipt in self.all():
            if (
                receipt.occurrence_id == occurrence_id
                and receipt.table == table
                and receipt.item_type == "release"
                and (round_ is None or receipt.round == round_)
            ):
                return receipt
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"receipts": [receipt.to_dict() for receipt in self.all()]}

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "SubmissionLedger":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls([Receipt.from_dict(item) for item in payload["receipts"]])


def _slug(text: str) -> str:
    return "".join(char if char.isalnum() else "-" for char in text).strip("-").upper() or "ITEM"


def issue_round1_receipts(
    ledger: SubmissionLedger, result: EvaluationResult, issued_at: str, *, round_: int = 1
) -> list[Receipt]:
    """Create the initial filing receipts for every fact outcome."""
    receipts: list[Receipt] = []
    source = result.source
    for view in result.views:
        fact = view.fact
        for assignment in view.assignments:
            receipt = Receipt(
                receipt_id=(
                    f"RCP-R{round_}-{source.source_kind.upper()}-O{fact.ordinal:02d}-{_slug(assignment.table)}-RELEASE"
                ),
                round=round_,
                issued_at=issued_at,
                source_kind=source.source_kind,
                source_id=source.source_id,
                occurrence_id=fact.occurrence_id,
                fact_order=fact.ordinal,
                concept=view.catalog_concept or fact.concept.lexical,
                context_id=fact.context_ref,
                item_type="release",
                decision="released",
                action="accept",
                table=assignment.table,
                row_id=assignment.row_id,
                basis=assignment.basis,
            )
            receipts.append(ledger.add(receipt))

        for blocked in view.blocked_tables:
            hit = blocked["hit"]
            receipt = Receipt(
                receipt_id=(
                    f"RCP-R{round_}-{source.source_kind.upper()}-O{fact.ordinal:02d}-"
                    f"{_slug(blocked['table'])}-QUARANTINE"
                ),
                round=round_,
                issued_at=issued_at,
                source_kind=source.source_kind,
                source_id=source.source_id,
                occurrence_id=fact.occurrence_id,
                fact_order=fact.ordinal,
                concept=view.catalog_concept or fact.concept.lexical,
                context_id=fact.context_ref,
                item_type="quarantine",
                decision="quarantined_by_prohibition",
                action="quarantine",
                table=blocked["table"],
                row_id=blocked["positive_row"],
                basis={
                    "positive_row": blocked["positive_row"],
                    "prohibition_row": blocked["prohibition_row"],
                    "active_prohibition": hit,
                },
            )
            receipts.append(ledger.add(receipt))

        if view.status in ("incomplete", "rejected", "context-missing", "no-handoff-row"):
            failing_decision = next(
                (
                    decision
                    for decision in view.row_decisions
                    if not decision.route_allowed and decision.kind == "positive"
                ),
                None,
            )
            missing = list(view.missing_dimensions)
            reasons = list(failing_decision.failure_reasons if failing_decision else [])
            receipt = Receipt(
                receipt_id=(
                    f"RCP-R{round_}-{source.source_kind.upper()}-O{fact.ordinal:02d}-"
                    f"{_slug(failing_decision.table if failing_decision else 'NO-TABLE')}-REJECT"
                ),
                round=round_,
                issued_at=issued_at,
                source_kind=source.source_kind,
                source_id=source.source_id,
                occurrence_id=fact.occurrence_id,
                fact_order=fact.ordinal,
                concept=view.catalog_concept or fact.concept.lexical,
                context_id=fact.context_ref,
                item_type="rejection",
                decision=view.status,
                action="reject",
                table=failing_decision.table if failing_decision else None,
                row_id=failing_decision.row_id if failing_decision else None,
                basis={
                    "missing_dimensions": missing,
                    "failure_reasons": reasons,
                    "row_decisions": [decision.to_dict() for decision in view.row_decisions],
                },
            )
            receipts.append(ledger.add(receipt))
    return receipts


def apply_correction(
    ledger: SubmissionLedger,
    before: EvaluationResult,
    after: EvaluationResult,
    correction: dict[str, Any],
    issued_at: str,
) -> CorrectionPlan:
    """Diff two evaluations of the same source and emit correction receipts.

    Only concepts listed in ``scope_concepts`` produce events.  Events walk
    the after-evaluation facts in document order and every event carries the
    stable original occurrence id; grants are therefore re-assignments of an
    existing occurrence, never period-new facts.
    """
    correction_id = str(correction["correction_id"])
    scope = list(correction.get("scope_concepts", []))
    reason = str(correction.get("reason", ""))
    round_ = int(correction.get("round", 2))

    before_map = before.assignment_map()
    after_map = after.assignment_map()
    plan = CorrectionPlan(correction_id=correction_id, scope_concepts=scope, reason=reason)

    sequence = 0
    seen_untouched: set[str] = set()
    for view in after.views:
        fact = view.fact
        concept_key = view.catalog_concept or fact.concept.lexical
        if scope and concept_key not in scope:
            seen_untouched.add(concept_key)
            continue

        occurrence_id = fact.occurrence_id
        before_tables = before_map.get(occurrence_id, {})
        after_tables = after_map.get(occurrence_id, {})

        def add_event(action: str, table: str, old: Assignment | None, new: Assignment | None) -> None:
            nonlocal sequence
            sequence += 1
            event = CorrectionEvent(
                sequence=sequence,
                correction_id=correction_id,
                source_kind=after.source.source_kind,
                source_id=after.source.source_id,
                occurrence_id=occurrence_id,
                original_occurrence_id=occurrence_id,
                fact_order=fact.ordinal,
                concept=concept_key,
                context_id=fact.context_ref,
                action=action,
                table=table,
                old_row_id=old.row_id if old else None,
                new_row_id=new.row_id if new else None,
                round=round_,
                is_new_occurrence=False,
                reason=reason,
            )
            plan.events.append(event)

        # Revocations first, in the adopted row order of the previous filing.
        revoked_tables = [table for table in before_tables if table not in after_tables]
        for table in revoked_tables:
            old_assignment = before_tables[table]
            add_event("revoke", table, old_assignment, None)
            old_receipt = ledger.release_receipt_for(occurrence_id, table, round_=1)
            receipt = Receipt(
                receipt_id=(
                    f"RCP-R{round_}-{after.source.source_kind.upper()}-O{fact.ordinal:02d}-"
                    f"{_slug(table)}-REVOKE-{correction_id}"
                ),
                round=round_,
                issued_at=issued_at,
                source_kind=after.source.source_kind,
                source_id=after.source.source_id,
                occurrence_id=occurrence_id,
                fact_order=fact.ordinal,
                concept=concept_key,
                context_id=fact.context_ref,
                item_type="revocation",
                decision="permission_revoked",
                action="revoke",
                table=table,
                row_id=old_assignment.row_id,
                correction_id=correction_id,
                supersedes=old_receipt.receipt_id if old_receipt else None,
                basis={"old_assignment": old_assignment.to_dict(), "correction_reason": reason},
            )
            ledger.add(receipt)
            plan.resent_receipt_ids.append(receipt.receipt_id)

        # Table retained but via a different row -> revoke old basis + grant new.
        retained_tables = [table for table in before_tables if table in after_tables]
        for table in retained_tables:
            old_assignment = before_tables[table]
            new_assignment = after_tables[table]
            if old_assignment.row_id == new_assignment.row_id:
                add_event("reaffirm", table, old_assignment, new_assignment)
                continue
            add_event("revoke", table, old_assignment, None)
            old_receipt = ledger.release_receipt_for(occurrence_id, table, round_=1)
            revoke_receipt = Receipt(
                receipt_id=(
                    f"RCP-R{round_}-{after.source.source_kind.upper()}-O{fact.ordinal:02d}-"
                    f"{_slug(table)}-REVOKE-ROW-{correction_id}"
                ),
                round=round_,
                issued_at=issued_at,
                source_kind=after.source.source_kind,
                source_id=after.source.source_id,
                occurrence_id=occurrence_id,
                fact_order=fact.ordinal,
                concept=concept_key,
                context_id=fact.context_ref,
                item_type="revocation",
                decision="row_replaced",
                action="revoke",
                table=table,
                row_id=old_assignment.row_id,
                correction_id=correction_id,
                supersedes=old_receipt.receipt_id if old_receipt else None,
                basis={"old_assignment": old_assignment.to_dict(), "new_row": new_assignment.row_id},
            )
            ledger.add(revoke_receipt)
            plan.resent_receipt_ids.append(revoke_receipt.receipt_id)
            add_event("grant", table, None, new_assignment)

        # Grants to new sub-tables, in the corrected adoption order.
        granted_tables = [table for table in after_tables if table not in before_tables]
        for table in granted_tables:
            new_assignment = after_tables[table]
            add_event("grant", table, None, new_assignment)
            receipt = Receipt(
                receipt_id=(
                    f"RCP-R{round_}-{after.source.source_kind.upper()}-O{fact.ordinal:02d}-"
                    f"{_slug(table)}-GRANT-{correction_id}"
                ),
                round=round_,
                issued_at=issued_at,
                source_kind=after.source.source_kind,
                source_id=after.source.source_id,
                occurrence_id=occurrence_id,
                fact_order=fact.ordinal,
                concept=concept_key,
                context_id=fact.context_ref,
                item_type="grant",
                decision="released_under_corrected_rows",
                action="grant",
                table=table,
                row_id=new_assignment.row_id,
                correction_id=correction_id,
                basis=new_assignment.basis,
            )
            ledger.add(receipt)
            plan.resent_receipt_ids.append(receipt.receipt_id)

    plan.untouched_concepts = sorted(seen_untouched)
    plan.new_in_period_occurrences = 0
    return plan


def add_historical_signoffs(ledger: SubmissionLedger, history: dict[str, Any], issued_at: str) -> list[Receipt]:
    """Load last-year original-caliber appendix sign-offs as read-only receipts."""
    receipts: list[Receipt] = []
    for signoff in history.get("signoffs", []):
        receipt = Receipt(
            receipt_id=str(signoff["receipt_id"]),
            round=int(signoff.get("round", 0)),
            issued_at=str(signoff.get("signed_at", issued_at)),
            source_kind="historical",
            source_id=str(signoff.get("source_id", "prior-filing")),
            occurrence_id=str(signoff.get("occurrence_id", signoff["receipt_id"])),
            fact_order=int(signoff.get("fact_order", 0)),
            concept=str(signoff.get("concept", "")),
            context_id=str(signoff.get("context_id", "")),
            item_type="historical",
            decision=str(signoff.get("decision", "signed_off_original_caliber")),
            action="historical-signoff",
            table=signoff.get("table"),
            row_id=signoff.get("row_id"),
            basis=dict(signoff.get("basis", {})),
        )
        receipts.append(ledger.add(receipt))
    return receipts
