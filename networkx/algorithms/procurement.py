"""Joint procurement planning over asset/job catalog DAGs.

A procurement catalog is a directed acyclic :class:`networkx.DiGraph` with two
kinds of nodes:

- asset nodes (node attribute ``kind="asset"``) and
- job nodes (node attribute ``kind="job"``).

Edges run from input assets to jobs and from a job to its single output asset.
A job can only run when every input asset is available. Every asset is either
taken as an existing original or produced by at most one job. Input edges carry
business references (``ref``) and may point at physical items (``physical``);
several references may share one physical item, which is then paid for only
once (at its cheapest catalog price) while every used reference is still
listed.

The planner (:func:`plan_procurement`) expands every feasible production
method into a set of leaf paid resources (physical items plus the fees of the
selected jobs), decomposes the request into independent sharing components,
and runs branch-and-bound on each. Every candidate state actually entered is
counted against a configurable candidate quota; the result carries an
admissible lower bound and the catalog facts justifying it.
"""

from dataclasses import dataclass, field
from fractions import Fraction
import heapq

import networkx as nx
from networkx.exception import NetworkXError

__all__ = [
    "ProcurementError",
    "UnfeasibleProcurement",
    "BusinessRef",
    "Purchase",
    "ProcurementPlan",
    "ProcurementResult",
    "validate_procurement_catalog",
    "canonical_topological_order",
    "plan_procurement",
    "verify_plan",
]

_ASSET = "asset"
_JOB = "job"
_TAKE = "take"


class ProcurementError(NetworkXError):
    """Raised when a procurement catalog, request or plan is invalid."""


class UnfeasibleProcurement(ProcurementError):
    """Raised when no procurement plan can satisfy a request."""


@dataclass(frozen=True)
class BusinessRef:
    """One use of a business reference on a selected job or take.

    ``price`` is the price declared on the catalog edge; ``paid`` is the amount
    actually charged through this reference. It is zero when the referenced
    physical item was already paid for through another reference.
    """

    job: object
    ref: object
    asset: object
    physical: object
    price: int
    paid: int


@dataclass(frozen=True)
class Purchase:
    """One physical item that is actually paid for."""

    physical: object
    price: int
    ref: object
    job: object = None
    asset: object = None


@dataclass
class ProcurementPlan:
    """A concrete, independently verifiable procurement plan."""

    asset_methods: dict
    jobs: list
    takes: list
    business_refs: list
    purchases: list
    total_cost: int

    def method_of(self, asset):
        """Return ``"take"`` or the job node selected for ``asset``."""
        return self.asset_methods[asset]


@dataclass
class ProcurementResult:
    """Outcome of a budgeted procurement search."""

    plan: object
    total_cost: object
    lower_bound: int
    gap: object
    optimal: bool
    candidate_checks: int
    candidate_limit: int
    limit_reached: bool
    bound_basis: tuple = field(default_factory=tuple)

    def __iter__(self):
        yield self.plan
        yield self.lower_bound
        yield self.optimal


def canonical_topological_order(G):
    """Topological order with ties broken by ``str(node)``.

    Unlike :func:`networkx.topological_sort`, the result does not depend on the
    order in which nodes and edges were inserted.
    """
    indegree = {node: deg for node, deg in G.in_degree()}
    ready = [(str(node), node) for node, deg in indegree.items() if deg == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        _, node = heapq.heappop(ready)
        order.append(node)
        for succ in sorted(G.successors(node), key=str):
            indegree[succ] -= 1
            if indegree[succ] == 0:
                heapq.heappush(ready, (str(succ), succ))
    if len(order) != len(G):
        raise ProcurementError("the procurement catalog must be acyclic")
    return order


def _node_kind(G, node):
    kind = G.nodes[node].get("kind")
    if kind not in (_ASSET, _JOB):
        raise ProcurementError(
            f"node {node!r} must declare kind={_ASSET!r} or kind={_JOB!r}"
        )
    return kind


def _nonneg_int(value, where):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ProcurementError(f"{where} must be a nonnegative integer, got {value!r}")
    return value


def validate_procurement_catalog(G):
    """Validate the node/edge conventions of a procurement catalog.

    Returns the normalized catalog data used by the planner; raises
    :exc:`ProcurementError` when a convention is violated.
    """
    if not isinstance(G, nx.DiGraph):
        raise ProcurementError("the procurement catalog must be a DiGraph")

    order = canonical_topological_order(G)
    assets = [n for n in order if _node_kind(G, n) == _ASSET]
    jobs = [n for n in order if _node_kind(G, n) == _JOB]

    take_cost, physical, base_available = {}, {}, {}
    for asset in assets:
        take_cost[asset] = _nonneg_int(
            G.nodes[asset].get("cost", 0), f"asset {asset!r} cost"
        )
        physical[asset] = G.nodes[asset].get("physical", asset)
        base_available[asset] = bool(G.nodes[asset].get("available", False))

    job_fee, job_inputs, job_output = {}, {}, {}
    for job in jobs:
        job_fee[job] = _nonneg_int(
            G.nodes[job].get("cost", 0), f"job {job!r} cost"
        )
        inputs, outputs, refs = [], [], []
        for src in sorted(G.predecessors(job), key=str):
            if _node_kind(G, src) != _ASSET:
                raise ProcurementError(
                    f"job {job!r} has non-asset input node {src!r}"
                )
            edge = G.edges[src, job]
            ref = edge.get("ref", f"{src}->{job}")
            phys = edge.get("physical", physical[src])
            price = _nonneg_int(
                edge.get("price", take_cost[src]),
                f"edge {src!r}->{job!r} price",
            )
            inputs.append((src, ref, phys, price))
            refs.append(ref)
        if not inputs:
            raise ProcurementError(f"job {job!r} must have at least one input")
        if len(set(refs)) != len(refs):
            raise ProcurementError(f"job {job!r} has duplicate business references")
        job_inputs[job] = inputs
        for dst in G.successors(job):
            if _node_kind(G, dst) != _ASSET:
                raise ProcurementError(
                    f"job {job!r} has non-asset output node {dst!r}"
                )
            outputs.append(dst)
        if len(outputs) != 1:
            raise ProcurementError(
                f"job {job!r} must have exactly one output asset, got {outputs!r}"
            )
        job_output[job] = outputs[0]

    producers = {asset: [] for asset in assets}
    for job in jobs:
        producers[job_output[job]].append(job)

    physical_min_price = {}
    for asset in assets:
        phys = physical[asset]
        if (
            phys not in physical_min_price
            or take_cost[asset] < physical_min_price[phys]
        ):
            physical_min_price[phys] = take_cost[asset]
    for job in jobs:
        for _src, _ref, phys, price in job_inputs[job]:
            if phys not in physical_min_price or price < physical_min_price[phys]:
                physical_min_price[phys] = price

    return {
        "order": order,
        "assets": assets,
        "jobs": jobs,
        "take_cost": take_cost,
        "physical": physical,
        "base_available": base_available,
        "job_fee": job_fee,
        "job_inputs": job_inputs,
        "job_output": job_output,
        "producers": producers,
        "physical_min_price": physical_min_price,
    }


def _effective_availability(data, available, unavailable):
    avail = dict(data["base_available"])
    if available is not None:
        for asset in available:
            if asset not in avail:
                raise ProcurementError(f"unknown asset in available=: {asset!r}")
            avail[asset] = True
    if unavailable is not None:
        for asset in unavailable:
            if asset not in avail:
                raise ProcurementError(f"unknown asset in unavailable=: {asset!r}")
            avail[asset] = False
    return avail


def _feasible_jobs(data, avail):
    obtainable = dict(avail)
    feasible = set()
    for node in data["order"]:
        if node not in data["job_fee"]:
            continue
        if all(obtainable[src] for src, _r, _p, _w in data["job_inputs"][node]):
            feasible.add(node)
            obtainable[data["job_output"][node]] = True
    return feasible


def _cartesian(lists):
    if not lists:
        yield ()
        return
    head, *rest = lists
    for item in head:
        for tail in _cartesian(rest):
            yield (item, *tail)


def plan_procurement(
    G,
    requested,
    *,
    available=None,
    unavailable=None,
    candidate_limit=4096,
):
    """Plan a minimum-cost joint procurement for ``requested`` assets.

    Parameters
    ----------
    G : DiGraph
        A procurement catalog using the node/edge conventions described in the
        module docstring.
    requested : iterable of asset nodes
        Assets that must be obtained.
    available, unavailable : iterable of asset nodes, optional
        Per-request overlay marking which existing originals can be taken.
    candidate_limit : int, default 4096
        Maximum number of candidate states that may be entered. Every entered
        state counts, including pruned, memoized and half-abandoned ones, and
        re-checking the same combination counts again. Whole subtrees excluded
        by a bound proof are never entered and therefore cost nothing.

    Returns
    -------
    ProcurementResult
        Holds the best feasible :class:`ProcurementPlan` found (or ``None``),
        its cost, an admissible lower bound, the optimality flag, quota
        accounting and a human-checkable ``bound_basis``.
    """
    data = validate_procurement_catalog(G)
    requested = list(requested)
    if not requested:
        raise ProcurementError("requested must contain at least one asset")
    for asset in requested:
        if asset not in data["take_cost"]:
            raise ProcurementError(f"requested node is not an asset: {asset!r}")
    if not isinstance(candidate_limit, int) or candidate_limit <= 0:
        raise ProcurementError("candidate_limit must be a positive integer")

    avail = _effective_availability(data, available, unavailable)
    feasible_job_set = _feasible_jobs(data, avail)
    for asset in requested:
        can_take = avail[asset]
        can_job = any(j in feasible_job_set for j in data["producers"][asset])
        if not can_take and not can_job:
            raise UnfeasibleProcurement(
                f"asset {asset!r} has neither an available original nor any "
                "feasible producing job"
            )

    topo_index = {asset: idx for idx, asset in enumerate(data["assets"])}
    initial_needed = sorted(set(requested), key=lambda a: (topo_index[a], str(a)))
    take_cost = data["take_cost"]
    physical = data["physical"]
    job_fee = data["job_fee"]
    job_inputs = data["job_inputs"]
    min_price = data["physical_min_price"]

    # ---- Expand every feasible method into leaf paid-resource sets. ---------
    acq_memo = {}

    def acquisition_sets(asset):
        if asset in acq_memo:
            return acq_memo[asset]
        sets = []
        if avail[asset]:
            sets.append(
                {
                    "jobs": frozenset(),
                    "items": frozenset((physical[asset],)),
                    "methods": ((asset, _TAKE),),
                    "key": ("take", asset),
                }
            )
        for job in data["producers"][asset]:
            if job not in feasible_job_set:
                continue
            input_assets = [src for src, _r, _p, _w in job_inputs[job]]
            sub_lists = [acquisition_sets(src) for src in input_assets]
            if any(not sub for sub in sub_lists):
                continue
            for combo in _cartesian(sub_lists):
                items, jobs, methods = set(), {job}, [(asset, job)]
                for sub in combo:
                    items.update(sub["items"])
                    jobs.update(sub["jobs"])
                    methods.extend(sub["methods"])
                sets.append(
                    {
                        "jobs": frozenset(jobs),
                        "items": frozenset(items),
                        "methods": tuple(methods),
                        "key": (
                            "job",
                            job,
                            tuple(sorted(sub["key"] for sub in combo)),
                        ),
                    }
                )
        unique = {}
        for acq in sets:
            sig = (acq["jobs"], acq["items"], acq["methods"])
            unique.setdefault(sig, acq)
        acq_memo[asset] = list(unique.values())
        return acq_memo[asset]

    for asset in data["assets"]:
        acquisition_sets(asset)
    asset_sets = {asset: acq_memo[asset] for asset in initial_needed}
    if any(not asset_sets[asset] for asset in initial_needed):
        raise UnfeasibleProcurement("a requested asset has no feasible acquisition set")

    # A paid resource is either a physical item or a selected job (its fee);
    # both are "pay once, share across every acquisition set referencing it".
    relevant_items, relevant_jobs = set(), set()
    for acqs in asset_sets.values():
        for acq in acqs:
            relevant_items.update(acq["items"])
            relevant_jobs.update(acq["jobs"])

    def item_resource(item):
        return ("phys", item)

    def job_resource(job):
        return ("job", job)

    resource_price = {}
    for item in relevant_items:
        resource_price[item_resource(item)] = min_price[item]
    for job in relevant_jobs:
        resource_price[job_resource(job)] = job_fee[job]
    for acqs in asset_sets.values():
        for acq in acqs:
            resources = {item_resource(i) for i in acq["items"]}
            resources.update(job_resource(j) for j in acq["jobs"])
            acq["resources"] = frozenset(resources)

    # ---- Search state. ------------------------------------------------------
    checks = 0
    limit_reached = False
    pruned_bound = 0
    pruned_memo = 0
    cutoff = {
        "lower_bound_exact": Fraction(0),
        "bought": set(),
        "forbidden": set(),
        "pending_assets": list(initial_needed),
    }

    def residual_acqs(asset, bought, forbidden):
        return [
            acq for acq in asset_sets[asset] if not acq["resources"] & forbidden
        ]

    def sharing_components(asset_list, bought, forbidden):
        """Split assets whose residual paid resources never meet.

        Two assets stay in the same component while some residual resource is
        referenced by both; components use disjoint paid resources and are
        solved independently, their costs and lower bounds summed.
        """
        owners = {}
        for asset in asset_list:
            local = set()
            for acq in residual_acqs(asset, bought, forbidden):
                for resource in acq["resources"]:
                    if resource in bought:
                        continue
                    local.add(resource)
            for resource in local:
                owners.setdefault(resource, []).append(asset)
        adjacency = {asset: set() for asset in asset_list}
        for members in owners.values():
            for asset in members:
                adjacency[asset].update(members)
        components, unseen = [], set(asset_list)
        while unseen:
            seed = min(unseen, key=str)
            stack, component = [seed], []
            unseen.discard(seed)
            while stack:
                node = stack.pop()
                component.append(node)
                for neighbor in adjacency[node]:
                    if neighbor in unseen:
                        unseen.discard(neighbor)
                        stack.append(neighbor)
            components.append(sorted(component, key=lambda a: (topo_index[a], str(a))))
        components.sort(key=lambda comp: (len(comp), str(comp[0])))
        return components

    def component_lb(asset_list, bought, forbidden):
        """Residual uniform-share dual; ``None`` when no feasible option exists.

        For a residual paid resource ``r`` with price ``w_r`` and ``m_r`` owner
        assets, charge every referencing acquisition set ``w_r / m_r``. The
        resource is paid at most once and at most ``m_r`` owners share it, so
        per-asset cheapest charges sum to an admissible lower bound on the
        residual (already-bought resources are excluded, never double counted).
        """
        users = {}
        for asset in asset_list:
            acqs = residual_acqs(asset, bought, forbidden)
            if not acqs:
                return None
            local = set()
            for acq in acqs:
                for resource in acq["resources"]:
                    if resource in bought:
                        continue
                    local.add(resource)
            for resource in local:
                users[resource] = users.get(resource, 0) + 1
        total = Fraction(0)
        for asset in asset_list:
            best_value = None
            for acq in residual_acqs(asset, bought, forbidden):
                value = Fraction(0)
                for resource in acq["resources"]:
                    if resource in bought:
                        continue
                    value += Fraction(resource_price[resource], users[resource])
                if best_value is None or value < best_value:
                    best_value = value
            total += best_value
        return total

    def completion(asset_list, bought, forbidden):
        chosen = {}
        for asset in asset_list:
            cover = [
                acq
                for acq in residual_acqs(asset, bought, forbidden)
                if acq["resources"] <= bought
            ]
            if not cover:
                return None
            chosen[asset] = min(
                cover, key=lambda acq: (len(acq["resources"]), str(acq["key"]))
            )
        return chosen

    def branch_resource(asset_list, bought, forbidden):
        counts = {}
        for asset in asset_list:
            local = set()
            for acq in residual_acqs(asset, bought, forbidden):
                for resource in acq["resources"]:
                    if resource not in bought:
                        local.add(resource)
            for resource in local:
                counts[resource] = counts.get(resource, 0) + 1
        if not counts:
            return None
        return max(counts, key=lambda r: (counts[r], resource_price[r], str(r)))

    def methods_from(chosen):
        methods = {}
        for acq in chosen.values():
            for asset, method in acq["methods"]:
                methods[asset] = method
        return methods

    def resources_of(chosen):
        used = set()
        for acq in chosen.values():
            used.update(acq["resources"])
        return frozenset(used)

    def constructive_dive(asset_list, seed_forbid):
        """Asset-driven constructive dive over an explicit asset list.

        Each iteration fixes one still-uncovered asset's acquisition set and
        finalizes every other asset the newly bought resources already cover,
        so a complete feasible plan for ``n`` assets needs at most ``n``
        entered states. Every entered state spends quota; running out mid-dive
        returns ``None`` and the partial work is discarded.
        """
        nonlocal checks, limit_reached, cutoff
        bought = set()
        forbidden = set(seed_forbid)
        chosen = {}
        remaining = list(asset_list)
        while remaining:
            if checks >= candidate_limit:
                limit_reached = True
                open_lb = component_lb(asset_list, frozenset(), frozenset())
                cutoff = {
                    "lower_bound_exact": (
                        open_lb if open_lb is not None else Fraction(0)
                    ),
                    "bought": set(bought),
                    "forbidden": set(forbidden),
                    "pending_assets": list(remaining),
                }
                return None
            checks += 1
            asset = remaining.pop(0)
            if asset in chosen:
                continue
            acqs = residual_acqs(asset, bought, forbidden)
            if not acqs:
                return None
            acq = min(
                acqs,
                key=lambda a: (
                    sum(
                        resource_price[r]
                        for r in a["resources"]
                        if r not in bought
                    ),
                    len(a["resources"]),
                    str(a["key"]),
                ),
            )
            chosen[asset] = acq
            bought.update(acq["resources"])
            for other in list(remaining):
                cover = [
                    c
                    for c in residual_acqs(other, bought, forbidden)
                    if c["resources"] <= bought
                ]
                if cover:
                    chosen[other] = min(
                        cover, key=lambda c: (len(c["resources"]), str(c["key"]))
                    )
                    remaining.remove(other)
        return methods_from(chosen), frozenset(bought)

    def solve_component(asset_list):
        """Branch-and-bound one sharing component.

        Returns ``(methods, used_resources, optimal)`` or ``None`` when the
        quota is exhausted. Recursion that disconnects the component keeps the
        same buy/forbid context and merges disjoint newly-decided resources, so
        a shared already-bought resource is never charged twice.
        """
        nonlocal checks, limit_reached, pruned_bound, pruned_memo, cutoff
        memo = {}

        def recurse(assets, bought, forbidden):
            nonlocal checks, limit_reached, pruned_bound, pruned_memo, cutoff
            assets = tuple(assets)
            bought = frozenset(bought)
            forbidden = frozenset(forbidden)
            # Every entered state spends quota, including memoized repeats,
            # infeasible states and half-abandoned combinations.
            if checks >= candidate_limit:
                limit_reached = True
                open_lb = component_lb(assets, bought, forbidden)
                cutoff = {
                    "lower_bound_exact": (
                        open_lb if open_lb is not None else Fraction(0)
                    ),
                    "bought": set(bought),
                    "forbidden": set(forbidden),
                    "pending_assets": list(assets),
                }
                return None
            checks += 1

            state_key = (assets, bought, forbidden)
            if state_key in memo:
                pruned_memo += 1
                return memo[state_key]
            for asset in assets:
                if not residual_acqs(asset, bought, forbidden):
                    memo[state_key] = False
                    return False

            components = sharing_components(assets, bought, forbidden)
            if len(components) > 1:
                merged_methods, merged_new, all_optimal = {}, set(), True
                for component in components:
                    answer = recurse(component, bought, forbidden)
                    if answer is False:
                        memo[state_key] = False
                        return False
                    if answer is None:
                        return None
                    sub_methods, sub_new, sub_optimal = answer
                    merged_methods.update(sub_methods)
                    merged_new.update(sub_new)
                    all_optimal = all_optimal and sub_optimal
                result = (merged_methods, frozenset(merged_new), all_optimal)
                memo[state_key] = result
                return result

            incumbent_methods = incumbent_new = None
            incumbent_cost = None
            chosen = completion(assets, bought, forbidden)
            if chosen is not None:
                incumbent_methods = methods_from(chosen)
                incumbent_new = resources_of(chosen) - bought
                incumbent_cost = sum(resource_price[r] for r in incumbent_new)

            lb = component_lb(assets, bought, forbidden)
            if incumbent_cost is not None and lb is not None and lb >= incumbent_cost:
                pruned_bound += 1
                result = (incumbent_methods, frozenset(incumbent_new), True)
                memo[state_key] = result
                return result

            resource = branch_resource(assets, bought, forbidden)
            if resource is None:
                if incumbent_methods is None:
                    memo[state_key] = False
                    return False
                result = (incumbent_methods, frozenset(incumbent_new), True)
                memo[state_key] = result
                return result

            buy_state_lb = component_lb(assets, bought | {resource}, forbidden)
            forbid_state_lb = component_lb(assets, bought, forbidden | {resource})
            price = resource_price[resource]
            # Lift child bounds into this frame: the buy child still owes r.
            candidates = [
                (
                    None if buy_state_lb is None else buy_state_lb + price,
                    bought | {resource},
                    forbidden,
                    True,
                ),
                (
                    forbid_state_lb,
                    bought,
                    forbidden | {resource},
                    False,
                ),
            ]
            candidates.sort(
                key=lambda entry: entry[0] if entry[0] is not None else Fraction(10**18)
            )

            best_methods, best_new, best_cost = (
                incumbent_methods,
                incumbent_new,
                incumbent_cost,
            )
            for child_lb, next_bought, next_forbidden, is_buy in candidates:
                if child_lb is None:
                    continue
                if best_cost is not None and child_lb >= best_cost:
                    pruned_bound += 1
                    continue
                answer = recurse(assets, next_bought, next_forbidden)
                if answer is None:
                    return None
                if answer is False:
                    continue
                sub_methods, sub_new, _sub_optimal = answer
                if is_buy:
                    sub_new = frozenset(sub_new | {resource})
                sub_cost = sum(resource_price[r] for r in sub_new)
                if best_cost is None or sub_cost < best_cost:
                    best_cost, best_new, best_methods = sub_cost, sub_new, sub_methods

            if best_methods is None:
                memo[state_key] = False
                return False
            result = (best_methods, frozenset(best_new), True)
            memo[state_key] = result
            return result

        # A default dive plus one that forbids the most-shared expensive
        # resource, so a local-only optimum that rejects a shared package is
        # also reachable within a small quota.
        first = constructive_dive(asset_list, frozenset())
        if first is None:
            return None
        best_methods, best_resources = first
        top = branch_resource(asset_list, set(), frozenset())
        if top is not None and not limit_reached:
            second = constructive_dive(asset_list, frozenset({top}))
            if second is not None:
                second_methods, second_resources = second
                if sum(resource_price[r] for r in second_resources) < sum(
                    resource_price[r] for r in best_resources
                ):
                    best_methods, best_resources = second_methods, second_resources

        answer = recurse(asset_list, frozenset(), frozenset())
        if answer is None:
            return best_methods, frozenset(best_resources), False
        sub_methods, sub_new, optimal = answer
        sub_cost = sum(resource_price[r] for r in sub_new)
        dive_cost = sum(resource_price[r] for r in best_resources)
        if sub_cost < dive_cost:
            return sub_methods, frozenset(sub_new), optimal and not limit_reached
        return best_methods, frozenset(best_resources), optimal and not limit_reached

    # ---- Driver: a global feasible plan first, then component refinement. ---
    fallback = constructive_dive(initial_needed, frozenset())
    fallback_methods = dict(fallback[0]) if fallback is not None else None

    root_components = sharing_components(
        initial_needed, frozenset(), frozenset()
    )
    combined_methods = {}
    combined_lb = Fraction(0)
    all_optimal = True
    component_evidence = []
    for component in root_components:
        untouched_lb = component_lb(component, frozenset(), frozenset())
        if limit_reached or fallback_methods is None:
            combined_lb += untouched_lb
            all_optimal = False
            if fallback_methods is not None:
                for asset in component:
                    combined_methods[asset] = fallback_methods[asset]
            component_evidence.append(
                {"assets": component, "status": "untouched",
                 "lower_bound_exact": str(untouched_lb)}
            )
            continue
        answer = solve_component(component)
        if answer is None:
            combined_lb += untouched_lb
            all_optimal = False
            for asset in component:
                combined_methods[asset] = fallback_methods[asset]
            component_evidence.append(
                {"assets": component, "status": "cutoff",
                 "lower_bound_exact": str(untouched_lb)}
            )
            continue
        methods, used_resources, optimal = answer
        combined_methods.update(methods)
        component_cost = sum(resource_price[r] for r in used_resources)
        component_bound = Fraction(component_cost) if optimal else untouched_lb
        combined_lb += component_bound
        all_optimal = all_optimal and optimal
        component_evidence.append(
            {
                "assets": component,
                "status": "optimal" if optimal else "cutoff",
                "cost": component_cost,
                "lower_bound_exact": str(component_bound),
            }
        )

    # Root-wide dual evidence for the bound basis.
    root_lb, root_per_asset, root_users = _root_dual_evidence(
        initial_needed, asset_sets, resource_price
    )

    plan = None
    if combined_methods:
        plan = _build_plan(data, combined_methods)
    best_cost = plan.total_cost if plan is not None else None

    if limit_reached or not all_optimal:
        lower_bound_exact = combined_lb
        bound_basis = _cutoff_basis(
            cutoff, root_lb, root_per_asset, root_users, resource_price,
            component_evidence, combined_lb,
        )
        optimal = False
    else:
        if plan is None:
            raise UnfeasibleProcurement("search exhausted without finding a plan")
        lower_bound_exact = Fraction(best_cost)
        bound_basis = _optimal_basis(plan, checks, pruned_bound, pruned_memo)
        optimal = True

    lower_bound = lower_bound_exact.numerator // lower_bound_exact.denominator
    gap = None if plan is None else plan.total_cost - lower_bound
    return ProcurementResult(
        plan=plan,
        total_cost=None if plan is None else plan.total_cost,
        lower_bound=lower_bound,
        gap=gap,
        optimal=optimal,
        candidate_checks=checks,
        candidate_limit=candidate_limit,
        limit_reached=limit_reached,
        bound_basis=tuple(bound_basis),
    )


def _root_dual_evidence(initial_needed, asset_sets, resource_price):
    """Recompute the uniform-share dual over the whole request for evidence."""
    users = {}
    for asset in initial_needed:
        local = set()
        for acq in asset_sets[asset]:
            local.update(acq["resources"])
        for resource in local:
            users[resource] = users.get(resource, 0) + 1
    per_asset, total = [], Fraction(0)
    for asset in initial_needed:
        best_value, best_acq, best_terms = None, None, None
        for acq in asset_sets[asset]:
            terms, value = [], Fraction(0)
            for resource in acq["resources"]:
                share = Fraction(resource_price[resource], users[resource])
                terms.append(
                    (resource, resource_price[resource], users[resource], share)
                )
                value += share
            if best_value is None or value < best_value:
                best_value, best_acq, best_terms = value, acq, terms
        total += best_value
        per_asset.append(
            {
                "asset": asset,
                "dual_value_exact": str(best_value),
                "evidence_set_key": best_acq["key"],
                "terms": [
                    {
                        "resource_kind": resource[0],
                        "resource": resource[1],
                        "price": w,
                        "sharing_assets": m,
                        "charge_exact": str(share),
                    }
                    for resource, w, m, share in best_terms
                ],
            }
        )
    return total, per_asset, users


def _cutoff_basis(cutoff, root_lb, root_per_asset, root_users, resource_price,
                  component_evidence, combined_lb):
    return (
        {
            "type": "quota_cutoff",
            "lower_bound_exact": str(combined_lb),
            "reported_integer_lower_bound": (
                combined_lb.numerator // combined_lb.denominator
            ),
            "root_lower_bound_exact": str(root_lb),
            "meaning": (
                "sum of the per-component LP-dual lower bounds still valid at "
                "the moment the quota was exhausted; components use disjoint "
                "resources, so every unvisited plan costs at least this much"
            ),
        },
        {"type": "component_evidence", "components": component_evidence},
        {
            "type": "committed_resources_at_cutoff",
            "bought_resources": [
                {"resource": resource[1], "kind": resource[0],
                 "price": resource_price[resource]}
                for resource in sorted(cutoff["bought"], key=str)
            ],
            "forbidden_resources": [
                {"resource": resource[1], "kind": resource[0]}
                for resource in sorted(cutoff["forbidden"], key=str)
            ],
            "pending_assets": list(cutoff["pending_assets"]),
        },
        {
            "type": "uniform_share_dual",
            "sharing_counts": {
                f"{resource[0]}:{resource[1]}": m
                for resource, m in sorted(root_users.items(), key=lambda kv: str(kv[0]))
            },
            "price_caps": {
                f"{resource[0]}:{resource[1]}": resource_price[resource]
                for resource in sorted(root_users, key=str)
            },
            "per_asset": root_per_asset,
            "proof": (
                "each residual paid resource r (a physical item or a selected "
                "job) with price w_r and m_r owner assets is charged w_r/m_r to "
                "every referencing acquisition set; the resource is paid at "
                "most once and at most m_r assets share it, so summing each "
                "asset's cheapest charged set gives a value no integral "
                "procurement can undercut"
            ),
        },
    )


def _optimal_basis(plan, checks, pruned_bound, pruned_memo):
    return (
        {
            "type": "exhaustive_branch_and_bound",
            "candidate_states_checked": checks,
            "subtrees_excluded_by_bound": pruned_bound,
            "repeated_combinations_memoized": pruned_memo,
            "note": (
                "every non-excluded combination was entered and no cheaper "
                "plan exists; the lower bound equals the proven optimum"
            ),
        },
        {
            "type": "winning_payments",
            "purchases": [
                {"physical": p.physical, "price": p.price, "ref": p.ref, "job": p.job}
                for p in plan.purchases
            ],
            "jobs": list(plan.jobs),
        },
    )


def _build_plan(data, methods):
    job_inputs = data["job_inputs"]
    job_fee = data["job_fee"]
    take_cost = data["take_cost"]
    physical = data["physical"]
    min_price = data["physical_min_price"]

    selected_jobs = [job for job in data["jobs"] if job in set(methods.values())]
    takes = sorted((a for a, m in methods.items() if m == _TAKE), key=str)
    purchases, refs = {}, []
    for job in selected_jobs:
        for src, ref, phys, edge_price in job_inputs[job]:
            charge = min_price[phys]
            if charge == 0 or phys in purchases:
                paid = 0
            else:
                paid = charge
                purchases[phys] = Purchase(phys, charge, ref, job=job, asset=src)
            refs.append(BusinessRef(job, ref, src, phys, edge_price, paid))
    for asset in takes:
        phys = physical[asset]
        edge_price = take_cost[asset]
        charge = min_price[phys]
        if charge == 0 or phys in purchases:
            paid = 0
        else:
            paid = charge
            purchases[phys] = Purchase(phys, charge, f"take:{asset}", asset=asset)
        refs.append(BusinessRef(None, f"take:{asset}", asset, phys, edge_price, paid))

    total = sum(job_fee[job] for job in selected_jobs)
    total += sum(purchase.price for purchase in purchases.values())
    return ProcurementPlan(
        asset_methods=dict(methods),
        jobs=selected_jobs,
        takes=takes,
        business_refs=sorted(
            refs, key=lambda r: (str(r.job), str(r.ref), str(r.asset))
        ),
        purchases=sorted(purchases.values(), key=lambda item: str(item.physical)),
        total_cost=total,
    )


def verify_plan(plan, G, requested, *, available=None, unavailable=None):
    """Independently re-check inputs, payments and the one-method rule.

    Raises :exc:`ProcurementError` on the first violated rule; returns ``True``
    when the plan is consistent with the catalog and request.
    """
    data = validate_procurement_catalog(G)
    avail = _effective_availability(data, available, unavailable)
    errors = []

    methods = plan.asset_methods
    stack, seen = list(requested), set()
    while stack:
        asset = stack.pop()
        if asset in seen:
            continue
        seen.add(asset)
        if asset not in methods:
            errors.append(f"requested/transitive asset {asset!r} has no method")
            continue
        method = methods[asset]
        if method == _TAKE:
            if not avail[asset]:
                errors.append(
                    f"asset {asset!r} is taken but its original is not available"
                )
        elif method in data["job_fee"]:
            if data["job_output"][method] != asset:
                errors.append(f"job {method!r} does not output asset {asset!r}")
            for src, _ref, _phys, _price in data["job_inputs"][method]:
                stack.append(src)
        else:
            errors.append(f"asset {asset!r} has unknown method {method!r}")

    selected = {job for job in data["jobs"] if job in set(methods.values())}
    expected_refs, edge_facts = set(), {}
    for job in selected:
        for _src, ref, phys, price in data["job_inputs"][job]:
            expected_refs.add((job, ref))
            edge_facts[(job, ref)] = (phys, price)
    actual_refs = {(r.job, r.ref) for r in plan.business_refs if r.job is not None}
    if actual_refs != expected_refs:
        errors.append("business_refs do not match the inputs of the selected jobs")

    take_refs = {f"take:{asset}" for asset in plan.takes}
    actual_take_refs = {r.ref for r in plan.business_refs if r.job is None}
    if actual_take_refs != take_refs:
        errors.append("take references do not match the taken assets")

    paid_once = {}
    for record in plan.business_refs:
        if record.job is not None:
            fact = edge_facts.get((record.job, record.ref))
            if fact is None or fact[0] != record.physical or fact[1] != record.price:
                errors.append(
                    f"business ref {(record.job, record.ref)!r} does not match "
                    "the catalog edge"
                )
        if record.paid == 0:
            continue
        if record.physical in paid_once:
            errors.append(
                f"physical item {record.physical!r} is paid for more than once"
            )
        paid_once[record.physical] = record.paid
    min_price = data["physical_min_price"]
    for purchase in plan.purchases:
        if paid_once.get(purchase.physical) != purchase.price:
            errors.append(
                f"purchase record for {purchase.physical!r} does not "
                "match business refs"
            )
        if purchase.price != min_price[purchase.physical]:
            errors.append(
                f"purchase for {purchase.physical!r} charges {purchase.price} "
                f"but the catalog minimum is {min_price[purchase.physical]}"
            )

    recomputed = sum(purchase.price for purchase in plan.purchases)
    recomputed += sum(data["job_fee"][job] for job in selected)
    if recomputed != plan.total_cost:
        errors.append(f"total_cost {plan.total_cost} != recomputed {recomputed}")
    if errors:
        raise ProcurementError("; ".join(errors))
    return True
