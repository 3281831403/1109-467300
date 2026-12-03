# Batch Import with Ambiguous Layouts

The filling line changed firmware, but old and new batch orders share one file
shape.  A batch file starts with a header line that gives the **body byte
total** and the **record count**.  Both totals exclude the header line itself
and the line endings of the record lines.  Every body record is therefore a
fixed number of bytes (`body_bytes // record_count`).

The factory may provide several acceptable layouts for the same batch.  Each
layout declares its own column ranges, encoding, padding and raw skip
segments.  All rows of one batch must be read with the **same** layout: the
importer never assembles a formal report by taking one column from layout A
and another from layout B.

This workflow lives in :mod:`fixwidth.batch` and is exported from the
`fixwidth` package.  The legacy single-layout entry points
(:func:`fixwidth.parse_file`, :func:`fixwidth.parse_lines`,
:class:`fixwidth.DictReader`) are unchanged.

## Two-Phase Workflow

1. **Preview.** The forward-only source is read exactly once and the raw
   records are staged locally.  Every candidate layout is evaluated against
   the staged bytes.  The preview reports the values that are common to all
   currently feasible layouts, plus the divergent columns and every
   candidate's failures.
2. **Confirm.** After a later signature (stamp/approval) sheet is observed,
   its column verdicts eliminate whole candidate layouts.  A single survivor
   becomes the formal report; several survivors with different formal values
   are handed back as reviewable candidates; no survivor produces
   per-candidate failure evidence.

```python
from fixwidth import (
    CandidateLayout, Column, Signature,
    preview_batch, confirm_batch,
)

layout_a = CandidateLayout('layout-a', encoding='windows-1252', columns=[
    Column('id', 0, 4, 'int'),
    Column('qty', 4, 8, 'int'),
    Column('goods', 8, 13, 'str'),
    Column('mark', 13, 20, 'str'),
])

layout_b = CandidateLayout('layout-b', encoding='utf-8', columns=[
    Column('id', 0, 4, 'int'),
    Column('qty', 4, 7, 'int'),
    Column('label', 8, 14, 'str'),
    Column('tail', 14, 20, 'str'),
], skips=[('firmware_tag', 7, 8)])

# The source may be a path, a binary file object, or a one-shot line iterator.
preview = preview_batch('batch-order.txt', [layout_a, layout_b])

print(preview.feasible_names)   # ['layout-a', 'layout-b']
for row in preview.common_rows:  # values identical under every feasible layout
    print(row)                    # OrderedDict([('id', 1)]), ...

# Later, the approval sheet retires layout-a's goods column and the stamp
# sheet fixes the authoritative qty range [4, 8), which layout-b misses.
approval = Signature('approval', reject_columns=['goods'])
stamp = Signature('stamp', correct_ranges={'qty': (4, 8)})

resolution = preview.confirm([approval, stamp])
print(resolution.status)        # 'no_solution'
for name, failures in resolution.evidence_by_candidate.items():
    for failure in failures:
        print(name, failure.kind, failure.message)
```

The stateful :class:`~fixwidth.BatchImporter` bundles the same flow:

```python
from fixwidth import BatchImporter

importer = BatchImporter([layout_a, layout_b])
preview = importer.preview(stream)        # source consumed once and staged
report = importer.confirm(signature)     # signature observed later
```

A one-call convenience is also available:

```python
from fixwidth import import_batch

resolution = import_batch(source, [layout_a, layout_b], signatures)
```

`parse_batch`, `read_batch` and `load_batch` are aliases for
`import_batch`.

## Resolution Statuses

`confirm_batch` (or `Preview.confirm`) returns a
:class:`~fixwidth.Resolution` with one of three statuses:

| Status | Meaning | Payload |
| --- | --- | --- |
| `confirmed` | Exactly one survivor, or several survivors with identical formal values | `selected` is the chosen whole-layout report and `rows` are the formal `OrderedDict` rows |
| `ambiguous` | Several survivors with different formal column values | `candidates` holds reviewable `CandidateReport` objects; no formal rows are emitted |
| `no_solution` | No candidate survives | `evidence_by_candidate` maps each layout name to its `Failure` list |

The importer never chooses between candidates whose formal values differ.
Call `resolution.raise_if_unresolved()` to turn `ambiguous`/`no_solution`
into a :class:`~fixwidth.BatchError`.

Every :class:`~fixwidth.Failure` is structured evidence with `kind`
(`range`, `decode`, `convert`, `record-length`, `layout`, `unknown-type`,
`signature`), record/line/column location, byte range, encoding, raw hex
bytes, expected vs actual values and the declaring sheet.  Use
`CandidateReport.evidence()` or `Failure.to_dict()` for review output.

## How Signatures Adjudicate

A :class:`~fixwidth.Signature` only eliminates candidates; it never rewrites
a layout's ranges or merges columns:

* `reject_columns` lists column names (or zero-based positions) declared
  erroneous or deprecated, such as a factory "retired column" on an approval
  sheet.  A candidate defining that column is eliminated with
  `kind='signature'` evidence.  A candidate that does not define the key is
  unaffected by that declaration.
* `correct_ranges` maps a column key to the authoritative half-open
  `(start, end)` byte range (a tuple, list, `Column` or mapping).  A
  candidate whose column range differs, or which lacks the column, is
  eliminated with `expected`/`actual` evidence.
* `correct_columns` accepts full authoritative :class:`Column` specs and
  checks their ranges.

Columns not mentioned by a signature are still checked exactly as declared
by each candidate's original byte ranges: decoding, padding and conversion
run for every column of every record, and any failure becomes evidence.

Multiple sheets (for example an approval sheet and a later stamp sheet) can
be passed as a list or repeated `--signature` arguments; their verdicts are
combined.  A signature may also be supplied as a mapping or loaded from
JSON.

## Staging and the One-Pass Source

`stage_batch(source)` accepts a file path, a binary file object, or any
forward-only iterable of binary lines whose first line is the header.  It
reads the source once, parses the header, strips record line endings and
verifies:

* the number of record lines equals `record_count`;
* the sum of record lengths equals `body_bytes`;
* every record has length `record_length`.

The returned :class:`~fixwidth.StagedBatch` holds the raw records and is the
only data used by preview and confirmation, so a non-seekable or one-shot
source never needs a second read.  Pass `spool_dir` (or call
`StagedBatch.spool()`) to additionally write `batch-header.txt` and
`records/record-NNNNN.bin` files for offline review.

For records already in memory, use `stage_records(records, ...)`; header
totals are inferred when omitted.

## Layout and Signature File Formats

Candidate layouts can be built in code with :class:`~fixwidth.CandidateLayout`
and :class:`~fixwidth.Column`, or loaded with
`load_candidate_layout(path)`.  The loader accepts the legacy tab-delimited
grammar (title first, then `width<TAB>datatype<TAB>name`, negative widths
become raw skip segments) and an extended range grammar activated by an
`@ranges` directive:

```text
my-batch-layout
@name layout-a
@ranges
@encoding windows-1252
# start<TAB>end<TAB>type<TAB>name<TAB>encoding<TAB>pad
0	4	int	id
4	8	int	qty
8	13	str	goods	windows-1252
13	20	str	mark	windows-1252
```

Skip segments use a `skip` row:

```text
skip	7	8	firmware_tag
```

Signature sheets use the simple tab grammar (or JSON):

```text
approval sheet title
@name approval
reject	goods
```

```text
stamp sheet title
@name stamp
range	qty	4	8
```

`load_signature(path)` also accepts a JSON object with `name`,
`reject_columns` and `correct_ranges`.

## Command Line

The separate `pyfixwidth-batch` entry point drives the same workflow:

```bash
# Preview the values common to every feasible layout (TSV on stdout,
# diagnostics and per-candidate failures on stderr).
pyfixwidth-batch preview batch-order.txt \
  --layout layout-a.layout --layout layout-b.layout \
  --json

# Apply the later signature sheets and write the formal TSV report.
pyfixwidth-batch confirm batch-order.txt \
  --layout layout-a.layout --layout layout-b.layout \
  --signature approval.signature --signature stamp.signature
```

Exit codes: `0` confirmed (TSV rows written), `2` ambiguous candidates, `3`
no solution (evidence on stderr), `1` usage/input error.  Use `--json` for
the full structured `Preview`/`Resolution` report.  The original
`pyfixwidth` command and `python -m fixwidth` keep their single-layout
behavior.

## Worked Example

The repository ships a complete replica of the firmware-change scenario in
`example/batch/`:

* `batch-order.txt` -- header `60 3` followed by three 20-byte records;
  record 2 contains `C3 A9` on the layout boundary.
* `layout-a.layout` -- the 甲 layout reading the bytes as Windows-1252,
  splitting `C3`/`A9` across `goods` and `mark`.
* `layout-b.layout` -- the 乙 layout reading `C3 A9` as UTF-8 `é` inside one
  column, with a shifted integer range.
* `approval.signature` -- retires A's `goods` column.
* `stamp.signature` -- fixes the integer column range `[4, 8)`, rejecting
  B's shifted `[4, 7)`.

Running the preview shows the shared integer column `id = 1, 2, 3` and the
divergent text readings (`AB CÃ`/`©` under Windows-1252 versus
`AB Cé` under UTF-8).  Confirming with both sheets yields `no_solution` with
one decisive evidence item per candidate, and never produces a mixed
甲/乙 report.  The unit tests in `tests/test_batch_import.py` cover this
chain plus decode/conversion evidence, ambiguous multi-solution handling,
single-survivor confirmation, one-pass staging, spooling and the CLI.
