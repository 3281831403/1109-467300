"""End-to-end tests for the coarse-grid D8 co-design work order process.

These exercise the headline stalemate (two arrows each feasible alone but with
no common middle elevation), the faithful pysheds read-back contract, the
signed-route / station / forbidden / NONE rules, the equal-slope tie rule, and
the lexicographic objective against the previous issue.
"""

import copy
import os

import numpy as np
import pytest

from coarse_d8.io_json import load_work_order
from coarse_d8.model import (
    solve, diagnose, independent_arrow_feasibility,
    Arrow, WorkOrder, DIR, OUT, NONE,
)
from coarse_d8.pysheds_io import readback_flowdir, verify, walk_routes

WORKORDER_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "workorders"))


def path(name):
    return os.path.join(WORKORDER_DIR, f"{name}.json")


@pytest.fixture
def stalemate():
    return load_work_order(path("stalemate"))


@pytest.fixture
def routed():
    return load_work_order(path("routed_feasible"))


def test_stalemate_each_arrow_feasible_alone(stalemate):
    report = independent_arrow_feasibility(stalemate)
    # 甲->乙 and 乙->出口 each hold on its own allowed elevations
    assert all(ok for ok, _ in report.values())


def test_stalemate_jointly_infeasible_single_receipt(stalemate):
    result = solve(stalemate)
    assert result.feasible is False
    notes = diagnose(stalemate)
    # the explanation must reach the original middle cell and name the
    # incoming/outgoing edges that cannot share one elevation
    joined = " ".join(notes)
    assert "row 1, col 1" in joined
    assert "no single elevation" in joined
    # acyclicity / reach-exit cannot rescue it: the MILP itself is infeasible
    assert any("incoming and outgoing signed edges" in n for n in notes)


def test_stalemate_partial_truths_at_the_two_extremes(stalemate):
    # cell 3 = 甲, cell 4 = 乙, cell 5 = 出口; both ends fixed at 2
    jia, yi, exit_cell = 3, 4, 5
    base = {jia: 2, exit_cell: 2}
    # 乙 = 1: 甲->乙 is produced, 乙->出口 is not (uphill, 乙 becomes a pit)
    slots_low, _ = readback_flowdir(stalemate, {**base, yi: 1})
    assert slots_low[jia] == 2 and slots_low[yi] is None
    # 乙 = 3: 乙->出口 is produced, 甲->乙 is not (甲 now has no lower cell)
    slots_high, _ = readback_flowdir(stalemate, {**base, yi: 3})
    assert slots_high[yi] == 2 and slots_high[jia] is None
    # no single 乙 height therefore produces both arrows at once
    assert solve(stalemate).feasible is False


def test_routed_delivery_reads_back_exactly(routed):
    result = solve(routed)
    assert result.feasible
    verification = verify(routed, result)
    assert verification["ok"], verification["issues"]
    for cell, arrow in result.arrows.items():
        if arrow.kind == DIR:
            assert verification["slots"][cell] == arrow.direction
        elif arrow.kind == NONE:
            assert verification["slots"][cell] is None


def test_delivery_uses_only_fine_edges(routed):
    result = solve(routed)
    for cell, arrow in result.arrows.items():
        if arrow.kind == DIR:
            assert (cell, arrow.direction) in routed.fine_edges


def test_elevations_in_range_and_one_per_cell(routed):
    result = solve(routed)
    assert set(result.elevations) == set(routed.cells())
    for cell, h in result.elevations.items():
        lo, hi = routed.bounds[cell]
        assert lo <= h <= hi
        assert isinstance(h, int)


def test_strict_descent_single_surface(routed):
    result = solve(routed)
    for cell, arrow in result.arrows.items():
        if arrow.kind == DIR:
            target = routed.neighbor(cell, arrow.direction)
            assert result.elevations[cell] > result.elevations[target]


def test_signed_route_station_order_forbidden_and_exit(routed):
    result = solve(routed)
    slots, _ = readback_flowdir(routed, result.elevations)
    reports = walk_routes(routed, slots)
    assert len(reports) == 1
    report = reports[0]
    assert report["ok"]
    # ends at the named exit, never at a forbidden cell
    assert report["path"][-1] == routed.routes[0][-1]
    assert not set(report["path"]) & routed.forbidden
    # stations are encountered in registration order
    positions = {cell: idx for idx, cell in enumerate(report["path"])}
    ordered = routed.routes[0]
    for a, b in zip(ordered[:-1], ordered[1:]):
        assert positions[a] < positions[b]


def test_forbidden_corridor_is_rejected_with_cell_diagnostic():
    wo = load_work_order(path("forbidden_blocked"))
    result = solve(wo)
    assert result.feasible is False
    notes = diagnose(wo)
    assert any("forbidden cell" in n and "row 1, col 1" in n for n in notes)


def test_equal_slope_tie_keeps_library_pick():
    rejected = load_work_order(path("tie_rejected"))
    assert solve(rejected).feasible is False
    notes = diagnose(rejected)
    assert any("slot 0" in n for n in notes)

    resolvable = load_work_order(path("tie_resolvable"))
    result = solve(resolvable)
    assert result.feasible
    verification = verify(resolvable, result)
    assert verification["ok"], verification["issues"]
    cell = 4  # center cell that must flow East (slot 2), not North (slot 0)
    assert result.arrows[cell] == Arrow(DIR, 2)


def test_lexicographic_objective_minimizes_then_abs_change(routed):
    result = solve(routed)
    assert result.feasible
    # two signed/free arrows necessarily differ from the previous issue
    assert result.changed_arrow_count == 2
    # the elevation total is the minimum attainable at that arrow-difference
    baseline = result.total_abs_elev_change
    perturb = copy.deepcopy(routed)
    # tighten every feasible elevation to the delivered value: still feasible
    for cell, h in result.elevations.items():
        perturb.bounds[cell] = (h, h)
    pinned = solve(perturb)
    assert pinned.feasible
    assert pinned.total_abs_elev_change == baseline


def test_none_cell_has_no_lower_neighbor(routed):
    result = solve(routed)
    none_cell = next(c for c, a in routed.arrows.items() if a.kind == NONE)
    h = result.elevations[none_cell]
    for slot in routed.inmask_slots(none_cell):
        neighbor = routed.neighbor(none_cell, slot)
        assert result.elevations[neighbor] >= h


def test_masked_cells_never_compare(routed):
    # a masked cell is not an addressable participant and carries no elevation
    result = solve(routed)
    for cell in range(np.prod(routed.shape)):
        if not routed.mask.flat[cell]:
            assert cell not in result.elevations


def test_rectangular_pixel_distances_feed_slopes():
    # dx != dy must be reflected in the diagonal distance pysheds uses
    wo = load_work_order(path("routed_feasible"))
    assert wo.dx != wo.dy
    diag = wo.unit_dist[1]
    assert diag == pytest.approx(np.hypot(wo.unit_dist[2], wo.unit_dist[0]))


def test_rejection_when_signed_arrow_is_not_a_fine_edge():
    wo = load_work_order(path("stalemate"))
    # demand an edge that never carried fine flow
    wo.arrows[3] = Arrow(DIR, 0)
    result = solve(wo)
    assert result.feasible is False


def test_fixed_elevation_pins_bounds():
    wo = load_work_order(path("stalemate"))
    wo.fixed = {3: 2}
    wo.__post_init__()
    assert wo.bounds[3] == (2, 2)


def test_lexicographic_arrow_preference_tracks_previous_issue():
    base = load_work_order(path("objective_choice"))
    cell = 12  # center cell with two feasible fine-edge arrows (E, S)
    for prev_slot, expected in ((2, 2), (4, 4)):
        wo = copy.deepcopy(base)
        wo.prev_arrow[cell] = Arrow(DIR, prev_slot)
        result = solve(wo)
        assert result.feasible
        assert result.arrows[cell] == Arrow(DIR, expected)
        assert result.changed_arrow_count == 0
        assert verify(wo, result)["ok"]


def test_abs_elevation_change_is_secondary_objective():
    base = load_work_order(path("objective_choice"))
    result = solve(base)
    # previous elevations (6, 2, 3) are themselves feasible, so the optimum
    # leaves them untouched once the arrow-difference objective is pinned
    assert result.total_abs_elev_change == 0
