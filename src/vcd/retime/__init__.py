"""Re-time a 1 ns VCD onto a 10 ns grid under signed work orders.

Public entry points:

* :func:`solve` runs the minimum-movement optimization;
* :func:`parse_waveform` reads an original VCD through
  :func:`vcd.reader.tokenize` without modifying it;
* :func:`write_roll` / :func:`verify_roll` emit and re-check the roll;
* :class:`InfeasibleWorkOrder` names the physical edges that truly conflict
  when no roll exists.
"""

from __future__ import annotations

from .io import (
    ParsedWaveform,
    apply_json_work_order,
    load_json,
    manifest,
    parse_edge_id,
    parse_waveform,
    render_manifest,
    save_json,
    verify_roll,
    write_roll,
)
from .model import (
    GRID_NS,
    Constraint,
    Edge,
    EdgeId,
    InfeasibleWorkOrder,
    Placement,
    Relation,
    Roll,
    Ticket,
    WorkOrder,
)
from .solver import solve

__all__ = [
    "GRID_NS",
    "Constraint",
    "Edge",
    "EdgeId",
    "InfeasibleWorkOrder",
    "ParsedWaveform",
    "Placement",
    "Relation",
    "Roll",
    "Ticket",
    "WorkOrder",
    "apply_json_work_order",
    "load_json",
    "manifest",
    "parse_edge_id",
    "parse_waveform",
    "render_manifest",
    "save_json",
    "solve",
    "verify_roll",
    "write_roll",
]
