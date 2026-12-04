"""Lease-fenced resume ledger.

The ledger is the policy layer beside Taskiq's ordinary result query
entry. It stores, for one original task id:

* the monotonic sequence of execution leases (delivery attempts);
* explicitly sealed page cursors per partition -- the only safe resume
  point; pages merely reported or prepared by a lease are never cursors;
* a full historical stream of every attempt's reports and receipts;
* a single sticky final completion, idempotent under redelivery.

Fencing rule: a write carrying ``(attempt, lease_id)`` equal to the
current lease may mutate visible state. Any older lease is accepted into
history only and cannot change visible checkpoints or the final result.
"""

import json
from dataclasses import dataclass
from hashlib import sha256
from time import time
from typing import Any
from uuid import uuid4

from taskiq.result import TaskiqResult
from taskiq.resume.backend import FaultyLocalResultBackend
from taskiq.resume.models import (
    TERMINAL_PHASES,
    ArtifactRecord,
    AttemptArchive,
    AttemptView,
    CompletionRecord,
    Lease,
    LeaseRecord,
    PageRecord,
    PreparedPageView,
    ProgressReport,
    Receipt,
    RestoredWrite,
    ResumeSnapshot,
    ResumeTaskState,
    SealedPageView,
    TaskPhase,
)


class ResumeError(RuntimeError):
    """Base class for resume ledger violations."""


class SealCursorError(ResumeError):
    """Raised when a seal skips the explicit contiguous cursor."""


class PageNotPreparedError(ResumeError):
    """Raised when sealing a page that has no matching prepared draft."""


class ChecksumMismatchError(ResumeError):
    """Raised when a seal checksum does not match the prepared payload."""


class StaleLeaseError(ResumeError):
    """Raised when a stale lease attempts a strict visible publication."""


@dataclass(slots=True)
class CompletionPublishResult:
    """Outcome of :meth:`ResumeLedger.publish_completion`."""

    accepted: bool
    duplicate: bool
    record: CompletionRecord | None
    receipt: Receipt


@dataclass(slots=True)
class RestoreOutcome:
    """Outcome of replaying one recovered/stale write."""

    write_id: str
    visible: bool
    duplicate: bool
    receipt: Receipt | None
    report: ProgressReport | None


def page_key(partition: str, page: int) -> str:
    """Build the visible slot key for a partition/page pair."""
    return f"{partition}:{page}"


def digest_payload(payload: dict[str, Any]) -> str:
    """Compute a stable short checksum for a JSON payload."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"sha256:{sha256(encoded.encode('utf-8')).hexdigest()[:16]}"


class ResumeLedger:
    """Concurrency-safe, lease-fenced progress and receipt ledger."""

    def __init__(self, backend: FaultyLocalResultBackend) -> None:
        self.backend = backend

    async def acquire_lease(
        self,
        task_id: str,
        source: str = "taskiq",
        note: str | None = None,
    ) -> Lease:
        """Acquire the next execution lease for an original task id.

        Each call increments the attempt sequence and supersedes every
        previously active lease. The returned :class:`Lease` is the
        fencing token for the new attempt.
        """
        lock = await self.backend.task_lock(task_id)
        async with lock:
            state = self.backend.ensure_resume_state(task_id)
            state.current_attempt += 1
            attempt = state.current_attempt
            lease_id = uuid4().hex
            now = time()
            for previous in state.leases:
                if previous.status == "active":
                    previous.status = "superseded"
                    previous_archive = state.attempts.get(previous.attempt)
                    if previous_archive is not None:
                        previous_archive.status = "superseded"
            record = LeaseRecord(
                task_id=task_id,
                attempt=attempt,
                lease_id=lease_id,
                source=source,
                acquired_at=now,
                note=note,
            )
            state.leases.append(record)
            state.current_lease_id = lease_id
            state.attempts[attempt] = AttemptArchive(
                attempt=attempt,
                lease_id=lease_id,
                source=source,
                acquired_at=now,
                status="active",
            )
            self._add_receipt(
                state,
                kind="lease",
                subject=f"attempt:{attempt}",
                attempt=attempt,
                lease_id=lease_id,
                detail={"source": source},
            )
        return Lease(task_id=task_id, attempt=attempt, lease_id=lease_id, source=source)

    async def report_progress(
        self,
        lease: Lease,
        phase: str,
        meta: dict[str, Any] | None = None,
    ) -> ProgressReport:
        """Publish a progress observation.

        Current leases update the visible phase unless the task is
        already terminal (success/failure is sticky). Stale leases and
        post-terminal reports are appended to history only.
        """
        lock = await self.backend.task_lock(lease.task_id)
        async with lock:
            state = self.backend.ensure_resume_state(lease.task_id)
            return self._record_progress_locked(state, lease, phase, meta or {})

    async def prepare_page(
        self,
        lease: Lease,
        partition: str,
        page: int,
        payload: dict[str, Any],
        checksum: str | None = None,
    ) -> PageRecord:
        """Publish a page draft in the ``prepared`` phase (first half).

        Prepared drafts are never resume cursors. For the current lease
        the draft occupies the visible page slot; a stale lease's draft
        is archived under its own attempt only.
        """
        lock = await self.backend.task_lock(lease.task_id)
        async with lock:
            state = self.backend.ensure_resume_state(lease.task_id)
            current = self._is_current(state, lease)
            key = page_key(partition, page)
            record = PageRecord(
                task_id=lease.task_id,
                partition=partition,
                page=page,
                status="prepared",
                payload=payload,
                checksum=checksum or digest_payload(payload),
                attempt=lease.attempt,
                lease_id=lease.lease_id,
                prepared_at=time(),
            )
            receipt = self._add_receipt(
                state,
                kind="page_prepare",
                subject=key,
                attempt=lease.attempt,
                lease_id=lease.lease_id,
                visible=current,
                detail={"checksum": record.checksum, "status": "prepared"},
            )
            record.prepare_receipt_id = receipt.receipt_id
            archive = state.attempts.get(lease.attempt)
            if archive is not None:
                archive.pages[key] = record
                if page not in archive.prepared_pages:
                    archive.prepared_pages.append(page)
            if current:
                state.pages[key] = record
            else:
                self._append_report(
                    state,
                    lease,
                    TaskPhase.PREPARE.value,
                    {
                        "partition": partition,
                        "page": page,
                        "stage": "prepared-stale",
                    },
                    visible=False,
                    reason="stale-lease",
                )
            return record

    async def seal_page(
        self,
        lease: Lease,
        partition: str,
        page: int,
        *,
        checksum: str | None = None,
    ) -> PageRecord:
        """Confirm a prepared page into the sealed checkpoint prefix.

        Sealing enforces the explicit contiguous cursor: a current lease
        may only seal ``cursor + 1``. Re-sealing a page already sealed by
        the same lease is an idempotent retry.
        """
        lock = await self.backend.task_lock(lease.task_id)
        async with lock:
            state = self.backend.ensure_resume_state(lease.task_id)
            current = self._is_current(state, lease)
            key = page_key(partition, page)
            existing = state.pages.get(key)

            if (
                existing is not None
                and existing.status == "sealed"
                and existing.attempt == lease.attempt
                and existing.lease_id == lease.lease_id
            ):
                return existing

            if not current:
                self._add_receipt(
                    state,
                    kind="page_seal",
                    subject=key,
                    attempt=lease.attempt,
                    lease_id=lease.lease_id,
                    visible=False,
                    detail={"reason": "stale-lease", "page": page},
                )
                self._append_report(
                    state,
                    lease,
                    TaskPhase.RUNNING.value,
                    {"partition": partition, "page": page, "stage": "seal-ignored"},
                    visible=False,
                    reason="stale-lease",
                )
                raise StaleLeaseError(
                    f"lease attempt {lease.attempt} is no longer current; "
                    f"page {key} seal kept in history only",
                )

            cursor = state.cursors.get(partition, 0)
            if page <= cursor:
                raise SealCursorError(
                    f"page {page} is already within sealed cursor {cursor} "
                    f"for partition '{partition}'",
                )
            if page != cursor + 1:
                raise SealCursorError(
                    f"cannot seal page {page} in partition '{partition}': "
                    f"explicit cursor is {cursor}",
                )
            if existing is None or existing.status != "prepared":
                raise PageNotPreparedError(
                    f"page {key} has no prepared draft for lease {lease.attempt}",
                )
            if existing.lease_id != lease.lease_id:
                raise PageNotPreparedError(
                    f"page {key} draft belongs to another lease "
                    f"(attempt {existing.attempt})",
                )
            if checksum is not None and existing.checksum != checksum:
                raise ChecksumMismatchError(
                    f"checksum mismatch for page {key}: "
                    f"draft={existing.checksum} seal={checksum}",
                )

            existing.status = "sealed"
            existing.sealed_at = time()
            receipt = self._add_receipt(
                state,
                kind="page_seal",
                subject=key,
                attempt=lease.attempt,
                lease_id=lease.lease_id,
                detail={"checksum": existing.checksum, "cursor": page},
            )
            existing.seal_receipt_id = receipt.receipt_id
            state.cursors[partition] = page
            if key not in state.sealed_keys:
                state.sealed_keys.append(key)
            archive = state.attempts.get(lease.attempt)
            if archive is not None and page not in archive.sealed_pages:
                archive.sealed_pages.append(page)
            return existing

    async def confirm_artifact(
        self,
        lease: Lease,
        artifact_id: str,
        partition: str,
        pages: list[int],
        checksums: dict[str, str] | None = None,
    ) -> ArtifactRecord:
        """Confirm that an artifact's pages are all explicitly sealed."""
        lock = await self.backend.task_lock(lease.task_id)
        async with lock:
            state = self.backend.ensure_resume_state(lease.task_id)
            if not self._is_current(state, lease):
                self._add_receipt(
                    state,
                    kind="artifact",
                    subject=artifact_id,
                    attempt=lease.attempt,
                    lease_id=lease.lease_id,
                    visible=False,
                    detail={"reason": "stale-lease"},
                )
                raise StaleLeaseError(
                    f"lease attempt {lease.attempt} cannot confirm artifact "
                    f"{artifact_id}; it is superseded",
                )
            for artifact in state.artifacts:
                if artifact.artifact_id == artifact_id:
                    return artifact

            expected = set(pages)
            sealed: dict[int, PageRecord] = {}
            for page in pages:
                record = state.pages.get(page_key(partition, page))
                if record is None or record.status != "sealed":
                    raise PageNotPreparedError(
                        f"artifact {artifact_id} requires sealed page "
                        f"{partition}:{page}",
                    )
                if (
                    checksums is not None
                    and checksums.get(str(page)) != record.checksum
                ):
                    raise ChecksumMismatchError(
                        f"artifact checksum mismatch on page {page}",
                    )
                sealed[page] = record
            if state.cursors.get(partition, 0) < max(pages):
                raise SealCursorError(
                    f"artifact {artifact_id} requires cursor >= {max(pages)} "
                    f"in partition '{partition}'",
                )

            receipt = self._add_receipt(
                state,
                kind="artifact",
                subject=artifact_id,
                attempt=lease.attempt,
                lease_id=lease.lease_id,
                detail={"pages": sorted(expected), "partition": partition},
            )
            artifact = ArtifactRecord(
                task_id=lease.task_id,
                artifact_id=artifact_id,
                attempt=lease.attempt,
                lease_id=lease.lease_id,
                partition=partition,
                pages=sorted(pages),
                checksums={str(p): sealed[p].checksum for p in sorted(sealed)},
                confirmed_at=time(),
                receipt_id=receipt.receipt_id,
            )
            state.artifacts.append(artifact)
            return artifact

    async def publish_completion(
        self,
        lease: Lease,
        completion_id: str,
        result: TaskiqResult[Any],
    ) -> CompletionPublishResult:
        """Publish the single final visible result.

        The fault point ``completion:publish`` is checked before any
        state mutation, so a crash armed there leaves the artifact
        confirmed but no final result -- exactly the redelivery window.
        Re-sending the same completion notification is idempotent: the
        first committed completion is the only visible final result.
        """
        await self.backend.faults.check("completion:publish")

        lock = await self.backend.task_lock(lease.task_id)
        publish_to_backend: TaskiqResult[Any] | None = None
        async with lock:
            state = self.backend.ensure_resume_state(lease.task_id)

            if state.final_completion_id is not None:
                existing = state.completions[state.final_completion_id]
                existing.delivery_count += 1
                receipt = self._add_receipt(
                    state,
                    kind="redelivery",
                    subject=completion_id,
                    attempt=lease.attempt,
                    lease_id=lease.lease_id,
                    detail={
                        "original_completion_id": existing.completion_id,
                        "delivery_count": existing.delivery_count,
                        "duplicate": True,
                    },
                )
                return CompletionPublishResult(
                    accepted=True,
                    duplicate=True,
                    record=existing,
                    receipt=receipt,
                )

            if not self._is_current(state, lease):
                receipt = self._add_receipt(
                    state,
                    kind="completion",
                    subject=completion_id,
                    attempt=lease.attempt,
                    lease_id=lease.lease_id,
                    visible=False,
                    detail={"reason": "stale-lease"},
                )
                self._append_report(
                    state,
                    lease,
                    TaskPhase.SUCCESS.value,
                    {"completion_id": completion_id},
                    visible=False,
                    reason="stale-lease",
                )
                return CompletionPublishResult(
                    accepted=False,
                    duplicate=False,
                    record=None,
                    receipt=receipt,
                )

            receipt = self._add_receipt(
                state,
                kind="completion",
                subject=completion_id,
                attempt=lease.attempt,
                lease_id=lease.lease_id,
                detail={"result_is_err": result.is_err},
            )
            record = CompletionRecord(
                task_id=lease.task_id,
                completion_id=completion_id,
                attempt=lease.attempt,
                lease_id=lease.lease_id,
                result=result,
                receipt_id=receipt.receipt_id,
                published_at=time(),
            )
            state.completions[completion_id] = record
            state.final_completion_id = completion_id
            state.phase = TaskPhase.SUCCESS.value
            self._append_report(
                state,
                lease,
                TaskPhase.SUCCESS.value,
                {"completion_id": completion_id},
                visible=True,
                reason=None,
            )
            publish_to_backend = result

        if publish_to_backend is not None:
            await self.backend.set_result(lease.task_id, publish_to_backend)

        return CompletionPublishResult(
            accepted=True,
            duplicate=False,
            record=record,
            receipt=receipt,
        )

    async def restore_lease_write(
        self,
        write: RestoredWrite,
    ) -> RestoreOutcome:
        """Replay a recovered write from a possibly dead lease.

        Recovery is fenced by lease identity: the write is always kept
        in the originating attempt's history, and it only reaches a
        visible slot/cursor when its lease is still current.
        """
        lock = await self.backend.task_lock(write.task_id)
        async with lock:
            state = self.backend.ensure_resume_state(write.task_id)
            if write.write_id in state.restored_write_ids:
                return RestoreOutcome(
                    write_id=write.write_id,
                    visible=False,
                    duplicate=True,
                    receipt=None,
                    report=None,
                )
            state.restored_write_ids.append(write.write_id)

            lease = Lease(
                task_id=write.task_id,
                attempt=write.attempt,
                lease_id=write.lease_id,
                source=write.source,
            )
            current = self._is_current(state, lease)
            reason = None if current else "stale-lease"
            receipt = self._add_receipt(
                state,
                kind="restore",
                subject=self._restore_subject(write),
                attempt=write.attempt,
                lease_id=write.lease_id,
                visible=current,
                detail={
                    "write_id": write.write_id,
                    "kind": write.kind,
                    "origin_receipt_id": write.origin_receipt_id,
                    "suppression_reason": reason,
                },
            )
            archive = state.attempts.get(write.attempt)
            if archive is not None:
                archive.restored_receipts.append(receipt)

            report: ProgressReport | None = None
            if write.kind == "progress":
                report = self._record_progress_locked(
                    state,
                    lease,
                    write.phase or TaskPhase.RUNNING.value,
                    {**write.meta, "restored_write_id": write.write_id},
                )
            elif (
                write.kind in {"page_prepare", "page_seal"}
                and write.partition
                and write.page is not None
            ):
                key = page_key(write.partition, write.page)
                record = PageRecord(
                    task_id=write.task_id,
                    partition=write.partition,
                    page=write.page,
                    status="sealed" if write.kind == "page_seal" else "prepared",
                    payload=write.payload or {},
                    checksum=write.checksum or digest_payload(write.payload or {}),
                    attempt=write.attempt,
                    lease_id=write.lease_id,
                    prepared_at=write.recovered_at,
                    sealed_at=(
                        write.recovered_at if write.kind == "page_seal" else None
                    ),
                    prepare_receipt_id=receipt.receipt_id,
                    seal_receipt_id=(
                        receipt.receipt_id if write.kind == "page_seal" else None
                    ),
                )
                if archive is not None:
                    archive.pages[key] = record
                    if write.page not in archive.prepared_pages:
                        archive.prepared_pages.append(write.page)
                if current:
                    state.pages[key] = record
                    if write.kind == "page_seal":
                        cursor = state.cursors.get(write.partition, 0)
                        state.cursors[write.partition] = max(cursor, write.page)
                        if key not in state.sealed_keys:
                            state.sealed_keys.append(key)
                report_phase = (
                    TaskPhase.PREPARE.value
                    if write.kind == "page_prepare"
                    else TaskPhase.RUNNING.value
                )
                report = self._append_report(
                    state,
                    lease,
                    report_phase,
                    {
                        "partition": write.partition,
                        "page": write.page,
                        "stage": f"restored-{write.kind}",
                        "write_id": write.write_id,
                    },
                    visible=current,
                    reason=reason,
                )
            return RestoreOutcome(
                write_id=write.write_id,
                visible=current,
                duplicate=False,
                receipt=receipt,
                report=report,
            )

    async def snapshot(self, task_id: str) -> ResumeSnapshot:
        """Build the read-only on-call view for one original task id."""
        lock = await self.backend.task_lock(task_id)
        async with lock:
            state = self.backend.peek_resume_state(task_id)
            if state is None:
                return ResumeSnapshot(
                    task_id=task_id,
                    phase=TaskPhase.PENDING.value,
                    current_attempt=0,
                    current_lease_id=None,
                    cursors={},
                    sealed_pages=[],
                    prepared_pages=[],
                    reports=[],
                    receipts=[],
                    attempts=[],
                    artifacts=[],
                    final_result=None,
                    completion_id=None,
                    completion_deliveries=0,
                )
            return self._build_snapshot(state)

    # ------------------------------------------------------------------
    # Internal helpers (callers must hold the per-task lock).
    # ------------------------------------------------------------------

    @staticmethod
    def _is_current(state: ResumeTaskState, lease: Lease) -> bool:
        return (
            lease.attempt == state.current_attempt
            and lease.lease_id == state.current_lease_id
        )

    @staticmethod
    def _restore_subject(write: RestoredWrite) -> str:
        """Build a compact receipt subject for a restored write."""
        target = str(write.page) if write.page is not None else (write.phase or "-")
        return f"{write.kind}:{write.partition or '-'}:{target}"

    def _next_seq(self, state: ResumeTaskState) -> int:
        state.seq_counter += 1
        return state.seq_counter

    def _add_receipt(
        self,
        state: ResumeTaskState,
        *,
        kind: str,
        subject: str,
        attempt: int | None,
        lease_id: str | None,
        visible: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> Receipt:
        receipt = Receipt(
            receipt_id=f"rcp-{uuid4().hex[:12]}",
            task_id=state.task_id,
            kind=kind,
            subject=subject,
            attempt=attempt,
            lease_id=lease_id,
            visible=visible,
            detail=detail or {},
            created_at=time(),
        )
        state.receipts.append(receipt)
        return receipt

    def _append_report(
        self,
        state: ResumeTaskState,
        lease: Lease,
        phase: str,
        meta: dict[str, Any],
        *,
        visible: bool,
        reason: str | None,
    ) -> ProgressReport:
        report = ProgressReport(
            report_id=f"rep-{uuid4().hex[:12]}",
            seq=self._next_seq(state),
            task_id=state.task_id,
            attempt=lease.attempt,
            lease_id=lease.lease_id,
            phase=phase,
            meta=meta,
            reported_at=time(),
            visible=visible,
            suppression_reason=reason,
        )
        state.reports.append(report)
        archive = state.attempts.get(lease.attempt)
        if archive is not None:
            archive.reports.append(report)
        return report

    def _record_progress_locked(
        self,
        state: ResumeTaskState,
        lease: Lease,
        phase: str,
        meta: dict[str, Any],
    ) -> ProgressReport:
        current = self._is_current(state, lease)
        visible = current
        suppression: str | None = None
        if current:
            if state.phase in TERMINAL_PHASES and phase not in TERMINAL_PHASES:
                visible = False
                suppression = "terminal-phase"
            else:
                state.phase = phase
        else:
            suppression = "stale-lease"
        return self._append_report(
            state,
            lease,
            phase,
            meta,
            visible=visible,
            reason=suppression,
        )

    @staticmethod
    def _build_snapshot(state: ResumeTaskState) -> ResumeSnapshot:
        sealed_pages: list[SealedPageView] = []
        for key in state.sealed_keys:
            record = state.pages[key]
            sealed_pages.append(
                SealedPageView(
                    partition=record.partition,
                    page=record.page,
                    attempt=record.attempt,
                    lease_id=record.lease_id,
                    checksum=record.checksum,
                    payload=record.payload,
                    sealed_at=record.sealed_at or record.prepared_at,
                ),
            )

        prepared_pages = [
            PreparedPageView(
                partition=record.partition,
                page=record.page,
                attempt=record.attempt,
                lease_id=record.lease_id,
                checksum=record.checksum,
                payload=record.payload,
                prepared_at=record.prepared_at,
            )
            for record in sorted(
                (rec for rec in state.pages.values() if rec.status == "prepared"),
                key=lambda rec: (rec.partition, rec.page),
            )
        ]

        attempts = [
            AttemptView(
                attempt=archive.attempt,
                lease_id=archive.lease_id,
                source=archive.source,
                acquired_at=archive.acquired_at,
                status=archive.status,
                sealed_pages=sorted(archive.sealed_pages),
                prepared_pages=sorted(archive.prepared_pages),
                report_count=len(archive.reports),
                restored_count=len(archive.restored_receipts),
            )
            for archive in sorted(
                state.attempts.values(),
                key=lambda item: item.attempt,
            )
        ]

        final_record = (
            state.completions.get(state.final_completion_id)
            if state.final_completion_id is not None
            else None
        )
        return ResumeSnapshot(
            task_id=state.task_id,
            phase=state.phase,
            current_attempt=state.current_attempt,
            current_lease_id=state.current_lease_id,
            cursors=dict(state.cursors),
            sealed_pages=sealed_pages,
            prepared_pages=prepared_pages,
            reports=list(state.reports),
            receipts=list(state.receipts),
            attempts=attempts,
            artifacts=list(state.artifacts),
            final_result=final_record.result if final_record is not None else None,
            completion_id=state.final_completion_id,
            completion_deliveries=(
                final_record.delivery_count if final_record is not None else 0
            ),
        )
