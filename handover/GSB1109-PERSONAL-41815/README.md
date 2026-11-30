# GSB1109-PERSONAL-41815 handover

All reads use the caller's parameters: stdlib `ConfigParser(strict=True,
interpolation=ExtendedInterpolation())`, default `optionxform` (`str.lower`), and
every piece fed to the *same* parser object in order. Reproduce with:

```bash
.venv/bin/python handover/GSB1109-PERSONAL-41815/split.py   # ConfigUpdater split
.venv/bin/python handover/GSB1109-PERSONAL-41815/verify.py  # caller-parameter check
.venv/bin/python handover/GSB1109-PERSONAL-41815/cuts.py    # rejected-cut audit
```

`split.py` parses the unreadable volume with `ConfigUpdater(strict=True)` (which,
unlike the caller's parser, keeps `Path` and `path` apart), locates the second
`path` option of `[pump]`, and cuts on the original line boundary. Each
`manifest.json` is generated from that parse, so the line numbers below are not
hand-counted.

## Result

Minimum piece count: **2**.

| Piece | Source lines | Added header | Read after this piece |
|---|---|---|---|
| `core/piece-01.ini` | `core/source.ini` lines 1-3 | none | `pump.path = 'in\nnorth'` |
| `core/piece-02.ini` | `core/source.ini` lines 4-6 | `[pump]` (line 1 repeated) | `pump.path = 'retry\neast'`, `pump.archive = 'retry\neast'` |

The cut is immediately before `core/source.ini` line 4 (`path = retry`). The
second piece starts with the original section name as a new header and then
repeats lines 4-6 verbatim, in order. No source line is moved, deleted, or
changed, and the first piece's lines 1-3 are likewise verbatim. The added
`[pump]` header is the only new line.

## Why 2 is the minimum

The whole volume cannot be one piece: `[pump]` assigns option `path` twice
(`Path` on line 2, `path` on line 4), and `optionxform=str.lower` makes them the
same key under `strict=True`:

```
DuplicateOptionError: While reading from 'source.ini' [line 4]:
option 'path' in section 'pump' already exists
```

So at least 2 pieces are needed, and 2 pieces satisfy every required reading.

## Why the cut before `north` fails

The manifest allows only "before `north`" or "before the second `path`". The
first looks safe only if keys are compared case-sensitively; with the caller's
lowercasing both spellings collide, yet the cut also removes the continuation
line that belongs to `Path`:

- **Cut before `north` (line 3), no added header:** piece 1 reads
  `pump.path = 'in'` (not `in\nnorth`), and piece 2 fails with
  `MissingSectionHeaderError` at its line 1, `'    north\n'`.
- **Cut before `north`, with `[pump]` prepended:** piece 2 then fails with
  `ParsingError`, `[line 2]: '    north\n'`, because `north` is indented and no
  option precedes it in that section. In both variants the first handover has no
  `in\nnorth` value, so the required first reading is not delivered.

Only the cut before the second `path`, with `[pump]` added to the next piece,
delivers `in\nnorth` first and `retry\neast` afterwards.

## Extended volume (comments, blank line, cross-section reference)

`extended/` keeps the same cut rule on a volume with a leading comment, a second
section, a blank line before `[pump]`, and a later `[log]` section referring to
`[dock]`:

| Piece | Source lines | Added header | Read after this piece |
|---|---|---|---|
| `extended/piece-01.ini` | `extended/source.ini` lines 1-9 | none | `dock.path = 'west\nberth'`, `pump.path = 'in\nnorth'` |
| `extended/piece-02.ini` | lines 10-15 | `[pump]` | `pump.path = 'retry\neast'`, `pump.archive = 'retry\neast'`, `dock.path = 'west\nberth'`, `log.source = 'west\nberth'` |

```bash
.venv/bin/python handover/GSB1109-PERSONAL-41815/verify.py
```

prints `after piece 2` with `log.source = 'west\nberth'`, so the reference to the
other original section still resolves through the same parser object. Read in
isolation, `extended/piece-02.ini` still resolves `pump.archive` but cannot
resolve `log.source` (`InterpolationMissingOptionError`), which is why the
`[dock]` piece must come first.

## Blocked positions

The manifest's two allowed cuts and the required readings can both be met only
by the second position; the first is not merely "no duplicate key in one piece"
but breaks the first reading, as listed above. No original section is
unreadable in that position, so no additional blocked section/line/value needs
to be reported beyond those two candidate-cut failures. `cuts.json` (produced by
`cuts.py`) records the exact exception text and values for every variant:
`core: cut before north` yields `pump.path = 'in'` and then
`MissingSectionHeaderError` or `ParsingError` on the indented `north`, while the
chosen cut yields `in\nnorth` then `retry\neast`.
