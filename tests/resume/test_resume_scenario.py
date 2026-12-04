"""End-to-end reproduction of the lease-resume scenario.

Two executor coroutines (Taskiq deliveries of one original task id) are
interleaved with deterministic gates and fault injection:

* attempt 1 reads pages 1..8 but only seals 1..5; it stops while
  publishing page 6 in ``prepare`` state;
* Taskiq redelivery creates attempt 2, which resumes from the explicit
  sealed cursor 5 and re-fetches/seals page 6 (new content);
* the delayed recovery of attempt 1's page-6 write is replayed in the
  race window around attempt 2's seal and is fenced by lease identity;
* attempt 2 confirms the artifact but dies before the final result is
  published; re-sending the original completion notification yields
  exactly one visible final result;
* a delayed progress report from attempt 2 lands after success and must
  not roll the visible phase back to running.

Every assertion is made through the original task id via the resume
query entry beside the stock Taskiq result entry.
"""

import asyncio
import contextlib

from taskiq import AsyncTaskiqTask, TaskiqResult
from taskiq.abc.broker import default_id_generator
from taskiq.resume import (
    CompletionPublishResult,
    ExecutorHooks,
    FaultController,
    FaultyLocalResultBackend,
    Lease,
    PageRecord,
    ProgressReport,
    RestoredWrite,
    RestoreOutcome,
    ResumableTaskHandle,
    ResumeLedger,
    ScriptedPageSource,
    SimulatedCrashError,
    TaskPhase,
    run_page_attempt,
)

PARTITION = "pages"
TOTAL_PAGES = 8
COMPLETION_ID = "completion-notify-original-59489"


async def test_two_parallel_executors_reproduce_full_resume_audit() -> None:  # noqa: C901, PLR0915
    faults = FaultController()
    backend = FaultyLocalResultBackend(faults)
    ledger = ResumeLedger(backend)
    task_id = default_id_generator()
    source = ScriptedPageSource(total_pages=TOTAL_PAGES)

    # --- Coordination channels -------------------------------------------------
    a_halt_gate = faults.gate("lease1:halt-after-page6-prepare")
    b_prepared_page6 = asyncio.Event()
    b_hold_before_seal6 = faults.gate("lease2:hold-before-seal-page6")
    restore_done = asyncio.Event()
    success_committed = asyncio.Event()
    delayed_done = asyncio.Event()

    a_page6_holder: dict[str, PageRecord] = {}
    restore_holder: dict[str, RestoreOutcome] = {}
    b_holder: dict[str, BaseException] = {}
    comp_holder: dict[str, CompletionPublishResult] = {}
    delayed_reports: list[ProgressReport] = []

    # --- Executor A: lease/attempt 1 ------------------------------------------
    async def a_after_prepare(
        lease: Lease,
        page: int,
        record: PageRecord,
    ) -> None:
        if page == 6:
            a_page6_holder["record"] = record
            await a_halt_gate.wait(timeout=10)

    async def run_executor_a() -> None:
        await run_page_attempt(
            ledger=ledger,
            task_id=task_id,
            source=source,
            source_label="taskiq-delivery#1",
            completion_id="never-reached-a",
            build_result=lambda pages: TaskiqResult(
                is_err=False,
                return_value={"attempt": 1, "pages": pages},
                execution_time=0.01,
            ),
            hooks=ExecutorHooks(after_prepare=a_after_prepare),
            partition=PARTITION,
            total_pages=TOTAL_PAGES,
            artifact_id=f"artifact:{task_id}",
        )

    # --- Executor B: lease/attempt 2 (Taskiq redelivery) ----------------------
    async def b_after_prepare(
        lease: Lease,
        page: int,
        record: PageRecord,
    ) -> None:
        if page == 6:
            b_prepared_page6.set()

    async def b_before_seal(
        lease: Lease,
        page: int,
        record: PageRecord,
    ) -> None:
        if page == 6:
            await b_hold_before_seal6.wait(timeout=10)

    async def run_executor_b() -> None:
        try:
            await run_page_attempt(
                ledger=ledger,
                task_id=task_id,
                source=source,
                source_label="taskiq-redelivery#2",
                completion_id=COMPLETION_ID,
                build_result=lambda pages: TaskiqResult(
                    is_err=False,
                    return_value={
                        "task_id": task_id,
                        "pages": pages,
                        "page6_source_attempt": 2,
                    },
                    execution_time=0.02,
                    labels={"X-Taskiq-requeue": "1"},
                ),
                hooks=ExecutorHooks(
                    after_prepare=b_after_prepare,
                    before_seal=b_before_seal,
                ),
                partition=PARTITION,
                total_pages=TOTAL_PAGES,
                artifact_id=f"artifact:{task_id}",
            )
        except BaseException as exc:  # captured for the crash-window assertion
            b_holder["error"] = exc

    # --- Recovery actor: replay lease 1's outstanding page-6 write ------------
    async def restore_lease1_write() -> None:
        record_a6 = a_page6_holder["record"]
        write = RestoredWrite(
            write_id="recover-lease1-page6-prepare",
            task_id=task_id,
            kind="page_prepare",
            attempt=1,
            lease_id=record_a6.lease_id,
            source="taskiq-delivery#1",
            partition=PARTITION,
            page=6,
            payload=record_a6.payload,
            checksum=record_a6.checksum,
            origin_receipt_id=record_a6.prepare_receipt_id,
            recovered_at=asyncio.get_running_loop().time(),
        )
        restore_holder["outcome"] = await ledger.restore_lease_write(write)
        restore_done.set()

    # --- Delayed progress actor for lease 2 (sent after success) --------------
    async def delayed_progress_from_lease2(lease2: Lease) -> None:
        await success_committed.wait()
        first = await ledger.report_progress(
            lease2,
            TaskPhase.RUNNING.value,
            {"stage": "delayed-heartbeat", "late": True, "cursor": 8},
        )
        second = await ledger.report_progress(
            lease2,
            TaskPhase.PREPARE.value,
            {"stage": "delayed-prepare", "page": 6},
        )
        delayed_reports.extend([first, second])
        delayed_done.set()

    # === Phase 1: attempt 1 reads 8 pages, seals 1..5, stops at page 6 prepare
    task_a = asyncio.create_task(run_executor_a())
    await asyncio.wait_for(a_halt_gate.entered.wait(), timeout=5)

    mid_view = await ledger.snapshot(task_id)
    assert mid_view.current_attempt == 1
    assert mid_view.phase == TaskPhase.PREPARE.value
    assert mid_view.sealed_cursor(PARTITION) == 5
    assert [page.page for page in mid_view.sealed_pages] == list(range(1, 6))
    assert all(page.attempt == 1 for page in mid_view.sealed_pages)
    assert [page.page for page in mid_view.prepared_pages] == [6]
    assert mid_view.prepared_pages[0].checksum == "checksum:page6:lease1"
    # The first executor really fetched pages 1..8 (read-ahead), though only
    # 1..5 were confirmed.
    assert [(page, attempt) for page, attempt in source.fetched if attempt == 1] == [
        (page, 1) for page in range(1, TOTAL_PAGES + 1)
    ]
    read_ahead_reports = [
        report
        for report in mid_view.reports
        if report.attempt == 1 and report.meta.get("read_through") == TOTAL_PAGES
    ]
    assert len(read_ahead_reports) == 1
    assert read_ahead_reports[0].meta["sealed_cursor"] == 0

    # === Phase 2: redelivery starts attempt 2 while A is still blocked
    faults.arm_crash("completion:publish", once=True)
    task_b = asyncio.create_task(run_executor_b())
    await asyncio.wait_for(b_prepared_page6.wait(), timeout=5)
    await asyncio.wait_for(b_hold_before_seal6.entered.wait(), timeout=5)

    # The two executors are genuinely alive in parallel at this instant.
    assert not task_a.done()
    assert not task_b.done()

    b_mid = await ledger.snapshot(task_id)
    assert b_mid.current_attempt == 2
    assert b_mid.sealed_cursor(PARTITION) == 5
    b_page6_draft = next(page for page in b_mid.prepared_pages if page.page == 6)
    assert b_page6_draft.attempt == 2
    assert b_page6_draft.checksum == "checksum:page6:lease2"
    # Resume cursor still points at 5: a prepared/reported page is not archived.
    assert b_mid.cursors == {PARTITION: 5}

    # === Phase 3: restore A's first write races B's page-6 seal
    restore_task = asyncio.create_task(restore_lease1_write())
    await asyncio.wait_for(restore_done.wait(), timeout=5)
    await restore_task
    assert restore_holder["outcome"].visible is False

    b_hold_before_seal6.release()
    await asyncio.wait_for(task_b, timeout=5)

    # B died exactly after artifact confirmation, before final publication.
    crash = b_holder.get("error")
    assert isinstance(crash, SimulatedCrashError)
    assert crash.point == "completion:publish"

    # The stale executor A is still parked at its gate; kill it as the
    # worker process would be gone after the lease takeover.
    task_a.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task_a

    # === Phase 4: verify the crash window state from the original task id
    crash_view = await ledger.snapshot(task_id)
    assert crash_view.completion_id is None
    assert crash_view.final_result is None
    assert crash_view.completion_deliveries == 0
    assert not await backend.is_result_ready(task_id)
    assert len(crash_view.artifacts) == 1
    artifact = crash_view.artifacts[0]
    assert artifact.attempt == 2
    assert artifact.pages == list(range(1, TOTAL_PAGES + 1))
    assert set(artifact.checksums) == {str(page) for page in range(1, TOTAL_PAGES + 1)}

    sealed_after_crash = {page.page: page for page in crash_view.sealed_pages}
    assert list(sealed_after_crash) == list(range(1, TOTAL_PAGES + 1))
    assert [sealed_after_crash[page].attempt for page in range(1, 6)] == [1] * 5
    assert [sealed_after_crash[page].attempt for page in range(6, 9)] == [2] * 3
    assert sealed_after_crash[6].checksum == "checksum:page6:lease2"
    assert sealed_after_crash[6].payload["body"] == ScriptedPageSource().refetch_body

    # === Phase 5: re-send the original completion notification + late progress
    lease2 = Lease(
        task_id=task_id,
        attempt=crash_view.current_attempt,
        lease_id=crash_view.current_lease_id or "",
        source="taskiq-redelivery#2",
    )
    final_result = TaskiqResult(
        is_err=False,
        return_value={
            "task_id": task_id,
            "pages": list(range(1, TOTAL_PAGES + 1)),
            "page6_source_attempt": 2,
        },
        execution_time=0.42,
        labels={"X-Taskiq-requeue": "1"},
    )

    delayed_task = asyncio.create_task(delayed_progress_from_lease2(lease2))

    async def redeliver_original_notification() -> CompletionPublishResult:
        outcome = await ledger.publish_completion(lease2, COMPLETION_ID, final_result)
        comp_holder["outcome"] = outcome
        success_committed.set()
        return outcome

    completion_task = asyncio.create_task(redeliver_original_notification())
    completion_outcome = await asyncio.wait_for(completion_task, timeout=5)
    await asyncio.wait_for(delayed_done.wait(), timeout=5)
    await delayed_task

    assert completion_outcome.accepted is True
    assert completion_outcome.duplicate is False

    # Further identical notification re-sends (at-least-once redelivery).
    duplicate_outcomes = await asyncio.gather(
        ledger.publish_completion(lease2, COMPLETION_ID, final_result),
        ledger.publish_completion(lease2, COMPLETION_ID, final_result),
    )
    assert all(outcome.duplicate for outcome in duplicate_outcomes)

    # === Phase 6: audit everything visible under the original task id -------
    handle = ResumableTaskHandle(task_id, backend, ledger)
    view = await handle.resume()

    # The on-call entry sees the terminal success state and one completion.
    assert view.task_id == task_id
    assert view.phase == TaskPhase.SUCCESS.value
    assert view.current_attempt == 2
    assert view.completion_id == COMPLETION_ID
    assert view.completion_deliveries == 3
    assert view.cursors == {PARTITION: TOTAL_PAGES}
    assert view.final_result is not None
    assert view.final_result.return_value["page6_source_attempt"] == 2

    # The unchanged common Taskiq query entry works against the double and
    # returns the same single final result.
    assert await handle.is_ready() is True
    handled_result = await handle.get_result()
    assert handled_result.return_value["pages"] == list(range(1, TOTAL_PAGES + 1))
    stock_task = AsyncTaskiqTask(task_id, backend)
    stock_result = await stock_task.get_result()
    assert stock_result.return_value == final_result.return_value
    assert len(backend.results) == 1
    assert backend.results[task_id].return_value["page6_source_attempt"] == 2

    # Sealed pages with their authoritative attempt sources.
    sealed_by_page = {page.page: page for page in view.sealed_pages}
    assert [page.page for page in view.sealed_pages] == list(range(1, 9))
    for page in range(1, 6):
        assert sealed_by_page[page].attempt == 1
        assert sealed_by_page[page].lease_id == (
            next(a for a in view.attempts if a.attempt == 1).lease_id
        )
    for page in range(6, 9):
        assert sealed_by_page[page].attempt == 2
        assert sealed_by_page[page].lease_id == (
            next(a for a in view.attempts if a.attempt == 2).lease_id
        )
    assert sealed_by_page[6].checksum == "checksum:page6:lease2"
    assert sealed_by_page[6].payload == {
        "page": 6,
        "body": "page-6-refetched-by-lease-2",
    }

    # All attempt sources are enumerated with their sealed/prepared pages.
    assert [attempt.attempt for attempt in view.attempts] == [1, 2]
    attempt_one = view.attempts[0]
    attempt_two = view.attempts[1]
    assert attempt_one.source == "taskiq-delivery#1"
    assert attempt_two.source == "taskiq-redelivery#2"
    assert attempt_one.status == "superseded"
    assert attempt_one.sealed_pages == [1, 2, 3, 4, 5]
    assert attempt_one.prepared_pages == [1, 2, 3, 4, 5, 6]
    assert attempt_one.restored_count == 1
    assert attempt_two.sealed_pages == [6, 7, 8]
    assert attempt_two.prepared_pages == [6, 7, 8]

    # History retains attempt 1's original page-6 report and the restored write.
    state = backend.peek_resume_state(task_id)
    assert state is not None
    archived_page6_lease1 = state.attempts[1].pages["pages:6"]
    assert archived_page6_lease1.status == "prepared"
    assert archived_page6_lease1.checksum == "checksum:page6:lease1"
    assert archived_page6_lease1.payload["body"] == "page-6-read-by-lease-1"

    restored_reports = [
        report
        for report in view.reports
        if report.meta.get("write_id") == "recover-lease1-page6-prepare"
    ]
    assert len(restored_reports) == 1
    assert restored_reports[0].attempt == 1
    assert restored_reports[0].visible is False
    assert restored_reports[0].suppression_reason == "stale-lease"

    restore_receipts = [
        receipt for receipt in view.receipts if receipt.kind == "restore"
    ]
    assert len(restore_receipts) == 1
    assert restore_receipts[0].attempt == 1
    assert restore_receipts[0].visible is False

    # The late lease-2 progress never rolled success back to running.
    assert len(delayed_reports) == 2
    assert all(report.visible is False for report in delayed_reports)
    assert all(
        report.suppression_reason == "terminal-phase" for report in delayed_reports
    )
    late_heartbeat = next(
        report for report in view.reports if report.meta.get("late") is True
    )
    assert late_heartbeat.attempt == 2
    assert late_heartbeat.visible is False
    assert (await ledger.snapshot(task_id)).phase == TaskPhase.SUCCESS.value

    # Receipt chain accounts for every publication and every redelivery.
    kind_counts: dict[str, int] = {}
    for receipt in view.receipts:
        kind_counts[receipt.kind] = kind_counts.get(receipt.kind, 0) + 1
        assert receipt.task_id == task_id
    assert kind_counts == {
        "lease": 2,
        "page_prepare": 9,
        "page_seal": 8,
        "artifact": 1,
        "completion": 1,
        "redelivery": 2,
        "restore": 1,
    }

    # Every report is attributable to one of the two known lease identities.
    lease_ids_by_attempt = {
        attempt.attempt: attempt.lease_id for attempt in view.attempts
    }
    assert all(
        report.lease_id == lease_ids_by_attempt[report.attempt]
        for report in view.reports
    )

    # The page source proves the second attempt re-fetched exactly 6..8 and
    # that page 6's second fetch is the authoritative content.
    lease2_fetches = sorted(page for page, attempt in source.fetched if attempt == 2)
    assert lease2_fetches == [6, 7, 8]
    assert restore_holder["outcome"].duplicate is False
    assert comp_holder["outcome"].duplicate is False


async def test_scenario_is_deterministic_under_repeated_runs() -> None:
    """Run the reproduction twice to guard against ordering flakiness."""
    for _ in range(2):
        await test_two_parallel_executors_reproduce_full_resume_audit()
