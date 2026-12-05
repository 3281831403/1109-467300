"""Probe roster schema, JSON loading and candidate-cell generation."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .grids import FLOW_CODES, FlowGrid, format_cell, grid_id


@dataclass(frozen=True)
class Candidate:
    row: int
    col: int
    gid: int
    x: float
    y: float
    cost: float  # displacement in the reference raster's coordinate units

    def as_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "col": self.col,
            "grid": format_cell(self.row, self.col),
            "gid": self.gid,
            "x": self.x,
            "y": self.y,
            "displacement_crs": self.cost,
        }


@dataclass
class Probe:
    id: str
    label: str
    nominal_row: int
    nominal_col: int
    range_spec: dict[str, Any]
    mask_spec: dict[str, Any] | None = None
    note: str = ""

    @property
    def nominal(self) -> tuple[int, int]:
        return (self.nominal_row, self.nominal_col)


@dataclass
class Constraint:
    id: str
    kind: str  # "flows_to" | "disjoint_upstream"
    a: str
    b: str
    versions: list[str]
    note: str = ""


@dataclass
class Roster:
    name: str
    path: Path
    grids: dict[str, str]
    probes: list[Probe]
    constraints: list[Constraint]
    grid_ref: str
    distance_metric: str = "crs_euclidean"
    require_routable_versions: list[str] = field(default_factory=list)
    report_season: str | None = None
    crs_override: str | None = None
    expected: dict[str, list[int]] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def base_dir(self) -> Path:
        return self.path.parent

    def grid_path(self, key: str) -> Path:
        raw = self.grids[key]
        p = Path(raw)
        return p if p.is_absolute() else (self.base_dir / p).resolve()


def load_roster(path: str | Path) -> Roster:
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    grids = dict(data["grids"])
    probes = [
        Probe(
            id=p["id"],
            label=p.get("label", p["id"]),
            nominal_row=int(p["nominal"]["row"]),
            nominal_col=int(p["nominal"]["col"]),
            range_spec=p.get("range", {"type": "cells", "cells": [p["nominal"]]}),
            mask_spec=p.get("mask"),
            note=p.get("note", ""),
        )
        for p in data["probes"]
    ]
    constraints = [
        Constraint(
            id=c["id"],
            kind=c["type"],
            a=c["a"],
            b=c["b"],
            versions=list(c.get("versions", list(grids.keys()))),
            note=c.get("note", ""),
        )
        for c in data.get("constraints", [])
    ]
    grid_ref = data.get("grid_ref", next(iter(grids)))
    require = data.get("require_routable_versions", list(grids.keys()))
    crs_override = data.get("crs")
    return Roster(
        name=data.get("name", path.stem),
        path=path,
        grids=grids,
        probes=probes,
        constraints=constraints,
        grid_ref=grid_ref,
        distance_metric=data.get("distance_metric", "crs_euclidean"),
        require_routable_versions=list(require),
        report_season=data.get("report_season"),
        crs_override=crs_override,
        expected=data.get("expected_assignment", {}),
        meta={k: v for k, v in data.items() if k not in {
            "name", "grids", "probes", "constraints", "grid_ref",
            "distance_metric", "require_routable_versions", "report_season",
            "expected_assignment", "crs",
        }},
    )


def _range_cells(probe: Probe, nrows: int, ncols: int) -> set[tuple[int, int]]:
    spec = probe.range_spec or {}
    rtype = spec.get("type", "cells")
    cells: set[tuple[int, int]] = set()
    nr, nc = probe.nominal_row, probe.nominal_col

    if rtype == "cells":
        for rc in spec["cells"]:
            cells.add((int(rc[0]), int(rc[1])))
    elif rtype == "window":
        r0 = int(spec["row_min"]); r1 = int(spec["row_max"])
        c0 = int(spec["col_min"]); c1 = int(spec["col_max"])
        for r in range(max(0, r0), min(nrows, r1 + 1)):
            for c in range(max(0, c0), min(ncols, c1 + 1)):
                cells.add((r, c))
    elif rtype == "radius_cells":
        radius = float(spec["radius"])
        reach = int(math.ceil(radius))
        for r in range(max(0, nr - reach), min(nrows, nr + reach + 1)):
            for c in range(max(0, nc - reach), min(ncols, nc + reach + 1)):
                if math.hypot(r - nr, c - nc) <= radius + 1e-9:
                    cells.add((r, c))
    elif rtype == "radius_coord":
        raise ValueError(
            "radius_coord needs the reference affine; use build_domains which resolves it"
        )
    else:
        raise ValueError(f"unknown range type {rtype!r} for probe {probe.id}")
    return cells


def _radius_coord_cells(probe: Probe, grid: FlowGrid, radius: float) -> set[tuple[int, int]]:
    nx, ny = grid.center_xy(probe.nominal_row, probe.nominal_col)
    # bounding box in index space from the affine pixel sizes
    px = abs(grid.affine.a) or 1.0
    py = abs(grid.affine.e) or 1.0
    reach_c = int(math.ceil(radius / px)) + 1
    reach_r = int(math.ceil(radius / py)) + 1
    cells: set[tuple[int, int]] = set()
    for r in range(max(0, probe.nominal_row - reach_r),
                   min(grid.nrows, probe.nominal_row + reach_r + 1)):
        for c in range(max(0, probe.nominal_col - reach_c),
                       min(grid.ncols, probe.nominal_col + reach_c + 1)):
            x, y = grid.center_xy(r, c)
            if math.hypot(x - nx, y - ny) <= radius + 1e-12:
                cells.add((r, c))
    return cells


def _mask_allowed(mask_spec: dict[str, Any], roster: Roster) -> set[tuple[int, int]] | None:
    """Return the set of cells allowed by an optional mask; None means no mask."""
    mtype = mask_spec.get("type", "raster")
    if mtype == "cells":
        return {(int(rc[0]), int(rc[1])) for rc in mask_spec["cells"]}
    if mtype == "raster":
        path = Path(mask_spec["path"])
        if not path.is_absolute():
            path = (roster.base_dir / path).resolve()
        mask_grid = FlowGrid.from_raster(path, name=mask_spec.get("name", path.stem))
        arr = mask_grid.array
        nodata = mask_grid.nodata
        if "values" in mask_spec:
            allowed = np.isin(arr, [float(v) for v in mask_spec["values"]])
        elif "gt" in mask_spec:
            allowed = arr > float(mask_spec["gt"])
        elif "ge" in mask_spec:
            allowed = arr >= float(mask_spec["ge"])
        else:
            allowed = arr != 0
            if nodata is not None:
                allowed &= arr != nodata
        return set(map(tuple, np.argwhere(allowed)))
    raise ValueError(f"unknown mask type {mtype!r}")


def load_grids(roster: Roster) -> dict[str, FlowGrid]:
    grids: dict[str, FlowGrid] = {}
    for key in roster.grids:
        grid = FlowGrid.from_raster(roster.grid_path(key), name=key)
        if roster.crs_override is not None:
            grid.crs = roster.crs_override
        grids[key] = grid
    ref = grids[roster.grid_ref]
    for key, grid in grids.items():
        if grid.shape != ref.shape:
            raise ValueError(
                f"grid {key} shape {grid.shape} differs from reference "
                f"{roster.grid_ref} shape {ref.shape}; one roster grid numbering "
                "requires identical row/column geometry"
            )
    return grids


def build_domains(
    roster: Roster, grids: dict[str, FlowGrid]
) -> dict[str, list[Candidate]]:
    """Build the ordered candidate list (cheapest first) for every probe."""
    ref = grids[roster.grid_ref]
    domains: dict[str, list[Candidate]] = {}
    for probe in roster.probes:
        spec = probe.range_spec or {}
        if spec.get("type") == "radius_coord":
            cells = _radius_coord_cells(probe, ref, float(spec["radius"]))
        else:
            cells = _range_cells(probe, ref.nrows, ref.ncols)

        if probe.mask_spec is not None:
            allowed = _mask_allowed(probe.mask_spec, roster)
            if allowed is not None:
                cells &= allowed

        nominal_x, nominal_y = ref.center_xy(probe.nominal_row, probe.nominal_col)
        candidates: list[Candidate] = []
        for row, col in sorted(cells):
            if not ref.inside(row, col):
                continue
            routable = all(
                grids[v].is_routable(row, col) for v in roster.require_routable_versions
            )
            if not routable:
                continue
            x, y = ref.center_xy(row, col)
            if roster.distance_metric == "geodesic" and ref.is_geographic:
                from .grids import geodesic_meters

                cost = geodesic_meters(nominal_x, nominal_y, x, y)
            else:
                cost = math.hypot(x - nominal_x, y - nominal_y)
            candidates.append(
                Candidate(
                    row=row,
                    col=col,
                    gid=grid_id(row, col, ref.ncols),
                    x=x,
                    y=y,
                    cost=cost,
                )
            )
        if not candidates:
            domains[probe.id] = []
            continue
        candidates.sort(key=lambda cand: (cand.cost, cand.gid))
        domains[probe.id] = candidates
    return domains


def nearest_baseline(domains: dict[str, list[Candidate]]) -> dict[str, Candidate]:
    """Independently nearest candidate per probe (the naive A+D choice)."""
    return {pid: cands[0] for pid, cands in domains.items() if cands}
