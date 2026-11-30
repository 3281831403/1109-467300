# Manifest — GSB1109-PERSONAL-41815

Caller read parameters, for every piece and for the whole volume:

```python
ConfigParser(strict=True, interpolation=ExtendedInterpolation())
# optionxform: default str.lower
```

Pieces are parsed by one and the same parser object, in the order below.

## Core sample (task text, `[pump]`)

Volume: `core/source.ini` (6 lines).

| Handover | Piece | Original lines | Added line | Readings after this handover |
|---|---|---|---|---|
| 1 | `core/piece-01.ini` | 1 `[pump]`, 2 `Path = in`, 3 `    north` | — | `pump.path = "in\nnorth"` |
| 2 | `core/piece-02.ini` | 4 `path = retry`, 5 `    east`, 6 `archive = ${pump:path}` | `[pump]` (copy of line 1) | `pump.path = "retry\neast"`, `pump.archive = "retry\neast"` |

- Cut: before original line 4, i.e. before the second `path`.
- The whole volume as one piece fails with
  `DuplicateOptionError ... [line 4]: option 'path' in section 'pump' already exists`,
  so **2 is the minimum**.
- `archive` resolves to the same value as `pump.path`, as required.

## Extended sample (comments, blank line, other section)

Volume: `extended/source.ini` (15 lines). It adds `[dock]`, a leading comment, a
blank line before `[pump]`, and `[log] source = ${dock:path}`.

| Handover | Piece | Original lines | Added line | Readings after this handover |
|---|---|---|---|---|
| 1 | `extended/piece-01.ini` | 1-9 (comments, `[dock]`, blank line, `[pump]` up to `north`) | — | `dock.path = "west\nberth"`, `pump.path = "in\nnorth"` |
| 2 | `extended/piece-02.ini` | 10-15 (second `path` through `[log]`) | `[pump]` (copy of line 7) | `pump.path = "retry\neast"`, `pump.archive = "retry\neast"`, `dock.path = "west\nberth"`, `log.source = "west\nberth"` |

- Same cut rule: before original line 10 (second `path`); **minimum 2**.
- The reference to the other original section (`log.source = ${dock:path}`)
  is still resolvable through the same parser object because `[dock]` was
  delivered in piece 1. Without piece 1, `log.source` raises
  `InterpolationMissingOptionError: ... 'dock:path' ...`, which is why piece 2
  must not be handed over alone.

## Rejected cut (before `north`)

`cuts.json` has the exact exceptions; in short, cutting before `north`
(original line 3) fails either way:

| Variant | Piece 1 reads | Piece 2 |
|---|---|---|
| no added header | `pump.path = "in"` (missing `north`) | `MissingSectionHeaderError` on `    north` |
| added `[pump]` | `pump.path = "in"` (missing `north`) | `ParsingError` on `    north` |

So the first handover never delivers `"in\nnorth"`; only the cut before the
second `path` meets both the cut list and the required readings. There is no
held-back section/line/value to escalate beyond these failures.
