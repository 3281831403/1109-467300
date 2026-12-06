# Last-hour spike: archive provenance report

Series: `max` aggregation, xFilesFactor `0.50`, archives 60s/20, 300s/36.

## Snapshots

| id | layer | role | now | step-60 live | step-300 live |
|---|---|---|---|---|---|
| fine-first-look | fine | first look, fine layer only | 1795997100 | 2 | 0 |
| fine-backfill | fine | duplicate backup of the first look | 1795997100 | 2 | 0 |
| coarse-before | coarse | coarse layer before the backfill | 1795997100 | 2 | 0 |
| coarse-after | coarse | coarse layer after the backfill | 1795997821 | 4 | 1 |

## Source types

| snapshot | layer | step | interval | value | explanations |
|---|---|---|---|---|---|
| fine-first-look | fine | 60 | 1795996800 | 10 | direct_raw; raw_sample_present |
| fine-first-look | fine | 60 | 1795996860 | 11 | direct_raw |
| fine-backfill | fine | 60 | 1795996800 | 10 | direct_raw; raw_sample_present |
| fine-backfill | fine | 60 | 1795996860 | 11 | direct_raw |
| coarse-after | coarse | 300 | 1795996800 | 90 | direct_raw; raw_sample_present; propagated_aggregate (3 known) |

## First-look gate

The first look exposes only the fine layer, so the coarse bucket's valid count is counted from the fine slots alone.

| bucket | total slots | required | visible first look | visible after backfill |
|---|---|---|---|---|
| 1795996800 | 5 | 3 | 2 | 3 |

## Small value ranges

| interval | recorded range | observed | verdict |
|---|---|---|---|
| 1795997760 | 6..8 | 7 | inside_recorded_range |

## Write histories

| variant | fits snapshots | reason |
|---|---|---|
| 0 | yes |  |
| 1 | yes |  |

History 0:
- `R1-first-look` at 1795996800 routes to step 0 under now=1795996861 (legal now range 1795996861..1795997100).
- `R1-first-look` at 1795996860 routes to step 0 under now=1795996861 (legal now range 1795996861..1795997100).
- `R2-backfill` at 1795996980 routes to step 0 under now=1795997041 (legal now range 1795997041..1795998180).
- `R2-backfill` at 1795997760 routes to step 0 under now=1795997760 (legal now range 1795997760..1795998480).

History 1:
- `R1-first-look` at 1795996800 routes to step 0 under now=1795996861 (legal now range 1795996861..1795997100).
- `R1-first-look` at 1795996860 routes to step 0 under now=1795996861 (legal now range 1795996861..1795997100).
- `R2-backfill` at 1795996980 routes to step 1 under now=1795998181 (legal now range 1795998181..1795998480).
- `R2-backfill` at 1795997760 routes to step 0 under now=1795997760 (legal now range 1795997760..1795998480).

## Confirmed raw peak

- interval `1795996980`, value `90`, exact: `True`, source `phys-sample`.
- duplicate backup records collapsed: `5`.

## Written cells

A cell is listed only when its bytes actually changed.

| step | slot | histories | receipt | before | after |
|---|---|---|---|---|---|
| 60 | 3 | 0 | R2-backfill | 0/0 | 1795996980/90 |
| 60 | 16 | 0 | R2-backfill | 0/0 | 1795997760/7 |
| 60 | 16 | 1 | R2-backfill | 0/0 | 1795997760/7 |
| 300 | 0 | 0 | R2-backfill | 0/0 | 1795996800/90 |
| 300 | 0 | 1 | R2-backfill | 0/0 | 1795996800/90 |

## Claims

- `propagated-from-two-known`: **refuted** -- recorded valid count 2 is below the required 3
- `final-value-alone-confirms-raw`: **refuted** -- the final coarse value is identical under a direct write and a propagation, so the value alone does not confirm a raw capture

## Distinguishing follow-up

- Fetch step `60` at interval `1795996980`.
- History 0 predicts value `90`.
- History 1 predicts value `n/a`.
- Discriminator: stored value.

## Wrap-around alias

- step `300`, 36 slots over 10800 s; windows `[(1795997100, 1796000100), (1796007900, 1796010900)]`.
  - slots `1..1` shared; example `[1795997100, 1796007900]`.

## Sealed repeats

- distinct intervals: `1000`; sum bounds `1000`; value bounds `1`.
- computed by an endpoint sweep over 2 sealed records; no per-second volume was materialised.

## Warnings

- several write histories fit the preserved receipts; the follow-up query separates them
