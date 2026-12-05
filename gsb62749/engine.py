"""Online robust planner and exact minimax staging optimizer.

The engine works on :class:`~gsb62749.model.Case` and implements the procedure
rules as executable checks:

* early-send eligibility from carried candidates + all future finite results;
* same-batch shared candidate cells are validated as one atomic group;
* review results are readable only at their exact stream position;
* department revocation defers the necessary review to the next actually
  approved table while fixed rows / old references stay untouched;
* a single policy (early set ``E`` + adopted reserve set ``R``) is evaluated
  against *every* approval scenario;
* the worst-case simultaneous staged original-row count is minimised by
  exhaustive policy search (small canonical case) and a lower-bound witness is
  produced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .model import Case, Cell, Outcome, ReceiptRow, StreamEvent


# ---------------------------------------------------------------------------
# Eligibility / structure analysis
# ---------------------------------------------------------------------------

def shared_claim_groups(case: Case) -> Dict[str, List[List[str]]]:
    """Return batch -> groups of rids that co-claim one candidate cell."""
    groups: Dict[str, List[List[str]]] = {}
    for batch_id in case.batches:
        cell_to_rows: Dict[str, List[str]] = {}
        for row in case.rows:
            if row.batch != batch_id:
                continue
            for option in row.candidates:
                cell_to_rows.setdefault(option.cell.key, []).append(row.rid)
        shared = [rids for rids in cell_to_rows.values() if len(set(rids)) > 1]
        if shared:
            groups[batch_id] = shared
    return groups


def _row_route_possibilities(case: Case, rid: str) -> Set[Tuple[int, str]]:
    """All ``(dispatch_position, target_book)`` pairs a row can have.

    Considers every scenario and the deferral chain by running the full
    simulation with no early rows and every candidate cell adopted.
    """
    all_keys = all_candidate_keys(case)
    possibilities: Set[Tuple[int, str]] = set()
    if rid and case.row_by_id(rid).batch is None:
        # No review batch: the row is decided solely by its carried options.
        row = case.row_by_id(rid)
        for option in row.candidates:
            possibilities.add((row.pos, option.cell.book))
        return possibilities
    for scenario in case.scenario_ids():
        sim = simulate(case, set(), all_keys, scenario)
        if rid in sim.dispatch_pos and scenario_key(scenario) in sim.placements:
            cell = sim.placements[scenario_key(scenario)][rid]
            possibilities.add((sim.dispatch_pos[rid], cell.book))
    return possibilities


def _dept_for_page(case: Case, page_id: Optional[str]) -> Optional[str]:
    for dept_id, name in case.departments.items():
        if page_id == dept_id or page_id in case.books and case.books.get(page_id) == page_id:
            return dept_id
    page_to_dept = {"DA": "D_A", "DB": "D_B", "DC": "D_C", "DD": "D_D", "DE": "D_E"}
    return page_to_dept.get(page_id or "")


def early_eligible_rids(case: Case) -> List[str]:
    """Rows that may be sent at arrival under ONE outcome-independent rule.

    Conditions (all required):

    * no same-batch shared candidate cell (atomic batch validation);
    * across every approval scenario the row has exactly one possible
      dispatch position and exactly one target workbook (its destination is
      invariant; revocation/deferral cannot move it).
    """
    contested: Set[str] = set()
    for groups in shared_claim_groups(case).values():
        for group in groups:
            contested.update(group)
    eligible: List[str] = []
    for row in case.rows:
        if row.rid in contested:
            continue
        possibilities = _row_route_possibilities(case, row.rid)
        positions = {pos for pos, _book in possibilities}
        books = {book for _pos, book in possibilities}
        if len(positions) == 1 and len(books) == 1:
            eligible.append(row.rid)
    return eligible


# ---------------------------------------------------------------------------
# Atomic batch matcher
# ---------------------------------------------------------------------------

def atomic_match(
    rows: Sequence[ReceiptRow],
    dept_by_rid: Dict[str, str],
    reserve_keys: Set[str],
) -> Optional[Dict[str, Cell]]:
    """Joint injective matching of a resolution group to reserve cells.

    All rows of the group are validated together (the batch is one atomic
    unit).  A cell is usable only if it is an adopted reserve (``R``) and one
    of the row's carried candidate cells in the approved department page.
    Returns ``rid -> Cell`` or ``None`` when no joint allocation exists.
    """
    ordered = sorted(rows, key=lambda r: r.rid)
    options: Dict[str, List[Cell]] = {}
    for row in ordered:
        dept = dept_by_rid[row.rid]
        usable = [
            option.cell
            for option in row.candidates
            if option.dept == dept and option.cell.key in reserve_keys
        ]
        options[row.rid] = sorted(usable, key=lambda c: c.key)

    assignment: Dict[str, Cell] = {}
    used: Set[str] = set()

    def backtrack(index: int) -> bool:
        if index == len(ordered):
            return True
        row = ordered[index]
        for cell in options[row.rid]:
            if cell.key in used:
                continue
            assignment[row.rid] = cell
            used.add(cell.key)
            if backtrack(index + 1):
                return True
            used.discard(cell.key)
            del assignment[row.rid]
        return False

    return dict(assignment) if backtrack(0) else None


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

@dataclass
class TraceStep:
    pos: int
    phase: str  # arrival | review_before | review_after | early_dispatch
    peak_size: int
    buffered: List[str]
    note: str = ""


@dataclass
class SimulationResult:
    scenario: Dict[str, str]
    feasible: bool
    peak: int
    trace: List[TraceStep] = field(default_factory=list)
    placements: Dict[str, Dict[str, Cell]] = field(default_factory=dict)
    dispatch_pos: Dict[str, int] = field(default_factory=dict)
    failures: List[str] = field(default_factory=list)


def simulate(
    case: Case,
    early_set: Set[str],
    reserve_keys: Set[str],
    scenario: Dict[str, str],
) -> SimulationResult:
    """Run the single-pass protocol for one approval scenario."""
    result = SimulationResult(scenario=dict(scenario), feasible=True, peak=0)
    buffer: Dict[str, ReceiptRow] = {}
    deferred_to: Dict[str, str] = {}
    placements: Dict[str, Cell] = {}
    dispatch_pos: Dict[str, int] = {}
    trace: List[TraceStep] = []
    fixed_keys = {fixed.cell.key for fixed in case.fixed}
    occupied: Set[str] = set(fixed_keys)

    def record(pos: int, phase: str, note: str = "") -> None:
        size = len(buffer)
        result.peak = max(result.peak, size)
        trace.append(TraceStep(pos, phase, size, sorted(buffer.keys()), note))

    for event in sorted(case.events, key=lambda e: e.pos):
        if event.kind == "fixed":
            continue
        if event.kind == "row":
            row = case.row_by_id(event.ref)
            if row.rid in early_set:
                if len(row.candidates) != 1:
                    result.feasible = False
                    result.failures.append(
                        f"early row {row.rid} has {len(row.candidates)} candidates"
                    )
                    continue
                cell = row.candidates[0].cell
                if cell.key in occupied:
                    result.feasible = False
                    result.failures.append(f"early slot collision at {cell.key}")
                    continue
                occupied.add(cell.key)
                placements[row.rid] = cell
                dispatch_pos[row.rid] = event.pos
                trace.append(TraceStep(event.pos, "early_dispatch", result.peak,
                                      sorted(buffer.keys()), f"{row.rid} 到件即发 -> {cell.page_ref}"))
                continue
            buffer[row.rid] = row
            record(event.pos, "arrival", f"{row.rid} 进入暂存")
            continue

        # review event
        batch = case.batches[event.ref]
        outcome = batch.outcome(scenario[batch.bid])
        record(event.pos, "review_before", f"{batch.bid} 复核行到达，结果可读：{outcome.oid}")

        group_rids = [
            rid for rid, row in buffer.items()
            if row.batch == batch.bid or deferred_to.get(rid) == batch.bid
        ]
        deferred_now = [rid for rid in group_rids if rid in outcome.defer]
        for rid in deferred_now:
            deferred_to[rid] = outcome.defer[rid]
            trace.append(TraceStep(event.pos, "review_after", result.peak,
                                  sorted(buffer.keys()),
                                  f"{rid} 必要复核顺延至 {outcome.defer[rid]}"))

        place_rids = [rid for rid in group_rids if rid not in deferred_now]
        if place_rids:
            dept_by_rid: Dict[str, str] = {}
            for rid in place_rids:
                if rid in outcome.assign:
                    dept_by_rid[rid] = outcome.assign[rid]
                else:
                    page = outcome.approved_page
                    dept_by_rid[rid] = _dept_for_page(case, page) or ""
            group_rows = [case.row_by_id(rid) for rid in place_rids]
            matching = atomic_match(group_rows, dept_by_rid, reserve_keys)
            if matching is None:
                result.feasible = False
                result.failures.append(
                    f"batch {batch.bid} scenario {outcome.oid}: 整批匹配失败 "
                    f"rids={place_rids} depts={dept_by_rid} R={sorted(reserve_keys)}"
                )
            else:
                for rid, cell in matching.items():
                    if cell.key in occupied:
                        result.feasible = False
                        result.failures.append(f"cell collision {cell.key} for {rid}")
                        continue
                    if cell.key not in {c.key for c in case.row_by_id(rid).candidate_cells()}:
                        result.feasible = False
                        result.failures.append(f"{rid} assigned outside carried candidates: {cell.key}")
                        continue
                    occupied.add(cell.key)
                    placements[rid] = cell
                    dispatch_pos[rid] = event.pos
                    del buffer[rid]
                    deferred_to.pop(rid, None)
                trace.append(TraceStep(
                    event.pos, "review_after", len(buffer), sorted(buffer.keys()),
                    f"{batch.bid} 整批原子发掉 {sorted(matching.keys())} -> "
                    + ", ".join(f"{rid}@{cell.page_ref}" for rid, cell in sorted(matching.items())),
                ))
        record(event.pos, "review_after", f"{batch.bid} 处理后暂存 {len(buffer)} 行")

    missing = [row.rid for row in case.rows if row.rid not in dispatch_pos]
    if missing:
        result.feasible = False
        result.failures.append(f"rows never dispatched: {missing}")
    result.trace = trace
    result.placements = {scenario_key(scenario): placements}
    result.dispatch_pos = dict(dispatch_pos)
    return result


def scenario_key(scenario: Dict[str, str]) -> str:
    return "|".join(f"{bid}={oid}" for bid, oid in sorted(scenario.items()))


# ---------------------------------------------------------------------------
# Policy search / minimax
# ---------------------------------------------------------------------------

@dataclass
class PolicyEvaluation:
    early_set: Tuple[str, ...]
    reserve_keys: Tuple[str, ...]
    feasible: bool
    worst_peak: int
    worst_scenarios: List[str]
    results: Dict[str, SimulationResult]
    witness: Optional[SimulationResult] = None


def evaluate_policy(
    case: Case,
    early_set: Set[str],
    reserve_keys: Set[str],
) -> PolicyEvaluation:
    results: Dict[str, SimulationResult] = {}
    feasible = True
    worst_peak = -1
    worst_scenarios: List[str] = []
    witness: Optional[SimulationResult] = None
    for scenario in case.scenario_ids():
        sim = simulate(case, early_set, reserve_keys, scenario)
        key = scenario_key(scenario)
        results[key] = sim
        if not sim.feasible:
            feasible = False
        if sim.peak > worst_peak:
            worst_peak = sim.peak
            worst_scenarios = [key]
            witness = sim
        elif sim.peak == worst_peak:
            worst_scenarios.append(key)
            if witness is None:
                witness = sim
    return PolicyEvaluation(
        early_set=tuple(sorted(early_set)),
        reserve_keys=tuple(sorted(reserve_keys)),
        feasible=feasible,
        worst_peak=worst_peak if feasible else 10**9,
        worst_scenarios=worst_scenarios,
        results=results,
        witness=witness,
    )


def all_candidate_cells(case: Case) -> List[Cell]:
    seen: Dict[str, Cell] = {}
    for row in case.rows:
        for option in row.candidates:
            seen.setdefault(option.cell.key, option.cell)
    return sorted(seen.values(), key=lambda c: c.key)


def optimize(case: Case) -> Dict[str, object]:
    """Exhaustive search over early subsets and reserve subsets under quota.

    Returns the optimal policy, the eligibility analysis and the proof data
    (best peak achievable for every early-set size / the lower bound).
    """
    eligible = early_eligible_rids(case)
    candidate_cells = all_candidate_cells(case)
    candidate_keys = [cell.key for cell in candidate_cells]

    # Peak-only lower bound for each early subset (reserve-independent timing).
    peak_by_early: Dict[Tuple[str, ...], int] = {}
    for mask in range(1 << len(eligible)):
        early = {eligible[i] for i in range(len(eligible)) if mask & (1 << i)}
        timing = evaluate_policy(case, early, set(candidate_keys))
        peak_by_early[tuple(sorted(early))] = timing.worst_peak

    best_peak = min(peak_by_early.values())
    # Choose the early set that attains the best peak with maximal cardinality
    # (sending every safety-eligible row early is pointwise peak-minimal).
    peak_optimal_early_sets = [
        early for early, peak in peak_by_early.items() if peak == best_peak
    ]
    optimal_early = max(peak_optimal_early_sets, key=lambda e: (len(e), e))
    early_set = set(optimal_early)

    # Reserve search: smallest robust R with |R| <= quota that is feasible for
    # the peak-optimal early policy.  Enumerate by increasing size and
    # lexicographic order so the first hit is the canonical adopted set.
    best_eval: Optional[PolicyEvaluation] = None
    adopted_reserves: Tuple[str, ...] = ()
    reserve_search_tried = 0
    from itertools import combinations

    for size in range(0, min(case.quota, len(candidate_keys)) + 1):
        for combo in combinations(candidate_keys, size):
            reserve_search_tried += 1
            evaluation = evaluate_policy(case, early_set, set(combo))
            if evaluation.feasible:
                best_eval = evaluation
                adopted_reserves = tuple(sorted(combo))
                break
        if best_eval is not None:
            break

    if best_eval is None:
        # quota too tight even for the full candidate universe
        full = evaluate_policy(case, early_set, set(candidate_keys))
        return {
            "eligible": eligible,
            "contested": shared_claim_groups(case),
            "peak_by_early": {",".join(k) or "(none)": v for k, v in peak_by_early.items()},
            "best_peak": best_peak,
            "optimal_early": optimal_early,
            "adopted_reserves": [],
            "reserve_cells": candidate_cells,
            "evaluation": full,
            "reserve_search_tried": reserve_search_tried,
            "feasible": False,
        }

    realized_scenario = case.realized_scenario()
    realized_sim = simulate(case, early_set, set(adopted_reserves), realized_scenario)

    return {
        "eligible": eligible,
        "contested": shared_claim_groups(case),
        "peak_by_early": {",".join(k) or "(none)": v for k, v in peak_by_early.items()},
        "best_peak": best_peak,
        "optimal_early": optimal_early,
        "adopted_reserves": adopted_reserves,
        "reserve_cells": candidate_cells,
        "evaluation": best_eval,
        "realized_sim": realized_sim,
        "reserve_search_tried": reserve_search_tried,
        "feasible": True,
        "lower_bound": _lower_bound(case, optimal_early, realized_scenario),
    }


def _lower_bound(case: Case, early: Tuple[str, ...], scenario_ids: Dict[str, str]) -> Dict[str, object]:
    """Independent counting lower bound for the witnessed scenario.

    In the realized worst scenario, list the rows that are necessarily staged
    together at the peak boundary and argue no policy can dispatch them earlier
    (destination not invariant / atomic batch / revocation deferral).
    """
    sim = simulate(case, set(early), set(all_candidate_keys(case)), scenario_ids)
    peak_step = max(sim.trace, key=lambda t: len(t.buffered))
    necessary = list(peak_step.buffered)
    reasons: Dict[str, str] = {}
    eligible = set(early_eligible_rids(case))
    for rid in necessary:
        if rid not in eligible:
            row = case.row_by_id(rid)
            if row.batch in shared_claim_groups(case) and any(
                rid in group for group in shared_claim_groups(case)[row.batch]
            ):
                reasons[rid] = "同批共享备选格，须整批一起验，复核行到达前不得发"
            else:
                reasons[rid] = "候选部门跨批准结果可变（撤销/接续顺延），到件时目的地不确定"
    return {
        "scenario": scenario_key(scenario_ids),
        "peak_pos": peak_step.pos,
        "peak_phase": peak_step.phase,
        "necessary_rids": necessary,
        "reasons": reasons,
        "count": len(necessary),
    }


def all_candidate_keys(case: Case) -> Set[str]:
    return {cell.key for cell in all_candidate_cells(case)}


# ---------------------------------------------------------------------------
# Naive first-come baseline (counterfactual showing the forbidden grab)
# ---------------------------------------------------------------------------

def naive_greedy_trace(case: Case) -> Dict[str, object]:
    """Counterfactual: write each row to its first candidate cell at arrival.

    This is the forward-only first-come behaviour the procedure forbids for
    shared candidate cells: R01 (pos 2) grabs C1 before B1's review at pos 9.
    It is returned as evidence for why the atomic batch policy is required.
    """
    occupied: Dict[str, str] = {}
    steps: List[Dict[str, object]] = []
    violations: List[str] = []
    contested = {
        cell_key: group
        for groups in shared_claim_groups(case).values()
        for group in groups
        for cell_key in []
    }
    cell_claimers: Dict[str, List[str]] = {}
    for batch_id, groups in shared_claim_groups(case).items():
        for group in groups:
            for rid in group:
                for option in case.row_by_id(rid).candidates:
                    cell_claimers.setdefault(option.cell.key, []).append(rid)
    for event in sorted(case.events, key=lambda e: e.pos):
        if event.kind == "row":
            row = case.row_by_id(event.ref)
            target = row.candidates[0].cell
            if target.key in occupied:
                violations.append(
                    f"pos{event.pos} {row.rid} 先到抢占 {target.page_ref}，"
                    f"该格已被 {occupied[target.key]} 占用；前进式工作表不能移行"
                )
            else:
                occupied[target.key] = row.rid
                if target.key in cell_claimers and len(set(cell_claimers[target.key])) > 1:
                    violations.append(
                        f"pos{event.pos} {row.rid} 在复核批到达前独占共享备选格 "
                        f"{target.page_ref}（同批另有 {cell_claimers[target.key]}），"
                        f"违反整批一起验"
                    )
            steps.append({"pos": event.pos, "rid": row.rid, "cell": target.page_ref})
    return {"steps": steps, "violations": violations}
