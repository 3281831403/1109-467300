# Resumable progress and receipts

When a Taskiq task is redelivered (for example via [`Context.requeue`](./getting-started.md) or a broker redelivery), the **original task id stays the same**. The on-call operator usually knows only that id. The `taskiq.resume` package adds a lease-fenced progress and receipt side-channel next to Taskiq's ordinary result-query entry (`AsyncTaskiqTask.get_result` / `result_backend.get_result`) without changing the semantics of ordinary tasks.

## The problem it solves

A long page-processing job can be interrupted between two publications:

- the first attempt reads ahead up to page 8 but only *seals* pages 1–5;
- it stops while publishing page 6 in the `prepare` state;
- a redelivered attempt must resume from the last **explicitly sealed** cursor (page 5), re-fetch page 6, and not trust pages the old attempt merely reported or prepared;
- a delayed write from the dead lease may arrive after the new lease has published page 6; it must be kept in history but must never overwrite the visible checkpoint;
- a late progress heartbeat after `success` must not roll the visible state back to `running`;
- a completion notification re-sent after a crash must produce exactly one final visible result.

## Core concepts

- **Lease / attempt sequence.** Every delivery calls `ResumeLedger.acquire_lease(task_id, source=...)`. The returned `Lease(task_id, attempt, lease_id, source)` is the fencing token. Attempt numbers are monotonic per original task id; acquiring a new lease supersedes the previous one.
- **Visible state vs history.** Only the current lease may publish visible progress, sealed pages and the final result. Writes from superseded leases are always appended to the per-attempt history and receipt stream with `visible=False` and a `stale-lease` reason; they cannot modify visible checkpoints.
- **Two-phase pages.** `prepare_page` publishes a draft (`prepared`); `seal_page` confirms it. Sealing enforces the contiguous explicit cursor: a current lease may only seal `cursor + 1`. Prepared pages and progress meta such as `read_through: 8` never advance the cursor.
- **Terminal stickiness.** Once the visible phase is `success` or `failure`, non-terminal progress reports are recorded in history but suppressed for the visible phase (`terminal-phase`).
- **Idempotent completion.** `publish_completion(lease, completion_id, result)` checks the fault point `completion:publish` before mutating state, then commits a single sticky final completion and mirrors the `TaskiqResult` to the ordinary result backend. Repeating the same notification (even concurrently) returns the first record with `duplicate=True`; the standard result store ends with one result per task id.
- **Receipts.** Every publication (`lease`, `page_prepare`, `page_seal`, `artifact`, `progress`-adjacent writes, `completion`, `redelivery`, `restore`) gets a `Receipt` tagged with the task id, attempt and lease id, so the operator can audit every source.

## Local fault-injectable backend double

`FaultyLocalResultBackend` is a concurrency-safe in-memory `AsyncResultBackend` (same ordinary `set_result` / `get_result` / `is_result_ready` / `set_progress` / `get_progress` semantics as `InmemoryResultBackend`) that also hosts the resume ledger state behind per-task `asyncio.Lock`s.

`FaultController` provides deterministic failure control:

```python
from taskiq.resume import FaultController, FaultyLocalResultBackend, ResumeLedger

faults = FaultController()
backend = FaultyLocalResultBackend(faults)
ledger = ResumeLedger(backend)

# Block an executor at a named rendezvous point.
gate = faults.gate("lease1:halt-after-page6-prepare")
await gate.entered.wait()
gate.release()

# Imitate a worker dying after artifact confirmation, before final publish.
faults.arm_crash("completion:publish", once=True)
```

## Querying with only the original task id

`ResumableTaskHandle` wraps the stock `AsyncTaskiqTask` entry and adds the resume snapshot beside it:

```python
from taskiq.resume import ResumableTaskHandle

handle = ResumableTaskHandle(original_task_id, backend, ledger)

# Unchanged common result-query entry:
result = await handle.get_result()
ready = await handle.is_ready()

# New side entry: visible phase, sealed cursors, pages with attempt
# sources, full report/receipt history and the single final result.
view = await handle.resume()
print(view.phase, view.cursors, [(p.page, p.attempt) for p in view.sealed_pages])
```

## Reference executor

`ScriptedPageSource` and `run_page_attempt` in `taskiq.resume.executor` implement the correct resume algorithm and accept `ExecutorHooks` (`after_prepare`, `before_seal`, `after_artifact`, `before_completion`) for interleaving and fault injection.

## Reproducing the incident

The complete two-parallel-executor interleaving is encoded as tests:

```bash
pytest tests/resume/test_resume_scenario.py -q
pytest tests/resume/ -q
```

A standalone runnable script prints the final audit:

```bash
python docs/examples/resume/lease_resume_reproduction.py
```

The Taskiq redelivery identity guarantee and the unchanged ordinary-task/progress entries are covered in `tests/resume/test_taskiq_redelivery.py`.
