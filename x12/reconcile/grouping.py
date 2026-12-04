"""Whole-group attribution recomputation after later returns arrive.

The first return in a group may have several feasible original targets
(e.g. two identical REF literals under a coarse range approval).  A later
return that names a known original occurrence and adds a relative-order
constraint turns the group into a small constraint problem:

* every return is assigned one original occurrence from its candidate set;
* assignments are one-to-one within the group;
* explicit ``names_original_occurrence`` fixes the domain;
* position order in the received resend must agree with original occurrence
  order because the approved edits never reorder physical segments.

The solver enumerates the small group solution space (a handful of REF
targets) rather than expanding global alignment combinations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from x12.reconcile.approval import ReturnNotice


@dataclass
class GroupSolution:
    group: str
    assignment: dict[str, int]
    unique: bool
    solutions: list[dict[str, int]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def solve_group(
    group: str,
    notices: list[ReturnNotice],
    domains: dict[str, list[int]],
    cited_ordinals: dict[str, int],
) -> GroupSolution:
    """Enumerate consistent one-to-one assignments for one return group."""

    return_ids = [notice.id for notice in notices]
    domains = {rid: sorted(set(domains.get(rid, []))) for rid in return_ids}

    fixed: dict[str, int] = {}
    for notice in notices:
        if notice.names_original_occurrence is not None:
            fixed[notice.id] = notice.names_original_occurrence

    constraints = [
        notice.order_constraint
        for notice in notices
        if notice.order_constraint is not None
    ]

    solutions: list[dict[str, int]] = []

    free_ids = [rid for rid in return_ids if rid not in fixed]

    # Enumerate injective assignments of free returns to candidate occurrences.
    candidate_lists = [domains[rid] for rid in free_ids]
    for assignment_tuple in _product(candidate_lists):
        assignment = dict(fixed)
        assignment.update(dict(zip(free_ids, assignment_tuple)))

        if len(set(assignment.values())) != len(assignment):
            continue
        if any(
            assignment[rid] not in domains[rid]
            for rid in return_ids
            if rid in domains and domains[rid]
        ):
            continue
        if not _order_constraints_hold(notices, assignment, cited_ordinals):
            continue
        solutions.append(dict(assignment))

    unique = len(solutions) == 1
    chosen = solutions[0] if unique else {}
    notes: list[str] = []
    if unique:
        notes.append(
            "整组约束求解得到唯一的一一归属："
            + "，".join(f"`{rid}`→原发生#{occ}" for rid, occ in sorted(chosen.items()))
        )
    elif not solutions:
        notes.append("点名发生号与次序约束下不存在满足条件的整组归属")
    else:
        notes.append(f"整组仍有 {len(solutions)} 种可行归属，需更多退件锚点")

    return GroupSolution(
        group=group,
        assignment=chosen,
        unique=unique,
        solutions=solutions,
        notes=notes,
    )


def _product(lists: list[list[int]]):
    if not lists:
        yield ()
        return
    first, *rest = lists
    for value in first:
        for tail in _product(rest):
            yield (value, *tail)


def _order_constraints_hold(
    notices: list[ReturnNotice],
    assignment: dict[str, int],
    cited_ordinals: dict[str, int],
) -> bool:
    by_id = {notice.id: notice for notice in notices}
    for notice in notices:
        constraint = notice.order_constraint
        if constraint is None:
            continue
        other = by_id.get(constraint.target_return_id)
        if other is None:
            continue
        if notice.id not in assignment or other.id not in assignment:
            return False
        a_ord = cited_ordinals[notice.id]
        b_ord = cited_ordinals[other.id]
        a_occ = assignment[notice.id]
        b_occ = assignment[other.id]
        if constraint.basis == "cited_new_ordinal":
            if constraint.relation == "before" and not (a_ord < b_ord):
                return False
            if constraint.relation == "after" and not (a_ord > b_ord):
                return False
        # Provenance order must follow physical order (no reorder edit exists).
        if constraint.relation == "before" and not (a_occ < b_occ):
            return False
        if constraint.relation == "after" and not (a_occ > b_occ):
            return False
    return True
