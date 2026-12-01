"""Optimal re-timing solvers.

The objective is the minimum total absolute movement in original ns; ties
break on the lexicographically smallest tick vector in original submission
order, so an edge filed earlier wins the earlier output tick.

Two backends share one difference-constraint model:

* :mod:`scipy` ``milp`` when SciPy is installed (the default backend);
* a self-contained branch-and-bound search over interval splits, so the tool
  also runs with nothing but the Python standard library.

Neither backend enumerates grid ticks: the difference system reasons about
whole closed intervals, and branching only bisects intervals that the
constraints leave open.
"""

from __future__ import annotations

from collections.abc import Sequence

from .diffconstraints import DifferenceSystem
from .model import (
    GRID_NS,
    Edge,
    InfeasibleWorkOrder,
    Placement,
    Relation,
    Roll,
    WorkOrder,
)

#: Branch-and-bound safety valve; signed work orders in scope are small.
_NODE_BUDGET = 200_000

#: Index of the fixed anchor variable (pinned at tick zero).
_ANCHOR = 0


def solve(order: WorkOrder, backend: str = "auto") -> Roll:
    """Return the minimum-movement roll for *order*.

    *backend* is ``"auto"`` (SciPy when importable, otherwise the standard
    library search), ``"scipy"``, or ``"python"``.

    :raises InfeasibleWorkOrder: if tickets and signatures contradict each
        other. The exception names the physical edges on the contradiction
        cycle.
    """

    if not order.edges:
        return Roll(placements=(), total_movement_ns=0)

    base = _build_system(order)
    cycle = base.negative_cycle()
    if cycle is not None:
        conflict = tuple(
            order.edges[node - 1].edge_id for node in cycle if node != _ANCHOR
        )
        raise InfeasibleWorkOrder(conflict, "negative constraint cycle")

    if backend == "python":
        ticks = _solve_branch_bound(order)
    elif backend == "scipy":
        ticks = _solve_scipy(order)
    else:
        try:
            ticks = _solve_scipy(order)
        except Exception:  # SciPy missing or the MILP failed: use the fallback.
            ticks = _solve_branch_bound(order)

    placements = tuple(
        Placement(
            edge=edge,
            original_ns=edge.edge_id.original_ns,
            actual_ns=ticks[i] * GRID_NS,
            ticket=edge.ticket,
        )
        for i, edge in enumerate(order.edges)
    )
    total = sum(placement.movement_ns for placement in placements)
    return Roll(placements=placements, total_movement_ns=total)


def _build_system(
    order: WorkOrder,
    lows: Sequence[int] | None = None,
    highs: Sequence[int] | None = None,
) -> DifferenceSystem:
    """Build the difference graph.

    Edge variable *i* of the work order lives on graph node ``i + 1``; node
    :data:`_ANCHOR` is pinned at zero. Ticket bounds become anchor edges, so
    an interval that contradicts the signatures shows up as a negative cycle.
    """

    n = len(order.edges)
    system = DifferenceSystem(n + 1, anchor=_ANCHOR)
    for index, edge in enumerate(order.edges):
        node = index + 1
        lo = lows[index] if lows is not None else edge.ticket.lo_tick
        hi = highs[index] if highs is not None else edge.ticket.hi_tick
        # x_node <= hi  <=>  x_node - x_anchor <= hi
        system.add(_ANCHOR, node, hi, f"upper:{edge.edge_id}")
        # x_node >= lo  <=>  x_anchor - x_node <= -lo
        system.add(node, _ANCHOR, -lo, f"lower:{edge.edge_id}")

    # Edges of one signal keep their original weak ordering: they must not
    # reverse, but sharing one output tick stays legal (submission order is
    # preserved when the roll is written). The strict one-tick gap only comes
    # from an explicit ORDERED signature.
    last_by_signal: dict[str, int] = {}
    for index, edge in enumerate(order.edges):
        previous = last_by_signal.get(edge.edge_id.signal)
        if previous is not None:
            # x_previous <= x_index  <=>  x_previous - x_index <= 0
            system.add(index + 1, previous + 1, 0, "signal-order")
        last_by_signal[edge.edge_id.signal] = index

    for constraint in order.constraints:
        a = order.edge_index(constraint.a) + 1
        b = order.edge_index(constraint.b) + 1
        if constraint.relation is Relation.ORDERED:
            _add_ordered(system, a, b, "ordered-signature")
        else:
            system.add(b, a, 0, "same-tick")
            system.add(a, b, 0, "same-tick")
    return system


def _add_ordered(
    system: DifferenceSystem, earlier: int, later: int, label: str
) -> None:
    """Encode ``x_later - x_earlier >= 1`` as ``x_earlier - x_later <= -1``."""
    system.add(later, earlier, -1, label)


def _nearest_tick(original_ns: int) -> int:
    """Grid tick closest to an original 1 ns timestamp (halves round up)."""
    return (original_ns + GRID_NS // 2) // GRID_NS


def _cheapest_in_interval(edge: Edge, lo: int, hi: int) -> int:
    """Cheapest movement achievable inside one (sub-)interval."""
    target = _nearest_tick(edge.edge_id.original_ns)
    target = min(max(target, lo), hi)
    return abs(target * GRID_NS - edge.edge_id.original_ns)


def _movement(ticks: Sequence[int], order: WorkOrder) -> int:
    return sum(
        abs(ticks[i] * GRID_NS - order.edges[i].edge_id.original_ns)
        for i in range(len(order.edges))
    )


def _solve_branch_bound(order: WorkOrder) -> list[int]:
    n = len(order.edges)
    root_low = [edge.ticket.lo_tick for edge in order.edges]
    root_high = [edge.ticket.hi_tick for edge in order.edges]

    best_key: tuple[int, tuple[int, ...]] | None = None
    best_ticks: list[int] = []
    nodes = 0

    def search(cur_low: list[int], cur_high: list[int]) -> None:
        nonlocal best_key, best_ticks, nodes
        nodes += 1
        if nodes > _NODE_BUDGET:
            raise RuntimeError("branch-and-bound node budget exhausted")

        lower_bound = sum(
            _cheapest_in_interval(order.edges[i], cur_low[i], cur_high[i])
            for i in range(n)
        )
        if best_key is not None and lower_bound > best_key[0]:
            return

        system = _build_system(order, cur_low, cur_high)
        if system.negative_cycle() is not None:
            return

        smallest = system.minimum_solution([0, *cur_low])[1:]
        largest = system.maximum_solution([0, *cur_high])[1:]

        for candidate in (smallest, largest):
            key = (_movement(candidate, order), tuple(candidate))
            if best_key is None or key < best_key:
                best_key = key
                best_ticks = candidate

        branch = -1
        width = 0
        for i in range(n):
            span = largest[i] - smallest[i]
            if span > width:
                width = span
                branch = i
        if branch < 0:
            return

        middle = (smallest[branch] + largest[branch]) // 2
        left_high = cur_high.copy()
        left_high[branch] = min(left_high[branch], middle)
        if cur_low[branch] <= left_high[branch]:
            search(cur_low, left_high)

        right_low = cur_low.copy()
        right_low[branch] = max(right_low[branch], middle + 1)
        if right_low[branch] <= cur_high[branch]:
            search(right_low, cur_high)

    search(root_low, root_high)
    if best_key is None:  # pragma: no cover - root feasibility was checked
        raise InfeasibleWorkOrder(tuple(), "search found no roll")
    return best_ticks


def _solve_scipy(order: WorkOrder) -> list[int]:
    from scipy.optimize import Bounds, LinearConstraint, milp

    n = len(order.edges)
    lows = [edge.ticket.lo_tick for edge in order.edges]
    highs = [edge.ticket.hi_tick for edge in order.edges]

    # Variables 0..n-1: tick variables. Variables n..2n-1: absolute
    # movement auxiliaries p_i = |x_i * GRID_NS - original_i|.
    objective = [0.0] * n + [1.0] * n
    integrality = [1] * (2 * n)
    bounds = Bounds(
        [float(lo) for lo in lows] + [0.0] * n,
        [float(hi) for hi in highs] + [float("inf")] * n,
    )

    matrix: list[list[float]] = []
    upper: list[float] = []
    base = _build_system(order)
    for diff_edge in base.edges:
        if diff_edge.src == _ANCHOR or diff_edge.dst == _ANCHOR:
            continue
        row = [0.0] * (2 * n)
        row[diff_edge.dst - 1] = 1.0
        row[diff_edge.src - 1] = -1.0
        matrix.append(row)
        upper.append(float(diff_edge.weight))

    for i, edge in enumerate(order.edges):
        original = edge.edge_id.original_ns

        row_plus = [0.0] * (2 * n)
        row_plus[i] = float(GRID_NS)
        row_plus[n + i] = -1.0
        matrix.append(row_plus)
        upper.append(float(original))

        row_minus = [0.0] * (2 * n)
        row_minus[i] = -float(GRID_NS)
        row_minus[n + i] = -1.0
        matrix.append(row_minus)
        upper.append(float(-original))

    lower = [float("-inf")] * len(upper)
    result = milp(
        objective,
        integrality=integrality,
        bounds=bounds,
        constraints=LinearConstraint(matrix, lower, upper),
    )
    if not result.success:
        raise RuntimeError(f"milp did not converge: {result.message}")
    optimum = round(float(result.fun))

    # Phase two: among minimum-movement rolls pick the lexicographically
    # smallest tick vector in submission order. Weighted positional costs are
    # exact while they stay inside the float integer range; otherwise fix the
    # positions one at a time, which needs no large weights at all.
    cap_row = [0.0] * (2 * n)
    for i in range(n):
        cap_row[n + i] = 1.0
    capped_matrix = [*matrix, cap_row]
    capped_upper = [*upper, float(optimum)]
    capped_lower = [*lower, float("-inf")]
    constraints = LinearConstraint(capped_matrix, capped_lower, capped_upper)

    widest = max(hi - lo for lo, hi in zip(lows, highs, strict=True))
    if (widest + 1) ** n <= 2**53:
        base_weight = widest + 1
        tie_objective = [float(base_weight ** (n - 1 - i)) for i in range(n)] + [
            0.0
        ] * n
        tie_result = milp(
            tie_objective,
            integrality=integrality,
            bounds=bounds,
            constraints=constraints,
        )
        chosen = tie_result.x if tie_result.success else result.x
    else:  # pragma: no cover - exercised only by very large work orders
        chosen = _lexicographic_milp(
            milp, integrality, bounds, capped_matrix, capped_lower, capped_upper, n
        )
    return [int(round(chosen[i])) for i in range(n)]


def _lexicographic_milp(
    milp,  # type: ignore[no-untyped-def]
    integrality: list[int],
    bounds,
    matrix: list[list[float]],
    lower: list[float],
    upper: list[float],
    n: int,
) -> list[float]:
    """Minimize positions 0..n-1 one at a time, fixing each chosen value."""
    from scipy.optimize import LinearConstraint

    working_matrix = list(matrix)
    working_lower = list(lower)
    working_upper = list(upper)
    chosen: list[float] = []
    for position in range(n):
        objective = [0.0] * (2 * n)
        objective[position] = 1.0
        result = milp(
            objective,
            integrality=integrality,
            bounds=bounds,
            constraints=LinearConstraint(working_matrix, working_lower, working_upper),
        )
        value = int(round(float(result.x[position])))
        chosen.append(float(value))
        fix_row = [0.0] * (2 * n)
        fix_row[position] = 1.0
        working_matrix.append(fix_row)
        working_lower.append(float(value))
        working_upper.append(float(value))
    return chosen + [0.0] * n
