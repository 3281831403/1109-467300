# Strict array-index ingestion sample

A local three-frame sample for the strict BSON ingestion gate. The outer
manifest gives the actual offset and length of each frame inside `roll.bson`;
the manifest only provides outer framing — every internal boundary and the
reported position are derived by parsing the frame bytes themselves.

## Files

- `build_sample.rb` — regenerates all artifacts deterministically.
- `roll.bson` — concatenation of the three frames (206 bytes).
- `manifest.json` — per-frame `offset`/`length`/`kind` and expected report
  fields for frame 2.
- `frame2-repaired.bson` — frame 2 rewritten with the legal contiguous keys
  `0`, `1`, `2`.
- `run_gate.rb` — runs the gate, prints the triage report and asserts every
  acceptance criterion (exits non-zero on failure).

## The three frames

- `frame-1` (document): normal sample points under `samples`
  (`[101, 202, 303, 404]`) plus an ordinary document field whose key is
  exactly `"01"`. Document keys are never checked by the array-index rule, so
  this frame is accepted.
- `frame-2` (array): the outer array has a single element at literal key
  `"0"`, which is a document containing a `values` array whose literal keys
  are `"0"`, `"02"`, `"2"`. The first violation is `"02"` at ordinal 1; the
  canonical key should be `"1"`. The strict gate routes only this frame to
  pending review, reporting array path `$[0].values`, seen `"02"`, expected
  `"1"`, and the key's byte offset (31) inside the frame (type byte at 30).
- `frame-3` (document): byte-identical to `frame-1`, but a separate manifest
  record at its own offset. It is accepted independently; an earlier
  rejection or identical content never causes a record to be dropped.

## Run

```bash
bundle exec ruby examples/strict_ingest/build_sample.rb
bundle exec ruby examples/strict_ingest/run_gate.rb
bundle exec ruby test/strict_array_index_test.rb
```

## Library API

The rule is opt-in through decoder options, on both the native C reader and
the pure-Ruby fallback:

```ruby
BSON::Document.from_bson(buffer, strict_array_indexes: true)
::Array.from_bson(buffer, strict_array_indexes: true)
BSON::ByteBuffer.new(bytes).get_array(strict: true)   # aliases: strict_indexes, strict
```

A mismatch raises `BSON::Error::ArrayIndexError` with `array_path`,
`seen_index`, `expected_index`, `position` (key offset within the frame) and
`element_position` (type-byte offset). The manifest-driven gate is
`BSON::StrictIngest::Gate#ingest(roll_bytes, manifest)`; accepted records are
in `result.accepted` and review items in `result.review`.

Normal mode (no strict option) keeps the historical behavior of reading
arrays in content order and ignoring literal keys. After repairing frame 2
to canonical keys, strict decoding and normal decoding produce identical
values.
