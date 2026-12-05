"""JSON work-order I/O and deliverable writing.

Work-order schema (all cell references are ``"row,col"`` strings)::

  {
    "name": "...",
    "shape": [rows, cols],
    "dirmap": [64, 128, 1, 2, 4, 8, 16, 32],
    "pixel_size": {"dx": 30.0, "dy": 30.0},
    "nodata": -9999,
    "mask": [[0, 1, ...], ...],                 # omit for all-inside
    "ranges": {"r,c": [lo, hi]},
    "fixed":  {"r,c": elevation},               # pins a cell to one value
    "arrows": {"r,c": {"kind": "dir", "slot": k},
               "r,c": {"kind": "out"},
               "r,c": {"kind": "none"}},
    "fine_edges": [["r,c", slot]],              # edges seen on the fine grid
    "forbidden": ["r,c"],
    "routes": [["entry", "station", ..., "exit"]],
    "previous": {"elevations": {"r,c": h},
                 "arrows": {"r,c": {"kind": "dir", "slot": k}}}
  }
"""

import json

import numpy as np

from .model import Arrow, WorkOrder, DIR, OUT, NONE


def _cell(ref, cols):
    if isinstance(ref, str):
        r, c = (int(x) for x in ref.split(","))
    else:
        r, c = ref
    return r * cols + c


def _arrow(spec):
    kind = spec["kind"].lower()
    if kind == DIR:
        return Arrow(DIR, int(spec["slot"]))
    if kind == OUT:
        return Arrow(OUT)
    if kind == NONE:
        return Arrow(NONE)
    raise ValueError(f"unknown arrow kind {spec['kind']}")


def load_work_order(path):
    with open(path) as fh:
        doc = json.load(fh)
    rows, cols = doc["shape"]
    shape = (int(rows), int(cols))
    mask = np.asarray(doc.get("mask", np.ones(shape, dtype=int)), dtype=bool)

    def cell(ref):
        return _cell(ref, cols)

    bounds = {cell(k): (int(v[0]), int(v[1])) for k, v in doc["ranges"].items()}
    fixed = {cell(k): int(v) for k, v in doc.get("fixed", {}).items()}
    arrows = {cell(k): _arrow(v) for k, v in doc.get("arrows", {}).items()}
    fine_edges = {(cell(ref), int(slot)) for ref, slot in doc.get("fine_edges", [])}
    forbidden = {cell(ref) for ref in doc.get("forbidden", [])}
    routes = [[cell(ref) for ref in route] for route in doc.get("routes", [])]
    prev = doc.get("previous", {})
    prev_elev = {cell(k): int(v) for k, v in prev.get("elevations", {}).items()}
    prev_arrow = {cell(k): _arrow(v) for k, v in prev.get("arrows", {}).items()}
    pixel = doc.get("pixel_size", {"dx": 1.0, "dy": 1.0})
    return WorkOrder(
        name=doc.get("name", path),
        shape=shape,
        dirmap=tuple(int(x) for x in doc["dirmap"]),
        dx=float(pixel["dx"]),
        dy=float(pixel["dy"]),
        mask=mask,
        bounds=bounds,
        fixed=fixed,
        arrows=arrows,
        fine_edges=fine_edges,
        forbidden=forbidden,
        routes=routes,
        prev_elev=prev_elev,
        prev_arrow=prev_arrow,
        nodata=int(doc.get("nodata", -9999)),
    )


def _ref(cell, wo):
    r, c = wo.rc(cell)
    return f"{r},{c}"


def write_deliverable(path, wo, result, verification):
    """Write one elevation table and one directly readable arrow table."""
    rows, cols = wo.shape
    elev_grid = [[None] * cols for _ in range(rows)]
    arrow_grid = [[None] * cols for _ in range(rows)]
    for cell in wo.cells():
        r, c = wo.rc(cell)
        elev_grid[r][c] = result.elevations[cell]
        arrow = result.arrows.get(cell)
        if arrow is None:
            continue
        if arrow.kind == DIR:
            arrow_grid[r][c] = {"kind": DIR, "slot": arrow.direction,
                                "code": wo.dirmap[arrow.direction]}
        elif arrow.kind == OUT:
            arrow_grid[r][c] = {"kind": OUT}
        elif arrow.kind == NONE:
            arrow_grid[r][c] = {"kind": NONE}
        else:
            # AUTO markers must be materialized from the pysheds read-back
            # (see pysheds_io.materialize_auto) before writing a deliverable
            slot = verification["slots"].get(cell)
            arrow_grid[r][c] = (
                {"kind": DIR, "slot": slot, "code": wo.dirmap[slot]}
                if slot is not None else {"kind": NONE})

    doc = {
        "work_order": wo.name,
        "feasible": result.feasible,
        "changed_arrow_count": result.changed_arrow_count,
        "total_abs_elevation_change": result.total_abs_elev_change,
        "dirmap": list(wo.dirmap),
        "pixel_size": {"dx": wo.dx, "dy": wo.dy},
        "elevations": elev_grid,
        "arrows": arrow_grid,
        "readback_slots": {
            _ref(cell, wo): slot for cell, slot in verification["slots"].items()
        },
        "route_walks": [
            {"route": [_ref(c, wo) for c in rep["route"]],
             "path": [_ref(c, wo) for c in rep["path"]],
             "ok": rep["ok"], "reason": rep["reason"]}
            for rep in verification["routes"]
        ],
        "issues": verification["issues"],
        "diagnostics": result.diagnostics,
    }
    with open(path, "w") as fh:
        json.dump(doc, fh, indent=2)
    return doc


def write_rejection(path, wo, diagnostics):
    doc = {
        "work_order": wo.name,
        "feasible": False,
        "diagnostics": diagnostics,
    }
    with open(path, "w") as fh:
        json.dump(doc, fh, indent=2)
    return doc
