# Nightly intake batch — GSB1109-PERSONAL-41870

Nighttime receipt YAMLs run the same validation group for every source file in
a `foreach`. When a file is bad, the warehouse operator needs the
notification to answer:

1. **Which validation run** — the exact pipeline call and foreach occurrence.
2. **At which level the continue decision was made** — step `swallow`,
   pype `raiseError: false`, or failure-group stop.
3. **Whether the batch finally delivered valid files** — per-occurrence
   status plus a batch verdict.

Business serials (流水号) can repeat: both foreach entries in
`pipelines/nightly-batch.yaml` carry `serial: P7`. The trace therefore keys
each occurrence by a unique `occurrence_id` plus the 1-based `foreach_index`
and the YAML location — never by the serial alone.

## Flow encoded

`pipelines/nightly-batch.yaml` (parent, `foreach` over two `P7` entries,
foreach-decorated `pypyr.steps.call` with `swallow: true`):

- **Position #1 — `P7` / `case: format`**
  - The shared child `pipelines/validate-receipt.yaml` runs
    `batch.intake.validate_receipt`; `ReceiptFormatError` is not in the
    retry `retryOn`, so it is not retried.
  - The child custom `write-ticket` failure group runs
    `batch.intake.write_ticket`, which writes
    `tickets/ticket-P7-foreach-1.json` and records a `ticket` event linked
    to the triggering source error and group.
  - The child re-raises the original error; it propagates through
    `pypyr.steps.pype` to the parent `pypyr.steps.call` layer, whose
    `swallow: true` records a `swallow-continue` decision and continues to
    position #2.
  - The source error exists exactly once as an `is_source` event; the pype
    layer record is a propagation copy linked by exception identity.
- **Position #2 — `P7` / `case: transient`**
  - The same child pype/step raises `RetryableReceiptError` on attempt 1,
    the retry decorator retries for real (`retryOn` match), and attempt 2
    validates the file (`validatedFile`).
  - The occurrence is `recovered`: one failed attempt + one success, no
    ticket, not a rejection.

`pipelines/nightly-batch-ticket-error.yaml` is the variant where the
`write-ticket` step itself is `batch.intake.write_ticket_fails` and raises
`SupplementTicketWriteError`. pypyr's failure-group runner logs and swallows
the handler error, then re-raises the original format error. The trace nests
the ticket-step error with `parent_error_id` under the source error that
triggered the ticket — the original rejection reason is not replaced.

## The trace ledger (`pypyr.trace`)

`pypyr/trace.py` is a generic, opt-in ordered event ledger. Instrumentation
sits at the pypyr choke points (`Pipeline` calls, `StepsRunner` groups and
failure scopes, `Step` foreach/error/decision handling, `RetryDecorator`
attempts, `pypyr.steps.pype`). It is a side-channel: `runErrors` is untouched
and keeps serving old scripts exactly as before.

- Activation (any one):
  - top-level `trace: true` in the pipeline YAML (used by these batch files);
  - `pypyr.pipelinerunner.run(..., trace=True)` (attaches the `RunTrace` to
    the returned context as `runTrace`);
  - `from pypyr.trace import trace_session` / `start_trace()`;
  - `PYPYR_TRACE=1`.
- Every record carries `seq` (real occurrence order), `kind`, `call_id`,
  `parent_call_id`, `pipeline`, `group`, `step`, foreach occurrence fields
  and error correlation ids. A child running with `useParentContext: false`
  gets its own `Context`, but shares the active trace session, so the parent
    still sees all child events and calls stay correlated.
- `RunTrace.batch_report()` / `RunTrace.to_json()` produce the per-occurrence
  report and batch verdict; `pypyr.trace.format_notification(report)` renders
  the operator notice. `RunTrace` is also indexable/iterable over its event
  records (`trace[0]`, `for event in trace`, `len(trace)`).
- `pypyr/audit.py` re-exports the same API under audit-oriented aliases
  (`AuditTrail`, `TraceRecorder`, `get_audit_trail`, ...).

The report step `batch/intake/report.py` runs in the parent `on_success` and
writes:

- `<reportDir>/validation-trace.json` — full ordered ledger + report;
- `<reportDir>/notification.txt` — the warehouse notification.

It also sets `context['batchReport']`, `context['batchNotification']`,
`context['validationTracePath']` and `context['notificationPath']`.

## Run

From the repository root (the driver puts the repo root on `sys.path` so the
`batch.intake.*` steps resolve):

```bash
.venv/bin/python batch/run_batch.py [output_dir]
```

Default output directory is `batch/out` (git-ignored). The ticket-error
variant can be run with:

```bash
PYTHONPATH=. .venv/bin/python -c "
from pypyr.pipelinerunner import run
run('batch/pipelines/nightly-batch-ticket-error', py_dir='.', trace=True,
    dict_in={'reportDir': 'batch/out-ticket-error',
             'ticketDir': 'batch/out-ticket-error/tickets'})
"
```

## Tests

```bash
.venv/bin/python -m pytest tests/unit/pypyr/trace_test.py \
    tests/integration/pypyr/trace_batch_int_test.py -q
```

The integration tests run both YAML flows into `pytest` `tmp_path` and assert
the full acceptance contract (unique source error, ticket attribution,
swallow decision locator, retry-then-success, nested ticket failure,
call correlation across independent contexts, notification contents and
legacy `runErrors` shape).
