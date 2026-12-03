"""Durable commit evidence ledger and archive replay.

The ledger is the system of record for what *really* completed:

* A :class:`CommitRecord` exists only for a successful commit backed by a
  success log entry (and optionally an existing receipt).  It carries the
  stable commit attempt number and the original task number, the database the
  commit targeted, the bookmarks it produced, and the bookmarks the attempt
  actually received/used (its causal inputs).
* Started-but-uncommitted or revoked writes are kept as
  :class:`AttemptRecord` with ``started`` / ``rolled_back`` status.  They can
  never be promoted to a success receipt.
* Ingestion is idempotent on the stable attempt identity
  ``(task_id, attempt_no)`` (or an explicit ``attempt_id``).  Re-delivering a
  log line or receipt for the same commit keeps the original number and is
  consumed exactly once.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .model import CommitStatus, DbBookmark


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def stable_attempt_id(task_id: str, attempt_no: int) -> str:
    """Deterministic stable identity for one commit attempt.

    A resend of the same commit (same original task number and stable attempt
    number) maps to the same id, even after an archive restart.
    """

    return f"ATT-{task_id}-{attempt_no}"


@dataclass(frozen=True)
class CommitRecord:
    """Evidence that one task attempt truly committed."""

    attempt_id: str
    task_id: str
    attempt_no: int
    database: str
    produced: tuple[DbBookmark, ...]
    observed: tuple[DbBookmark, ...] = ()
    receipt_id: str | None = None
    log_seq: int | None = None
    recorded_at: str = field(default_factory=_now)
    sources: tuple[str, ...] = ("commit_log",)

    @property
    def produced_raw(self) -> tuple[str, ...]:
        return tuple(b.raw for b in self.produced)

    @property
    def observed_raw(self) -> tuple[str, ...]:
        return tuple(b.raw for b in self.observed)

    def to_dict(self) -> dict:
        return {
            "kind": "commit",
            "attempt_id": self.attempt_id,
            "task_id": self.task_id,
            "attempt_no": self.attempt_no,
            "database": self.database,
            "produced": [b.to_dict() for b in self.produced],
            "observed": [b.to_dict() for b in self.observed],
            "receipt_id": self.receipt_id,
            "log_seq": self.log_seq,
            "recorded_at": self.recorded_at,
            "sources": list(self.sources),
        }

    @classmethod
    def from_dict(cls, data: dict) -> CommitRecord:
        return cls(
            attempt_id=data["attempt_id"],
            task_id=data["task_id"],
            attempt_no=int(data["attempt_no"]),
            database=data["database"],
            produced=tuple(
                DbBookmark.from_dict(b) for b in data.get("produced", ())
            ),
            observed=tuple(
                DbBookmark.from_dict(b) for b in data.get("observed", ())
            ),
            receipt_id=data.get("receipt_id"),
            log_seq=data.get("log_seq"),
            recorded_at=data.get("recorded_at", _now()),
            sources=tuple(data.get("sources", ("commit_log",))),
        )


@dataclass(frozen=True)
class CommitReceipt:
    """An existing success receipt carrying the same stable identifiers."""

    receipt_id: str
    attempt_id: str
    task_id: str
    attempt_no: int
    database: str
    bookmarks: tuple[str, ...]
    issued_at: str = field(default_factory=_now)

    def to_dict(self) -> dict:
        return {
            "kind": "receipt",
            "receipt_id": self.receipt_id,
            "attempt_id": self.attempt_id,
            "task_id": self.task_id,
            "attempt_no": self.attempt_no,
            "database": self.database,
            "bookmarks": list(self.bookmarks),
            "issued_at": self.issued_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> CommitReceipt:
        return cls(
            receipt_id=data["receipt_id"],
            attempt_id=data["attempt_id"],
            task_id=data["task_id"],
            attempt_no=int(data["attempt_no"]),
            database=data["database"],
            bookmarks=tuple(data.get("bookmarks", ())),
            issued_at=data.get("issued_at", _now()),
        )


@dataclass(frozen=True)
class AttemptRecord:
    """A write attempt that never became a committed success."""

    attempt_id: str
    task_id: str
    attempt_no: int
    database: str
    status: str
    note: str = ""
    started_at: str = field(default_factory=_now)
    ended_at: str | None = None

    def to_dict(self) -> dict:
        return {
            "kind": "attempt",
            "attempt_id": self.attempt_id,
            "task_id": self.task_id,
            "attempt_no": self.attempt_no,
            "database": self.database,
            "status": self.status,
            "note": self.note,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> AttemptRecord:
        return cls(
            attempt_id=data["attempt_id"],
            task_id=data["task_id"],
            attempt_no=int(data["attempt_no"]),
            database=data["database"],
            status=data["status"],
            note=data.get("note", ""),
            started_at=data.get("started_at", _now()),
            ended_at=data.get("ended_at"),
        )


@dataclass(frozen=True)
class IngestResult:
    attempt_id: str
    applied: bool
    duplicate: bool
    source: str


@dataclass(frozen=True)
class ReplayReport:
    log_entries_seen: int
    log_entries_applied: int
    log_duplicates_ignored: int
    receipts_seen: int
    receipts_applied: int
    receipts_duplicates_ignored: int
    commits: tuple[CommitRecord, ...]
    attempts: tuple[AttemptRecord, ...]

    def to_dict(self) -> dict:
        return {
            "log_entries_seen": self.log_entries_seen,
            "log_entries_applied": self.log_entries_applied,
            "log_duplicates_ignored": self.log_duplicates_ignored,
            "receipts_seen": self.receipts_seen,
            "receipts_applied": self.receipts_applied,
            "receipts_duplicates_ignored": self.receipts_duplicates_ignored,
            "commits": [c.to_dict() for c in self.commits],
            "attempts": [a.to_dict() for a in self.attempts],
        }


class CommitEvidenceMissingError(KeyError):
    """Raised when a success receipt is requested for a non-committed attempt."""


class CommitLedger:
    """Thread-safe in-memory ledger with optional JSONL append/persistence."""

    def __init__(self, log_path: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self._commits: dict[str, CommitRecord] = {}
        self._attempts: dict[str, AttemptRecord] = {}
        self._receipts: dict[str, CommitReceipt] = {}
        self._consumed_entries: set[str] = set()
        self._duplicate_consumptions = 0
        self._log_seq = 0
        self._log_path = Path(log_path) if log_path is not None else None
        if self._log_path is not None:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ commits

    def record_commit(
        self,
        *,
        task_id: str,
        attempt_no: int,
        database: str,
        produced: Iterable[DbBookmark] | Iterable[str],
        observed: Iterable[DbBookmark] | Iterable[str] = (),
        attempt_id: str | None = None,
        receipt_id: str | None = None,
        recorded_at: str | None = None,
        sources: tuple[str, ...] = ("commit_log",),
        append_log: bool = True,
        create_receipt: bool = True,
    ) -> tuple[CommitRecord, bool]:
        """Record a committed attempt.

        Returns ``(record, created)``; a repeated submission of the same
        stable attempt returns the original record with ``created=False`` and
        counts one duplicate consumption.  Re-sends never change the original
        evidence (in particular they cannot rewrite the observed P1 with a
        newer global P2).
        """

        attempt_id = attempt_id or stable_attempt_id(task_id, attempt_no)
        produced_bm = _coerce_bookmarks(produced, database)
        observed_bm = _coerce_bookmarks(observed, database)
        with self._lock:
            existing = self._commits.get(attempt_id)
            if existing is not None:
                self._duplicate_consumptions += 1
                self._consumed_entries.add(attempt_id)
                return existing, False

            self._log_seq += 1
            record = CommitRecord(
                attempt_id=attempt_id,
                task_id=task_id,
                attempt_no=int(attempt_no),
                database=database,
                produced=tuple(produced_bm),
                observed=tuple(observed_bm),
                receipt_id=receipt_id,
                log_seq=self._log_seq,
                recorded_at=recorded_at or _now(),
                sources=tuple(sources),
            )
            self._commits[attempt_id] = record
            self._consumed_entries.add(f"log:{attempt_id}")
            if append_log and self._log_path is not None:
                self._append_jsonl(self._log_path, record.to_dict())
            if receipt_id is not None and create_receipt:
                self._receipts.setdefault(
                    receipt_id,
                    CommitReceipt(
                        receipt_id=receipt_id,
                        attempt_id=attempt_id,
                        task_id=task_id,
                        attempt_no=int(attempt_no),
                        database=database,
                        bookmarks=record.produced_raw,
                        issued_at=record.recorded_at,
                    ),
                )
            return record, True

    def add_receipt(self, receipt: CommitReceipt) -> bool:
        """Ingest an existing receipt.

        Receipts are deduplicated by receipt id and by the stable attempt they
        cite.  A receipt for an unknown / non-committed attempt is still
        stored as evidence but does not fabricate a commit.
        """

        with self._lock:
            key = f"receipt:{receipt.receipt_id}"
            if (
                key in self._consumed_entries
                or receipt.receipt_id in self._receipts
            ):
                self._duplicate_consumptions += 1
                return False
            self._receipts[receipt.receipt_id] = receipt
            self._consumed_entries.add(key)
            commit = self._commits.get(receipt.attempt_id)
            if commit is not None and commit.receipt_id is None:
                updated = CommitRecord(
                    **{
                        **commit.to_dict(),
                        "receipt_id": receipt.receipt_id,
                        "sources": tuple(
                            dict.fromkeys((*commit.sources, "receipt"))
                        ),
                    }
                )
                self._commits[commit.attempt_id] = updated
            return True

    def record_attempt(
        self,
        *,
        task_id: str,
        attempt_no: int,
        database: str,
        status: str | CommitStatus,
        note: str = "",
        attempt_id: str | None = None,
        started_at: str | None = None,
        ended_at: str | None = None,
        append_journal: bool = True,
    ) -> AttemptRecord:
        """Record a started / rolled-back / unconfirmed write attempt."""

        attempt_id = attempt_id or stable_attempt_id(task_id, attempt_no)
        status_value = (
            status.value if isinstance(status, CommitStatus) else str(status)
        )
        with self._lock:
            existing = self._attempts.get(attempt_id)
            if existing is not None:
                if status_value == CommitStatus.ROLLED_BACK.value and (
                    existing.status != CommitStatus.ROLLED_BACK.value
                ):
                    updated = AttemptRecord(
                        attempt_id=existing.attempt_id,
                        task_id=existing.task_id,
                        attempt_no=existing.attempt_no,
                        database=existing.database,
                        status=status_value,
                        note=note or existing.note,
                        started_at=existing.started_at,
                        ended_at=ended_at or _now(),
                    )
                    self._attempts[attempt_id] = updated
                    return updated
                return existing
            record = AttemptRecord(
                attempt_id=attempt_id,
                task_id=task_id,
                attempt_no=int(attempt_no),
                database=database,
                status=status_value,
                note=note,
                started_at=started_at or _now(),
                ended_at=ended_at,
            )
            self._attempts[attempt_id] = record
            if append_journal and self._log_path is not None:
                journal = self._log_path.with_name(
                    self._log_path.stem + ".attempts.jsonl"
                )
                self._append_jsonl(journal, record.to_dict())
            return record

    def issue_receipt(self, attempt_id: str, receipt_id: str) -> CommitReceipt:
        """Issue a receipt only for a record that truly committed.

        Requesting a receipt for a rolled-back or unknown attempt raises
        :class:`CommitEvidenceMissingError`; callers must never manufacture a
        success receipt for a write such as W that was revoked before commit.
        """

        with self._lock:
            record = self._commits.get(attempt_id)
            if record is None:
                raise CommitEvidenceMissingError(
                    f"no committed evidence for attempt {attempt_id!r}; "
                    "a success receipt cannot be issued"
                )
            receipt = CommitReceipt(
                receipt_id=receipt_id,
                attempt_id=record.attempt_id,
                task_id=record.task_id,
                attempt_no=record.attempt_no,
                database=record.database,
                bookmarks=record.produced_raw,
                issued_at=record.recorded_at,
            )
            self._receipts[receipt_id] = receipt
            self._consumed_entries.add(f"receipt:{receipt_id}")
            updated = CommitRecord(
                **{
                    **record.to_dict(),
                    "receipt_id": receipt_id,
                    "sources": tuple(
                        dict.fromkeys((*record.sources, "receipt"))
                    ),
                }
            )
            self._commits[attempt_id] = updated
            return receipt

    # ----------------------------------------------------------------- queries

    def get_commit(self, attempt_id: str) -> CommitRecord | None:
        with self._lock:
            return self._commits.get(attempt_id)

    def get_attempt(self, attempt_id: str) -> AttemptRecord | None:
        with self._lock:
            return self._attempts.get(attempt_id)

    @property
    def commits(self) -> tuple[CommitRecord, ...]:
        with self._lock:
            return tuple(self._commits.values())

    @property
    def attempts(self) -> tuple[AttemptRecord, ...]:
        with self._lock:
            return tuple(self._attempts.values())

    @property
    def receipts(self) -> tuple[CommitReceipt, ...]:
        with self._lock:
            return tuple(self._receipts.values())

    @property
    def duplicate_consumptions(self) -> int:
        with self._lock:
            return self._duplicate_consumptions

    def commits_for_task(self, task_id: str) -> tuple[CommitRecord, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (
                        c
                        for c in self._commits.values()
                        if c.task_id == task_id
                    ),
                    key=lambda c: (c.attempt_no, c.log_seq or 0),
                )
            )

    def latest_committed(self, task_id: str) -> CommitRecord | None:
        task_commits = self.commits_for_task(task_id)
        return task_commits[-1] if task_commits else None

    def has_committed(self, attempt_id: str) -> bool:
        with self._lock:
            return attempt_id in self._commits

    # ------------------------------------------------------------------ replay

    def ingest_log_entry(
        self, data: dict, *, source: str = "commit_log"
    ) -> IngestResult:
        kind = data.get("kind", "commit")
        with self._lock:
            if kind == "receipt":
                receipt = CommitReceipt.from_dict(data)
                applied = self.add_receipt(receipt)
                return IngestResult(
                    attempt_id=receipt.attempt_id,
                    applied=applied,
                    duplicate=not applied,
                    source=source,
                )
            if kind == "attempt":
                record = AttemptRecord.from_dict(data)
                self.record_attempt(
                    task_id=record.task_id,
                    attempt_no=record.attempt_no,
                    database=record.database,
                    status=record.status,
                    note=record.note,
                    attempt_id=record.attempt_id,
                    started_at=record.started_at,
                    ended_at=record.ended_at,
                    append_journal=False,
                )
                return IngestResult(record.attempt_id, True, False, source)

            record = CommitRecord.from_dict(data)
            key = f"log:{record.attempt_id}:{record.log_seq}"
            if record.attempt_id in self._commits:
                self._duplicate_consumptions += 1
                return IngestResult(record.attempt_id, False, True, source)
            created_record, created = self.record_commit(
                task_id=record.task_id,
                attempt_no=record.attempt_no,
                database=record.database,
                produced=record.produced,
                observed=record.observed,
                attempt_id=record.attempt_id,
                receipt_id=record.receipt_id,
                recorded_at=record.recorded_at,
                sources=record.sources,
                append_log=False,
                create_receipt=False,
            )
            assert created
            self._consumed_entries.add(key)
            return IngestResult(created_record.attempt_id, True, False, source)

    def replay(
        self,
        log_entries: Iterable[dict],
        receipt_entries: Iterable[dict] = (),
    ) -> ReplayReport:
        """Consume a durable log + receipt stream after a restart.

        Duplicate entries (same stable commit attempt / receipt id) are ignored
        after the first consumption and counted as duplicates.
        """

        log_seen = log_applied = log_dup = 0
        for entry in log_entries:
            log_seen += 1
            result = self.ingest_log_entry(entry, source="replay_log")
            if result.applied:
                log_applied += 1
            else:
                log_dup += 1

        rcv_seen = rcv_applied = rcv_dup = 0
        for entry in receipt_entries:
            rcv_seen += 1
            receipt = CommitReceipt.from_dict(entry)
            applied = self.add_receipt(receipt)
            if applied:
                rcv_applied += 1
            else:
                rcv_dup += 1

        return ReplayReport(
            log_entries_seen=log_seen,
            log_entries_applied=log_applied,
            log_duplicates_ignored=log_dup,
            receipts_seen=rcv_seen,
            receipts_applied=rcv_applied,
            receipts_duplicates_ignored=rcv_dup,
            commits=self.commits,
            attempts=self.attempts,
        )

    def replay_jsonl(
        self,
        log_path: str | Path,
        receipt_path: str | Path | None = None,
    ) -> ReplayReport:
        entries = _read_jsonl(Path(log_path))
        receipts = _read_jsonl(Path(receipt_path)) if receipt_path else ()
        return self.replay(entries, receipts)

    # -------------------------------------------------------------- persistence

    def export_log_jsonl(self, path: str | Path) -> int:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, path.open("w", encoding="utf-8") as handle:
            for record in self.commits:
                handle.write(
                    json.dumps(record.to_dict(), ensure_ascii=False) + "\n"
                )
        return len(self._commits)

    def export_receipts_jsonl(self, path: str | Path) -> int:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, path.open("w", encoding="utf-8") as handle:
            for receipt in self.receipts:
                handle.write(
                    json.dumps(receipt.to_dict(), ensure_ascii=False) + "\n"
                )
        return len(self._receipts)

    @staticmethod
    def _append_jsonl(path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _coerce_bookmarks(
    values: Iterable[DbBookmark] | Iterable[str],
    default_database: str,
) -> list[DbBookmark]:
    coerced: list[DbBookmark] = []
    for value in values:
        if isinstance(value, DbBookmark):
            coerced.append(value)
        else:
            coerced.append(
                DbBookmark(database=default_database, token=str(value))
            )
    return coerced


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    entries: list[dict] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    return entries
