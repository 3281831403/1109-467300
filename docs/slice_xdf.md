# Extracting self-contained XDF slices

`pyxdf.slice_xdf` (CLI: `python -m pyxdf.cli.slice_xdf`) cuts a recording into a
small XDF file that downstream analysis can open on its own. Ranges are given
in **original sample numbers** (`(start, stop)`, half-open).

```python
report = pyxdf.slice_xdf(
    "recording.xdf",
    {2: [(0, 300), (900, 1000)]},   # stream 2: drop the middle
    "slice.xdf",
    explicit_timestamp_budget={2: 4},
)
```

## What is guaranteed

* **Values unchanged**: the emitted samples are exactly
  `load_xdf(source)["time_series"][start:stop]` concatenated over the kept
  ranges. No out-of-range sample is invented.
* **Times unchanged**: each emitted time stamp equals the value the same clock
  options produce for the full recording. Both sides of a removed middle piece
  retain their original order and precision (floating point, verified to
  1e-9 s by default).
* **Reopens by itself**: the file carries no `[ClockOffset]` chunks, so a later
  `load_xdf` with the default `synchronize_clocks=True` and
  `dejitter_timestamps=True` returns the reference times instead of correcting
  them again. `slice_xdf` reopens the file and checks every time stamp, sample
  value, and segment boundary before returning (`verify=True`).
* **Explicit time stamps are budgeted**: a regular segment usually needs two
  markers (the loader's jitter fit reproduces the rest), more only where the
  reference bends faster than the nominal interval; an irregular stream
  (`nominal_srate == 0`), a `can_drop_samples` stream, or
  `dejitter_timestamps=False` stores a marker wherever the delta rule cannot
  reproduce the value, which for an irregular stream is normally one per
  sample. `report[sid]["required"]` is the minimum; `explicit_timestamps` is
  what was written.
* **Original clock measurements travel** with the slice as footer metadata.
  They are inert: the loader never applies footer clock offsets.

## What is reported instead of done

* `TimestampBudgetError` — the budget is below `required`. `error.required`,
  `error.budget`, `error.shortfall` (`required - budget`) give the minimum
  relaxation, and `error.segments` the per-segment marker counts.
* `SliceConflictError` — the constraints cannot be satisfied by any marker
  budget:
  * the removed middle piece is shorter than the downstream break threshold
    (`error.gap` vs `error.threshold`), so the reader would fit both sides as
    one segment and shift them. Lower
    `jitter_break_threshold_seconds` below `error.gap`, keep a longer piece, or
    accept the shifted values;
  * the supplied time stamps are not a straight line within a segment, so the
    downstream jitter fit would return a different line no matter how many
    markers are written. Slice with `dejitter_timestamps=False`, or pass times
    that are already dejittered.

## Verifying after the fact

Each report entry contains `parts` (source/slice indices and time bounds),
`samples`, `explicit_timestamps`, `required`, `segments` (slice and source
indices plus start/stop times), and `clock_times`/`clock_values`.
`verify_slice(source, slice, report=report)` reopens both and returns per-stream
`times_ok`, `segments_ok`, `max_abs_error`, `reference_segments`, and
`loaded_segments`; it raises `SliceVerificationError` on mismatch.
