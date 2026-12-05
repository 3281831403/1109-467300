# Coarse-grid D8 co-design

A work order gives the fine-grid flow directions, the coarse/fine cell
correspondence, an inclusive **integer elevation range** for every coarse
cell, and the previous issue's full elevation + arrow table on the same coarse
cells. This package produces **one integer elevation surface** and a
**directly readable coarse arrow table** such that running the unmodified
`pysheds.Grid.flowdir` (ordinary `d8` routing) on the delivered DEM reads back
exactly the handed-over arrows.

## Guarantees

- **Exact read-back.** The delivered DEM is passed to pysheds with the work
  order's actual pixel width/height, mask and dirmap; every delivered `dir`
  arrow equals the slot pysheds itself computes (`coarse_d8/pysheds_io.py`).
- **Fine edges only.** A coarse arrow may only traverse a neighbor edge that
  genuinely carried fine-grid flow (`fine_edges`) and lands inside the mask.
  Masked/outside cells never take part in a slope comparison.
- **Library tie rule preserved.** `np.argmax` over the eight slopes, in dirmap
  order, decides equal-slope ties. An earlier dirmap slot must therefore be
  beaten strictly; the solver never substitutes a different same-slope
  neighbor.
- **One elevation per cell.** Each cell owns a single integer variable, so the
  same value explains both its incoming and its outgoing edge. There is no way
  to present two height receipts for one cell.
- **Signed routes.** Each signed inlet walks its arrows through the
  monitoring stations in registration order, never enters a forbidden cell,
  and terminates at the named exit.
- **NONE cells.** A cell signed `none` has no strictly lower in-mask
  neighbor, so pysheds labels it a flat/pit rather than assigning a direction.
- **Preference order.** Among feasible deliveries the solver first minimizes
  the number of cells whose arrow differs from the previous issue, then the
  sum of absolute elevation changes.

When the signed arrows cannot all be realized at once, the work order is
**rejected** (never relaxed) with diagnostics down to the original cells and
ranges. Acyclicity or "everything can reach the exit" cannot mask such a
contradiction: the underlying MILP is infeasible.

## The headline stalemate

Three adjacent in-mask cells 甲 → 乙 → 出口; both ends are fixed at elevation
2 and 乙 may only take 1, 2, or 3.

- At 乙 = 1, pysheds produces 甲 → 乙 (2 → 1), but 乙 → 出口 would be uphill,
  so 乙 becomes a pit.
- At 乙 = 3, pysheds produces 乙 → 出口 (3 → 2), but 甲 (2) no longer has a
  lower neighbor, so 甲 → 乙 disappears.

Each arrow is feasible on its own; there is **no single middle elevation**
that supports both. `workorders/stalemate.json` is rejected with a diagnostic
naming cell 乙 and the two edges that cannot share one height receipt.

## Work order format

See `workorders/*.json`; cell references are `"row,col"` strings.

```json
{
  "name": "...",
  "shape": [rows, cols],
  "dirmap": [64, 128, 1, 2, 4, 8, 16, 32],
  "pixel_size": {"dx": 30.0, "dy": 40.0},
  "mask": [[0, 1], ...],
  "ranges": {"r,c": [lo, hi]},
  "fixed": {"r,c": elevation},
  "arrows": {"r,c": {"kind": "dir", "slot": 2},
             "r,c": {"kind": "out"},
             "r,c": {"kind": "none"}},
  "fine_edges": [["r,c", slot]],
  "forbidden": ["r,c"],
  "routes": [["inlet", "station", ..., "exit"]],
  "previous": {"elevations": {"r,c": h},
               "arrows": {"r,c": {"kind": "dir", "slot": 2}}}
}
```

Cells without an explicit `arrows` entry choose among their `fine_edges` (or no
direction); cells with no fine edge at all are reported with whatever arrow
pysheds itself produces.

## Usage

```bash
python -m coarse_d8.run workorders/routed_feasible.json --outdir deliveries
python -m pytest tests/test_coarse_d8.py
```

The MILP is solved with `scipy.optimize.milp` (HiGHS); no extra solver is
required beyond the packages already used by pysheds.
