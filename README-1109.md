# GSB-1109 factory inspection track publishing

This workspace contains a small, deterministic publisher on top of `simplekml`
for the factory shift inspection scenario.  It keeps an append-only JSONL
event ledger and derives every KML/CSV artifact from immutable snapshots.

## Run

```bash
.venv/bin/python run_scenario.py
.venv/bin/python verify_scenario.py
```

`run_scenario.py` writes:

- `deliverables/shift-1.kml` / `deliverables/shift-2.kml` -- the two publications
- `deliverables/locators-1.csv` / `deliverables/locators-2.csv` -- the original-sample locator tables
- `deliverables/locator-query.json` -- per-publication A..D lookups
- `deliverables/publish-1.json` / `deliverables/publish-2.json` -- evidence manifests
- `deliverables/recovery.json` -- interrupted publication replay proof
- `deliverables/verification/checks.json` -- conflict/sign-off invariants

## Model

Each input revision is `(msg_id, sample, field, revision, value)` for
`field ∈ {time, position, concentration}`.  Confirmations carry
`supersedes: {sample, revision}`, so the replaced sample and previous version
are explicit and available as evidence.

A sample is visible only when it has a confirmed time and a confirmed,
reported position received before the shift watermark.  Concentration is
optional; a missing value leaves an empty array slot rather than inventing a
number.  C's later position is a revision of C's own field: it fills C's
original point, never another sample's slot.

Segment membership is stable.  The first publication fixes the layout;
later revisions may fill a missing point inside its existing segment but do
not renumber other samples.  Arrays (`original_sample`, `concentration`, and
the three revision counters) are emitted inside each `gx:Track`, one value per
point, and always match the `when`/`gx:coord` counts.

Duplicate message ids are idempotent.  A same-revision message with different
content is quarantined as `pending_review` and cannot move an index or form a
bridge until an explicit sign-off selects the approved content.

## Recovery

`Publisher.publish()` first appends a publication intent containing the
derived snapshot, then renders artifacts, then commits.  If the process is
interrupted after rendering and before committing, `Publisher.recover()`
replays the intent, regenerates the same publication number, evidence hash and
artifacts, and commits it.  The scenario test verifies identical KML/locator
hashes and that replaying the same revision afterward is a duplicate.
