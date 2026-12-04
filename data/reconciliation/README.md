# Realistic reconciliation batch pack (2026-12-05)

A self-contained monitoring batch for the exact-value billing reconciliation.
Generated deterministically by `examples/reconciliation/generate_fixture.rb`
(seed `59473`); regenerate with:

```sh
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby examples/reconciliation/generate_fixture.rb
```

## Layout

- `occurrences.jsonl` — 172 audited original occurrences (one JSON record per
  line). Each record carries `occurrence_id` (原发生号), `source`, `graph`,
  `subject`, `predicate`, `term` (`lexical` + XSD `datatype`), `shift`,
  `segment` (`seg-01`..`seg-06`), `batch_id` and a logical `seq`.
- `graph_groups.json` — named graph groups and their classification:
  `gg-raw`, `gg-corrected`, `gg-precision`, `gg-production`, `gg-sites` are
  `included`; `gg-quarantine` is `excluded` (calibration/quarantine).
- `graphs/*.nq` — 10 N-Quads files with the physical RDF statements (171
  quads): the dual-source identical statement in `01-raw-shift.nq` is written
  once even though two occurrence numbers (`O-2001`, `O-2002`) audit it.
- `delta-v2.json` — the new-version delta. Only **8 of 172** original numbers
  change:
  - `O-2001` revoked (one of the dual sources);
  - `O-2003` added in the new `corrected-shift` graph as the surviving source
    `O-2002`'s make-up of the same statement (`makeup_of: O-2002`);
  - `O-4001` revises type `xsd:decimal` → `xsd:double` at publication
    (lexical `9007199254740993`, exact binary value `9007199254740992`);
  - `O-6010`, `O-6120` revoked; `O-6055` revised `decimal` → `double`;
  - `O-9001`, `O-9002` new readings.
- `delta_graphs/*.nq` — physical evidence for the delta: the new-graph
  make-up quad and the revised-type production quad.

## Narrative anchors

- Precision boundary (`gg-precision`, `graphs/02-precision-boundary.nq`):
  `O-1001` integer `9007199254740992`, `O-1002` decimal `9007199254740993`,
  `O-1003` double lexical `9007199254740993` → two exact groups; `O-1004`
  double `-0.0` and `O-1005` integer `0` share the zero group.
- Cross-segment exact merges: `O-7101` decimal `2026.125` (seg-01) with
  `O-7102` double `2026.125` (seg-04, exact binary `16209/8`); `O-7103`/
  `O-7104` are the cross-segment signed-zero pair.
- Excluded group: `O-5001` (double `0.1`) and `O-5002` (`xsd:string`) in
  `calibration-quarantine`; both surface in the excluded reconciliation with
  reason `graph_group_excluded`.

## Quick checks

```sh
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby bin/reconcile report
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby bin/reconcile report --delta
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec rspec spec/reconciliation
```
