# Contract-aware intake delivery (GSB1109)

This directory contains the optional contract-aware export added to Gyoku for
merging the two legacy supply systems' Gyoku XML records into one warehouse
dataset. The ordinary `Gyoku.xml` path is unchanged; everything here is opt-in
through `Gyoku::Intake`.

## Files

- `contracts.json` — the two exact field contracts. Each column is identified
  by the attribute `namespace_uri` + `local_name` resolved at the actual node
  and carries the new-schema `field` name, plus a `type` permission. It also
  contains the merged conflict contract and the duplicate-gate contract used
  by the fixtures.
- `scenario.rb` — the exact legacy Ruby documents from the task (parent
  `p`/`q` bindings to `urn:old`; one shared Ruby hash reused for two array
  items with `p:unit=K` via `:attributes!` and `@q:unit=C`; 甲 inherits the
  binding, 乙 rebinds `q` to `urn:new`; a prefix-less `unit` that never
  inherits the default URI; the prefix-literal-swapped second document; the
  same-identity duplicate document).
- `run.rb` — generates the real Gyoku XML deliveries and the manifests.
- `verify.rb` — independent acceptance check using REXML (the ordinary Ruby XML
  reader) on the reader-clean document and the namespace-correct reader on the
  deliberate expanded-name collision; asserts visible fields/values, pending
  positions and the preserved overridden evidence. Writes `out/verification-report.txt`.
- `out/` — generated deliverables:
  - `doc_one.xml`, `doc_two_prefix.xml`, `doc_conflict.xml`, `doc_duplicate.xml`
    — the exact XML Gyoku emitted for each Ruby document.
  - `manifest.json` — the combined batch manifest for the two upstream versions,
    queryable by node path/id and source version.
  - `manifest_document-one.json`, `manifest_document-two.json` — per-delivery
    manifests.
  - `manifest_conflict.json` — the one-column/two-identities conflict case
    (乙's column is `pending`).
  - `manifest_duplicate_rejected.json`, `manifest_duplicate_approved.json` —
    the duplicate-identity node rejection and the approved-selection resolution.
  - `verification-report.txt` — the 18-check verification report (`RESULT: OK`).

## Run

```sh
BUNDLE_GEMFILE=.gsb/Gemfile BUNDLE_PATH=.gems bundle exec ruby intake/run.rb
BUNDLE_GEMFILE=.gsb/Gemfile BUNDLE_PATH=.gems bundle exec ruby intake/verify.rb
# or: bundle exec ruby verify_intake.rb
```

The RSpec coverage for the same scenario lives in `spec/gyoku/intake_spec.rb`
(23 examples); the full suite is `bundle exec rspec`.

## Semantics implemented by `Gyoku::Intake`

1. Generate the XML with the unmodified `Gyoku.xml`; the delivered XML files
   are byte-identical to that output.
2. Read the XML and resolve every attribute identity `[namespace URI, local
   name]` from the namespace declarations in scope at its own node (including
   prefix rebinding). Prefix literals do not matter; unprefixed attributes
   resolve to no namespace and never inherit a default `xmlns`.
3. Attribute provenance is traced from the Ruby input so the `:attributes!`
   layer and the explicit `@` layer are both recorded; `@` wins per Gyoku's
   existing merge rule. Identity collisions across different prefixes bound to
   the same URI are resolved by the same layer precedence after identity
   resolution, and the overridden occurrence stays in the evidence.
4. Winning values pass through contract field mapping and type admission.
5. Same source + same identity repeated at a node at equal layer rank without
   an approved selection rejects (returns) that node.
6. Two distinct valid attributes mapped to one public column with conflicting
   values and no explicit choice mark that column `pending`; input traversal
   order never decides the value.
