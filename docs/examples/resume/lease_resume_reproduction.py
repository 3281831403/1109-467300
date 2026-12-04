"""Runnable reproduction of lease-fenced Taskiq redelivery progress.

Run from the repository root with the project virtualenv::

    python docs/examples/resume/lease_resume_reproduction.py

The script reproduces the exact incident described in the task:

1. A Taskiq task id is known to the on-call operator only.
2. Attempt 1 (lease 1) reads pages 1..8 but seals only 1..5 and stops
   while publishing page 6 in ``prepare`` state.
3. Taskiq redelivers the same message (same task id); attempt 2 (lease 2)
   resumes from the explicit sealed cursor 5 and re-fetches page 6.
4. The delayed recovery of lease 1's page-6 write is fenced by lease
   identity: history keeps the first report, visible page 6 is lease 2's.
5. Lease 2 confirms the artifact but crashes before the final result;
   re-sending the original completion notification creates one result.
6. A delayed progress report after success cannot roll the state back.
"""

import asyncio
import contextlib
from typing import Any

from taskiq import TaskiqResult
from taskiq.abc.broker import default_id_generator
from taskiq.resume import (
    FaultController,
    FaultyLocalResultBackend,
    Lease,
    RestoredWrite,
    ResumableTaskHandle,
    ResumeLedger,
    ScriptedPageSource,
    SimulatedCrashError,
    TaskPhase,
)

PARTITION = "pages"
TOTAL_PAGES = 8
COMPLETION_ID = "completion-notify-original-demo"


def _line(title: str, value: Any) -> None:
    print(f"{title:>34}: {value}")


async def main() -> None:  # noqa: PLR0915
    faults = FaultController()
    backend = FaultyLocalResultBackend(faults)
    ledger = ResumeLedger(backend)
    task_id = default_id_generator()
    source = ScriptedPageSource(total_pages=TOTAL_PAGES)

    a_gate = faults.gate("lease1:halt-page6-prepare")
    b_prepared6 = asyncio.Event()
    b_hold_seal6 = faults.gate("lease2:hold-before-seal-page6")
    restore_done = asyncio.Event()
    success_committed = asyncio.Event()
    delayed_done = asyncio.Event()

    a_page6: dict[str, Any] = {}
    b_error: BaseException | None = None

    async def executor_a() -> None:
        lease_a = await ledger.acquire_lease(task_id, source="taskiq-delivery#1")
        reads = {p: await source.fetch(p, lease_a.attempt) for p in range(1, 9)}
        await ledger.report_progress(
            lease_a,
            TaskPhase.RUNNING.value,
            {"read_through": 8, "sealed_cursor": 0},
        )
        for page in range(1, 6):
            fetch = reads[page]
            await ledger.prepare_page(
                lease_a,
                PARTITION,
                page,
                {"page": page},
                checksum=fetch.checksum,
            )
            await ledger.seal_page(
                lease_a,
                PARTITION,
                page,
                checksum=fetch.checksum,
            )
        draft6 = await ledger.prepare_page(
            lease_a,
            PARTITION,
            6,
            {"page": 6, "body": reads[6].body},
            checksum=reads[6].checksum,
        )
        a_page6["record"] = draft6
        await ledger.report_progress(
            lease_a,
            TaskPhase.PREPARE.value,
            {"page": 6, "stage": "prepared", "cursor": 5},
        )
        # Worker stops (freezes) right after publishing page 6 in prepare.
        await a_gate.wait()

    async def executor_b() -> None:
        nonlocal b_error
        try:
            lease_b = await ledger.acquire_lease(
                task_id,
                source="taskiq-redelivery#2",
            )
            cursor = (await ledger.snapshot(task_id)).sealed_cursor(PARTITION)
            for page in range(cursor + 1, TOTAL_PAGES + 1):
                fetch = await source.fetch(page, lease_b.attempt)
                await ledger.prepare_page(
                    lease_b,
                    PARTITION,
                    page,
                    {"page": page, "body": fetch.body},
                    checksum=fetch.checksum,
                )
                if page == 6:
                    b_prepared6.set()
                    await b_hold_seal6.wait()
                await ledger.seal_page(
                    lease_b,
                    PARTITION,
                    page,
                    checksum=fetch.checksum,
                )
            await ledger.confirm_artifact(
                lease_b,
                f"artifact:{task_id}",
                PARTITION,
                list(range(1, 9)),
            )
            faults.arm_crash("completion:publish", once=True)
            await ledger.publish_completion(
                lease_b,
                COMPLETION_ID,
                TaskiqResult(
                    is_err=False,
                    return_value={"pages": list(range(1, 9))},
                    execution_time=0.01,
                ),
            )
        except BaseException as exc:
            b_error = exc

    async def restore_a_write() -> None:
        record = a_page6["record"]
        await ledger.restore_lease_write(
            RestoredWrite(
                write_id="recover-lease1-page6",
                task_id=task_id,
                kind="page_prepare",
                attempt=1,
                lease_id=record.lease_id,
                source="taskiq-delivery#1",
                partition=PARTITION,
                page=6,
                payload=record.payload,
                checksum=record.checksum,
                origin_receipt_id=record.prepare_receipt_id,
                recovered_at=asyncio.get_running_loop().time(),
            ),
        )
        restore_done.set()

    async def delayed_progress(lease_b: Lease) -> None:
        await success_committed.wait()
        await ledger.report_progress(
            lease_b,
            TaskPhase.RUNNING.value,
            {"late": True, "cursor": 8},
        )
        delayed_done.set()

    print("=== Lease-fenced Taskiq resume reproduction ===")
    _line("original task id", task_id)

    task_a = asyncio.create_task(executor_a())
    await a_gate.entered.wait()
    print("[A] attempt 1 stopped at page 6 in prepare; sealed cursor = 5")

    task_b = asyncio.create_task(executor_b())
    await b_prepared6.wait()
    await b_hold_seal6.entered.wait()

    restore_task = asyncio.create_task(restore_a_write())
    await restore_done.wait()
    await restore_task
    b_hold_seal6.release()

    await asyncio.wait_for(task_b, timeout=10)
    assert isinstance(b_error, SimulatedCrashError)
    print(f"[B] attempt 2 confirmed artifact then crashed at '{b_error.point}'")

    task_a.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task_a

    view = await ledger.snapshot(task_id)
    lease2 = Lease(
        task_id=task_id,
        attempt=view.current_attempt,
        lease_id=view.current_lease_id or "",
    )
    final_result = TaskiqResult(
        is_err=False,
        return_value={"task_id": task_id, "pages": list(range(1, 9))},
        execution_time=0.42,
    )

    delayed_task = asyncio.create_task(delayed_progress(lease2))

    async def redeliver() -> None:
        await ledger.publish_completion(lease2, COMPLETION_ID, final_result)
        success_committed.set()

    await redeliver()
    await delayed_done.wait()
    await delayed_task
    # Re-send the same completion notification twice more.
    await asyncio.gather(
        ledger.publish_completion(lease2, COMPLETION_ID, final_result),
        ledger.publish_completion(lease2, COMPLETION_ID, final_result),
    )

    handle = ResumableTaskHandle(task_id, backend, ledger)
    view = await handle.resume()
    stock_result = await handle.get_result()

    print("\n=== Audit via the original task id ===")
    _line("visible phase", view.phase)
    _line("current lease attempt", view.current_attempt)
    _line("completion id", view.completion_id)
    _line("completion deliveries", view.completion_deliveries)
    _line("sealed cursor", view.cursors.get(PARTITION))
    _line(
        "sealed pages",
        [
            (page.page, f"attempt-{page.attempt}", page.checksum)
            for page in view.sealed_pages
        ],
    )
    _line(
        "attempt sources",
        [(a.attempt, a.source, a.status, a.sealed_pages) for a in view.attempts],
    )
    _line(
        "suppressed history reports",
        [
            (r.attempt, r.phase, r.suppression_reason)
            for r in view.reports
            if not r.visible
        ],
    )
    _line(
        "receipt kinds",
        sorted({receipt.kind for receipt in view.receipts}),
    )
    _line("stock result entry return", stock_result.return_value)
    _line("final backend result count", len(backend.results))
    print("\nAll invariants verified by tests/resume/test_resume_scenario.py")


if __name__ == "__main__":
    asyncio.run(main())
