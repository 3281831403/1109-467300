# JSON Parameter Archive (`f90nml.jsonarchive`)

The calibration bench stores parameters read by `f90nml` as ordinary JSON so
that two environments can query the same parameter file, and can later export
the archive back to a native Fortran namelist for the original program.

The implementation is the stdlib-only module `f90nml/jsonarchive.py`.  The
acceptance harness is `verify_json_archive.py` (repository root) and the
unittest coverage is `tests/test_jsonarchive.py`.

## Archive format

A document is a JSON object with the marker `"schema": "f90nml-param-archive"`,
`"format_version": 1`, a `groups` object, and a `pending` list of
pending-evidence records:

```json
{
  "schema": "f90nml-param-archive",
  "format_version": 1,
  "source": {"kind": "f90nml-namelist", "file": "calib_stations.nml"},
  "groups": {
    "calib": {
      "start_index": {"station": [0], "cube": [-1, 0]},
      "positional": [],
      "sliced_attrs": {},
      "entries": { "...": "..." }
    }
  },
  "pending": []
}
```

Every value is an ordinary JSON value (object, array, string, number,
boolean, `null`).  Types that JSON cannot express directly use small tagged
envelopes with the reserved `"@arc"` key (Fortran names cannot contain `@`):

- Complex scalar: `{"@arc": "complex", "re": 1.0, "im": 0.0}`.
- Array, sparse and multi-dimensional, keyed by **physical** index tuples in
  namelist source-axis order:

  ```json
  {"@arc": "array", "rank": 2, "start": [-1, 0], "extent": [3, 3],
   "cells": [{"i": [-1, 0], "v": {"@arc": "complex", "re": 1.0, "im": 2.0}}]}
  ```

  Grid positions covered by `start`/`extent` but absent from `cells` are
  unassigned (null) cells.  A `start` component of `null` records an unknown
  lower bound; cell components then use zero-based offsets.
- Derived type: `{"@arc": "derived", "fields": {"response": <node>}}`, with
  optional `start_index` / `positional` / `sliced_attrs` metadata when the
  derived scope itself carries indexed or slice assignments.

This representation removes the ambiguity of a bare `[1.0, 0.0]`: a tagged
complex node is `(1+0i)`, while a tagged array node is the real two-cell
array `[1.0, 0.0]`.  Arrays of derived types are ordinary rank-1 array nodes
whose cells are derived nodes; a missing station (e.g. station 1 between
stations 0 and 2) is simply an absent cell, not a zero-filled record.

## Python API

```python
import f90nml
import f90nml.jsonarchive as ja

# Namelist (from a .nml file or f90nml.reads) -> new archive document
nml = f90nml.read("calib_stations.nml")
doc = ja.nml_to_archive(nml, source={"kind": "f90nml-file"})
ja.dump_archive(doc, "calib_archive.json")

# Query
arc = ja.ParamArchive.load("calib_archive.json")
arc.groups                                  # ["calib"]
arc.start_index("calib", "station")         # [0]
arc.cell("calib", "station", 0)["response"]   # (1+0j)
arc.cell("calib", "station", 2)["response"]     # [1.0, 0.0]
arc.cell("calib", "station", 1)            # KeyError: station 1 unrecorded
arc.cells("calib", "cube")                  # [((-1, 0), (1+2j)), ...]

# Back to the native namelist world
nml_back = arc.to_nml()                     # f90nml.Namelist
nml_back.write("calib_f90nml_writer.nml", force=True)
arc.write_nml("calib_roundtrip.nml")        # explicit-cell Fortran text
```

`archive_to_nml(doc)` reconstructs the f90nml object model with
`start_index` restored, so all of f90nml's writer/patch/CLI workflows remain
available.  `emit_namelist(doc)` / `ParamArchive.write_nml` additionally
emit deterministic explicit assignments; dense rank-1 arrays are rendered as
one plain or `lo:hi` assignment (the form f90nml parses most robustly), and
sparse/multidimensional arrays as one indexed line per assigned cell.

## Legacy archives and migration

Two older product batches are recognized automatically by
`ja.detect_dialect(obj)`:

- `"plain"`: ordinary nested JSON dictionaries/lists (zero-based positions).
  Lists become array nodes with `start: [0, ...]`; nested objects become
  derived nodes.
- `"marked"`: `Namelist.todict(complex_tuple=True)` output — complex values
  are `[re, im]` pairs with variable-level `_complex` markers at the owning
  scope, plus `_start_index` physical bases and optional `_positional` /
  `_sliced_attrs` metadata.  Markers are honored at every scope, including
  inside arrays of derived types and nested multidimensional complex trees.
- `"archive"`: a document already in the new format (passed through).

```python
legacy = json.load(open("legacy_todict_marked.json"))
archive = ja.migrate_legacy(legacy)          # new-format doc + pending list
ja.dump_archive(archive, "migrated.json")
```

**Pending evidence (待补证).**  In the marked pair dialect, a bare two-number
list such as `[1, 0]` is ambiguous between a complex scalar `(1, 0)` and a
real two-cell array.  It is migrated directly when evidence proves the
reading: a `_complex` marker at its scope (complex), or concrete
`_start_index` physical bounds (indexed real array).  If the entry is a
bare pair in a scope that uses `_complex` markers but has neither marker nor
physical-index evidence for that entry, it is recorded in `pending` with its
path, raw value, candidate readings and reason; the rest of the archive is
migrated unchanged.

Evidence can then be supplied:

```python
# Re-migrate with a decision keyed by dotted path or variable name
resolved = ja.migrate_legacy(legacy,
                             decisions={"bench_q.mystery": "complex"})
# or promote one pending record on an existing archive
ja.resolve_pending(archive, "P001", "real_array")
```

The migration of the repository's own `tests/types.json` is fully clean;
`tests/vector.json` migrates all marked/indexed items while its two unmarked
two-element merge pairs (`v_implicit_merge`, `v_explicit_merge`) are listed
as pending, demonstrating the conservative rule on a real archive.

## Command line

```bash
python -m f90nml.jsonarchive pack   input.nml archive.json [--label L]
python -m f90nml.jsonarchive unpack archive.json output.nml
python -m f90nml.jsonarchive migrate legacy.json new.json \
    [--pending pending.json] [--decision path=complex|real_array]
python -m f90nml.jsonarchive info   archive.json [-g group] [-v var] \
    [--index -1,0]
python -m f90nml.jsonarchive pending archive.json
```

`--index` accepts a physical tuple; the natural `--index -1,0` form is
normalized automatically.

## Verification

```bash
.venv/bin/python verify_json_archive.py     # 37 acceptance checks
.venv/bin/python -m unittest tests.test_jsonarchive -v
.venv/bin/python -m unittest discover -s tests   # full upstream + new suite
```

The harness regenerates every file under `deliverables/` and writes
`deliverables/verification_report.json`.
