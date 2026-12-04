"""Unit and invariant tests for the lease-fenced resume ledger."""

import asyncio
from typing import Any

import pytest

from taskiq import AsyncTaskiqTask, TaskiqResult
from taskiq.depends.progress_tracker import TaskProgress
from taskiq.resume import (
    FaultController,
    FaultyLocalResultBackend,
    Lease,
    RestoredWrite,
    ResumableTaskHandle,
    ResumeLedger,
    SealCursorError,
    SimulatedCrashError,
    StaleLeaseError,
    TaskPhase,
)

TASK_ID = "orig-task-59489"


def _result(value: Any = None, *, is_err: bool = False) -> TaskiqResult[Any]:
    return TaskiqResult(
        is_err=is_err,
        return_value=value if value is not None else {"ok": True},
        execution_time=0.01,
    )


async def test_lease_sequence_fences_stale_writers_to_history() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)

    first = await ledger.acquire_lease(TASK_ID, source="delivery-1")
    second = await ledger.acquire_lease(TASK_ID, source="redelivery-2")

    assert first.attempt == 1
    assert second.attempt == 2
    snapshot = await ledger.snapshot(TASK_ID)
    assert snapshot.current_attempt == 2
    assert [attempt.attempt for attempt in snapshot.attempts] == [1, 2]
    assert snapshot.attempts[0].status == "superseded"
    assert snapshot.attempts[1].status == "active"

    stale_report = await ledger.report_progress(
        first,
        TaskPhase.RUNNING.value,
        {"source": "old-lease"},
    )
    assert stale_report.visible is False
    assert stale_report.suppression_reason == "stale-lease"

    snapshot = await ledger.snapshot(TASK_ID)
    # The stale report must not move the visible phase away from pending.
    assert snapshot.phase == TaskPhase.PENDING.value
    assert any(
        report.attempt == 1 and report.visible is False for report in snapshot.reports
    )

    current_report = await ledger.report_progress(
        second,
        TaskPhase.RUNNING.value,
        {"source": "current-lease"},
    )
    assert current_report.visible is True
    snapshot = await ledger.snapshot(TASK_ID)
    assert snapshot.phase == TaskPhase.RUNNING.value


async def test_sealed_cursor_is_contiguous_and_ignores_reported_pages() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)
    lease = await ledger.acquire_lease(TASK_ID)

    for page in range(1, 6):
        await ledger.prepare_page(
            lease,
            "pages",
            page,
            {"page": page},
            checksum=f"c{page}",
        )
        await ledger.seal_page(lease, "pages", page, checksum=f"c{page}")

    await ledger.prepare_page(lease, "pages", 6, {"page": 6}, checksum="c6-draft")
    await ledger.report_progress(
        lease,
        TaskPhase.RUNNING.value,
        {"read_through": 8, "sealed_through": 5},
    )

    snapshot = await ledger.snapshot(TASK_ID)
    assert snapshot.sealed_cursor("pages") == 5
    assert [page.page for page in snapshot.sealed_pages] == list(range(1, 6))
    assert [page.page for page in snapshot.prepared_pages] == [6]

    # Sealing ahead of the explicit cursor is rejected.
    with pytest.raises(SealCursorError):
        await ledger.seal_page(lease, "pages", 7, checksum="c7")

    # The prepared page 6 can be confirmed and advances the cursor exactly.
    sealed_six = await ledger.seal_page(lease, "pages", 6, checksum="c6-draft")
    assert sealed_six.status == "sealed"
    assert (await ledger.snapshot(TASK_ID)).sealed_cursor("pages") == 6


async def test_stale_restore_page6_uses_new_lease() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)

    first = await ledger.acquire_lease(TASK_ID, source="delivery-1")
    for page in range(1, 6):
        await ledger.prepare_page(
            first,
            "pages",
            page,
            {"page": page},
            checksum=f"c1-{page}",
        )
        await ledger.seal_page(first, "pages", page, checksum=f"c1-{page}")
    first_page_six = await ledger.prepare_page(
        first,
        "pages",
        6,
        {"page": 6, "body": "first-read-v1"},
        checksum="page6-lease1",
    )

    second = await ledger.acquire_lease(TASK_ID, source="redelivery-2")
    assert (await ledger.snapshot(TASK_ID)).sealed_cursor("pages") == 5

    await ledger.prepare_page(
        second,
        "pages",
        6,
        {"page": 6, "body": "refetched-v2"},
        checksum="page6-lease2",
    )
    await ledger.seal_page(second, "pages", 6, checksum="page6-lease2")

    restored = await ledger.restore_lease_write(
        RestoredWrite(
            write_id="restore-first-page6",
            task_id=TASK_ID,
            kind="page_prepare",
            attempt=first.attempt,
            lease_id=first.lease_id,
            source="delivery-1",
            partition="pages",
            page=6,
            payload=first_page_six.payload,
            checksum=first_page_six.checksum,
            origin_receipt_id=first_page_six.prepare_receipt_id,
            recovered_at=0.0,
        ),
    )
    assert restored.visible is False
    assert restored.duplicate is False

    snapshot = await ledger.snapshot(TASK_ID)
    visible_six = next(page for page in snapshot.sealed_pages if page.page == 6)
    assert visible_six.attempt == 2
    assert visible_six.checksum == "page6-lease2"
    assert visible_six.payload["body"] == "refetched-v2"

    state = backend.peek_resume_state(TASK_ID)
    assert state is not None
    archived_six = state.attempts[1].pages["pages:6"]
    assert archived_six.checksum == "page6-lease1"
    assert archived_six.payload["body"] == "first-read-v1"

    restore_receipt = next(
        receipt for receipt in snapshot.receipts if receipt.kind == "restore"
    )
    assert restore_receipt.attempt == 1
    assert restore_receipt.visible is False
    assert restore_receipt.detail["suppression_reason"] == "stale-lease"

    # Replaying the same recovered write is idempotent.
    again = await ledger.restore_lease_write(
        RestoredWrite(
            write_id="restore-first-page6",
            task_id=TASK_ID,
            kind="page_prepare",
            attempt=first.attempt,
            lease_id=first.lease_id,
            partition="pages",
            page=6,
            payload=first_page_six.payload,
            checksum=first_page_six.checksum,
            recovered_at=0.0,
        ),
    )
    assert again.duplicate is True
    assert again.receipt is None


async def test_terminal_phase_is_sticky_against_late_progress() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)
    lease = await ledger.acquire_lease(TASK_ID)

    await ledger.report_progress(lease, TaskPhase.RUNNING.value, {"stage": "work"})
    completion = await ledger.publish_completion(
        lease,
        "completion-1",
        _result({"done": True}),
    )
    assert completion.accepted is True
    assert (await ledger.snapshot(TASK_ID)).phase == TaskPhase.SUCCESS.value

    late_running = await ledger.report_progress(
        lease,
        TaskPhase.RUNNING.value,
        {"delayed": True},
    )
    late_prepare = await ledger.report_progress(
        lease,
        TaskPhase.PREPARE.value,
        {"page": 6},
    )
    assert late_running.visible is False
    assert late_running.suppression_reason == "terminal-phase"
    assert late_prepare.visible is False
    assert late_prepare.suppression_reason == "terminal-phase"
    assert (await ledger.snapshot(TASK_ID)).phase == TaskPhase.SUCCESS.value


async def test_completion_crash_redelivery_is_single_result() -> None:
    faults = FaultController()
    backend = FaultyLocalResultBackend(faults)
    ledger = ResumeLedger(backend)
    lease = await ledger.acquire_lease(TASK_ID)

    faults.arm_crash("completion:publish", once=True)
    with pytest.raises(SimulatedCrashError, match="completion:publish"):
        await ledger.publish_completion(lease, "original-notification", _result())

    snapshot = await ledger.snapshot(TASK_ID)
    assert snapshot.completion_id is None
    assert snapshot.final_result is None
    assert not await backend.is_result_ready(TASK_ID)

    first = await ledger.publish_completion(lease, "original-notification", _result())
    assert first.accepted is True
    assert first.duplicate is False
    assert await backend.is_result_ready(TASK_ID)

    redeliveries = await asyncio.gather(
        *[
            ledger.publish_completion(lease, "original-notification", _result())
            for _ in range(5)
        ],
    )
    assert all(outcome.duplicate for outcome in redeliveries)

    snapshot = await ledger.snapshot(TASK_ID)
    assert snapshot.completion_id == "original-notification"
    assert snapshot.completion_deliveries == 6
    assert len(backend.results) == 1
    fetched = await AsyncTaskiqTask(TASK_ID, backend).get_result()
    assert fetched.return_value == {"ok": True}


async def test_concurrent_completion_notifications_create_one_final_result() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)
    lease = await ledger.acquire_lease(TASK_ID)

    outcomes = await asyncio.gather(
        *[
            ledger.publish_completion(lease, "same-notification", _result(i))
            for i in range(12)
        ],
    )
    first_wins = [outcome for outcome in outcomes if not outcome.duplicate]
    assert len(first_wins) == 1
    snapshot = await ledger.snapshot(TASK_ID)
    assert snapshot.completion_id == "same-notification"
    assert snapshot.completion_deliveries == 12
    assert len(backend.results) == 1


async def test_concurrent_progress_reports_are_all_preserved_with_unique_seq() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)
    lease = await ledger.acquire_lease(TASK_ID)

    reports = await asyncio.gather(
        *[
            ledger.report_progress(lease, TaskPhase.RUNNING.value, {"i": i})
            for i in range(200)
        ],
    )
    snapshot = await ledger.snapshot(TASK_ID)
    assert len(snapshot.reports) == 200
    assert len({report.seq for report in snapshot.reports}) == 200
    assert all(report.visible for report in reports)


async def test_two_parallel_executors_interleave_and_fence() -> None:
    faults = FaultController()
    backend = FaultyLocalResultBackend(faults)
    ledger = ResumeLedger(backend)
    gate = faults.gate("executor-a:at-page-1")
    b_finished = asyncio.Event()
    b_error: BaseException | None = None
    a_error: BaseException | None = None
    captured: dict[str, Lease] = {}

    async def executor_a() -> None:
        nonlocal a_error
        lease_a = await ledger.acquire_lease(TASK_ID, source="parallel-a")
        captured["a"] = lease_a
        await ledger.prepare_page(
            lease_a,
            "pages",
            1,
            {"body": "from-a"},
            checksum="page1-a",
        )
        await gate.wait(timeout=5)
        try:
            await ledger.seal_page(lease_a, "pages", 1, checksum="page1-a")
        except StaleLeaseError as exc:
            a_error = exc

    async def executor_b() -> None:
        nonlocal b_error
        await gate.entered.wait()
        lease_b = await ledger.acquire_lease(TASK_ID, source="parallel-b")
        captured["b"] = lease_b
        try:
            await ledger.prepare_page(
                lease_b,
                "pages",
                1,
                {"body": "from-b"},
                checksum="page1-b",
            )
            await ledger.seal_page(lease_b, "pages", 1, checksum="page1-b")
        except BaseException as exc:  # pragma: no cover - asserted below
            b_error = exc
        finally:
            b_finished.set()

    task_a = asyncio.create_task(executor_a())
    task_b = asyncio.create_task(executor_b())

    await asyncio.wait_for(gate.entered.wait(), timeout=5)
    await asyncio.wait_for(b_finished.wait(), timeout=5)
    gate.release()
    await asyncio.gather(task_a, task_b)

    assert isinstance(a_error, StaleLeaseError)
    assert b_error is None
    snapshot = await ledger.snapshot(TASK_ID)
    assert snapshot.current_attempt == 2
    page_one = snapshot.sealed_pages[0]
    assert page_one.attempt == 2
    assert page_one.checksum == "page1-b"
    assert page_one.payload["body"] == "from-b"
    assert snapshot.cursors == {"pages": 1}
    stale_seal_receipt = next(
        receipt
        for receipt in snapshot.receipts
        if receipt.kind == "page_seal" and receipt.attempt == 1
    )
    assert stale_seal_receipt.visible is False


async def test_faulty_backend_keeps_standard_result_and_progress_semantics() -> None:
    faults = FaultController()
    backend = FaultyLocalResultBackend(faults)
    result = _result("value")

    await backend.set_result(TASK_ID, result)
    assert await backend.is_result_ready(TASK_ID) is True
    assert await backend.get_result(TASK_ID) is result

    progress = TaskProgress(state="STARTED", meta={"step": 1})
    await backend.set_progress(TASK_ID, progress)
    assert await backend.get_progress(TASK_ID) is progress

    with pytest.raises(KeyError):
        await backend.get_result("missing-task")

    faults.arm_crash("backend.set_result", once=True)
    with pytest.raises(SimulatedCrashError):
        await backend.set_result("other", _result())
    assert await backend.is_result_ready("other") is False
    await backend.set_result("other", _result())


async def test_resumable_handle_keeps_stock_entry_beside_resume_entry() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)
    handle = ResumableTaskHandle(TASK_ID, backend, ledger)

    lease = await ledger.acquire_lease(TASK_ID, source="kiq")
    await ledger.report_progress(lease, TaskPhase.RUNNING.value, {"step": 1})
    await ledger.publish_completion(lease, "cid-handle", _result({"pages": 8}))

    assert await handle.is_ready() is True
    result = await handle.get_result()
    assert result.return_value == {"pages": 8}

    view = await handle.resume()
    assert view.task_id == TASK_ID
    assert view.phase == TaskPhase.SUCCESS.value
    assert view.completion_id == "cid-handle"
    assert await handle.sealed_cursor() == 0
    # The ordinary Taskiq progress store is independent and untouched
    # by the resume ledger.
    assert await handle.get_progress() is None


async def test_oncall_operator_reconstructs_audit_from_task_id_only() -> None:
    backend = FaultyLocalResultBackend()
    ledger = ResumeLedger(backend)
    lease = await ledger.acquire_lease(TASK_ID, source="taskiq-delivery")
    await ledger.prepare_page(lease, "pages", 1, {"page": 1}, checksum="p1")
    await ledger.seal_page(lease, "pages", 1, checksum="p1")
    await ledger.publish_completion(lease, "notify-only-id", _result({"pages": [1]}))

    # The on-call side has only the original task id and the shared
    # backend double: no ledger/lease objects are passed.
    oncall_handle = ResumableTaskHandle(TASK_ID, backend)
    assert oncall_handle.ledger is not ledger
    view = await oncall_handle.resume()
    assert view.task_id == TASK_ID
    assert view.phase == TaskPhase.SUCCESS.value
    assert view.cursors == {"pages": 1}
    assert view.sealed_pages[0].attempt == 1
    assert view.completion_id == "notify-only-id"
    assert [receipt.kind for receipt in view.receipts].count("lease") == 1

    # The stock query entry reachable from the same task id still works.
    stock = AsyncTaskiqTask(TASK_ID, backend)
    assert await stock.is_ready() is True
    assert (await stock.get_result()).return_value == {"pages": [1]}
