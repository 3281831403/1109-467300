"""Evidence-vault archive clerk.

The clerk consumes an ordered flow against a KV bucket and turns approval
sheets into sealed archive cases. Its rules encode the vault's evidence
discipline:

* A cited row is only accepted when the *exact* revision can be read from the
  bucket. The read goes through the internal entry point (``_get`` /
  :meth:`ScriptedKV.read_entry`) so DEL and PURGE markers are observable, and
  is rejected unless it is an original PUT.
* Once read, the row is frozen as this case's material and is never replaced:
  if the same key is later deleted and re-created with identical bytes, the
  rebuilt row carries a new revision and cannot substitute for the old one.
* A seal-purge notice only withdraws sealing permission for cases not yet
  sealed. An already sealed case stays openable; it additionally records the
  later withdrawal and the reason its bucket-side original disappeared.
* If the bucket simply cannot produce an old revision, the clerk cannot tell
  ordinary history eviction apart from an evidenced purge on its own. It
  records the gap as missing/pending rather than guessing.
* Sealing happens once, at an explicit archive line, against the permission
  state known at that moment.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum

from nats.key_value import KeyValueEntry, KeyValueOp, KeyNotFoundError

from archive_handoff.handoff_journal import (
    ApprovalReceived,
    ArchiveLine,
    BucketAdvance,
    DetailRecorded,
    Journal,
    JournalEvent,
    SealPurgeReceived,
)
from archive_handoff.scripted_kv import ScriptedKV, utc_clock


class CaseState(str, Enum):
    PENDING = "pending"
    COLLECTED = "collected"
    SEALED = "sealed"
    WITHHELD = "withheld"


class WithholdReason(str, Enum):
    REVOKED = "seal_permission_purged"
    MISSING = "original_row_unreadable"


@dataclass(frozen=True)
class FrozenMaterial:
    """A verified original row, kept locally exactly as first read."""

    key: str
    revision: int
    value: bytes
    operation: str
    captured_at: datetime
    captured_journal_pos: int

    @classmethod
    def from_entry(cls, entry: KeyValueEntry, when: datetime, pos: int) -> FrozenMaterial:
        return cls(
            key=entry.key,
            revision=entry.revision,
            value=bytes(entry.value),
            operation=entry.operation.value,
            captured_at=when,
            captured_journal_pos=pos,
        )

    def matches_entry(self, entry: KeyValueEntry) -> bool:
        """A re-delivered row is the same original only if every field matches."""
        return (
            entry.key == self.key
            and entry.revision == self.revision
            and bytes(entry.value) == self.value
            and entry.operation.value == self.operation
        )

    def __eq__(self, other: object) -> bool:
        """Two freezes are the same material when they pin the same original row.

        Capture time and journal position are provenance, not identity: approvals
        41 and 46 freeze B@38 at different moments but hold one shared original.
        """
        if not isinstance(other, FrozenMaterial):
            return NotImplemented
        return (
            self.key == other.key
            and self.revision == other.revision
            and self.value == other.value
            and self.operation == other.operation
        )

    def __hash__(self) -> int:
        return hash((self.key, self.revision, self.value, self.operation))


@dataclass(frozen=True)
class WithdrawalRecord:
    """Later lifecycle attached to a sealed original after its bucket row was purged."""

    seal_id: str
    key: str
    original_revision: int
    marker_revision: int
    noticed_at: datetime
    noticed_journal_pos: int


@dataclass
class RefStatus:
    material: FrozenMaterial | None = None
    verified_journal_pos: int | None = None
    revoked: bool = False
    missing: bool = False
    note: str = ""


@dataclass
class Case:
    approval_id: str
    refs: tuple[tuple[str, int], ...]
    state: CaseState = CaseState.PENDING
    ref_status: dict[tuple[str, int], RefStatus] = field(default_factory=dict)
    opened_journal_pos: int | None = None
    sealed_journal_pos: int | None = None
    sealed_at: datetime | None = None
    withhold_reasons: dict[tuple[str, int], WithholdReason] = field(default_factory=dict)
    withhold_notes: list[str] = field(default_factory=list)
    withdrawals: list[WithdrawalRecord] = field(default_factory=list)

    def all_collected(self) -> bool:
        return all(status.material is not None for status in self.ref_status.values())

    def disposition_reason(self) -> str:
        if self.state == CaseState.SEALED:
            if self.withdrawals:
                return "sealed_on_original_evidence_bucket_row_later_purged"
            return "sealed_with_verified_originals"
        reasons = sorted({reason.value for reason in self.withhold_reasons.values()})
        return "withheld: " + ",".join(reasons) if reasons else "withheld"


class ArchiveClerk:
    """Drives verification, freezing, purge bookkeeping and sealing."""

    def __init__(self, bucket: ScriptedKV, journal: Journal) -> None:
        self._bucket = bucket
        self._journal = journal
        self._cases: dict[str, Case] = {}
        self._processed_pos = -1
        self._audit: list[str] = []

    @property
    def processed_pos(self) -> int:
        return self._processed_pos

    @property
    def audit_trail(self) -> list[str]:
        return list(self._audit)

    def get_case(self, approval_id: str) -> Case:
        return self._cases[approval_id]

    def cases(self) -> dict[str, Case]:
        return dict(self._cases)

    def _now(self, pos: int) -> datetime:
        return utc_clock(self._journal.base_time, pos)

    def _log(self, message: str) -> None:
        self._audit.append(message)

    def run(self, *, until_pos: int | None = None) -> None:
        """Process journal events in publish order, optionally stopping at a breakpoint."""
        end = len(self._journal.events) if until_pos is None else until_pos + 1
        for pos in range(self._processed_pos + 1, end):
            event = self._journal.events[pos]
            self._apply(event, pos)
            self._processed_pos = pos

    def _apply(self, event: JournalEvent, pos: int) -> None:
        if isinstance(event, BucketAdvance):
            for _ in range(event.count):
                self._bucket.put(
                    f"_traffic/seq-gap/{self._bucket.last_seq or 0}",
                    b"",
                    now=self._now(pos),
                )
            self._log(f"pos {pos:>2}: bucket advanced {event.count} revision(s), now at {self._bucket.last_seq}")
            return

        if isinstance(event, DetailRecorded):
            self._apply_detail(event, pos)
            return

        if isinstance(event, ApprovalReceived):
            self._open_case(event, pos)
            return

        if isinstance(event, SealPurgeReceived):
            self._apply_seal_purge(event, pos)
            return

        if isinstance(event, ArchiveLine):
            self._seal_at_line(event.line_id, pos)
            return

        raise TypeError(f"unknown journal event {event!r}")

    def _apply_detail(self, event: DetailRecorded, pos: int) -> None:
        if event.operation == KeyValueOp.PUT:
            revision = self._bucket.put(event.key, event.value, now=self._now(pos))
        elif event.operation == KeyValueOp.DELETE:
            revision = self._bucket.delete(event.key, now=self._now(pos))
        else:
            revision = self._bucket.purge(event.key, now=self._now(pos))
        if revision != event.revision:
            raise AssertionError(
                f"journal expected {event.key} at revision {event.revision}, bucket assigned {revision}"
            )
        self._log(f"pos {pos:>2}: {event.operation.value:<5} {event.key} -> revision {revision}")

    def _open_case(self, event: ApprovalReceived, pos: int) -> None:
        if event.approval_id in self._cases:
            raise AssertionError(f"duplicate approval {event.approval_id}")
        case = Case(
            approval_id=event.approval_id,
            refs=tuple(event.refs),
            opened_journal_pos=pos,
            ref_status={ref: RefStatus() for ref in event.refs},
        )
        self._cases[event.approval_id] = case
        self._log(
            f"pos {pos:>2}: approval {event.approval_id} opened citing "
            + ", ".join(f"{key}@{revision}" for key, revision in event.refs)
        )
        self._verify_case(case, pos)

    def _verify_case(self, case: Case, pos: int) -> None:
        """Fetch each cited original through the KV read entry point and freeze it."""
        for ref in case.refs:
            key, revision = ref
            status = case.ref_status[ref]
            if status.material is not None or status.missing or status.revoked:
                continue
            try:
                entry = self._bucket.read_entry(key, revision)
            except KeyNotFoundError:
                status.missing = True
                status.note = (
                    f"revision {revision} of {key} unreadable at pos {pos}; this read alone cannot tell "
                    "ordinary history eviction from an evidenced purge — held as a pending gap"
                )
                self._log(f"          ? {key}@{revision} missing -> pending, gap recorded")
                continue

            if entry.operation != KeyValueOp.PUT:
                status.missing = True
                status.note = f"revision {revision} of {key} is a {entry.operation.value} marker, not an original PUT"
                self._log(f"          ? {key}@{revision} is {entry.operation.value} marker -> pending")
                continue

            material = FrozenMaterial.from_entry(entry, self._now(pos), pos)
            status.material = material
            status.verified_journal_pos = pos
            self._log(f"          + {key}@{revision} read and frozen as case material")

        if case.all_collected() and case.state == CaseState.PENDING:
            case.state = CaseState.COLLECTED
            self._log(f"          = approval {case.approval_id} has all cited originals")

    def _apply_seal_purge(self, event: SealPurgeReceived, pos: int) -> None:
        marker_revision = self._bucket.purge(event.key, now=self._now(pos))
        if marker_revision != event.marker_revision:
            raise AssertionError(
                f"seal-purge {event.seal_id} expected marker revision {event.marker_revision}, "
                f"bucket assigned {marker_revision}"
            )
        self._log(
            f"pos {pos:>2}: seal-purge {event.seal_id} purges {event.key} "
            f"(marker revision {marker_revision}) and withdraws sealing permission for "
            f"{event.key}@{event.original_revision}"
        )
        for case in self._cases.values():
            ref = (event.key, event.original_revision)
            if ref not in case.ref_status:
                continue
            status = case.ref_status[ref]
            if case.state == CaseState.SEALED:
                case.withdrawals.append(
                    WithdrawalRecord(
                        seal_id=event.seal_id,
                        key=event.key,
                        original_revision=event.original_revision,
                        marker_revision=event.marker_revision,
                        noticed_at=self._now(pos),
                        noticed_journal_pos=pos,
                    )
                )
                self._log(
                    f"          ! sealed {case.approval_id}: receipt stays valid, later withdrawal recorded"
                )
                continue

            status.revoked = True
            status.note = f"sealing permission withdrawn by {event.seal_id} at pos {pos}"
            if status.material is None:
                status.missing = True
            self._log(f"          x pending {case.approval_id}: permission for {ref} revoked before sealing")

    def _seal_at_line(self, line_id: str, pos: int) -> None:
        self._log(f"pos {pos:>2}: === archive line {line_id}: sealing decision ===")
        for case in self._cases.values():
            if case.state in (CaseState.SEALED, CaseState.WITHHELD):
                continue

            for ref in case.refs:
                status = case.ref_status[ref]
                if status.revoked:
                    case.withhold_reasons[ref] = WithholdReason.REVOKED
                elif status.material is None:
                    case.withhold_reasons[ref] = WithholdReason.MISSING
                    if not status.note:
                        status.note = f"{ref} never became readable before the archive line"

            if not case.withhold_reasons:
                case.state = CaseState.SEALED
                case.sealed_journal_pos = pos
                case.sealed_at = self._now(pos)
                self._log(f"          SEALED   {case.approval_id}: frozen originals archived")
            else:
                case.state = CaseState.WITHHELD
                case.withhold_notes = [
                    f"{ref}: {reason.value}" for ref, reason in sorted(case.withhold_reasons.items())
                ]
                self._log(f"          WITHHELD {case.approval_id}: {case.withhold_notes}")

    # ------------------------------------------------------------------
    # Local checkpoint: resume from a locally archived breakpoint
    # ------------------------------------------------------------------

    def save_checkpoint(self, path: str) -> None:
        """Persist everything a successor needs without reading the bucket again."""
        payload = {
            "journal_name": self._journal.name,
            "processed_pos": self._processed_pos,
            "cases": {
                approval_id: {
                    "approval_id": case.approval_id,
                    "refs": [list(ref) for ref in case.refs],
                    "state": case.state.value,
                    "opened_journal_pos": case.opened_journal_pos,
                    "sealed_journal_pos": case.sealed_journal_pos,
                    "sealed_at": case.sealed_at.isoformat() if case.sealed_at else None,
                    "withhold_reasons": {
                        f"{key}@{revision}": reason.value for (key, revision), reason in case.withhold_reasons.items()
                    },
                    "withhold_notes": case.withhold_notes,
                    "ref_status": {
                        f"{key}@{revision}": {
                            "material": self._dump_material(status.material),
                            "verified_journal_pos": status.verified_journal_pos,
                            "revoked": status.revoked,
                            "missing": status.missing,
                            "note": status.note,
                        }
                        for (key, revision), status in case.ref_status.items()
                    },
                    "withdrawals": [asdict(record) | {"noticed_at": record.noticed_at.isoformat()}
                                    for record in case.withdrawals],
                }
                for approval_id, case in self._cases.items()
            },
            "audit": self._audit,
        }
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)

    @staticmethod
    def _dump_material(material: FrozenMaterial | None) -> dict | None:
        if material is None:
            return None
        import base64

        return {
            "key": material.key,
            "revision": material.revision,
            "value_base64": base64.b64encode(material.value).decode(),
            "operation": material.operation,
            "captured_at": material.captured_at.isoformat(),
            "captured_journal_pos": material.captured_journal_pos,
        }

    @classmethod
    def resume_from_checkpoint(cls, path: str, bucket: ScriptedKV, journal: Journal) -> ArchiveClerk:
        """Reopen a clerk from the local archive, rehydrating frozen real revisions."""
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)

        clerk = cls(bucket, journal)
        clerk._processed_pos = payload["processed_pos"]
        clerk._audit = list(payload["audit"]) + ["--- resumed from local checkpoint ---"]

        for approval_id, raw in payload["cases"].items():
            case = Case(
                approval_id=raw["approval_id"],
                refs=tuple((key, revision) for key, revision in raw["refs"]),
                state=CaseState(raw["state"]),
                opened_journal_pos=raw["opened_journal_pos"],
                sealed_journal_pos=raw["sealed_journal_pos"],
                sealed_at=datetime.fromisoformat(raw["sealed_at"]) if raw["sealed_at"] else None,
                withhold_notes=list(raw["withhold_notes"]),
            )
            for ref_text, reason in raw["withhold_reasons"].items():
                key, revision = ref_text.rsplit("@", 1)
                case.withhold_reasons[(key, int(revision))] = WithholdReason(reason)
            for ref_text, raw_status in raw["ref_status"].items():
                key, revision = ref_text.rsplit("@", 1)
                material = cls._load_material(raw_status["material"])
                case.ref_status[(key, int(revision))] = RefStatus(
                    material=material,
                    verified_journal_pos=raw_status["verified_journal_pos"],
                    revoked=raw_status["revoked"],
                    missing=raw_status["missing"],
                    note=raw_status["note"],
                )
            for raw_record in raw["withdrawals"]:
                case.withdrawals.append(
                    WithdrawalRecord(
                        seal_id=raw_record["seal_id"],
                        key=raw_record["key"],
                        original_revision=raw_record["original_revision"],
                        marker_revision=raw_record["marker_revision"],
                        noticed_at=datetime.fromisoformat(raw_record["noticed_at"]),
                        noticed_journal_pos=raw_record["noticed_journal_pos"],
                    )
                )
            clerk._cases[approval_id] = case
        return clerk

    @staticmethod
    def _load_material(raw: dict | None) -> FrozenMaterial | None:
        if raw is None:
            return None
        import base64

        return FrozenMaterial(
            key=raw["key"],
            revision=raw["revision"],
            value=base64.b64decode(raw["value_base64"]),
            operation=raw["operation"],
            captured_at=datetime.fromisoformat(raw["captured_at"]),
            captured_journal_pos=raw["captured_journal_pos"],
        )
