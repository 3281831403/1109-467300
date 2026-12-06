# Pressure Audit — GSB1109-PERSONAL-62782

Creek-based reconciliation toolkit for the “两版压力盘点表 / 两个同叫『实际』的列 /
原列编号延续” task. Creek (`lib/creek`, pinned at the workspace snapshot
`efec984`, Creek 2.6.3) is the mandated read path for real worksheets and cells;
the OOXML layer (`rubyzip` + `nokogiri`) only recovers what Creek does not
expose: formula text (`<f>`) and workbook defined names (global +
sheet-local).

## Layout

- `lib/pressure_audit.rb` — `BookModel` (Creek rows + OOXML cells/shared strings/
  defined names), `Evaluator` (SUM-only formulas, cell/range refs, local-first
  then global names, original-range overrides, legal edits), `MissingPolicy`
  (blank positions + allowed ranges from the old signed form),
  `ReferenceGraph` (formula/name inbound references), `RefParser`.
- `bin/audit.rb PACKAGE_DIR` — generic inventory + formula recompute + signature
  scan (every 『实际』 header with code neighbors, 停用 markers, defined names,
  reference hints). Writes `output/audit-report.json` and `.md`.
- `bin/resolve.rb PACKAGE_DIR RULES.json` — rules-driven dispatch search over
  the two candidate original-column assignments, before/after the legal cell
  corrections; reports the unique survivor or the two residual interpretations;
  also audits the relocated name and the unused column. Exit `0` = one survivor,
  `2` = none, `3` = two or more (residual ambiguity).
- `examples/build_case.rb` — generates the small real XLSX case in
  `case/pressure_case/` (3 workbooks exercising every clause of the prompt).
- `examples/run_demo.rb` — full end-to-end audit of that case with 11 hard
  self-checks (exits non-zero on any failure); writes
  `case/demo-output/audit-report.json` and `run-log.txt`.
- `examples/rules.demo.json` — rules file for `bin/resolve.rb` on the demo case.
- `REPORT.md` — the Chinese deliverable report (method, results, two
  recomputable interpretations, real-package runbook, recovery recommendation).

## Run the verified small case

From the workspace root (the Bash environment already exports `GEM_HOME` to
`.gems/ruby/4.0.0`):

```bash
ruby pressure_audit/examples/build_case.rb
ruby -Ilib -Ipressure_audit/lib pressure_audit/examples/run_demo.rb
ruby pressure_audit/bin/audit.rb pressure_audit/case/pressure_case
ruby pressure_audit/bin/resolve.rb pressure_audit/case/pressure_case \
  pressure_audit/examples/rules.demo.json \
  --out pressure_audit/case/demo-output/resolve-report.json
```

`run_demo.rb` ends with `ALL SELF-CHECKS PASSED` and exit 0. The small case is
a *constructed miniature* of the task scenario; its numbers are not the real
business values.

## Run on the real GSB1109-PERSONAL-62782 package

The agent sandbox for this run denies reads outside the workspace (see
`REPORT.md` §0), so the real workbooks must be placed inside the workspace by
the operator/reviewer (or a future run with access):

```bash
mkdir -p pressure_audit/inputs
# copy the real task workbooks (真正工作簿、公式册、旧签单/值班抄表、已签月报、两张视图)
cp /path/to/GSB1109-PERSONAL-62782/<package>/*.xlsx pressure_audit/inputs/

ruby pressure_audit/bin/audit.rb pressure_audit/inputs
# inspect output/audit-report.json: 『实际』 header coords, code neighbors,
# formula recompute mismatches, local/global name targets, 停用 rows.
# transcribe the old signed-form anchors + two legal correction cells into
# pressure_audit/inputs/rules.json (copy examples/rules.demo.json as the schema)
ruby pressure_audit/bin/resolve.rb pressure_audit/inputs pressure_audit/inputs/rules.json \
  --out pressure_audit/output/resolve-report.json
```

The resolver emits the precise change list (`book/sheet/coord/kind/from/to`)
for the surviving dispatch and, on exit 3, keeps both recomputable historical
interpretations instead of guessing.
