# Offline page-billing diagnostic

Offline toolkit that answers one question from archived psutil-style
measurements: **how many distinct physical pages can be confirmed inside the
billing group at each report instant, and is the group definitely over quota?**

It never touches a live process. Every input is an archived JSON document;
every output is a deterministic bound plus the raw-sample witnesses behind it.

## Data-availability note for this workspace

The narrative measurement archive described in the task is **not present in
any readable location**. The only task-specific files on disk are:

- `…/GSB1109-PERSONAL-62745/prompt.txt` (1517 bytes) — the prompt text;
- `…/GSB1109-PERSONAL-62745/attempt-1/events.jsonl` — the live transcript of
  the previous attempt.

The sandbox profile (`sandbox.sb`) explicitly denies `file-read-data` on both
paths, and on everything else outside this workspace and the worker home.
The workspace itself is the pristine upstream psutil snapshot (verified by
`git ls-files`), with no embedded fixtures, data files, git notes or hidden
objects. Consequently no numeric upper/lower bounds can be computed here:
doing so would require inventing PSS/USS readings, which the task forbids.

The toolkit below implements every rule the task states, so feeding the real
archive through `python -m audit <archive.json>` produces the pointwise
bounds, definite/uncertain overage verdicts and witnesses directly.

## The rules the engine enforces

1. **Identity is `(pid, create_time)`.** A reused PID with a new
   `create_time` is a different process incarnation; its samples never merge
   with the old one (`schema.ProcessRecord.key`).
2. **One lifecycle ledger for every report.** All tables are rendered from a
   single `LifecycleLedger`; there is no per-report re-interpretation.
3. **Signed stable intervals.** A reading made inside a signed stable sample
   is attested for the whole `stable_window` (clipped to the process
   lifetime), not just at the read instant.
4. **Per-item read windows.** When a sample spans an exit, mapping change or
   reclaim, an item with its own `read_window` stays valid as an *instant*
   attestation on that window. Items without one are quarantined as
   `PENDING` and never enter a bound.
5. **No auto-merged snapshots.** Two instant attestations describe the same
   moment only if their windows actually overlap. Disjoint windows are
   evaluated separately; the engine never stitches them into one snapshot.
6. **Joint feasibility, not per-process guesses.** At each instant the engine
   enumerates full worlds — one page-sharing registration per mapping — and
   keeps a world only if every co-valid process reading is simultaneously
   satisfied. Giving each process its own private set of possible pages is
   rejected by construction.
7. **PSS as an exact page relation.** On one shared physical page a per-holder
   PSS of `1/N` pages forces exactly `N` holders. The engine uses exact
   `Fraction` arithmetic; a unit-fraction PSS pins the holder count and
   overrides the declared outsider range. Such a pin is reported as a
   **witness**, so a bound that is not just rounding artefact cites a page
   relation checkable against a raw sample.
8. **One or two unregistered sharers.** The archive declares
   `external_sharers_min/max`; without PSS evidence the holder count spans
   that whole range, which is what widens the bounds.
9. **Page-precision ambiguity.** A mapping flagged `page` precision with a
   rounded counter keeps both branches alive at once: `reclaim` (the shared
   page is gone) and `new_page` (a whole new page appeared). Both branches
   use the same registration rules; the report shows the page spread of each.
10. **Rounding is declared, not guessed.** `share_rounding` is one of
    `floor`, `ceil`, `half-up`, `none`; overage verdicts apply that same
    mode to the rational billed share.
11. **Verdicts.** `definite-overage` only when the rounded *lower* billed
    share exceeds the quota; `definite-within-quota` only when the rounded
    *upper* share is within the quota; otherwise `uncertain`. No verdict is
    ever drawn from a quarantined item.

## Intake contract

See `examples/worked_example.json` for a complete annotated archive. Top
level:

- `page_size` (bytes), `share_rounding`, `external_sharers_min/max`;
- `billing_group`: process keys `"<pid>@<create_time>"`;
- `processes`: `pid`, `create_time`, optional `exit_time`;
- `mappings`: `mapping_id`, `kind` (`private|shared|unknown`),
  `page_precision` (`exact|page`);
- `samples`: `sample_id`, `window`, `signed_stable`, optional
  `stable_window`, `events` (exit / mapping_change / reclaim), and
  `readings`;
- each reading names a process and mapping and any of `uss_pages`,
  `pss_pages`, `rss_pages`, `page_rounded_pages`, plus an optional
  per-item `read_window`;
- optional `quota_pages` and `report_instants`.

Validation failures raise `SchemaError` before any computation, so an
ill-formed archive can never silently produce a bound.

## Running

```
.venv/bin/python -m pytest audit            # 23 tests
.venv/bin/python -m audit audit/examples/worked_example.json
.venv/bin/python -m audit audit/examples/worked_example.json --format json
```

The text report contains, in order: parameters, the shared lifecycle ledger
(attestations and quarantined items), per-instant bounds with witnesses and
unresolved branches, and elementary timeline-segment bounds.

## Layout

- `audit/schema.py` — intake contract, identity rules, validation;
- `audit/lifecycle.py` — the single shared ledger, quarantine logic;
- `audit/engine.py` — rational share math, joint world enumeration, bounds,
  witnesses and overage verdicts;
- `audit/report.py` — deterministic text/JSON rendering;
- `audit/examples/worked_example.json` — synthetic archive exercising every
  rule (three processes with one private and two shared pages, PSS-pinned
  sharing, PID reincarnation, a stable interval, a quarantine, disjoint read
  windows and a page-precision fork);
- `audit/tests/` — one test per rule above.
