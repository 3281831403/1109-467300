"""Coarse-grid D8 co-design package.

Takes a work order (fine flow edges, coarse/fine correspondence, per-cell
integer elevation ranges, previous issue's elevations and arrows) and produces
one integer elevation surface whose unmodified-pysheds D8 read-back is exactly
the handed-over coarse arrow table, with signed inlets walking their registered
stations, avoiding forbidden cells, and ending at the named exits.
"""

from .model import (
    Arrow, WorkOrder, SolveResult, solve, diagnose,
    independent_arrow_feasibility, DIR, OUT, NONE,
)
from .pysheds_io import readback_flowdir, walk_routes, verify, build_grid

__all__ = [
    "Arrow", "WorkOrder", "SolveResult", "solve", "diagnose",
    "independent_arrow_feasibility", "readback_flowdir", "walk_routes",
    "verify", "build_grid", "DIR", "OUT", "NONE",
]
