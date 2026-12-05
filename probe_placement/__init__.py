"""Probe placement across two pysheds D8 flow-direction grids.

This package solves the constrained grid-cell assignment problem described in
the GSB1109 probe-roster task:

* each probe has one issued grid number (nominal cell), an allowed range and
  an optional mask;
* displacement is measured from the real affine coordinates of the local
  raster (cell centers), not from raw row/column indices;
* no grid cell may be assigned to two probes;
* signed upstream/downstream relations must hold in every flow version;
* two independently sampled sites must not share any upstream cell in any
  version;
* among all feasible assignments the total displacement is minimized.

The D8 code -> (row delta, column delta) mapping below is the ESRI/pysheds
0.2.x convention used by ``pysheds.grid.Grid.flowdir`` and by the shipped
``data/dir.asc`` (default ``dirmap=(64, 128, 1, 2, 4, 8, 16, 32)`` ordered
over neighbours [N, NE, E, SE, S, SW, W, NW]).  The reverse catchment
traversal implemented here was verified cell-for-cell against
``Grid.catchment(..., xytype='index')`` on ``data/dir.asc``.
"""

from .grids import (
    D8_DIRECTION_NAMES,
    D8_OFFSETS,
    FLOW_CODES,
    FlowGrid,
    TraceResult,
    geodesic_meters,
    grid_id,
)
from .roster import Candidate, Constraint, Probe, Roster, load_roster
from .solver import SolveResult, diagnose_roster, solve_assignment
from .report import write_scenario_outputs

__all__ = [
    "D8_DIRECTION_NAMES",
    "D8_OFFSETS",
    "FLOW_CODES",
    "FlowGrid",
    "TraceResult",
    "geodesic_meters",
    "grid_id",
    "Candidate",
    "Constraint",
    "Probe",
    "Roster",
    "load_roster",
    "SolveResult",
    "diagnose_roster",
    "solve_assignment",
    "write_scenario_outputs",
]

__version__ = "1.0.0"
