"""Reference executor algorithm for the resumable page job.

The driver encodes the correct resume protocol:

1. acquire a lease (attempt sequence = execution lease);
2. derive the start page solely from the explicitly sealed cursor;
3. read pages (read-ahead may cover more than the sealed prefix);
4. publish each page as ``prepared`` then ``sealed`` under the lease;
5. confirm the artifact only after every page is sealed;
6. publish the completion idempotently.

Hooks let the reproduction harness stop an attempt at exact points
(prepare-of-page-N, before seal, after artifact) to interleave two
parallel executors and inject crashes.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from taskiq.result import TaskiqResult
from taskiq.resume.ledger import ResumeLedger
from taskiq.resume.models import (
    ArtifactRecord,
    Lease,
    PageRecord,
    TaskPhase,
)

Partition = "pages"


@dataclass(frozen=True, slots=True)
class PageFetch:
    """One fetched page payload."""

    page: int
    body: str
    checksum: str


class PageSource(Protocol):
    """Protocol for a page reader (the real system would fetch remote pages)."""

    async def fetch(self, page: int, attempt: int) -> PageFetch:
        """Fetch one page for the given lease attempt."""


class ScriptedPageSource:
    """Deterministic local page source with per-attempt re-fetch content.

    The first attempt reads all ``total_pages`` pages. The second attempt
    re-fetches page 6 with a distinct body/checksum so the verification
    can prove the visible page 6 comes from the winning lease.
    """

    def __init__(
        self,
        total_pages: int = 8,
        *,
        refetch_page: int = 6,
        refetch_body: str = "page-6-refetched-by-lease-2",
    ) -> None:
        self.total_pages = total_pages
        self.refetch_page = refetch_page
        self.refetch_body = refetch_body
        self.fetched: list[tuple[int, int]] = []

    async def fetch(self, page: int, attempt: int) -> PageFetch:
        """Return the scripted payload for a page and attempt."""
        self.fetched.append((page, attempt))
        if attempt >= 2 and page == self.refetch_page:
            body = self.refetch_body
            checksum = f"checksum:page{page}:lease2"
        else:
            body = f"page-{page}-read-by-lease-{attempt}"
            checksum = f"checksum:page{page}:lease{attempt}"
        return PageFetch(page=page, body=body, checksum=checksum)


@dataclass(slots=True)
class ExecutorHooks:
    """Async callbacks invoked at publication points for interleaving."""

    after_prepare: Callable[[Lease, int, PageRecord], Awaitable[None]] | None = None
    before_seal: Callable[[Lease, int, PageRecord], Awaitable[None]] | None = None
    after_artifact: Callable[[Lease, ArtifactRecord], Awaitable[None]] | None = None
    before_completion: Callable[[Lease], Awaitable[None]] | None = None


@dataclass(slots=True)
class PageAttemptResult:
    """Outcome of one executor lease run."""

    lease: Lease
    start_page: int
    reads: dict[int, PageFetch] = field(default_factory=dict)
    prepared: dict[int, PageRecord] = field(default_factory=dict)
    sealed: dict[int, PageRecord] = field(default_factory=dict)
    artifact: ArtifactRecord | None = None
    completion_accepted: bool = False
    completion_duplicate: bool = False
    crashed: BaseException | None = None


async def run_page_attempt(
    *,
    ledger: ResumeLedger,
    task_id: str,
    source: PageSource,
    source_label: str,
    completion_id: str,
    build_result: Callable[[list[int]], TaskiqResult[Any]],
    hooks: ExecutorHooks | None = None,
    partition: str = Partition,
    total_pages: int = 8,
    artifact_id: str | None = None,
) -> PageAttemptResult:
    """Run one page-job attempt under a fresh lease.

    The function does not catch crashes: fault points raised by the
    ledger/controller propagate to the caller, which records the death
    and drives redelivery.
    """
    hooks = hooks or ExecutorHooks()
    lease = await ledger.acquire_lease(task_id, source=source_label)
    snapshot = await ledger.snapshot(task_id)
    start_page = snapshot.sealed_cursor(partition) + 1

    reads: dict[int, PageFetch] = {}
    for page in range(start_page, total_pages + 1):
        reads[page] = await source.fetch(page, lease.attempt)

    await ledger.report_progress(
        lease,
        TaskPhase.RUNNING.value,
        {
            "stage": "resume",
            "start_page": start_page,
            "read_through": total_pages,
            "sealed_cursor": start_page - 1,
        },
    )

    prepared: dict[int, PageRecord] = {}
    sealed: dict[int, PageRecord] = {}
    for page in range(start_page, total_pages + 1):
        fetched = reads[page]
        record = await ledger.prepare_page(
            lease,
            partition,
            page,
            {"page": page, "body": fetched.body},
            checksum=fetched.checksum,
        )
        prepared[page] = record
        await ledger.report_progress(
            lease,
            TaskPhase.PREPARE.value,
            {"page": page, "stage": "prepared", "cursor": page - 1},
        )
        if hooks.after_prepare is not None:
            await hooks.after_prepare(lease, page, record)

        if hooks.before_seal is not None:
            await hooks.before_seal(lease, page, record)

        sealed_record = await ledger.seal_page(
            lease,
            partition,
            page,
            checksum=fetched.checksum,
        )
        sealed[page] = sealed_record
        await ledger.report_progress(
            lease,
            TaskPhase.RUNNING.value,
            {"stage": "sealed", "sealed_through": page},
        )

    all_pages = list(range(1, total_pages + 1))
    checksums: dict[str, str] = {}
    for page in all_pages:
        page_record = sealed.get(page)
        if page_record is None:
            page_record = await _existing_sealed(
                ledger,
                task_id,
                partition,
                page,
            )
        checksums[str(page)] = page_record.checksum
    artifact = await ledger.confirm_artifact(
        lease,
        artifact_id or f"artifact:{task_id}",
        partition,
        all_pages,
        checksums=checksums,
    )
    if hooks.after_artifact is not None:
        await hooks.after_artifact(lease, artifact)

    if hooks.before_completion is not None:
        await hooks.before_completion(lease)

    result = build_result(all_pages)
    outcome = await ledger.publish_completion(lease, completion_id, result)
    return PageAttemptResult(
        lease=lease,
        start_page=start_page,
        reads=reads,
        prepared=prepared,
        sealed=sealed,
        artifact=artifact,
        completion_accepted=outcome.accepted,
        completion_duplicate=outcome.duplicate,
    )


async def _existing_sealed(
    ledger: ResumeLedger,
    task_id: str,
    partition: str,
    page: int,
) -> PageRecord:
    """Fetch a sealed page from another lease (pages 1..5 in retry)."""
    snapshot = await ledger.snapshot(task_id)
    for view in snapshot.sealed_pages:
        if view.partition == partition and view.page == page:
            return PageRecord(
                task_id=task_id,
                partition=view.partition,
                page=view.page,
                status="sealed",
                payload=view.payload,
                checksum=view.checksum,
                attempt=view.attempt,
                lease_id=view.lease_id,
                prepared_at=view.sealed_at,
                sealed_at=view.sealed_at,
            )
    raise KeyError(f"sealed page {partition}:{page} not found")
