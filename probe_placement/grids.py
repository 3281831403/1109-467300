"""D8 flow-grid loading, tracing, catchments and true-coordinate distances."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import numpy as np
import rasterio
from affine import Affine

# ESRI / pysheds D8 bit codes -> (delta row, delta column).  Row increases
# downward; column increases eastward.
D8_OFFSETS: dict[int, tuple[int, int]] = {
    1: (0, 1),      # E
    2: (1, 1),      # SE
    4: (1, 0),      # S
    8: (1, -1),     # SW
    16: (0, -1),    # W
    32: (-1, -1),   # NW
    64: (-1, 0),    # N
    128: (-1, 1),   # NE
}

D8_DIRECTION_NAMES: dict[int, str] = {
    1: "E",
    2: "SE",
    4: "S",
    8: "SW",
    16: "W",
    32: "NW",
    64: "N",
    128: "NE",
}

FLOW_CODES: frozenset[int] = frozenset(D8_OFFSETS)


def grid_id(row: int, col: int, ncols: int) -> int:
    """1-based row-major linear grid number (格号)."""
    return int(row * ncols + col + 1)


def format_cell(row: int, col: int) -> str:
    return f"R{row:03d}C{col:03d}"


def geodesic_meters(x1: float, y1: float, x2: float, y2: float) -> float:
    """Geodesic distance in metres between two lon/lat points (WGS84)."""
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    return float(geod.line_length([x1, x2], [y1, y2]))


@dataclass(frozen=True)
class PathStep:
    row: int
    col: int
    gid: int
    x: float
    y: float
    code: int
    direction: str


@dataclass
class TraceResult:
    start: tuple[int, int]
    path: list[PathStep] = field(default_factory=list)
    reached: tuple[int, int] | None = None
    status: str = "ok"  # ok | exit_grid | invalid_code | cycle | max_steps
    terminal: tuple[int, int] | None = None
    reason: str = ""

    @property
    def reached_target(self) -> bool:
        return self.reached is not None

    def compact(self) -> str:
        return " -> ".join(
            f"{format_cell(s.row, s.col)}[{s.code}:{s.direction}]" for s in self.path
        )


class FlowGrid:
    """A single D8 flow-direction raster with its real affine coordinates."""

    def __init__(
        self,
        name: str,
        array: np.ndarray,
        affine: Affine,
        crs: str | None = None,
        nodata: float | int | None = None,
        source_path: str | Path | None = None,
    ) -> None:
        self.name = name
        self.array = np.asarray(array)
        if self.array.ndim != 2:
            raise ValueError(f"flow grid {name!r} must be 2-D, got {self.array.shape}")
        self.nrows, self.ncols = self.array.shape
        self.shape: tuple[int, int] = self.array.shape
        self.affine = affine
        self.crs = crs
        self.nodata = nodata
        self.source_path = str(source_path) if source_path is not None else None
        self._catchment_cache: dict[tuple[int, int], frozenset[tuple[int, int]]] = {}

    @classmethod
    def from_raster(cls, path: str | Path, name: str | None = None) -> "FlowGrid":
        path = Path(path)
        with rasterio.open(path) as ds:
            array = ds.read(1)
            affine = ds.transform
            crs = str(ds.crs) if ds.crs is not None else None
            nodata = ds.nodata
        return cls(
            name=name or path.stem,
            array=array.astype(np.int64),
            affine=affine,
            crs=crs,
            nodata=nodata,
            source_path=path,
        )

    @property
    def is_geographic(self) -> bool:
        if not self.crs:
            return False
        return "4326" in self.crs or "longlat" in self.crs.lower() or "geog" in self.crs.lower()

    def inside(self, row: int, col: int) -> bool:
        return 0 <= row < self.nrows and 0 <= col < self.ncols

    def code_at(self, row: int, col: int) -> int:
        return int(self.array[row, col])

    def is_routable(self, row: int, col: int) -> bool:
        return self.inside(row, col) and self.code_at(row, col) in FLOW_CODES

    def center_xy(self, row: int, col: int) -> tuple[float, float]:
        """Real coordinates of the cell centre via the raster affine."""
        x, y = self.affine * (col + 0.5, row + 0.5)
        return float(x), float(y)

    def corner_xy(self, row: int, col: int) -> tuple[float, float]:
        """Coordinates of the cell's top-left (north-west) corner."""
        x, y = self.affine * (col, row)
        return float(x), float(y)

    def xy_to_cell(self, x: float, y: float, snap: str = "floor") -> tuple[int, int]:
        """Map a coordinate to a cell (row, col).

        ``snap='floor'`` returns the cell containing the point; ``'center'``
        returns the nearest cell centre.
        """
        px, py = ~self.affine * (x, y)
        if snap == "center":
            col = int(round(px - 0.5))
            row = int(round(py - 0.5))
        else:
            col = int(math.floor(px))
            row = int(math.floor(py))
        return row, col

    def displacement_metres(self, r0: int, c0: int, r1: int, c1: int) -> float | None:
        """Metric displacement between two cell centres when definable."""
        x0, y0 = self.center_xy(r0, c0)
        x1, y1 = self.center_xy(r1, c1)
        if self.is_geographic:
            return geodesic_meters(x0, y0, x1, y1)
        if self.crs and ("meter" in self.crs.lower() or "metre" in self.crs.lower()
                         or "3089" in self.crs or "326" in self.crs or "3857" in self.crs):
            return math.hypot(x1 - x0, y1 - y0)
        return None

    def trace_downstream(
        self,
        row: int,
        col: int,
        target: tuple[int, int] | None = None,
        max_steps: int | None = None,
    ) -> TraceResult:
        """Follow D8 arrows from ``(row, col)``.

        If ``target`` is given the walk stops as soon as it reaches it and
        marks ``reached``.  Terminal reasons: ``exit_grid``, ``invalid_code``
        (a code outside the eight D8 powers, e.g. pysheds pit marker -1 or
        border 0), ``cycle`` or ``max_steps``.
        """
        if max_steps is None:
            max_steps = self.nrows * self.ncols + 1
        result = TraceResult(start=(row, col))
        seen: set[tuple[int, int]] = set()
        cur_r, cur_c = row, col
        for _ in range(max_steps):
            if not self.inside(cur_r, cur_c):
                result.status = "exit_grid"
                result.terminal = (cur_r, cur_c)
                result.reason = "next step leaves the raster bounds"
                return result
            code = self.code_at(cur_r, cur_c)
            x, y = self.center_xy(cur_r, cur_c)
            step = PathStep(
                row=cur_r,
                col=cur_c,
                gid=grid_id(cur_r, cur_c, self.ncols),
                x=x,
                y=y,
                code=code,
                direction=D8_DIRECTION_NAMES.get(code, "?"),
            )
            result.path.append(step)
            if target is not None and (cur_r, cur_c) == target:
                result.reached = (cur_r, cur_c)
                result.status = "ok"
                return result
            if code not in D8_OFFSETS:
                result.status = "invalid_code"
                result.terminal = (cur_r, cur_c)
                result.reason = f"cell code {code} is not a valid D8 direction"
                return result
            if (cur_r, cur_c) in seen and len(result.path) > 1:
                result.status = "cycle"
                result.terminal = (cur_r, cur_c)
                result.reason = "D8 walk revisits a cell"
                return result
            seen.add((cur_r, cur_c))
            dr, dc = D8_OFFSETS[code]
            cur_r, cur_c = cur_r + dr, cur_c + dc
        result.status = "max_steps"
        result.terminal = (cur_r, cur_c)
        result.reason = "walk exceeded the step cap"
        return result

    def path_between(self, up: tuple[int, int], down: tuple[int, int]) -> TraceResult:
        return self.trace_downstream(up[0], up[1], target=down)

    def reaches(self, up: tuple[int, int], down: tuple[int, int]) -> bool:
        return self.path_between(up, down).reached_target

    def upstream_catchment(self, row: int, col: int) -> frozenset[tuple[int, int]]:
        """All cells whose D8 path passes through ``(row, col)``.

        Reverse traversal uses the exact inverse of the D8 offsets (the same
        neighbour test pysheds' ``_d8_catchment`` uses).  Results are cached.
        """
        key = (row, col)
        cached = self._catchment_cache.get(key)
        if cached is not None:
            return cached
        seen: set[tuple[int, int]] = {(row, col)}
        stack: list[tuple[int, int]] = [(row, col)]
        while stack:
            r, c = stack.pop()
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    nr, nc = r + dr, c + dc
                    if not self.inside(nr, nc):
                        continue
                    code = self.code_at(nr, nc)
                    offset = D8_OFFSETS.get(code)
                    if offset is None:
                        continue
                    if offset == (r - nr, c - nc) and (nr, nc) not in seen:
                        seen.add((nr, nc))
                        stack.append((nr, nc))
        catchment = frozenset(seen)
        self._catchment_cache[key] = catchment
        return catchment

    def code_window_text(
        self,
        rows: Iterable[int],
        cols: Iterable[int],
        marker_cells: dict[tuple[int, int], str] | None = None,
        width: int | None = None,
    ) -> str:
        rows = list(rows)
        cols = list(cols)
        r0, r1 = min(rows), max(rows)
        c0, c1 = min(cols), max(cols)
        if width is not None:
            c1 = min(self.ncols - 1, c0 + width - 1)
        marker_cells = marker_cells or {}
        header = f"rows {r0}..{r1}, cols {c0}..{c1} (codes: {sorted(D8_DIRECTION_NAMES)})"
        lines = [header, "     " + " ".join(f"{c % 10:3d}" for c in range(c0, c1 + 1))]
        for r in range(r0, r1 + 1):
            tokens = []
            for c in range(c0, c1 + 1):
                marker = marker_cells.get((r, c))
                if marker is not None:
                    tokens.append(f" {marker:>2}")
                else:
                    tokens.append(f"{self.code_at(r, c):3d}")
            lines.append(f"r{r:03d} " + " ".join(tokens))
        return "\n".join(lines)


def d8_accumulation(grid: FlowGrid) -> np.ndarray:
    """Upstream contributing-cell count for every cell of a D8 grid.

    Uses the same inverse-offset graph as ``FlowGrid.upstream_catchment`` and
    propagates counts from upstream-most cells toward their downstream parent.
    Cells with non-D8 codes or out-of-bounds arrows are treated as roots.
    """
    nrows, ncols = grid.shape
    parent = np.full((nrows, ncols), -1, dtype=np.int64)
    depth = np.zeros((nrows, ncols), dtype=np.int64)
    for r in range(nrows):
        for c in range(ncols):
            offset = D8_OFFSETS.get(grid.code_at(r, c))
            if offset is None:
                continue
            dr, dc = offset
            nr, nc = r + dr, c + dc
            if 0 <= nr < nrows and 0 <= nc < ncols:
                parent[r, c] = nr * ncols + nc

    for r in range(nrows):
        for c in range(ncols):
            if depth[r, c] > 0 or parent[r, c] == -1:
                continue
            chain: list[tuple[int, int]] = []
            rr, cc = r, c
            while True:
                if depth[rr, cc] > 0 or parent[rr, cc] == -1:
                    break
                chain.append((rr, cc))
                rr, cc = divmod(int(parent[rr, cc]), ncols)
            distance = depth[rr, cc] if (depth[rr, cc] > 0 or parent[rr, cc] == -1) else 0
            for cell in reversed(chain):
                distance += 1
                depth[cell] = distance

    acc = np.ones((nrows, ncols), dtype=np.int64)
    for flat_index in np.argsort(-depth.ravel()):
        r, c = divmod(int(flat_index), ncols)
        p = parent[r, c]
        if p != -1:
            pr, pc = divmod(int(p), ncols)
            acc[pr, pc] += acc[r, c]
    return acc


def write_ascii_grid(path: str | Path, array: np.ndarray, affine: Affine,
                     nodata: int | float = -9999) -> Path:
    """Write a 2-D integer array as an ESRI ASCII grid with the given affine."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    nrows, ncols = array.shape
    cellsize = float(abs(affine.a))
    xll = float(affine.c)
    yll = float(affine.f + nrows * affine.e)
    header = (
        f"ncols         {ncols}\n"
        f"nrows         {nrows}\n"
        f"xllcorner     {xll:.15g}\n"
        f"yllcorner     {yll:.15g}\n"
        f"cellsize      {cellsize:.15g}\n"
        f"NODATA_value  {nodata}\n"
    )
    body = "\n".join(" ".join(str(int(v)) for v in row) for row in array) + "\n"
    path.write_text(header + body, encoding="utf-8")
    return path
