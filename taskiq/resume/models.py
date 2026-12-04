"""Lease-fenced resumable progress and receipt models.

The resume layer keys every record by the *original* Taskiq task id.
An attempt sequence number identifies an execution lease: only the
lease with the highest sequence may publish visible checkpoints and the
final result. Older leases may still append reports to the historical
record, but they can never mutate visible checkpoints.
"""

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from taskiq.result import TaskiqResult

PartitionName = str


class TaskPhase(str, Enum):
    """Visible phase of a resumable task.

    The values are plain strings so that custom phases (for example
    ``"prepare"``) survive serialization and display unchanged.
    """

    PENDING = "pending"
    RUNNING = "running"
    PREPARE = "prepare"
    SUCCESS = "success"
    FAILURE = "failure"


TERMINAL_PHASES: frozenset[str] = frozenset(
    {TaskPhase.SUCCESS.value, TaskPhase.FAILURE.value},
)

PageStatus = Literal["prepared", "sealed"]
LeaseStatus = Literal["active", "superseded", "released"]


class Lease(BaseModel):
    """A live execution lease handle returned by the ledger.

    The combination of ``task_id`` + ``attempt`` + ``lease_id`` is the
    fencing token carried by every write performed by an executor.
    """

    task_id: str
    attempt: int
    lease_id: str
    source: str = "taskiq"

    def fence(self) -> tuple[str, int, str]:
        """Return the fencing triple used for write classification."""
        return self.task_id, self.attempt, self.lease_id


class LeaseRecord(BaseModel):
    """Persistent record of one acquired lease (one delivery attempt)."""

    task_id: str
    attempt: int
    lease_id: str
    source: str
    acquired_at: float
    status: LeaseStatus = "active"
    note: str | None = None


class PageRecord(BaseModel):
    """A page publication in the two-phase prepare/confirm protocol.

    A page only becomes an archived checkpoint when its status is
    ``sealed``. A ``prepared`` page is an in-flight draft and must not
    be used as a resume cursor.
    """

    task_id: str
    partition: PartitionName
    page: int
    status: PageStatus
    payload: dict[str, Any]
    checksum: str
    attempt: int
    lease_id: str
    prepared_at: float
    sealed_at: float | None = None
    prepare_receipt_id: str | None = None
    seal_receipt_id: str | None = None


class ProgressReport(BaseModel):
    """One progress observation from an executor lease."""

    report_id: str
    seq: int
    task_id: str
    attempt: int
    lease_id: str
    phase: str
    meta: dict[str, Any] = Field(default_factory=dict)
    reported_at: float
    visible: bool = True
    suppression_reason: str | None = None


class Receipt(BaseModel):
    """Acknowledgement record for a ledger write.

    Receipts are the "回执" (receipts) shown next to the task id: every
    accepted publication gets one, tagged with the lease that produced
    it and whether it affected the visible state.
    """

    receipt_id: str
    task_id: str
    kind: str
    subject: str
    attempt: int | None = None
    lease_id: str | None = None
    ok: bool = True
    visible: bool = True
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: float


class ArtifactRecord(BaseModel):
    """Confirmation that the complete artifact (all sealed pages) exists."""

    task_id: str
    artifact_id: str
    attempt: int
    lease_id: str
    partition: PartitionName
    pages: list[int]
    checksums: dict[str, str]
    confirmed_at: float
    receipt_id: str


class CompletionRecord(BaseModel):
    """The single final visible result for an original task id."""

    task_id: str
    completion_id: str
    attempt: int
    lease_id: str
    result: TaskiqResult[Any]
    receipt_id: str
    published_at: float
    delivery_count: int = 1


class RestoredWrite(BaseModel):
    """A write recovered from a dead lease's delayed/outstanding buffer.

    Recovery always goes through lease classification: a restored write
    from a superseded lease is preserved in history but never promoted
    to a visible checkpoint.
    """

    write_id: str
    task_id: str
    kind: Literal["page_prepare", "page_seal", "progress"]
    attempt: int
    lease_id: str
    source: str = "taskiq"
    partition: PartitionName | None = None
    page: int | None = None
    payload: dict[str, Any] | None = None
    checksum: str | None = None
    phase: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    origin_receipt_id: str | None = None
    recovered_at: float


class AttemptArchive(BaseModel):
    """Everything one attempt reported, kept forever as historical source."""

    attempt: int
    lease_id: str
    source: str
    acquired_at: float
    status: LeaseStatus = "active"
    sealed_pages: list[int] = Field(default_factory=list)
    prepared_pages: list[int] = Field(default_factory=list)
    reports: list[ProgressReport] = Field(default_factory=list)
    pages: dict[str, PageRecord] = Field(default_factory=dict)
    restored_receipts: list[Receipt] = Field(default_factory=list)


class ResumeTaskState(BaseModel):
    """Full mutable ledger state for one original task id."""

    task_id: str
    phase: str = TaskPhase.PENDING.value
    current_attempt: int = 0
    current_lease_id: str | None = None
    leases: list[LeaseRecord] = Field(default_factory=list)
    # Visible page slots keyed by ``"{partition}:{page}"``. Only writes
    # from the current lease replace these slots.
    pages: dict[str, PageRecord] = Field(default_factory=dict)
    # Explicit sealed cursors: partition -> highest contiguous sealed page.
    cursors: dict[PartitionName, int] = Field(default_factory=dict)
    sealed_keys: list[str] = Field(default_factory=list)
    reports: list[ProgressReport] = Field(default_factory=list)
    receipts: list[Receipt] = Field(default_factory=list)
    artifacts: list[ArtifactRecord] = Field(default_factory=list)
    completions: dict[str, CompletionRecord] = Field(default_factory=dict)
    final_completion_id: str | None = None
    attempts: dict[int, AttemptArchive] = Field(default_factory=dict)
    restored_write_ids: list[str] = Field(default_factory=list)
    seq_counter: int = 0


class SealedPageView(BaseModel):
    """Read-only view of one visible sealed page."""

    partition: PartitionName
    page: int
    attempt: int
    lease_id: str
    checksum: str
    payload: dict[str, Any]
    sealed_at: float


class PreparedPageView(BaseModel):
    """Read-only view of one visible prepared-but-unsealed draft."""

    partition: PartitionName
    page: int
    attempt: int
    lease_id: str
    checksum: str
    payload: dict[str, Any]
    prepared_at: float


class AttemptView(BaseModel):
    """Summary of one attempt for the "all attempt sources" audit."""

    attempt: int
    lease_id: str
    source: str
    acquired_at: float
    status: LeaseStatus
    sealed_pages: list[int]
    prepared_pages: list[int]
    report_count: int
    restored_count: int


class ResumeSnapshot(BaseModel):
    """The on-call view reached with only the original task id."""

    task_id: str
    phase: str
    current_attempt: int
    current_lease_id: str | None
    cursors: dict[PartitionName, int]
    sealed_pages: list[SealedPageView]
    prepared_pages: list[PreparedPageView]
    reports: list[ProgressReport]
    receipts: list[Receipt]
    attempts: list[AttemptView]
    artifacts: list[ArtifactRecord]
    final_result: TaskiqResult[Any] | None
    completion_id: str | None
    completion_deliveries: int

    def sealed_cursor(self, partition: PartitionName = "pages") -> int:
        """Return the explicit sealed page cursor for a partition."""
        return self.cursors.get(partition, 0)
