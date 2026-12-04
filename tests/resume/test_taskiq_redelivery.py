"""Integration with real Taskiq brokers and the unchanged query entries.

These tests pin the boundary of the additive resume layer:

* Taskiq re-delivery (``Context.requeue``) keeps the original task id,
  which is the only id the on-call operator knows and the resume ledger
  is keyed by;
* ordinary Taskiq tasks and the stock ``ProgressTracker``/result query
  entry keep their semantics when the local faulty backend double is
  installed;
* a Taskiq task can drive the lease ledger across a real re-delivery and
  the resumed view is readable through the original task id.
"""

from typing import Any

from taskiq import Context, InMemoryBroker, TaskiqDepends, TaskiqResult
from taskiq.depends.progress_tracker import ProgressTracker, TaskState
from taskiq.resume import (
    FaultyLocalResultBackend,
    ResumableTaskHandle,
    ResumeLedger,
    ScriptedPageSource,
    TaskPhase,
)

ORIGINAL_TASK_ID = "59489-original-task-id"


async def test_taskiq_requeue_keeps_the_original_task_id() -> None:
    broker = InMemoryBroker()
    seen_task_ids: list[str] = []
    requeue_labels: list[str] = []
    runs = 0

    @broker.task
    async def redeliver_job(context: Context = TaskiqDepends()) -> str:
        nonlocal runs
        runs += 1
        seen_task_ids.append(context.message.task_id)
        requeue_labels.append(context.message.labels.get("X-Taskiq-requeue", "0"))
        if runs == 1:
            await context.requeue()
        return f"final-delivery-{runs}"

    kicked = await redeliver_job.kiq()
    result = await kicked.wait_result(timeout=5)

    assert runs == 2
    assert kicked.task_id == seen_task_ids[0] == seen_task_ids[1]
    assert requeue_labels == ["0", "1"]
    assert result.is_err is False
    assert result.return_value == "final-delivery-2"

    stock = await kicked.get_result()
    assert stock.return_value == "final-delivery-2"
    assert await kicked.is_ready() is True


async def test_ordinary_task_and_progress_entry_unchanged_with_double_backend() -> None:
    broker = InMemoryBroker()
    backend = FaultyLocalResultBackend()
    broker.result_backend = backend

    @broker.task
    async def ordinary_job(
        value: int,
        tracker: ProgressTracker[int] = TaskiqDepends(),
    ) -> dict[str, int]:
        await tracker.set_progress(TaskState.STARTED, {"value": value})
        await tracker.set_progress("PROCESSING", {"doubled": value * 2})
        return {"doubled": value * 2}

    kicked = await ordinary_job.kiq(21)
    result = await kicked.wait_result(timeout=5)

    assert result.return_value == {"doubled": 42}
    progress = await kicked.get_progress()
    assert progress is not None
    assert progress.state == "PROCESSING"
    assert progress.meta == {"doubled": 42}

    fetched = await kicked.get_result()
    assert fetched.return_value == {"doubled": 42}
    assert backend.results[kicked.task_id].return_value == {"doubled": 42}
    assert backend.progress[kicked.task_id].state == "PROCESSING"


async def test_taskiq_redelivery_drives_lease_resume_from_sealed_cursor() -> None:  # noqa: PLR0915
    broker = InMemoryBroker(await_inplace=True)
    backend = FaultyLocalResultBackend()
    broker.result_backend = backend
    ledger = ResumeLedger(backend)
    source = ScriptedPageSource(total_pages=8)
    seen_task_ids: list[str] = []

    @broker.task
    async def resumable_page_job(context: Context = TaskiqDepends()) -> dict[str, Any]:
        task_id = context.message.task_id
        seen_task_ids.append(task_id)
        requeue_label = context.message.labels.get("X-Taskiq-requeue", "0")
        lease = await ledger.acquire_lease(
            task_id,
            source=f"taskiq-delivery-label-{requeue_label}",
        )
        snapshot = await ledger.snapshot(task_id)
        start_page = snapshot.sealed_cursor("pages") + 1
        # The first delivery only confirms pages 1..5; the redelivered
        # lease resumes from cursor 5 and seals 6..8.
        last_confirmed_page = 5 if lease.attempt == 1 else 8

        fetched_pages: dict[int, Any] = {}
        for page in range(start_page, last_confirmed_page + 1):
            fetched_pages[page] = await source.fetch(page, lease.attempt)

        await ledger.report_progress(
            lease,
            TaskPhase.RUNNING.value,
            {"start_page": start_page, "attempt": lease.attempt},
        )

        for page in range(start_page, last_confirmed_page + 1):
            fetch = fetched_pages[page]
            await ledger.prepare_page(
                lease,
                "pages",
                page,
                {"page": page, "body": fetch.body},
                checksum=fetch.checksum,
            )
            await ledger.seal_page(lease, "pages", page, checksum=fetch.checksum)
            await ledger.report_progress(
                lease,
                TaskPhase.RUNNING.value,
                {"sealed_through": page},
            )

        if lease.attempt == 1:
            # Read ahead to page 6 and publish it in prepare state only,
            # then hand the same message (same original task id) back to
            # Taskiq for redelivery.
            page_six = await source.fetch(6, lease.attempt)
            await ledger.prepare_page(
                lease,
                "pages",
                6,
                {"page": 6, "body": page_six.body},
                checksum=page_six.checksum,
            )
            await ledger.report_progress(
                lease,
                TaskPhase.PREPARE.value,
                {"page": 6, "stage": "prepared", "cursor": 5},
            )
            await context.requeue()

        artifact_checksums = {
            str(page): (await ledger.snapshot(task_id)).sealed_pages[page - 1].checksum
            for page in range(1, 9)
        }
        await ledger.confirm_artifact(
            lease,
            f"artifact:{task_id}",
            "pages",
            list(range(1, 9)),
            checksums=artifact_checksums,
        )
        task_result = TaskiqResult(
            is_err=False,
            return_value={
                "task_id": task_id,
                "resumed_from": start_page,
                "attempt": lease.attempt,
                "pages": list(range(1, 9)),
            },
            execution_time=0.05,
        )
        await ledger.publish_completion(lease, f"notify:{task_id}", task_result)
        return task_result.return_value

    kicker = resumable_page_job.kicker().with_task_id(ORIGINAL_TASK_ID)
    kicked = await kicker.kiq()

    assert kicked.task_id == ORIGINAL_TASK_ID
    assert seen_task_ids == [ORIGINAL_TASK_ID, ORIGINAL_TASK_ID]

    result = await kicked.wait_result(timeout=5)
    assert result.is_err is False
    assert result.return_value["attempt"] == 2
    assert result.return_value["resumed_from"] == 6

    handle = ResumableTaskHandle(ORIGINAL_TASK_ID, backend, ledger)
    view = await handle.resume()
    assert view.phase == TaskPhase.SUCCESS.value
    assert view.current_attempt == 2
    assert view.cursors == {"pages": 8}
    assert [page.page for page in view.sealed_pages] == list(range(1, 9))
    assert [page.attempt for page in view.sealed_pages[:5]] == [1] * 5
    assert [page.attempt for page in view.sealed_pages[5:]] == [2] * 3
    assert view.sealed_pages[5].checksum == "checksum:page6:lease2"
    assert [attempt.source for attempt in view.attempts] == [
        "taskiq-delivery-label-0",
        "taskiq-delivery-label-1",
    ]
    assert view.completion_id == f"notify:{ORIGINAL_TASK_ID}"

    # The ordinary query entry sees the Taskiq receiver's final result too.
    stock_result = await kicked.get_result()
    assert stock_result.return_value["pages"] == list(range(1, 9))
    assert await handle.is_ready() is True
