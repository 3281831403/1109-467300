# Placement audit (`placement/`)

Archive-side check that the flower pieces can be laid on one backing without
exceeding any cell's needle tolerance. It is built entirely on the local
`pyembroidery` and uses only the small sample pieces in `sample/`.

## What counts as a needle

The quality limit is the number of physical holes in a cell, not path crossings.

- Only `STITCH`, `SEW_TO` and `NEEDLE_AT` punch the backing (`ACTUAL_COMMANDS`).
- `JUMP` and `TRIM` move the frame and are reported separately as non-holes.
- Commands after the first `END` are debug data and are ignored.
- A backing cell is the half-open unit square
  `[floor(x), floor(x)+1) x [floor(y), floor(y)+1)`. A needle on a right
  boundary enters the cell to its right; a needle on a negative grid line
  starts the cell on that line.

## Placement model

Each piece has work-order approved placements, each a quarter-turn count
(0..3, rotation about the origin, integer-preserving) plus an integer
translation `(dx, dy)`. Every original command of a piece is transformed with
that piece's own placement. The finished base embroidery is fixed and its
needles are always counted.

`WorkOrder.solve` enumerates every placement combination, checks all pieces
together against the fixed base and the cell limits, and selects the feasible
set with the smallest total translation Manhattan length; ties resolve by the
work-order placement order of each piece. With no legal full set it returns the
least-bad combination plus a pressure report.

## Outputs

`write_audit_record` writes one JSON file. Its `stitches`, `threadlist` and
`extras` block is a normal pyembroidery document, so `pyembroidery.read` opens
it through the original read port; the `placement_audit` block adds:

- `placements` — chosen turn/shift per piece, with Manhattan length and order;
- `max_needle_count` / `max_cells` — heaviest cell count;
- `cell_counts`, `cell_limits`, `violations` — counts, tolerances and over-limit check;
- `reverse_lookup` — for each cell, the original piece, command index and needle number;
- `duplicates` — every repeated drop listed individually;
- `ignored_movements` — JUMP/TRIM records explicitly marked as non-holes;
- `pressure_report` — pressured real cells and their actual needles when infeasible.

## Run

```sh
.venv/bin/python -m placement.sample      # build sources, solve, write sample/placement_audit.json
.venv/bin/python -m pytest test/test_placement.py
```
