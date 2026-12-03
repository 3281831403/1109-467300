# Python API

The public API is intentionally small.

## `read_file_format(path)`

Loads a tab-delimited layout file and returns `(title, spec)`, where `spec` is
a list of `FieldInfo(width, datatype, name)` values.

```python
from fixwidth import read_file_format

title, spec = read_file_format('example/data.layout')
print(title)
```

## `parse_file(path, spec, ...)`

Opens a file in binary mode and yields parsed rows as `OrderedDict` objects.

```python
from fixwidth import parse_file, read_file_format

_, spec = read_file_format('example/data.layout')

for row in parse_file('example/data1.txt', spec=spec, type_errors='ignore'):
    print(row['employee_id'], row['salary'])
```

Important defaults:

* `encoding='ascii'`
* `type_errors='raise'`
* `skip_blank_lines=False`

## `parse_lines(lines, spec, ...)`

Parses an iterable of binary lines. This is useful for tests, streams, and
in-memory data.

```python
from io import BytesIO
from fixwidth import parse_lines

layout = [(2, 'int', 'row_id'), (5, 'str', 'name')]
rows = parse_lines(BytesIO(b'01Bob  \n02Susan\n'), layout)
print(next(rows))
```

Important defaults:

* `encoding='utf-8'`
* `type_errors='raise'`
* `skip_blank_lines=False`

## `DictReader(fileobj, fieldinfo, ...)`

Provides a `csv.DictReader`-like interface for binary file objects.

```python
import fixwidth

with open('example/data1.txt', 'rb') as fh:
    reader = fixwidth.DictReader(fh, 'example/data.layout')
    first = next(reader)
    print(first['job_title'])
```

Notes:

* `fileobj` must be opened in binary read mode.
* `fieldinfo` can be a layout path or a sequence of layout tuples.
* `line_num` increments as rows are consumed.

## `register_type(name)`

Registers a custom converter function in the global converter registry.

```python
from fixwidth import register_type

@register_type('uppercase')
def convert_uppercase(value):
    return value.strip().upper()
```

After registration, use `uppercase` in a layout just like any built-in type.

## Batch Import with Multiple Layouts

For batch orders whose firmware change leaves several plausible layouts
(each with its own ranges, encoding, padding and skip segments), use
`fixwidth.batch`. The source is read once and staged locally; the preview
exposes values shared by all feasible candidates, and a later signature sheet
confirms one whole layout or returns reviewable candidates/evidence.

```python
from fixwidth import (
    CandidateLayout, Column, Signature, BatchImporter,
    preview_batch, confirm_batch, import_batch, stage_batch,
)

layout_a = CandidateLayout('a', encoding='windows-1252', columns=[
    Column('id', 0, 4, 'int'),
    Column('qty', 4, 8, 'int'),
    Column('goods', 8, 13, 'str'),
])
layout_b = CandidateLayout('b', encoding='utf-8', columns=[
    Column('id', 0, 4, 'int'),
    Column('qty', 4, 7, 'int'),
    Column('label', 8, 14, 'str'),
], skips=[('tag', 7, 8)])

preview = preview_batch('batch-order.txt', [layout_a, layout_b])
preview.common_rows          # values identical across feasible layouts
preview.feasible_names       # layouts passing every range/decode/convert check

resolution = preview.confirm([
    Signature('approval', reject_columns=['goods']),
    Signature('stamp', correct_ranges={'qty': (4, 8)}),
])
resolution.status            # 'confirmed' | 'ambiguous' | 'no_solution'
resolution.rows              # formal rows only when 'confirmed'
resolution.candidates        # reviewable reports when 'ambiguous'
resolution.evidence_by_candidate  # Failure lists when 'no_solution'
```

Key objects:

* `parse_batch_header(line)` / `BatchHeader` -- the first line's body byte
  total and record count; the fixed record length is their quotient.
* `stage_batch(source, spool_dir=None)` / `stage_records(records)` -- one-pass
  staging with header/count/length verification; `StagedBatch` retains the
  raw records.
* `Column(name, start, end, datatype='str', encoding=None, pad=None, strip=True)`
  and `SkipSegment(name, start, end)` -- per-layout ranges. Positional forms
  `Column('name', start, end, 'int')` and `Column(start, end, 'int', 'name')`
  are accepted; legacy `(width, datatype, name)` specs work via
  `CandidateLayout.from_spec(...)`.
* `CandidateLayout(name, columns, skips, encoding='utf-8', pad=None)`
  (aliases `LayoutCandidate`, `BatchLayout`).
* `Signature(name, reject_columns=(), correct_ranges={}, correct_columns=())`
  (aliases `StampSheet`, `VerificationSheet`); also loadable from tab
  sheets or JSON with `load_signature(path)`.
* `evaluate_candidate(layout, staged)` returns a `CandidateReport` with
  `feasible`, `rows` and structured `failures`.
* `BatchImporter(layouts)` offers `preview(source)` and `confirm(signatures)`.

See [Batch Import](batch-import.md) for the full semantics, file grammars,
evidence model and CLI.
