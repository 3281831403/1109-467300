# -*- coding: utf-8 -*-
"""Joint batch placement and per-state / robust review.

The solver works on interval arithmetic and arithmetic progressions of
aligned slots; it never enumerates a 64-bit address space.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from . import intervals as ivmod
from .model import (
    Board,
    PermissionState,
    Request,
    ReviewCase,
    Scenario,
    CertificateLedger,
    state_free_windows,
)

Interval = ivmod.Interval


@dataclass(frozen=True)
class Assignment:
    """One adoptable process-table row."""

    request: str
    start: int
    length: int

    @property
    def interval(self) -> Interval:
        return (self.start, self.start + self.length)

    def as_row(self) -> Dict[str, object]:
        return {
            "request": self.request,
            "start": self.start,
            "length": self.length,
            "start_hex": "0x%x" % self.start,
            "length_hex": "0x%x" % self.length,
            "interval": ivmod.format_iv(self.interval),
        }


@dataclass
class BatchSolution:
    """A jointly adoptable assignment tuple for one batch."""

    assignments: List[Assignment]

    def rows(self) -> List[Dict[str, object]]:
        return [a.as_row() for a in self.assignments]

    def intervals(self) -> List[Interval]:
        return [a.interval for a in self.assignments]


@dataclass
class StateReview:
    state: PermissionState
    free: List[Interval]
    batch_solutions: List[BatchSolution]
    single_solutions: Dict[str, List[BatchSolution]] = field(default_factory=dict)

    @property
    def feasible(self) -> bool:
        return bool(self.batch_solutions)

    @property
    def plan(self) -> Optional[BatchSolution]:
        return self.batch_solutions[0] if self.batch_solutions else None


@dataclass
class CaseReview:
    case: ReviewCase
    board: Board
    states: List[StateReview]
    common_free: List[Interval]
    robust_solutions: List[BatchSolution]

    @property
    def robust(self) -> Optional[BatchSolution]:
        return self.robust_solutions[0] if self.robust_solutions else None

    def robust_verified(self, solution: Optional[BatchSolution] = None) -> bool:
        """Defensive check: the fixed tuple sits in every state's free set."""
        plan = solution or self.robust
        if plan is None:
            return False
        for state_review in self.states:
            for assignment in plan.assignments:
                if not ivmod.intersect_sets(
                    [assignment.interval], state_review.free
                ):
                    # intersection non-empty but not full containment; check
                    # containment explicitly below.
                    lo, hi = assignment.interval
                    if not any(flo <= lo and hi <= fhi
                               for flo, fhi in state_review.free):
                        return False
        return True


def solve_batch(requests: Sequence[Request],
                free_windows: Sequence[Interval],
                max_solutions: int = 1) -> List[BatchSolution]:
    """Find joint non-overlapping placements for a whole request batch.

    Search uses most-constrained-first ordering and ascending aligned starts.
    Returns up to ``max_solutions`` distinct solutions (``max_solutions=0``
    means unlimited, capped only by the search itself).
    """
    requests = list(requests)
    if not requests:
        return [BatchSolution([])]

    progressions: Dict[str, List[ivmod.SlotProgression]] = {}
    for request in requests:
        progressions[request.name] = ivmod.candidate_starts(
            request.allowed, free_windows, request.size, request.align
        )

    order = sorted(
        range(len(requests)),
        key=lambda idx: (ivmod.count_candidates(progressions[requests[idx].name]), idx),
    )

    solutions: List[BatchSolution] = []
    chosen: Dict[str, Assignment] = {}

    def record() -> None:
        solutions.append(
            BatchSolution(
                [
                    Assignment(
                        request=request.name,
                        start=chosen[request.name].start,
                        length=request.size,
                    )
                    for request in requests
                ]
            )
        )

    def search(position: int) -> None:
        if max_solutions and len(solutions) >= max_solutions:
            return
        if position == len(order):
            record()
            return
        request = requests[order[position]]
        for start in ivmod.iter_candidates(progressions[request.name]):
            candidate_interval = (start, start + request.size)
            clash = False
            for placed in chosen.values():
                if not ivmod.disjoint(candidate_interval, placed.interval):
                    clash = True
                    break
            if clash:
                continue
            chosen[request.name] = Assignment(request.name, start, request.size)
            search(position + 1)
            del chosen[request.name]
            if max_solutions and len(solutions) >= max_solutions:
                return

    search(0)
    return solutions


def review_case(case: ReviewCase, board: Board,
                solution_limit: int = 8) -> CaseReview:
    """Answer the two review questions for one case.

    1. Per permission state: can the whole batch be arranged (plus each
       request alone), with concrete adoptable addresses?
    2. Robust: is there one fixed address tuple usable under every state,
       i.e. a packing inside the intersection of all state free sets?
    """
    states = board.states or [board.default_state()]
    state_reviews: List[StateReview] = []

    for state in states:
        free = state_free_windows(board, state)
        batch = solve_batch(case.requests, free, max_solutions=solution_limit)
        singles: Dict[str, List[BatchSolution]] = {}
        for request in case.requests:
            singles[request.name] = solve_batch(
                [request], free, max_solutions=solution_limit
            )
        state_reviews.append(
            StateReview(state=state, free=free, batch_solutions=batch,
                        single_solutions=singles)
        )

    common_free: List[Interval] = ivmod.normalize([board.domain])
    for state_review in state_reviews:
        common_free = ivmod.intersect_sets(common_free, state_review.free)

    robust = solve_batch(case.requests, common_free, max_solutions=solution_limit)
    return CaseReview(case=case, board=board, states=state_reviews,
                      common_free=common_free, robust_solutions=robust)


def review_scenario(scenario: Scenario, solution_limit: int = 8) -> List[CaseReview]:
    reviews: List[CaseReview] = []
    for case in scenario.cases:
        board = scenario.boards[case.board_id]
        reviews.append(review_case(case, board, solution_limit=solution_limit))
    return reviews
