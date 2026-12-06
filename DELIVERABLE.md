# Last-hour spike: archive provenance

This repository answers one question about a preserved Whisper archive: the
spike reported for the last hour was it captured raw, or was it written out
by aggregation?

The workspace snapshot is the upstream `graphite-project/whisper` code with no
archive files attached, so the ticket is reproduced as a small, deterministic
fixture built from the real Whisper library, then analysed by a forensics
engine. Every number below is computed, never typed.

## Layout

- `whisper_forensics.py` - the analysis engine: snapshot reading, `now`
  routing, xFilesFactor gates, value-range aggregation, sealed repeats,
  round-robin alias detection, replay through the original `whisper` code.
- `build_fixture.py` - writes `fixtures/`: two fine disks, two coarse disks,
  `case.json` with the receipts and confirmed samples.
- `report.py` - renders `REPORT.md` and `report.json` from the engine.
- `test_whisper_forensics.py` - 18 tests, one per ticket requirement.

## Reproduce

```bash
python build_fixture.py
python report.py
python -m unittest test_whisper_forensics -v
```

The fixture is anchored at `1795996800` (2026-11-30 00:00:00 UTC); nothing
reads the wall clock.

## What the ticket asks, and where it is answered

- **Four snapshots and every source type.** `REPORT.md` has a per-point table
  producing `empty`, `direct_raw`, `propagated_aggregate`, `raw_sample_present`
  and `stale_preserved`.
- **First look, then a backfill.** The first look sees 2 of 5 known slots in
  the spike bucket (below the xFilesFactor of 0.5); the backfilled raw sample
  makes it 3, so the coarse bucket can now propagate. See the *First-look
  gate* table.
- **A `now` candidate that routes the same timestamp to the coarse layer.**
  `R2`'s legal `now` range splits into a fine sub-range and a coarse
  sub-range; both are legal and they produce different written cells.
- **A final value alone does not confirm a raw capture.** Both histories end
  at the same coarse value 90, so the `final-value-alone-confirms-raw` claim
  is refuted. See *Claims*.
- **Both histories replay through the original Whisper code.** The engine
  replays each routing variant against a scratch archive; both fit the fine
  checkpoints.
- **Confirmed real peak, written cells, one distinguishing query.** The peak
  is 90 at `1795996980`; the fine cell `step 60 / slot 3` is written by
  history 0 only, so fetching that bucket separates the histories.
- **Sealed repeats and wrap-around.** Long repeats are counted from their
  seals via an endpoint sweep (`1000` distinct intervals, sum `1000`); the
  two observation windows collide on `step 300`, slot 1 without any
  per-second expansion.

## Known-upstream failure

`test_whisper.py::test_resize_with_aggregate` fails on the pristine tree as
well (it shells out to `whisper-resize.py` and depends on installed scripts).
It is unrelated to this analysis.
