# Offline manifest verification for h3-py

This package checks a page-limited delivery manifest that compresses same-day
coverage by H3 parent, while allowing approved fine-grained deductions. It
depends only on `h3`; no network access and no helper geometry are required.

## Input model

A fixture contains:

- `target_resolution`: the layer every include is expanded to.
- `universe`: the full set of target cells in scope.
- `teams`: for each sampling group, its raw sample, its actual coverage, the
  approved deduct cells, and the allowed include/deduct cells.
- `signed_manifest`: the rows already signed, as `{group, role, cell}`.

Each row is read as follows:

1. Expand every include row of that group to the target layer.
2. Expand every deduct row of the group and remove it from the group's covered
   set.
3. Merge the surviving per-group sets.

The expansion uses `h3.uncompact_cells([cell], target_resolution)`, so a
receiver only iterates the cells explicitly named in the manifest. It never
walks the whole map.

## Commands

```sh
python -m offline_manifest.cli report \
  offline_manifest/fixtures/pentagon_neighbourhood.json
python -m offline_manifest.cli report \
  offline_manifest/fixtures/pentagon_neighbourhood.json --format json
python -m offline_manifest.cli verify \
  offline_manifest/fixtures/pentagon_neighbourhood.json
python -m offline_manifest.receiver \
  offline_manifest/fixtures/pentagon_neighbourhood.json
```

`receiver.py` is the audited receiver path: it also depends only on `h3`,
does not import the solver, and reports per-group coverage plus the two
withdrawal results.

Checked-in outputs for the fixture:

- `work_order.md`: readable work order.
- `work_order.json`: the same data plus per-cell before/after coverage,
  unavailable cells, and the blocking-cell to parent map.

`verify` exits non-zero only when the manifest fails to reproduce the fixture.
A manifest that is correct but exceeds the page limit reports
`"row_limit_ok": false` and still exits zero, because the shortage is a
capacity fact, not a coverage error.

The CLI imports the installed `h3` package; it needs no network connection
and no files beyond the fixture and this package.

## Minimal manifests

`minimum_manifest` searches allowed include combinations per group, computes the
smallest exact deduct cover for each candidate's excess, and picks the fewest
total rows. Ties prefer the most already-signed rows. The search is exact for
fixtures of this size and errors out if the deduct candidate pool exceeds 16
cells.

## Work order fields

- `minimum_rows`: the shortest reproducible manifest, or `null` if no
  combination works.
- `signed_rows_reused`: how many of those rows were already signed.
- `full_coverage` / `full_unavailable`: coverage and gaps of the manifest as a
  whole.
- `groups.<g>.withdraw_coverage` / `withdraw_unavailable`: coverage and gaps
  after that group's rows are deleted and every other group is re-read.
- `blocked_includes`: coarse parents whose excess children cannot all be
  deducted by approved cells. Each entry lists the excess and blocked cells.

## Fixture

`fixtures/pentagon_neighbourhood.json` uses res-0 pentagon
`8009fffffffffff` and its six res-1 children. Expanding to res 2 yields a
41-cell fan. Red and blue each cover four of the six parents, with one deducted
child each. The two teams overlap on 12 cells, yet one overlap cell is allowed
only for red and another only for blue after the other team withdraws.
