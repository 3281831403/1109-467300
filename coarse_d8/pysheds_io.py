"""Faithful pysheds read-back and route verification.

The delivered DEM is handed to an unmodified ``pysheds.Grid.flowdir`` using the
work order's actual pixel width/height, mask and dirmap. Nothing here re-derives
a direction: the library's own D8 output is the source of truth. A one-cell
nodata ring is added around the work-order raster because pysheds never assigns
directions to the raster boundary (``_inside_indices``); the ring matches the
work-order mask, whose cells never sit on the outer edge.
"""

import numpy as np
import pyproj
from affine import Affine

from pysheds.grid import Grid, _pyproj_init
from .model import Arrow, DIR, NONE, AUTO


def materialize_auto(wo, result, slots):
    """Replace AUTO markers (no fine edge) with the arrow pysheds produced."""
    for cell, arrow in list(result.arrows.items()):
        if arrow.kind == AUTO:
            slot = slots.get(cell)
            result.arrows[cell] = Arrow(DIR, slot) if slot is not None else Arrow(NONE)
    return result


def _slot_to_code(dirmap):
    return {k: code for k, code in enumerate(dirmap)}


def build_grid(wo, elevations):
    rows, cols = wo.shape
    padded = np.full((rows + 2, cols + 2), wo.nodata, dtype=np.float64)
    for cell, h in elevations.items():
        r, c = wo.rc(cell)
        padded[r + 1, c + 1] = h
    # cells outside the work-order mask stay nodata
    for cell in range(rows * cols):
        if not wo.mask.flat[cell]:
            r, c = wo.rc(cell)
            padded[r + 1, c + 1] = wo.nodata
    affine = Affine(wo.dx, 0.0, 0.0, 0.0, -abs(wo.dy), (rows + 2) * abs(wo.dy))
    grid = Grid()
    grid.add_gridded_data(padded, "dem", affine=affine, shape=padded.shape,
                          nodata=wo.nodata, crs=pyproj.Proj(_pyproj_init))
    return grid


def readback_flowdir(wo, elevations):
    """Run pysheds D8 on the delivered DEM.

    Returns ``(slots, raw)`` where ``slots`` maps each DIR cell to the dirmap
    slot pysheds actually produces (or None for pits/flats/nodata), and ``raw``
    is the library's flow-direction raster in the padded frame.
    """
    grid = build_grid(wo, elevations)
    fdir = grid.flowdir("dem", nodata_in=wo.nodata, nodata_out=wo.nodata,
                        pits=-1, flats=-1, dirmap=tuple(wo.dirmap),
                        inplace=False, ignore_metadata=True)
    code_to_slot = {code: k for k, code in enumerate(wo.dirmap)}
    slots = {}
    for cell in wo.cells():
        r, c = wo.rc(cell)
        value = int(fdir[r + 1, c + 1])
        slots[cell] = code_to_slot.get(value)      # None if pit/flat/nodata
    return slots, np.asarray(fdir)


def walk_routes(wo, slots):
    """Follow the pysheds arrows from each signed inlet to its exit."""
    reports = []
    for route_idx, route in enumerate(wo.routes):
        entry, exit_cell = route[0], route[-1]
        stations = route[1:-1]
        path, seen, current, ok, reason = [], set(), entry, True, ""
        while True:
            if current in seen:
                ok, reason = False, f"cycle at cell {current}"
                break
            seen.add(current)
            path.append(current)
            if current in wo.forbidden:
                ok, reason = False, f"entered forbidden cell {current}"
                break
            if current == exit_cell:
                break
            slot = slots.get(current)
            if slot is None:
                ok, reason = False, f"cell {current} has no D8 direction before exit"
                break
            nxt = wo.neighbor(current, slot)
            if nxt is None:
                ok, reason = False, f"arrow from cell {current} leaves the mask"
                break
            current = nxt
            if len(path) > wo.shape[0] * wo.shape[1] + 1:
                ok, reason = False, "walk did not terminate"
                break
        if ok:
            positions = {cell: idx for idx, cell in enumerate(path)}
            ordered = [entry] + stations + [exit_cell]
            for a, b in zip(ordered[:-1], ordered[1:]):
                if positions.get(a, -1) >= positions.get(b, -1):
                    ok = False
                    reason = (f"station order violated: cell {a} is not "
                              f"reached before cell {b}")
                    break
            if path[-1] != exit_cell:
                ok, reason = False, f"walk ends at {path[-1]} not exit {exit_cell}"
        reports.append({"route": route, "path": path, "ok": ok, "reason": reason})
    return reports


def verify(wo, result):
    """Full acceptance check of a solved work order."""
    issues = []
    slots, raw = readback_flowdir(wo, result.elevations)
    materialize_auto(wo, result, slots)
    for cell, arrow in result.arrows.items():
        if arrow.kind == DIR:
            if slots.get(cell) != arrow.direction:
                issues.append(
                    f"cell {cell}: delivered slot {arrow.direction} but pysheds "
                    f"read back slot {slots.get(cell)}")
        elif arrow.kind == NONE and slots.get(cell) is not None:
            issues.append(
                f"cell {cell}: delivered NONE but pysheds assigned slot "
                f"{slots[cell]}")
        # OUT cells are path endpoints; pysheds may label them pits, which is
        # expected and is not compared
    # every elevation inside its allowed range and one value per cell
    for cell, h in result.elevations.items():
        lo, hi = wo.bounds[cell]
        if not lo <= h <= hi:
            issues.append(f"cell {cell}: elevation {h} outside range [{lo},{hi}]")
    # strict descent along every delivered arrow (single surface)
    for cell, arrow in result.arrows.items():
        if arrow.kind == DIR:
            tgt = wo.neighbor(cell, arrow.direction)
            if result.elevations[cell] <= result.elevations[tgt]:
                issues.append(
                    f"cell {cell}: arrow to {tgt} is not strictly downhill "
                    f"({result.elevations[cell]} -> {result.elevations[tgt]})")
    route_reports = walk_routes(wo, slots)
    for report in route_reports:
        if not report["ok"]:
            issues.append(f"route {report['route']}: {report['reason']}")
    return {"ok": not issues, "issues": issues, "slots": slots,
            "routes": route_reports, "raw_fdir": raw}
