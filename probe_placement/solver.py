"""Exact min-total-displacement assignment under flow-network constraints."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .grids import FlowGrid, TraceResult, format_cell
from .roster import Candidate, Roster, build_domains, load_grids, nearest_baseline

Cell = tuple[int, int]


@dataclass
class VersionCheck:
    version: str
    ok: bool
    detail: str
    trace: TraceResult | None = None
    overlap: int | None = None
    catch_a: int | None = None
    catch_b: int | None = None


@dataclass
class ConstraintOutcome:
    id: str
    kind: str
    a: str
    b: str
    ok: bool
    versions: list[VersionCheck]


@dataclass
class SolveResult:
    status: str  # "optimal" | "infeasible"
    roster_name: str
    assignment: dict[str, Candidate] = field(default_factory=dict)
    total_cost: float | None = None
    tie_key: tuple[int, ...] = ()
    nodes: int = 0
    elapsed_seconds: float = 0.0
    constraint_outcomes: list[ConstraintOutcome] = field(default_factory=list)
    baseline: dict[str, Candidate] = field(default_factory=dict)
    baseline_outcomes: list[ConstraintOutcome] = field(default_factory=list)
    baseline_duplicates: list[list[str]] = field(default_factory=list)
    empty_domains: list[str] = field(default_factory=list)
    diagnosis: "Diagnosis | None" = None

    def assignment_rows(self) -> list[dict[str, Any]]:
        rows = []
        for probe_id, cand in self.assignment.items():
            rows.append({"probe": probe_id, "candidate": cand.as_dict(), "cost": cand.cost})
        return rows


class Evaluator:
    """Constraint predicates with cached D8 walks and catchment sets."""

    def __init__(self, roster: Roster, grids: dict[str, FlowGrid]) -> None:
        self.roster = roster
        self.grids = grids
        self._trace_cache: dict[tuple[str, Cell, Cell], TraceResult] = {}

    def _trace(self, version: str, up: Cell, down: Cell) -> TraceResult:
        key = (version, up, down)
        if key not in self._trace_cache:
            self._trace_cache[key] = self.grids[version].path_between(up, down)
        return self._trace_cache[key]

    def flows_outcome(self, con, cells: dict[str, Cell], full_trace: bool = True) -> ConstraintOutcome:
        up, down = cells[con.a], cells[con.b]
        checks: list[VersionCheck] = []
        all_ok = True
        for version in con.versions:
            trace = self._trace(version, up, down)
            ok = trace.reached_target
            all_ok = all_ok and ok
            if ok:
                detail = f"path reaches target in {len(trace.path)} D8 steps"
            else:
                terminal = trace.terminal or up
                detail = (
                    f"no route to target; walk ended status={trace.status} "
                    f"reason={trace.reason} at cell (row={terminal[0]}, col={terminal[1]})"
                )
            checks.append(VersionCheck(
                version=version, ok=ok, detail=detail,
                trace=trace if full_trace else None,
            ))
        return ConstraintOutcome(con.id, con.kind, con.a, con.b, all_ok, checks)

    def disjoint_outcome(self, con, cells: dict[str, Cell], full_trace: bool = True) -> ConstraintOutcome:
        ca, cb = cells[con.a], cells[con.b]
        checks: list[VersionCheck] = []
        all_ok = True
        for version in con.versions:
            grid = self.grids[version]
            catch_a = grid.upstream_catchment(*ca)
            catch_b = grid.upstream_catchment(*cb)
            overlap = len(catch_a & catch_b)
            ok = overlap == 0
            all_ok = all_ok and ok
            detail = (
                f"upstream cells: {con.a}={len(catch_a)}, {con.b}={len(catch_b)}, "
                f"shared={overlap}"
            )
            checks.append(VersionCheck(
                version=version, ok=ok, detail=detail, overlap=overlap,
                catch_a=len(catch_a), catch_b=len(catch_b),
            ))
        return ConstraintOutcome(con.id, con.kind, con.a, con.b, all_ok, checks)

    def outcome(self, con, cells: dict[str, Cell], full_trace: bool = True) -> ConstraintOutcome:
        if con.kind == "flows_to":
            return self.flows_outcome(con, cells, full_trace)
        if con.kind == "disjoint_upstream":
            return self.disjoint_outcome(con, cells, full_trace)
        raise ValueError(f"unknown constraint kind {con.kind!r}")

    def constraint_ok(self, con, cells: dict[str, Cell]) -> bool:
        return self.outcome(con, cells, full_trace=False).ok


@dataclass
class PairDiagnosis:
    constraint_id: str
    kind: str
    a: str
    b: str
    a_candidates: list[Candidate]
    b_candidates: list[Candidate]
    pair_rows: list[dict[str, Any]]
    feasible_pairs: int
    stuck: bool


@dataclass
class Diagnosis:
    pair_diagnoses: list[PairDiagnosis]
    stuck_constraint_ids: list[str]
    season_dump_version: str | None
    season_dump_text: str | None
    notes: list[str] = field(default_factory=list)


def _duplicate_groups(assignment: dict[str, Candidate]) -> list[list[str]]:
    by_cell: dict[Cell, list[str]] = {}
    for pid, cand in assignment.items():
        by_cell.setdefault((cand.row, cand.col), []).append(pid)
    return [pids for pids in by_cell.values() if len(pids) > 1]


def diagnose_roster(
    roster: Roster,
    grids: dict[str, FlowGrid] | None = None,
    domains: dict[str, list[Candidate]] | None = None,
) -> Diagnosis:
    grids = grids or load_grids(roster)
    domains = domains or build_domains(roster, grids)
    evaluator = Evaluator(roster, grids)
    pair_diagnoses: list[PairDiagnosis] = []
    stuck_ids: list[str] = []
    notes: list[str] = []

    for con in roster.constraints:
        dom_a = domains.get(con.a, [])
        dom_b = domains.get(con.b, [])
        rows: list[dict[str, Any]] = []
        feasible = 0
        for cand_a in dom_a:
            for cand_b in dom_b:
                cells = {con.a: (cand_a.row, cand_a.col), con.b: (cand_b.row, cand_b.col)}
                outcome = evaluator.outcome(con, cells, full_trace=False)
                version_bits = {}
                for vc in outcome.versions:
                    version_bits[vc.version] = {"ok": vc.ok, "detail": vc.detail}
                pair_ok = outcome.ok
                feasible += int(pair_ok)
                rows.append({
                    "a_cell": format_cell(cand_a.row, cand_a.col),
                    "b_cell": format_cell(cand_b.row, cand_b.col),
                    "a_gid": cand_a.gid,
                    "b_gid": cand_b.gid,
                    "ok": pair_ok,
                    "versions": version_bits,
                })
        stuck = feasible == 0
        if stuck:
            stuck_ids.append(con.id)
            notes.append(
                f"关系 {con.id}（{con.kind}：{con.a}→{con.b}）在全部候选对中，"
                f"没有任何一对能同时满足版本 {'、'.join(con.versions)} 的约束"
            )
        pair_diagnoses.append(PairDiagnosis(
            constraint_id=con.id, kind=con.kind, a=con.a, b=con.b,
            a_candidates=dom_a, b_candidates=dom_b, pair_rows=rows,
            feasible_pairs=feasible, stuck=stuck,
        ))

    dump_version = roster.report_season if roster.report_season in grids else (
        roster.report_season if roster.report_season else next(iter(grids))
    )
    dump_text = None
    if stuck_ids:
        dump_text = _build_season_dump(roster, grids[dump_version], pair_diagnoses, stuck_ids)
    return Diagnosis(
        pair_diagnoses=pair_diagnoses,
        stuck_constraint_ids=stuck_ids,
        season_dump_version=dump_version if stuck_ids else None,
        season_dump_text=dump_text,
        notes=notes,
    )


def _build_season_dump(
    roster: Roster, grid: FlowGrid,
    pair_diagnoses: list[PairDiagnosis], stuck_ids: list[str],
) -> str:
    interest: set[Cell] = set()
    markers: dict[Cell, str] = {}
    marker_letters = {"a": "A", "b": "B"}
    for pd in pair_diagnoses:
        if pd.constraint_id not in stuck_ids:
            continue
        for idx, cand in enumerate(pd.a_candidates):
            cell = (cand.row, cand.col)
            interest.add(cell)
            markers.setdefault(cell, "A" if idx == 0 else "a")
        for idx, cand in enumerate(pd.b_candidates):
            cell = (cand.row, cand.col)
            interest.add(cell)
            markers.setdefault(cell, "B" if idx == 0 else "b")
    # include a neighbourhood halo so the actual routing is visible
    halo: set[Cell] = set()
    for r, c in interest:
        for dr in range(-6, 7):
            for dc in range(-6, 7):
                if grid.inside(r + dr, c + dc):
                    halo.add((r + dr, c + dc))
    return grid.code_window_text(
        rows=[r for r, _ in halo], cols=[c for _, c in halo], marker_cells=markers
    )


def solve_assignment(
    roster: Roster,
    grids: dict[str, FlowGrid] | None = None,
    domains: dict[str, list[Candidate]] | None = None,
    diagnose_if_infeasible: bool = True,
) -> SolveResult:
    started = time.perf_counter()
    grids = grids or load_grids(roster)
    domains = domains or build_domains(roster, grids)
    evaluator = Evaluator(roster, grids)

    empty = [pid for pid, cands in domains.items() if not cands]
    baseline = nearest_baseline(domains)
    baseline_dups = _duplicate_groups(baseline) if baseline else []

    if empty:
        result = SolveResult(
            status="infeasible", roster_name=roster.name,
            empty_domains=empty, baseline=baseline, baseline_duplicates=baseline_dups,
            elapsed_seconds=time.perf_counter() - started,
        )
        if diagnose_if_infeasible:
            result.diagnosis = diagnose_roster(roster, grids, domains)
        return result

    degree = {probe.id: 0 for probe in roster.probes}
    for con in roster.constraints:
        degree[con.a] += 1
        degree[con.b] += 1
    ordered = sorted(
        roster.probes,
        key=lambda p: (-degree[p.id], len(domains[p.id]), p.id),
    )
    order_ids = [p.id for p in ordered]
    probe_order_index = {p.id: i for i, p in enumerate(roster.probes)}
    min_cost = {pid: min(cand.cost for cand in domains[pid]) for pid in domains}

    best_total: float | None = None
    best_tie: tuple[int, ...] | None = None
    best_assignment: dict[str, Candidate] | None = None
    nodes = 0

    assignment: dict[str, Candidate] = {}
    used_cells: set[Cell] = set()

    def newly_complete_constraints_ok(pid: str) -> bool:
        cells = {p: (cand.row, cand.col) for p, cand in assignment.items()}
        for con in roster.constraints:
            if pid not in (con.a, con.b):
                continue
            if con.a in assignment and con.b in assignment:
                if not evaluator.constraint_ok(con, cells):
                    return False
        return True

    def search(depth: int, cost_so_far: float) -> None:
        nonlocal best_total, best_tie, best_assignment, nodes
        nodes += 1
        if best_total is not None:
            remaining = order_ids[depth:]
            lower_bound = cost_so_far + sum(min_cost[pid] for pid in remaining)
            if lower_bound > best_total + 1e-12:
                return
        if depth == len(order_ids):
            tie = tuple(
                assignment[pid].gid for pid in sorted(
                    assignment, key=lambda p: probe_order_index[p]
                )
            )
            if best_total is None or cost_so_far < best_total - 1e-12 or (
                abs(cost_so_far - best_total) <= 1e-12 and tie < best_tie
            ):
                best_total = cost_so_far
                best_tie = tie
                best_assignment = dict(assignment)
            return

        pid = order_ids[depth]
        for cand in domains[pid]:
            cell = (cand.row, cand.col)
            if cell in used_cells:
                continue
            assignment[pid] = cand
            used_cells.add(cell)
            if newly_complete_constraints_ok(pid):
                search(depth + 1, cost_so_far + cand.cost)
            used_cells.discard(cell)
            del assignment[pid]

    search(0, 0.0)

    elapsed = time.perf_counter() - started
    if best_assignment is None:
        result = SolveResult(
            status="infeasible", roster_name=roster.name,
            nodes=nodes, elapsed_seconds=elapsed,
            baseline=baseline, baseline_duplicates=baseline_dups,
        )
        if diagnose_if_infeasible:
            result.diagnosis = diagnose_roster(roster, grids, domains)
        return result

    cells = {pid: (cand.row, cand.col) for pid, cand in best_assignment.items()}
    outcomes = [evaluator.outcome(con, cells) for con in roster.constraints]
    baseline_cells = {pid: (cand.row, cand.col) for pid, cand in baseline.items()}
    baseline_outcomes = (
        [evaluator.outcome(con, baseline_cells) for con in roster.constraints]
        if baseline_cells else []
    )

    result = SolveResult(
        status="optimal",
        roster_name=roster.name,
        assignment=best_assignment,
        total_cost=best_total,
        tie_key=best_tie or (),
        nodes=nodes,
        elapsed_seconds=elapsed,
        constraint_outcomes=outcomes,
        baseline=baseline,
        baseline_outcomes=baseline_outcomes,
        baseline_duplicates=baseline_dups,
    )
    return result


def brute_force_solve(roster: Roster, domains: dict[str, list[Candidate]],
                      grids: dict[str, FlowGrid]) -> SolveResult:
    """Exhaustive enumeration used by tests to validate the branch-and-bound."""
    import itertools

    evaluator = Evaluator(roster, grids)
    probe_ids = [p.id for p in roster.probes]
    best: tuple[float, tuple[int, ...], dict[str, Candidate]] | None = None
    for combo in itertools.product(*(domains[pid] for pid in probe_ids)):
        assignment = dict(zip(probe_ids, combo))
        cells = {pid: (c.row, c.col) for pid, c in assignment.items()}
        if len(set(cells.values())) != len(cells):
            continue
        if not all(evaluator.constraint_ok(con, cells) for con in roster.constraints):
            continue
        total = sum(c.cost for c in combo)
        tie = tuple(assignment[pid].gid for pid in probe_ids)
        key = (total, tie)
        if best is None or key < (best[0], best[1]):
            best = (total, tie, assignment)
    if best is None:
        return SolveResult(status="infeasible", roster_name=roster.name)
    total, tie, assignment = best
    cells = {pid: (c.row, c.col) for pid, c in assignment.items()}
    outcomes = [evaluator.outcome(con, cells) for con in roster.constraints]
    return SolveResult(
        status="optimal", roster_name=roster.name, assignment=assignment,
        total_cost=total, tie_key=tie, constraint_outcomes=outcomes,
    )
