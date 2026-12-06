"""Find the minimum set of pages that must be reprinted for a new manifest.

The old manifest is the previously signed report.  Each old page keeps:

* the exact stamped output bytes of the body plus its footer;
* the downstream sample lines (``customer, line_within_page``);
* the customer each body line was approved to belong to.

A new page may replace an old page only when its bytes, page number, and
ownership are all identical.  Pages that are "locked" (already stamped and
not approved for reprint) are hard constraints: if no separator ownership
choice keeps them intact, the plan is infeasible and the conflicts are
reported one by one.

The search is over separator ownership.  A separator line between two
customers may be approved to belong to the previous or the following
customer; choosing a side moves the line, which can shift the print position
of the following group even when its amount is unchanged.  Among feasible
plans, the minimum number of reprinted pages wins; newly added pages count
as one each.  Ties are broken by the lexicographically smallest sorted page
set, page numbers ascending.
"""

from __future__ import annotations

from itertools import product
from typing import Iterable
from typing import Optional

from .model import Customer
from .model import Manifest
from .model import Page
from .model import PageConflict
from .model import ReissuePlan
from .model import ReportParams
from .model import ParameterTable
from .model import normalize_allowed_sides
from .render import build_manifest
from .render import _lookup
from .render import render_elements
from .render import render_body


def plan_reissue(
    customers: Iterable[Customer],
    params: ReportParams,
    old: Manifest,
    allowed_sides: Optional[Iterable[Iterable[str] | str]] = None,
) -> ReissuePlan:
    """Return the minimum reprint plan, searching separator ownership.

    ``allowed_sides`` describes which side each separator may be approved
    for.  A single ``"prev"``/``"next"`` entry fixes all separators; a list
    of per-boundary choices enables the search.
    """

    customer_list = list(customers)
    boundaries = max(0, len(customer_list) - 1)
    choices = _choices(params, allowed_sides, boundaries)
    body = render_body(customer_list, params)
    elements = render_elements(customer_list, params, _lookup())
    mako_body_bytes = body.encode("utf-8")
    best: Optional[ReissuePlan] = None
    for sides in choices:
        plan = _plan_for_rendered(
            customer_list, params, old, sides, elements, body, mako_body_bytes
        )
        if plan.feasible:
            if best is None:
                best = plan
            elif not best.feasible:
                best = plan
            else:
                best = _prefer_plan(best, plan)
        elif best is None:
            best = plan
        elif not best.feasible:
            best = _prefer_conflicts(best, plan)
    assert best is not None
    return best


def _plan_for_rendered(
    customers: list[Customer],
    params: ReportParams,
    old: Manifest,
    sides: tuple[str, ...],
    elements,
    body: str,
    mako_body_bytes: bytes,
) -> ReissuePlan:
    new = build_manifest(
        customers, params, sides=sides, elements=elements, body=body
    )
    locked = tuple(params.locked_pages)
    conflicts = _locked_conflicts(old, new, locked)
    old_by_no = {page.page_no: page for page in old.pages}
    reprinted: list[int] = []
    reused: list[int] = []
    new_pages: list[int] = []
    delivered: list[Page] = []
    for page in new.pages:
        old_page = old_by_no.get(page.page_no)
        if old_page is None:
            new_pages.append(page.page_no)
            reprinted.append(page.page_no)
            delivered.append(page)
        elif old_page.reusable_as(page):
            reused.append(page.page_no)
            delivered.append(old_page)
        else:
            reprinted.append(page.page_no)
            delivered.append(page)
    return ReissuePlan(
        feasible=not conflicts,
        reprint_count=len(reprinted),
        reprinted_pages=tuple(sorted(reprinted)),
        reused_pages=tuple(sorted(reused)),
        new_pages=tuple(sorted(new_pages)),
        conflicts=conflicts,
        ownership=tuple(sides),
        manifest=Manifest(
            pages=tuple(delivered),
            body=new.body,
            params=new.params,
            customers=new.customers,
            ownership=new.ownership,
        ),
        locked_pages=tuple(sorted(locked)),
        mako_body_bytes=mako_body_bytes,
    )


def _choices(
    params: ReportParams,
    allowed_sides: Optional[Iterable[Iterable[str] | str]],
    boundaries: int,
) -> list[tuple[str, ...]]:
    if boundaries == 0:
        return [()]
    if allowed_sides is None:
        return [(params.separator_side,) * boundaries]
    per_boundary = normalize_allowed_sides(boundaries, allowed_sides)
    return list(product(*per_boundary))


def build_manifest_with_boundary_sides(
    customers: list[Customer],
    params: ReportParams,
    sides: tuple[str, ...],
) -> Manifest:
    """Build a new manifest with one approved side per separator boundary."""

    return build_manifest(customers, params, sides=sides)


def _locked_conflicts(
    old: Manifest, new: Manifest, locked: tuple[int, ...]
) -> tuple[PageConflict, ...]:
    """Report locked pages whose bytes, line keys, or ownership changed."""

    conflicts: list[PageConflict] = []
    new_by_no = {page.page_no: page for page in new.pages}
    for page_no in sorted(locked):
        old_page = old.page_for(page_no)
        if old_page is None:
            conflicts.append(
                PageConflict(page_no, None, None, None, "no_old_page")
            )
            continue
        new_page = new_by_no.get(page_no)
        if new_page is None:
            conflicts.append(
                PageConflict(page_no, None, None, None, "page_removed")
            )
            continue
        old_customers = set(old_page.original_customers)
        new_customers = set(new_page.original_customers)
        for customer in sorted(old_customers | new_customers):
            old_lines = old_page.sample_lines(customer)
            new_lines = new_page.sample_lines(customer)
            if old_lines == new_lines:
                continue
            if not old_lines:
                kind = "customer_added"
            elif not new_lines:
                kind = "customer_lost"
            else:
                kind = "line"
            for old_line, new_line in zip(old_lines, new_lines):
                if old_line == new_line:
                    continue
                conflicts.append(
                    PageConflict(
                        page_no, customer, old_line, new_line, kind
                    )
                )
            if len(old_lines) != len(new_lines):
                if len(old_lines) > len(new_lines):
                    for line in old_lines[len(new_lines) :]:
                        conflicts.append(
                            PageConflict(
                                page_no, customer, line, None, kind
                            )
                        )
                else:
                    for line in new_lines[len(old_lines) :]:
                        conflicts.append(
                            PageConflict(
                                page_no, customer, None, line, kind
                            )
                        )
        if old_page.out_bytes != new_page.out_bytes:
            conflicts.append(PageConflict(page_no, None, None, None, "bytes"))
    return tuple(conflicts)


def _prefer_plan(a: ReissuePlan, b: ReissuePlan) -> ReissuePlan:
    if b.reprint_count < a.reprint_count:
        return b
    if a.reprint_count < b.reprint_count:
        return a
    if b.reprinted_pages < a.reprinted_pages:
        return b
    return a


def _prefer_conflicts(
    current: Optional[ReissuePlan], candidate: ReissuePlan
) -> ReissuePlan:
    if current is None:
        return candidate
    candidate_key = tuple(
        (c.page_no, c.customer or "", c.kind) for c in candidate.conflicts
    )
    current_key = tuple(
        (c.page_no, c.customer or "", c.kind) for c in current.conflicts
    )
    return candidate if candidate_key < current_key else current


def approved_reissue(
    table: ParameterTable,
    approved_regions: dict[str, str],
    approved_params: dict[str, object],
    old: Manifest,
    allowed_sides: Optional[Iterable[Iterable[str] | str]] = None,
) -> ReissuePlan:
    """Apply the approved parameter-table updates and plan the reissue."""

    updated = table.apply(regions=approved_regions, params=approved_params)
    return plan_reissue(updated.customers, updated.params, old, allowed_sides)


__all__ = [
    "approved_reissue",
    "build_manifest_with_boundary_sides",
    "plan_reissue",
]
