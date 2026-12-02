# edn_format #

Implements the [EDN format](https://github.com/edn-format/edn) in Python.

All features of EDN are implemented, including custom tagged elements.

![Build Status](https://github.com/swaroopch/edn_format/workflows/build/badge.svg)
[![PyPI version](https://img.shields.io/pypi/v/edn_format.svg)](https://pypi.org/project/edn_format/)

## Installation ##

    pip install edn_format

## Usage ##

```pycon
>>> import edn_format
>>> edn_format.dumps({1, 2, 3})
'#{1 2 3}'
>>> edn_format.loads("[1 true nil]")
[1, True, None]
>>> edn_format.loads_all("1 2 3 4")
[1, 2, 3, 4]
```


In general, `edn_format.loads(edn_format.dumps(obj)) == obj`. If this is
false, it may be a bug.

See `tests.py` for full details.

## Confirmation-provenance inspection tables ##

EDN submissions can carry confirmation marks in `^` metadata outside a
value, e.g. `^{:checked true} [...]`. `MetadataValue` equality is
transparent (it compares the wrapped value only), so a plain
value-to-table conversion collapses two equal readings into one credential
even when the instrument applied different confirmation histories.

`edn_format.inspection` builds an inspection table that keeps the
confirmation source for every reading. The convention it implements:

- metadata on a container gives a default `:checked` to every entry below;
- entry- or value-level metadata overrides the default;
- an explicit `:checked nil` retracts the inherited default (the reading
  goes to re-inspection, verdict `recheck`);
- a metadata map that omits `:checked` keeps inheriting the chain;
- with several `^` layers stacked on one value, the declaration closest to
  the bare value wins.

Resolution walks the parsed tree only, so compact and pretty-printed
submissions yield identical verdicts and structural source locations. The
legacy `loads`/`dumps` metadata structure is unchanged.

The bundled narrative fixture `fixtures/confirmation_submission.edn`
covers a container default, an entry-level `^{:checked nil}` retraction on
two equal `101.30` readings, a leaf-level verified `pressure` that stamps
only its own column, and a twice-nested metadata declaration.

```pycon
>>> from edn_format import build_default_table
>>> table = build_default_table()
>>> len(table.records)
3
>>> table.query(record_id="OBS-001", field="pressure").verdict
'confirmed'
>>> table.query(record_id="OBS-001", field="temperature").verdict
'recheck'
>>> resolution = table.query(record_id="OBS-001", field="temperature")
>>> resolution.source.path_text
'$[0]'
>>> resolution.source.declared is None
True
>>> table.query(record_id="OBS-002", field="pressure").source.path_text
'$'
```

Each `CheckResolution` exposes `verdict` (`confirmed`/`recheck`/
`rejected`/`unmarked`), the effective `checked` value, the winning
`MetaSite` (`path`, `path_text`, stacked `layer`, `metadata`, `role`), and
the full audit `chain`. Table exports: `to_markdown()` (long provenance
table), `to_wide_markdown()`, `to_csv()`, and `to_dict()` (JSON-ready).

Command line:

```bash
python -m edn_format.inspection --format markdown
python -m edn_format.inspection fixtures/confirmation_submission.edn --format csv
python -m edn_format.inspection --query OBS-001:pressure
python -m edn_format.inspection --query 1:temperature
```

Rendered examples live at `fixtures/inspection_table.md` and
`fixtures/inspection_table.csv`; the behavior is covered by
`test_inspection.py`.

## Contributors ##

Special thanks to the following contributors for making this library
usable:

- [@bfontaine](https://github.com/bfontaine)
- [@marianoguerra](https://github.com/marianoguerra)
- [@bitemyapp](https://github.com/bitemyapp)
- [@jashugan](https://github.com/jashugan)
- [@exilef](https://github.com/exilef)

## FAQ ##

### Why immutable list & dict? ###

IIRC, it was related to https://github.com/edn-format/edn#rationale :

> edn will yield distinct object identities when read, unless a reader implementation goes out of its way to make such a promise. Thus **the resulting values should be considered immutable**, and a reader implementation should yield values that ensure this, to the extent possible.
