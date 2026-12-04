# Sealed TOML append cases

Small, self-contained fixtures for `tomli_w.append`, the append-only planner
for a sealed TOML configuration that may only grow at the end of the file.

Each case directory contains:

- `sealed.toml` — the byte-frozen original document (never modified in place);
- `approvals.json` — the approval specification: each item names the atomic
  target tree (`target`, dotted string or segment list, with explicit AoT
  indices where needed), the fields/tree to write (`fields`), and the allowed
  write methods (`methods`: `active_scope`, `dotted`, `header`,
  `aot_item`, with hyphen/underscore aliases accepted).

Run all cases:

```bash
.venv/bin/python append_cases/run_cases.py
```

Reports are written to `reports/<case>.report.json` and the materialized
whole documents to `reports/<case>.augmented.toml`; `reports/summary.json`
summarizes status, appended bytes and the first failed constraint.

| Case | Clause exercised | Expected outcome |
| --- | --- | --- |
| `case_jobs_ok` | Two `[[job]]`; EOF inside the last job's `inputs`; two input lines must be written in the active scope first, then new `result` and `result.audit` tables | `ok`, 140 appended bytes, 3 shared-header/bare blocks |
| `case_jobs_joint` | The same feasible chain plus a first-job `result` backfill in one batch | `infeasible`; `first_failure` is `AOT_INDEX_UNREACHABLE` for the first job; the 140-byte chain is still the joint minimum patch |
| `case_jobs_first_backfill` | First `[[job]]` wants `result` with no approved suffix path | `infeasible`, zero appended bytes; never redirected to job[1] or a third `[[job]]` |
| `case_scopes_joint` | A dotted-key-created closed position (header-only) and a supplementable implicit parent in one batch | First failure `HEADER_ALREADY_DECLARED` for the dotted position; only the `[implicit]` supplement is accepted |
| `case_scopes_dotted_ok` | The same dotted-closed table but dotted keys are approved | `ok`; `dotted.only.extra = …` continues the existing table |
| `case_many_fields` | 47 items: two active-scope fields plus 45 optional fields targeting one new `inbox.meta` table | `ok`; exactly one `[inbox.meta]` header, 2 blocks, all 45 fields verified after re-parse |
| `case_aot_append` | `aot_item` appends a new `[[job]]` while a `[job.result]` header anchors to the existing last element | `ok`; header block ordered before the AoT append; new element lands at `job[2]` |

The planner parses the sealed document once for analysis and the chosen
assembly once for verification; candidate renderings are compared
symbolically and by byte cost, never by re-reading/re-parsing every full
concatenation.
