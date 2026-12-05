"""Tests for the probe-placement dual-network optimizer.

Run from the repository root:

    .venv/bin/python -m pytest tests/test_probe_placement.py -v
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from affine import Affine

from probe_placement.grids import (
    D8_OFFSETS,
    FlowGrid,
    geodesic_meters,
    grid_id,
    write_ascii_grid,
)
from probe_placement.roster import (
    Candidate,
    Constraint,
    Probe,
    Roster,
    build_domains,
    load_grids,
    load_roster,
)
from probe_placement.solver import (
    Evaluator,
    brute_force_solve,
    diagnose_roster,
    solve_assignment,
)

ROOT = Path(__file__).resolve().parent.parent
TOY_ROSTER = ROOT / "scenarios" / "toy_abcd" / "roster.json"
REFERENCE_ROSTER = ROOT / "scenarios" / "reference" / "roster.json"
INFEASIBLE_ROSTER = ROOT / "scenarios" / "infeasible" / "roster.json"
SEASON2_GRID = ROOT / "reports" / "grids" / "season2_pysheds_d8.asc"
DIR_ASC = ROOT / "data" / "dir.asc"


def write_grid(path: Path, rows: list[list[int]], cellsize: float = 10.0,
               xll: float = 0.0, yll: float = 0.0) -> Path:
    arr = np.asarray(rows, dtype=np.int64)
    aff = Affine(cellsize, 0.0, xll, 0.0, -cellsize, yll + arr.shape[0] * cellsize)
    return write_ascii_grid(path, arr, aff, nodata=-9999)


def test_d8_offset_table_matches_pysheds_convention():
    # Standard ESRI/pysheds 0.2.x encoding used by data/dir.asc.
    assert D8_OFFSETS == {
        1: (0, 1), 2: (1, 1), 4: (1, 0), 8: (1, -1),
        16: (0, -1), 32: (-1, -1), 64: (-1, 0), 128: (-1, 1),
    }
    assert geodesic_meters(-97.294583, 32.737917, -97.260417, 32.77625) > 2000


@pytest.mark.skipif(not DIR_ASC.exists(), reason="pysheds sample data absent")
def test_reverse_catchment_matches_pysheds_native():
    """Our reverse traversal must equal pysheds Grid.catchment on data/dir.asc."""
    from pysheds.grid import Grid

    grid = FlowGrid.from_raster(DIR_ASC, name="season1")
    anchor = (100, 228)
    ours = grid.upstream_catchment(*anchor)

    pysheds_grid = Grid.from_ascii(str(DIR_ASC), data_name="dir")
    catch = pysheds_grid.catchment(
        x=anchor[1], y=anchor[0], data="dir", xytype="index", inplace=False,
        dirmap=(64, 128, 1, 2, 4, 8, 16, 32),
    )
    pysheds_set = set(map(tuple, np.argwhere(np.asarray(catch) != 0)))
    assert ours == pysheds_set
    assert len(ours) == 11430


def test_toy_abcd_committed_scenario_resolves_to_c_and_d():
    roster = load_roster(TOY_ROSTER)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    result = solve_assignment(roster, grids, domains)

    assert result.status == "optimal"
    assert (result.assignment["US"].row, result.assignment["US"].col) == (1, 5)  # C
    assert (result.assignment["DS"].row, result.assignment["DS"].col) == (4, 5)  # D
    assert roster.expected["US"] == [1, 5]
    assert roster.expected["DS"] == [4, 5]

    # Exact true-coordinate displacements from the issued nominal cells.
    assert result.assignment["US"].cost == pytest.approx(math.sqrt(1700))
    assert result.assignment["DS"].cost == pytest.approx(10.0)
    assert result.total_cost == pytest.approx(math.sqrt(1700) + 10.0)

    # The independently nearest choices are A and D, but that combo is infeasible.
    assert (result.baseline["US"].row, result.baseline["US"].col) == (1, 1)   # A
    assert (result.baseline["DS"].row, result.baseline["DS"].col) == (4, 5)   # D
    baseline_ok = all(oc.ok for oc in result.baseline_outcomes)
    assert baseline_ok is False

    # Every signed relation in the chosen assignment holds in both versions.
    assert all(oc.ok for oc in result.constraint_outcomes)
    by_version = {vc.version: vc for oc in result.constraint_outcomes for vc in oc.versions}
    assert by_version["season1"].trace.reached_target
    assert by_version["season2"].trace.reached_target
    # Season-2 path must be the C->D column chain only (4 cells).
    assert len(by_version["season2"].trace.path) == 4


def test_toy_abcd_matches_exhaustive_bruteforce():
    roster = load_roster(TOY_ROSTER)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    fast = solve_assignment(roster, grids, domains)
    brute = brute_force_solve(roster, domains, grids)
    assert fast.status == brute.status == "optimal"
    fast_cells = {pid: (c.row, c.col) for pid, c in fast.assignment.items()}
    brute_cells = {pid: (c.row, c.col) for pid, c in brute.assignment.items()}
    assert fast_cells == brute_cells
    assert fast.total_cost == pytest.approx(brute.total_cost)


def test_distance_uses_real_affine_coordinates_not_cell_index():
    # A grid with 0.5-degree-ish affine steps: one cell east is 0.5 CRS units.
    arr = np.zeros((3, 3), dtype=np.int64)
    grid = FlowGrid("g", arr, Affine(0.5, 0.0, -100.0, 0.0, -0.5, 0.0))
    x0, y0 = grid.center_xy(1, 0)
    x1, y1 = grid.center_xy(1, 1)
    assert x1 - x0 == pytest.approx(0.5)
    assert y0 == y1
    assert math.hypot(x1 - x0, y1 - y0) == pytest.approx(0.5)
    assert grid_id(1, 1, 3) == 5


def test_range_window_radius_and_raster_mask(tmp_path: Path):
    grid_path = write_grid(tmp_path / "g.asc", [
        [4, 4, 4, 4, 4],
        [4, 4, 4, 4, 4],
        [4, 4, 4, 4, 4],
        [4, 4, 4, 4, 4],
        [4, 4, 4, 4, 4],
    ])
    mask_path = write_grid(tmp_path / "mask.asc", [
        [0, 0, 1, 0, 0],
        [0, 1, 1, 1, 0],
        [0, 1, 1, 1, 0],
        [0, 0, 1, 0, 0],
        [0, 0, 0, 0, 0],
    ])
    roster_json = {
        "name": "mask_test",
        "grids": {"g": str(grid_path)},
        "grid_ref": "g",
        "probes": [{
            "id": "P",
            "nominal": {"row": 2, "col": 2},
            "range": {"type": "radius_cells", "radius": 2},
            "mask": {"type": "raster", "path": str(mask_path)},
        }],
        "constraints": [],
    }
    roster_file = tmp_path / "roster.json"
    roster_file.write_text(json.dumps(roster_json), encoding="utf-8")
    roster = load_roster(roster_file)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    cells = {(c.row, c.col) for c in domains["P"]}
    assert cells == {
        (0, 2),
        (1, 1), (1, 2), (1, 3),
        (2, 1), (2, 2), (2, 3),
        (3, 2),
    }
    # Cheapest candidate is the nominal cell itself with zero displacement.
    assert domains["P"][0].row == 2 and domains["P"][0].col == 2
    assert domains["P"][0].cost == 0.0


def test_duplicate_cell_assignment_is_infeasible():
    grid = FlowGrid("g", np.full((4, 4), 4, dtype=np.int64),
                    Affine(1, 0, 0, 0, -1, 4))
    common = Candidate(1, 1, grid_id(1, 1, 4), 1.5, 2.5, 0.0)
    roster = Roster(
        name="dup", path=Path("roster.json"), grids={"g": "g.asc"},
        probes=[
            Probe("A", "A", 1, 1, {"type": "cells", "cells": [[1, 1]]}),
            Probe("B", "B", 1, 1, {"type": "cells", "cells": [[1, 1]]}),
        ],
        constraints=[], grid_ref="g",
    )
    domains = {"A": [common], "B": [common]}
    result = solve_assignment(roster, {"g": grid}, domains)
    assert result.status == "infeasible"


def test_disjoint_upstream_constraint_separates_branches():
    # Two independent south-flowing columns on the same grid.
    arr = np.ones((6, 6), dtype=np.int64)
    arr[:, 1] = 4
    arr[:, 4] = 4
    grid = FlowGrid("g", arr, Affine(10, 0, 0, 0, -10, 60))

    def probe(pid, r, c):
        return Probe(pid, pid, r, c, {"type": "cells", "cells": [[r, c]]})

    roster = Roster(
        name="indep", path=Path("roster.json"), grids={"g": "g.asc"},
        probes=[probe("IA", 1, 1), probe("IB", 1, 4)],
        constraints=[Constraint("c1", "disjoint_upstream", "IA", "IB", ["g"])],
        grid_ref="g",
    )
    domains = {
        "IA": [Candidate(1, 1, grid_id(1, 1, 6), 15, 45, 0.0)],
        "IB": [Candidate(1, 4, grid_id(1, 4, 6), 45, 45, 0.0)],
    }
    result = solve_assignment(roster, {"g": grid}, domains)
    assert result.status == "optimal"
    oc = result.constraint_outcomes[0]
    assert oc.ok and oc.versions[0].overlap == 0

    # Putting IB on the same column downstream of IA makes catchments overlap.
    domains_bad = {
        "IA": [Candidate(1, 1, grid_id(1, 1, 6), 15, 45, 0.0)],
        "IB": [Candidate(4, 1, grid_id(4, 1, 6), 15, 15, 0.0)],
    }
    result_bad = solve_assignment(roster, {"g": grid}, domains_bad)
    assert result_bad.status == "infeasible"


def test_solver_matches_bruteforce_on_random_small_instances():
    rng = np.random.default_rng(20261206)
    # A 7x7 grid whose D8 arrows are mostly south with occasional east links.
    arr = np.full((7, 7), 4, dtype=np.int64)
    for r in range(7):
        for c in range(7):
            if rng.random() < 0.18 and c < 6:
                arr[r, c] = 1
    grid = FlowGrid("g", arr, Affine(1.0, 0, 0, 0, -1.0, 7))

    for case in range(12):
        probe_ids = ["P0", "P1", "P2"]
        probes = [Probe(pid, pid, 0, 0, {"type": "cells", "cells": []}) for pid in probe_ids]
        domains = {}
        for pid in probe_ids:
            cells = [(int(r), int(c)) for r, c in zip(rng.integers(0, 6, 3),
                                                       rng.integers(0, 7, 3))]
            cands = []
            for r, c in cells:
                x, y = grid.center_xy(r, c)
                cands.append(Candidate(r, c, grid_id(r, c, 7), x, y, float(r + c)))
            domains[pid] = cands
        constraints = []
        if case % 2 == 0:
            constraints.append(Constraint("flow", "flows_to", "P0", "P1", ["g"]))
        if case % 3 == 0:
            constraints.append(Constraint("indep", "disjoint_upstream", "P1", "P2", ["g"]))
        roster = Roster(
            name=f"rand{case}", path=Path("r.json"), grids={"g": "g.asc"},
            probes=probes, constraints=constraints, grid_ref="g",
        )
        fast = solve_assignment(roster, {"g": grid}, domains, diagnose_if_infeasible=False)
        brute = brute_force_solve(roster, domains, {"g": grid})
        assert fast.status == brute.status, (case, fast.status, brute.status)
        if fast.status == "optimal":
            fast_cells = {p: (c.row, c.col) for p, c in fast.assignment.items()}
            brute_cells = {p: (c.row, c.col) for p, c in brute.assignment.items()}
            assert fast_cells == brute_cells, (case, fast_cells, brute_cells)


def test_infeasible_diagnosis_lists_stuck_relation_and_season_dump(tmp_path: Path):
    # Two versions: v1 has A->B, v2 removes the branch entirely.
    v1 = [
        [1, 4, 1, 1],
        [1, 4, 1, 1],
        [1, 4, 1, 1],
        [1, 4, 1, 1],
    ]
    v2 = [
        [32, 1, 1, 1],
        [16, 16, 1, 1],
        [16, 16, 1, 1],
        [16, 16, 1, 1],
    ]
    p1 = write_grid(tmp_path / "v1.asc", v1)
    p2 = write_grid(tmp_path / "v2.asc", v2)
    roster_json = {
        "name": "stuck",
        "grids": {"season1": str(p1), "season2": str(p2)},
        "grid_ref": "season1",
        "report_season": "season2",
        "require_routable_versions": ["season1"],
        "probes": [
            {"id": "U", "nominal": {"row": 0, "col": 1},
             "range": {"type": "cells", "cells": [[1, 1]]}},
            {"id": "D", "nominal": {"row": 3, "col": 1},
             "range": {"type": "cells", "cells": [[3, 1]]}},
        ],
        "constraints": [
            {"id": "must_connect_both", "type": "flows_to", "a": "U", "b": "D",
             "versions": ["season1", "season2"]},
        ],
    }
    rf = tmp_path / "roster.json"
    rf.write_text(json.dumps(roster_json), encoding="utf-8")
    roster = load_roster(rf)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    result = solve_assignment(roster, grids, domains)
    assert result.status == "infeasible"
    diagnosis = diagnose_roster(roster, grids, domains)
    assert diagnosis.stuck_constraint_ids == ["must_connect_both"]
    assert diagnosis.season_dump_version == "season2"
    assert "-1" not in diagnosis.season_dump_text  # this toy uses codes only
    assert "R00" in diagnosis.season_dump_text or "rows" in diagnosis.season_dump_text
    # The v1 pair connects; the v2 pair does not.
    ev = Evaluator(roster, grids)
    cells = {"U": (1, 1), "D": (3, 1)}
    outcome = ev.outcome(roster.constraints[0], cells)
    by_version = {vc.version: vc.ok for vc in outcome.versions}
    assert by_version == {"season1": True, "season2": False}


@pytest.mark.skipif(not SEASON2_GRID.exists(),
                    reason="run probe_placement.pipeline to generate season2 grid")
def test_committed_infeasible_east_branch_is_stuck_on_real_grids():
    roster = load_roster(INFEASIBLE_ROSTER)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    diagnosis = diagnose_roster(roster, grids, domains)
    assert diagnosis.stuck_constraint_ids == ["signed_east_branch_both_seasons"]
    pd = diagnosis.pair_diagnoses[0]
    assert pd.feasible_pairs == 0
    # Every candidate pair is reachable in season1 but broken in season2.
    for row in pd.pair_rows:
        assert row["versions"]["season1"]["ok"] is True
        assert row["versions"]["season2"]["ok"] is False
    assert diagnosis.season_dump_text and "rows" in diagnosis.season_dump_text


@pytest.mark.skipif(not SEASON2_GRID.exists(),
                    reason="run probe_placement.pipeline to generate season2 grid")
def test_committed_reference_scenario_constraints_hold_on_real_grids():
    roster = load_roster(REFERENCE_ROSTER)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    result = solve_assignment(roster, grids, domains)
    assert result.status == "optimal"
    assert all(oc.ok for oc in result.constraint_outcomes)
    # IB must move off the shared main confluence to the disjoint tributary mouth.
    assert (result.assignment["IB"].row, result.assignment["IB"].col) == (54, 269)
    assert result.assignment["IB"].cost > 0
    # No duplicate cells across the four probes.
    cells = [(c.row, c.col) for c in result.assignment.values()]
    assert len(set(cells)) == len(cells)
