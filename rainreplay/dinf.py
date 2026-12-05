"""Adapter that derives D-infinity real flow proportions with pysheds.

The seeded workspace ships the pysheds library and its sample grids
(``data/dem.tif``).  This module conditions the DEM exactly like the pysheds
flow-directions documentation (fill depressions, resolve flats), computes the
Tarboton D-infinity angle grid with ``Grid.flowdir(routing='dinf')`` and splits
each angle into the two downstream D8 edges with
``Grid.angle_to_d8``.  The returned proportions are the "D-infinity 实流比例"
used by :mod:`rainreplay.engine`; every proportion carries its raster cell,
angle and direction codes as provenance.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

DEFAULT_DIRMAP = (64, 128, 1, 2, 4, 8, 16, 32)
DIRECTION_OFFSETS = {
    64: (-1, 0),    # N
    128: (-1, 1),   # NE
    1: (0, 1),      # E
    2: (1, 1),      # SE
    4: (1, 0),      # S
    8: (1, -1),     # SW
    16: (0, -1),    # W
    32: (-1, -1),   # NW
}
DIRECTION_NAMES = {
    64: "N", 128: "NE", 1: "E", 2: "SE", 4: "S", 8: "SW", 16: "W", 32: "NW",
}


@dataclass
class DinfSplit:
    row: int
    col: int
    angle_rad: float
    code0: int
    code1: int
    proportion0: float
    proportion1: float
    target0_row: int
    target0_col: int
    target1_row: int
    target1_col: int
    elevation: Optional[float]

    def provenance(self, dem_path: str) -> Dict[str, Any]:
        return {
            "method": "pysheds Grid.flowdir(routing='dinf') + Grid.angle_to_d8",
            "dem": dem_path,
            "source_cell": {"row": self.row, "col": self.col},
            "angle_rad": round(self.angle_rad, 9),
            "dirmap": list(DEFAULT_DIRMAP),
            "edge0": {"direction_code": self.code0, "direction": DIRECTION_NAMES.get(self.code0, "?"),
                      "target_cell": {"row": self.target0_row, "col": self.target0_col},
                      "proportion": round(self.proportion0, 9)},
            "edge1": {"direction_code": self.code1, "direction": DIRECTION_NAMES.get(self.code1, "?"),
                      "target_cell": {"row": self.target1_row, "col": self.target1_col},
                      "proportion": round(self.proportion1, 9)},
        }


def compute_dinf_splits(dem_path: str | Path,
                        *,
                        condition: bool = True) -> List[DinfSplit]:
    """Return every interior D-infinity split cell with both proportions."""
    import warnings

    warnings.filterwarnings("ignore")
    from pysheds.grid import Grid

    dem_path = str(dem_path)
    grid = Grid.from_raster(dem_path, data_name="dem")
    if condition:
        grid.fill_depressions(data="dem", out_name="flooded_dem")
        grid.resolve_flats(data="flooded_dem", out_name="inflated_dem")
        direction_input = "inflated_dem"
        elevation_grid = np.asarray(grid.inflated_dem, dtype=float)
    else:
        direction_input = "dem"
        elevation_grid = np.asarray(grid.dem, dtype=float)

    grid.flowdir(data=direction_input, out_name="dinf_angle", routing="dinf")
    angle = np.asarray(grid.dinf_angle, dtype=float)
    code0, code1, prop0, prop1 = grid.angle_to_d8(grid.dinf_angle)
    shape = angle.shape
    code0 = np.asarray(code0).reshape(shape)
    code1 = np.asarray(code1).reshape(shape)
    prop0 = np.asarray(prop0).reshape(shape)
    prop1 = np.asarray(prop1).reshape(shape)

    splits: List[DinfSplit] = []
    rows, cols = shape
    for row in range(1, rows - 1):
        for col in range(1, cols - 1):
            angle_value = angle[row, col]
            if not np.isfinite(angle_value):
                continue
            p0 = float(prop0[row, col])
            p1 = float(prop1[row, col])
            if not (0.0 < p0 < 1.0 and 0.0 < p1 < 1.0):
                continue
            c0 = int(code0[row, col])
            c1 = int(code1[row, col])
            offset0 = DIRECTION_OFFSETS.get(c0)
            offset1 = DIRECTION_OFFSETS.get(c1)
            if offset0 is None or offset1 is None:
                continue
            t0r, t0c = row + offset0[0], col + offset0[1]
            t1r, t1c = row + offset1[0], col + offset1[1]
            if not (0 <= t0r < rows and 0 <= t0c < cols and 0 <= t1r < rows and 0 <= t1c < cols):
                continue
            elevation = elevation_grid[row, col]
            splits.append(DinfSplit(
                row=row, col=col, angle_rad=float(angle_value),
                code0=c0, code1=c1, proportion0=p0, proportion1=p1,
                target0_row=t0r, target0_col=t0c,
                target1_row=t1r, target1_col=t1c,
                elevation=None if not np.isfinite(elevation) else float(elevation),
            ))
    return splits


def pick_balanced_split(splits: List[DinfSplit], *, seed_index: int = 0,
                        min_margin: float = 0.0) -> DinfSplit:
    """Pick a deterministic near-balanced split suitable for a demo graph."""
    candidates = [
        split for split in splits
        if abs(split.proportion0 - 0.5) <= 0.02 and split.proportion0 > min_margin
    ]
    if not candidates:
        candidates = list(splits)
    candidates.sort(key=lambda item: (abs(item.proportion0 - 0.5), item.row, item.col))
    return candidates[seed_index % len(candidates)]


def split_table_rows(splits: List[DinfSplit]) -> List[Dict[str, Any]]:
    return [
        {
            "row": split.row,
            "col": split.col,
            "angle_rad": round(split.angle_rad, 9),
            "code0": split.code0,
            "code1": split.code1,
            "direction0": DIRECTION_NAMES.get(split.code0, "?"),
            "direction1": DIRECTION_NAMES.get(split.code1, "?"),
            "proportion0": round(split.proportion0, 9),
            "proportion1": round(split.proportion1, 9),
            "target0_row": split.target0_row,
            "target0_col": split.target0_col,
            "target1_row": split.target1_row,
            "target1_col": split.target1_col,
            "elevation": split.elevation,
        }
        for split in splits
    ]
