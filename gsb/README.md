# GSB1109 — RSS 1.0 syndication fetch-schedule solver

Computes the earliest allowed collection time for each RSS 1.0 program from
its channel `sy:` syndication declaration and the shift's banned UTC intervals.
All scheduling rules follow the task statement exactly; feed values are read
with the workspace's Ruby `rss` library (`RSS::Parser` + `rss/syndication`).

## Files

- `lib/gsb/syndication_schedule.rb` — pure scheduling engine: UTC rational
  instants, period boundaries, equal sub-segment slots, ban merging and the
  non-enumerating skip search. No RSS dependency.
- `lib/gsb/schedule_batch.rb` — feed/work-order loading via Ruby RSS,
  declaration location and missing-field reporting, JSON report and CLI.
- `bin/gsb-syndication-schedule` — executable CLI (`ruby bin/...`).
- `solve.rb` — root-level wrapper with the same CLI.
- `test/test-gsb-syndication-schedule.rb` — Test::Unit conformance tests
  (canonical example, hourly/frequency-7 exact fractions, monthly/yearly
  short-month clamp-and-revert, ban endpoints, missing/invalid fields,
  million-point ban jump, CLI paths).
- `gsb_fixtures/` — prompt-derived conformance batch (6 feeds + work order).
- `gsb_output/result.json` — report produced from `gsb_fixtures/`.

## Run

```sh
# Built-in conformance checks (canonical example + f=7 fractions + huge ban)
ruby bin/gsb-syndication-schedule --selftest

# Full batch: a feed directory (recursive *.rdf/*.rss/*.xml) plus work order
ruby bin/gsb-syndication-schedule \
  --feeds gsb_fixtures/feeds \
  --workorder gsb_fixtures/workorder.json \
  --out gsb_output/result.json

# Single feed with explicit query instant and repeated half-open bans
ruby bin/gsb-syndication-schedule --feed path/to/site.rdf \
  --query-at 2025-02-28T12:00:00Z \
  --ban 2025-02-28T12:00:00Z,2025-03-16T00:00:00Z
```

Under the GSB runtime the same commands run with
`BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby ...` (the Gemfile uses
`gem "rss", path: ".."`, i.e. this snapshot).

The full repository suite (including the new tests) runs with
`ruby test/run-test.rb`.

## Work order JSON

```json
{
  "feeds": ["feeds/site-a.rdf"],
  "query_at": "2025-02-28T12:00:00Z",
  "bans": [
    { "start": "2025-02-28T12:00:00Z", "end": "2025-03-16T00:00:00Z" }
  ],
  "sites": [
    {
      "match": "site-a",
      "query_at": "2025-02-28T12:00:00Z",
      "bans": [{ "from": "2025-02-28T12:00:00Z", "to": "2025-03-16T00:00:00Z" }]
    }
  ]
}
```

- `feeds` is optional when `--feed` is passed; relative paths resolve against
  the work-order directory. `--feed` accepts files, directories (recursive)
  and globs, repeatable, plus `--feeds a,b,c`.
- Query keys accepted: `query_at`, `query`, `specified_at`, `at`, `from`,
  `moment`. Ban-list keys: `bans`, `stop_intervals`, `stops`, `intervals`.
- Ban entries accept `[start, end]` arrays or objects with
  `start/end`, `from/to`, `begin/until`, `finish`. Times are ISO 8601 and
  converted to UTC.
- Per-site entries match by `feed` path (relative to the work order), or by
  `match`/`id` against the file id, channel title, link or source path
  (exact, else case-insensitive substring). Per-site `query_at`/`bans`
  override the top-level defaults. A missing query defaults to the site's
  `sy:updateBase`.

## Implemented semantics

- Each site starts at its own `sy:updateBase` (W3CDTF, read by Ruby RSS as a
  `Time` with fractional seconds preserved).
- Periods are adjacent boundaries indexed from 0.
  - `hourly`/`daily`/`weekly`: boundaries add exact UTC seconds
    (3600 / 86400 / 604800) from the base.
  - `monthly`/`yearly`: every boundary is located fresh from the anchor's
    original month-day and clock. A short target month clamps the day to that
    month's end; the next boundary returns to the original day (never rolls
    forward from the clamped date). E.g. anchor 2025-01-31 12:00 gives
    2025-02-28 12:00 then 2025-03-31 12:00.
- A period's actual elapsed duration is divided exactly by
  `sy:updateFrequency`; one fetch slot sits at the left end of each
  sub-segment (`k = 0..frequency-1`). Slot instants are exact `Rational`
  epoch seconds, so slots between integer seconds keep their exact fraction
  (hourly/frequency-7 slot k=1 is base + 3600/7 s =
  `00:08:34.285714285714…Z`).
- Stop intervals are half-open `[start, end)`: the left endpoint is blocked,
  the right endpoint is restored. The answer is the first slot at or after
  the query instant that is outside every merged ban. Blocked slots are not
  rewritten to the ban end: the search jumps to the first scheduled slot at
  or after the ban end (which equals the recovery instant only when a slot
  lands there).
- A ban covering millions of slots costs one arithmetic jump per merged
  interval; slots are never enumerated or listed.
- Rows missing or carrying invalid required declarations
  (`sy:updatePeriod`, `sy:updateFrequency`, `sy:updateBase`) are excluded from
  answers and reported under `issues` with the source file, channel line and
  per-tag declaration lines plus the missing/invalid items.

## Output coordinates

Every answered site reports both conventions for the same actual instant:

- `period_index` / `slot_index`: zero-based coordinates used by the engine
  (period 0 starts at `updateBase`; slot 0 is the period's left end).
- `period_no` / `slot_no`: one-based human numbers (`period_index + 1`,
  `slot_index + 1`).
- `time_utc` (high-precision ISO 8601 with an 18-digit fraction expansion
  when needed), `epoch_seconds_exact` (Rational string, e.g. `12149830800/7`),
  plus the period boundaries and exact segment length.

Canonical statement case: base `2025-01-31T12:00:00Z`, monthly, frequency 2,
query `2025-02-28T12:00:00Z`, ban `[2025-02-28T12:00:00Z,
2025-03-16T00:00:00Z)` → answer `2025-03-16T00:00:00Z`, coordinates
`period_index=1, slot_index=1` (周期号 2、周期内编号 2 in one-based numbering).
