"""Reproducible pipeline: build the season-2 pysheds D8 grid and run scenarios."""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from pathlib import Path

import numpy as np

from .grids import FlowGrid, d8_accumulation, write_ascii_grid
from .report import sha256_file, write_scenario_outputs
from .roster import build_domains, load_grids, load_roster
from .solver import solve_assignment

WORKSPACE = Path(__file__).resolve().parent.parent
GRIDS_DIR = WORKSPACE / "reports" / "grids"
SEASON2_PATH = GRIDS_DIR / "season2_pysheds_d8.asc"
SEASON2_META = GRIDS_DIR / "season2_generation.json"
CROSSCHECK_PATH = GRIDS_DIR / "pysheds_crosscheck.json"
REFERENCE_MASK = WORKSPACE / "scenarios" / "reference" / "channel_mask.asc"
MASK_ACCUM_THRESHOLD = 800


def _sha256_array(arr: np.ndarray) -> str:
    return hashlib.sha256(arr.tobytes()).hexdigest()


def build_season2_grid(
    workspace: Path | str = WORKSPACE,
    dem_path: Path | str | None = None,
    out_path: Path | str = SEASON2_PATH,
) -> Path:
    """Recompute the second D8 version from data/dem.tif with the pinned pysheds.

    Pipeline (pysheds 0.2.6, the version vendored in this repository)::

        Grid.from_raster(dem.tif, data_name='dem')
        -> fill_depressions(grid.dem, inplace=False)
        -> resolve_flats(filled, inplace=False)
        -> flowdir(inflated, inplace=False, dirmap=(64,128,1,2,4,8,16,32))

    The result is written as an ESRI ASCII grid with the same geometry as
    data/dir.asc so the single issued roster grid numbering applies to both.
    """
    import rasterio
    import pysheds
    from pysheds.grid import Grid

    workspace = Path(workspace)
    dem_path = Path(dem_path) if dem_path else workspace / "data" / "dem.tif"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    grid = Grid.from_raster(str(dem_path), data_name="dem")
    dem = grid.dem
    filled = grid.fill_depressions(dem, inplace=False)
    inflated = grid.resolve_flats(filled, inplace=False)
    fdir = grid.flowdir(inflated, inplace=False)
    codes = np.asarray(fdir).astype(np.int64)

    with rasterio.open(dem_path) as ds:
        aff = ds.transform
        nrows, ncols = ds.height, ds.width
        dem_sha = sha256_file(dem_path)

    cellsize = float(abs(aff.a))
    xll = float(aff.c)
    yll = float(aff.f + nrows * aff.e)  # lower edge (aff.e is negative)

    header = (
        f"ncols         {ncols}\n"
        f"nrows         {nrows}\n"
        f"xllcorner     {xll:.15g}\n"
        f"yllcorner     {yll:.15g}\n"
        f"cellsize      {cellsize:.15g}\n"
        f"NODATA_value  -9999\n"
    )
    body = "\n".join(" ".join(str(int(v)) for v in row) for row in codes) + "\n"
    out_path.write_text(header + body, encoding="utf-8")

    unique, counts = np.unique(codes, return_counts=True)
    metadata = {
        "description": "Season-2 D8 flow direction recomputed from data/dem.tif with the pinned pysheds",
        "pysheds_version": getattr(pysheds, "__version__", "unknown"),
        "pysheds_source": str(Path(pysheds.__file__).resolve()),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "numpy_version": np.__version__,
        "rasterio_version": rasterio.__version__,
        "input_dem": str(dem_path),
        "input_dem_sha256": dem_sha,
        "output_grid": str(out_path),
        "output_sha256": sha256_file(out_path),
        "output_array_sha256": _sha256_array(codes),
        "geometry": {
            "ncols": ncols, "nrows": nrows,
            "xllcorner": xll, "yllcorner": yll, "cellsize": cellsize,
            "affine": list(aff),
        },
        "dirmap_order_neighbours": [64, 128, 1, 2, 4, 8, 16, 32],
        "code_convention": "1=E,2=SE,4=S,8=SW,16=W,32=NW,64=N,128=NE; 0=border/undefined; -1=pits",
        "pipeline": [
            "Grid.from_raster(data/dem.tif, data_name='dem')",
            "grid.fill_depressions(grid.dem, inplace=False)",
            "grid.resolve_flats(filled, inplace=False)",
            "grid.flowdir(inflated, inplace=False)",
        ],
        "code_counts": {str(int(k)): int(v) for k, v in zip(unique, counts)},
    }
    SEASON2_META.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def run_pysheds_crosscheck() -> dict:
    """Verify this package's reverse catchment against pysheds' own catchment."""
    from pysheds.grid import Grid

    dir_asc = WORKSPACE / "data" / "dir.asc"
    grid = FlowGrid.from_raster(dir_asc, name="season1")
    anchor = (100, 228)  # cell containing the tutorial pour point (-97.294167, 32.73750)

    mine = grid.upstream_catchment(*anchor)

    pysheds_grid = Grid.from_ascii(str(dir_asc), data_name="dir")
    catch = pysheds_grid.catchment(
        x=anchor[1], y=anchor[0], data="dir", xytype="index", inplace=False,
        dirmap=(64, 128, 1, 2, 4, 8, 16, 32),
    )
    pysheds_set = set(map(tuple, np.argwhere(np.asarray(catch) != 0)))

    report = {
        "anchor_row_col": list(anchor),
        "our_catchment_size": len(mine),
        "pysheds_catchment_size": len(pysheds_set),
        "identical": mine == pysheds_set,
        "missing_vs_pysheds": len(mine - pysheds_set),
        "extra_vs_pysheds": len(pysheds_set - mine),
        "reference": "pysheds.grid.Grid._d8_catchment with default dirmap on data/dir.asc",
    }
    CROSSCHECK_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


SCENARIOS = [
    ("toy_abcd", WORKSPACE / "scenarios" / "toy_abcd" / "roster.json",
     WORKSPACE / "reports" / "toy_abcd"),
    ("reference", WORKSPACE / "scenarios" / "reference" / "roster.json",
     WORKSPACE / "reports" / "reference"),
    ("infeasible", WORKSPACE / "scenarios" / "infeasible" / "roster.json",
     WORKSPACE / "reports" / "infeasible"),
]


def build_reference_mask() -> Path:
    """Build the optional channel qualification mask used by the reference roster.

    The mask marks cells whose season-1 (``data/dir.asc``) upstream contributing
    count is at least ``MASK_ACCUM_THRESHOLD``, i.e. the mapped channel network.
    """
    season1 = FlowGrid.from_raster(WORKSPACE / "data" / "dir.asc", name="season1")
    acc = d8_accumulation(season1)
    mask = (acc >= MASK_ACCUM_THRESHOLD).astype(np.int64)
    path = write_ascii_grid(REFERENCE_MASK, mask, season1.affine, nodata=-9999)
    meta = {
        "mask": str(path),
        "source_grid": "data/dir.asc",
        "rule": f"d8_accumulation >= {MASK_ACCUM_THRESHOLD}",
        "allowed_cells": int(mask.sum()),
        "total_cells": int(mask.size),
    }
    (REFERENCE_MASK.parent / "channel_mask.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def run_all(rebuild_season2: bool = False) -> dict:
    GRIDS_DIR.mkdir(parents=True, exist_ok=True)
    if rebuild_season2 or not SEASON2_PATH.exists():
        build_season2_grid()
    crosscheck = run_pysheds_crosscheck()
    if (WORKSPACE / "scenarios" / "reference" / "roster.json").exists():
        build_reference_mask()

    summary = {"crosscheck": crosscheck, "scenarios": {}}
    for name, roster_path, outdir in SCENARIOS:
        if not roster_path.exists():
            summary["scenarios"][name] = {"skipped": "roster missing"}
            continue
        roster = load_roster(roster_path)
        grids = load_grids(roster)
        domains = build_domains(roster, grids)
        result = solve_assignment(roster, grids, domains)
        paths = write_scenario_outputs(roster, grids, result, outdir)
        summary["scenarios"][name] = {
            "status": result.status,
            "total_cost": result.total_cost,
            "assignment": {
                pid: {"grid": f"R{cand.row:03d}C{cand.col:03d}", "gid": cand.gid,
                      "displacement": cand.cost}
                for pid, cand in result.assignment.items()
            },
            "stuck": result.diagnosis.stuck_constraint_ids if result.diagnosis else [],
            "outputs": paths,
        }
    (WORKSPACE / "reports" / "run_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    if argv and argv[0] == "build-season2":
        build_season2_grid()
        print(f"wrote {SEASON2_PATH}")
        return 0
    summary = run_all(rebuild_season2=("--rebuild" in argv))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
