# RDF 精确值对账（Exact-Value Reconciliation）

Monitoring readings stored in an `RDF::Repository` are merged for billing by
quantity value. Ordinary `RDF::Literal` numeric comparison is **not** used as
the merge basis: it compares `xsd:decimal` against `xsd:double` through
`Float`, so the fixed-point value `9007199254740993` can be collapsed with the
double whose exact binary value is `9007199254740992`.

This subsystem adds an audit-ledger reconciliation layer to the `rdf` gem:

- `RDF::Reconciliation::ValueKey` — exact common-basis key.
  - `xsd:integer` / `xsd:decimal` (and XML Schema integer-derived types): exact
    mathematical `Rational` value parsed from the lexical form.
  - `xsd:double` / `xsd:float`: exact value of the binary representation
    (`Float#to_r`; `xsd:float` is rounded to binary32 first).
  - `+0` and `-0` normalize to `Rational(0, 1)` and share one group.
  - Finite values from any family with the same exact rational merge;
    `NaN`/`±Infinity` get deterministic special keys.
- `RDF::Reconciliation::Occurrence` — one audited original occurrence number
  (原发生号), preserving the original `RDF::Literal` term, named graph,
  source, shift/segment and revision history.
- `RDF::Reconciliation::Ledger` — append-only event audit register with
  idempotent revocation, same-number type revisions, logical `seq` snapshots
  and order-independent bulk import.
- `RDF::Reconciliation::GraphRegistry` / `GraphGroup` / `SelectionPolicy` —
  named graph groups classified `included` (包含图组) or `excluded`
  (排除图组), plus type-channel policies (default common basis vs.
  fixed-point-only).
- `RDF::Reconciliation::Reconciler` — full and incremental (`reconcile_delta`)
  partitioning into `ValueGroup`s and `ExcludedEntry`s, with per-graph and
  per-segment roll-ups and a `CrossCheck` against the physical repository.
- `RDF::Reconciliation::Report` / `ReportService` — immutable published
  report versions with included/excluded query views and incremental new
  versions driven by a tiny delta batch.
- `RDF::Reconciliation::BatchLoader` / `FixturePack` — JSONL audit batches and
  N-Quads graph files; `RDF::Reconciliation::Renderer` text output;
  `RDF::RepositorySync` graph write/revision helpers.

## Run the acceptance probe

```sh
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby examples/reconciliation/verify.rb
# => CHECKS RUN: 95  FAILURES: 0 / ALL ACCEPTANCE CHECKS PASSED (exit 0)

BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby bin/reconcile verify
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec rspec spec/reconciliation --format progress
# => 33 examples, 0 failures
```

The probe is a standalone assertion harness in the style of the independent
review probes: it prints `PASS`/`FAIL` per requirement and exits non-zero on
any mismatch. It is also exposed as `bin/reconcile verify`.

## Command line

```sh
# Exact-key boundary demonstration
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby bin/reconcile boundary

# Reconcile the realistic pack (v1, all graph groups, common-basis policy)
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby bin/reconcile report

# Apply the 8-id delta and publish the incremental v2; strict fixed-point channel
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby bin/reconcile report --delta --policy=fixed
```

## Library usage

```ruby
require "rdf"
require "rdf/reconciliation"

# 1) Exact grouping key
key = RDF::Reconciliation::ValueKey.for_term(
  RDF::Literal::Double.new("9007199254740993")
)
key.label #=> "9007199254740992"  (the double's exact binary value)

# 2) Wire repository + ledger + graph groups
repo     = RDF::Repository.new
ledger   = RDF::Reconciliation::Ledger.new
registry = RDF::Reconciliation::GraphRegistry.new
registry.register("gg-raw", graphs: ["http://monitor/g/raw"], classification: :included)
service  = RDF::Reconciliation::ReportService.new(
  ledger: ledger, registry: registry, repository: repo
)

# 3) Record occurrences (two sources, identical statement in one graph)
ledger.submit(id: "O-2001", source: "site-alpha", graph: "http://monitor/g/raw",
              subject: "http://monitor/m/dual", predicate: RDF::URI("http://monitor/p"),
              term: RDF::Literal::Integer.new("1200"))
ledger.submit(id: "O-2002", source: "site-beta", graph: "http://monitor/g/raw",
              subject: "http://monitor/m/dual", predicate: RDF::URI("http://monitor/p"),
              term: RDF::Literal::Integer.new("1200"))

# 4) Publish the old report version (frozen)
v1 = service.publish(id: "RPT", graph_groups: ["gg-raw"])
v1.included.first.occurrence_ids #=> ["O-2001", "O-2002"]

# 5) Revoke one original number (idempotent) and make-up in a new graph
ledger.revoke("O-2001", reason: "withdrawn")
ledger.submit(id: "O-2003", source: "site-beta", graph: "http://monitor/g/new",
              subject: "http://monitor/m/dual", predicate: RDF::URI("http://monitor/p"),
              term: RDF::Literal::Integer.new("1200"), makeup_of: "O-2002")
registry.register("gg-new", graphs: ["http://monitor/g/new"])

# 6) New version queries the two report graph groups; old version is unchanged
v2 = service.publish(id: "RPT", graph_groups: ["gg-raw", "gg-new"])
v2.included.first.occurrence_ids #=> ["O-2003", "O-2002"] (canonical order)
v2.excluded.first.id             #=> "O-2001", reason :revoked
service.version("RPT", 1).fingerprint == v1.fingerprint #=> true
```

Incremental new versions from a delta batch reuse the previous partition and
recompute only changed occurrence ids:

```ruby
v2_inc = service.publish_delta(id: "RPT", delta: delta_document,
                               graph_groups: ["gg-raw", "gg-new"])
v2_inc.fingerprint == full_rebuild.fingerprint #=> true
v2_inc.result.build_stats
#=> {:mode=>:incremental, :occurrences_considered=>8,
#    :changed_occurrence_ids=>[...], :repository_statements_scanned=>0}
```

## Requirement traceability

| Prompt requirement | Implementation / evidence |
| --- | --- |
| 不沿用 `RDF::Literal` 普通数值比较 | `ValueKey`; probe A asserts ordinary `Decimal<=>Double` returns 0 while exact keys differ |
| 整数/定点按精确数学值，double 按确切二进制值，共同口径 | `ValueKey.exact_rational_from_lexical` / `Float#to_r`; `spec/reconciliation/value_key_spec.rb` |
| `9007199254740992` 整数、`9007199254740993` 定点、确切值 `2^53` 的 double 落两组，double 与整数同组 | verify A + pack v1 groups (`O-1001`/`O-1003`/`O-4002` 同组; `O-1002`/`O-4001`/`O-4003` 另组) |
| 正负零可同组 | `ValueKey` zero normalization; `O-1004`(-0.0 double) 与 `O-1005`(0 integer) 同组 |
| 原 term、named graph、原发生号保留 | `Occurrence` immutable value object; `ValueGroup#members`; every result row carries `to_h` with term lexical/datatype/graph/id |
| 包含和排除图组的对账查口 | `GraphRegistry` classifications; `ReconciliationResult#included_groups` / `#excluded_entries`; `Report#included` / `#excluded`; `bin/reconcile report` |
| 已发报告旧版本与后来撤销版本 | `ReportService` versioned frozen `Report`; `Ledger#snapshot(seq)`; verify B replays v1 at its sequence and checks `service.version(...,1)` unchanged |
| 双来源同图相同语句，仓内一个声明、审计两个原号 | `CrossCheck#shared_statements`; pack baseline 171 quads / 172 occurrences; `O-2001`+`O-2002` share one physical quad |
| 只撤一个 + 另一来源新图补交同样 statement | verify B: revoke `O-2001`; `O-2003` in `G_NEW` with `makeup_of`; `RepositorySync` writes the new quad |
| 按两份报告图组查，旧值不动 | v1 graph group `gg-raw` frozen with both ids; v2 groups `gg-raw+gg-new` |
| 新版只有真正没被撤的原发生给当前图；原图字面还在不得误报两笔 | v2 group ids `O-2002`+`O-2003`; `by_graph[G_OLD][:included] == ["O-2002"]`; revoked `O-2001` in excluded; literal still present (`revoked_still_present`) |
| 同一原号发布时修订类型并从入选范围移到不入选范围；组数、当班证据、每个图真实原 term 一致 | verify C / `scenario_spec`: `O-4001` decimal→double under `fixed_point` policy gets `:datatype_out_of_scope`; common-basis view merges it with integer `2^53`; revision history + report JSON evidence; `RepositorySync.replace_term!` rewrites the graph and the read-back term `eql?` the current term |
| 两种入件顺序 | reversed-record import fingerprints equal (verify D, `ledger_spec`, `scenario_spec`) |
| 分段汇总 | `ReconciliationResult#segment_summary` / `by_graph`; per-segment ledgers sum to the whole; segment-by-segment ingestion matches |
| 重复撤回对照 | `Ledger#revoke` idempotent (`changed=false`, one event); second revocation leaves fingerprint stable; pack `O-6010` and probe id checks |
| 补一批只改极少数原号的现实档；新版本无需逐条重扫全部图 | `data/reconciliation/` 172 occurrences / 10 graph files; `delta-v2.json` changes 8 ids; `publish_delta` fingerprint equals full rebuild, `occurrences_considered=8`, `repository_statements_scanned=0`; 3000-row scale proof touches 5 |

## Data pack

See [`../../data/reconciliation/README.md`](../../data/reconciliation/README.md).
Regenerate with:

```sh
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby examples/reconciliation/generate_fixture.rb
```
