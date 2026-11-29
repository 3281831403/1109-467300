"""Check handover receipt checklists against a directed multigraph.

Two parallel collection lines write handover receipts into the same
:class:`~networkx.MultiDiGraph`.  A handover may be handled by a primary or a
backup station, and the receipts of the handover can only be archived when
both lines match at the *same* station.

A :class:`HandoverChecklist` describes what a valid batch of handovers must
look like: roles that have to be mapped onto distinct original nodes and
record slots that each have to be filled by an original edge whose direction,
station and category all fit.  The checklist may also constrain

* the clock offset (station clock minus trusted time) at every station, and
* the corrected time difference between any pair of record slots.

Time values, clock offsets and delays are exact rational numbers.  Every
interval is closed.  :func:`check_handover_checklist` searches for a complete
matching within a bounded number of candidate attempts and reports separately
whether the checklist has been confirmed to match, confirmed not to match, or
could not be decided before the attempt budget was exhausted.
"""

from fractions import Fraction

import networkx as nx

__all__ = ["HandoverChecklist", "HandoverCheckResult", "check_handover_checklist"]

_INF = None


def _rational(value):
    """Coerce a time, offset or bound to an exact :class:`Fraction`."""
    if isinstance(value, Fraction):
        return value
    return Fraction(value)


class HandoverChecklist:
    """A checklist of handover receipts to match against a multigraph.

    A checklist is built from *roles*, *slots* and optional constraints.

    Parameters
    ----------
    roles : dict
        Maps each role name to a non-empty iterable of candidate original
        nodes.  A matching assigns every role to one of its candidates and no
        two roles may share a node.
    slots : dict
        Maps each slot name to a tuple ``(u_role, v_role, station,
        categories)``.  ``u_role`` and ``v_role`` name roles and fix the edge
        direction (the original edge must run from the node bound to
        ``u_role`` to the node bound to ``v_role``).  ``station`` is the
        station recorded on the receipt; ``categories`` is an iterable of
        acceptable category values, any one of which must be present on the
        edge.
    edge_attr : str, optional
        Name of the edge attribute holding the iterable of categories
        (default ``"categories"``).
    time_attr : str, optional
        Name of the edge attribute holding the local original time
        (default ``"time"``).
    station_attr : str, optional
        Name of the edge attribute holding the station (default ``"station"``).

    Constraints are added through :meth:`set_station_range`,
    :meth:`fix_station_offset`, :meth:`add_time_window` and
    :meth:`add_time_difference`.
    """

    def __init__(
        self,
        roles,
        slots,
        *,
        edge_attr="categories",
        time_attr="time",
        station_attr="station",
    ):
        self.roles = {role: tuple(candidates) for role, candidates in roles.items()}
        if not self.roles:
            raise ValueError("a checklist needs at least one role")
        for role, candidates in self.roles.items():
            if not candidates:
                raise ValueError(f"role {role!r} has no candidate nodes")
        self.slots = {}
        for name, (u_role, v_role, station, categories) in slots.items():
            if u_role not in self.roles or v_role not in self.roles:
                raise ValueError(f"slot {name!r} references an unknown role")
            cats = tuple(categories)
            if not cats:
                raise ValueError(f"slot {name!r} accepts no categories")
            self.slots[name] = (u_role, v_role, station, cats)
        if not self.slots:
            raise ValueError("a checklist needs at least one record slot")
        self.edge_attr = edge_attr
        self.time_attr = time_attr
        self.station_attr = station_attr
        self.station_ranges = {}
        self.fixed_offsets = {}
        self.time_windows = {}
        self.time_differences = []

    def set_station_range(self, station, lower, upper):
        """Bound the clock offset of *station* by the closed interval."""
        lower, upper = _rational(lower), _rational(upper)
        if lower > upper:
            raise ValueError("station range lower bound exceeds upper bound")
        self.station_ranges[station] = (lower, upper)

    def fix_station_offset(self, station, offset):
        """Pin the clock offset of *station* to an exact value."""
        self.fixed_offsets[station] = _rational(offset)
        self.set_station_range(station, offset, offset)

    def add_time_window(self, slot, lower, upper):
        """Bound the corrected time ``original_time + station_offset`` of a slot."""
        if slot not in self.slots:
            raise ValueError(f"unknown slot {slot!r}")
        lower, upper = _rational(lower), _rational(upper)
        if lower > upper:
            raise ValueError("time window lower bound exceeds upper bound")
        self.time_windows[slot] = (lower, upper)

    def add_time_difference(self, slot_a, slot_b, lower, upper):
        """Bound ``corrected_time(slot_a) - corrected_time(slot_b)``.

        The bound is a closed interval.  Either slot may appear in several
        differences.
        """
        if slot_a not in self.slots or slot_b not in self.slots:
            raise ValueError("time difference references an unknown slot")
        lower, upper = _rational(lower), _rational(upper)
        if lower > upper:
            raise ValueError("difference lower bound exceeds upper bound")
        self.time_differences.append((slot_a, slot_b, lower, upper))

    def stations(self):
        """All stations referenced by the record slots."""
        return {spec[2] for spec in self.slots.values()}


class HandoverCheckResult:
    """Outcome of :func:`check_handover_checklist`.

    Attributes
    ----------
    status : str
        One of ``"matched"``, ``"infeasible"`` or ``"inconclusive"``.
    node_mapping : dict
        Role to original node mapping of the found matching (empty when no
        matching was confirmed).
    edge_mapping : dict
        Slot name to ``(u, v, key)`` triples of the original edges used.
    offsets : dict
        Station to clock offset values that satisfy the whole checklist.
    attempts : int
        Number of candidate attempts consumed, including failed ones.
    budget : int
        The attempt limit passed to the check.
    """

    __slots__ = (
        "status",
        "node_mapping",
        "edge_mapping",
        "offsets",
        "attempts",
        "budget",
    )

    def __init__(self, status, node_mapping, edge_mapping, offsets, attempts, budget):
        self.status = status
        self.node_mapping = dict(node_mapping)
        self.edge_mapping = dict(edge_mapping)
        self.offsets = dict(offsets)
        self.attempts = attempts
        self.budget = budget

    @property
    def matched(self):
        """Whether a complete matching was confirmed."""
        return self.status == "matched"

    @property
    def exhausted(self):
        """Whether the attempt budget ran out before a decision was reached."""
        return self.status == "inconclusive"

    def __repr__(self):
        return (
            f"HandoverCheckResult(status={self.status!r}, "
            f"attempts={self.attempts}/{self.budget})"
        )


@nx._dispatchable
def check_handover_checklist(G, checklist, *, budget=40000):
    """Match a :class:`HandoverChecklist` against the directed multigraph `G`.

    Each role is bound to a distinct original node and each record slot is
    filled by a distinct original edge (edges are identified by their
    endpoint pair and key) whose direction, station and category fit the slot.
    Station clock offsets must simultaneously satisfy every station range and
    every corrected-time window and pairwise difference.  Original edges may
    carry several categories; extra edges that no slot uses are simply left
    outside the checklist.

    The discrete part of the checklist is split into independent local
    subproblems: roles are connected only when they share a slot or a time
    difference.  Every feasible local matching is enumerated first; its
    clock-offset constraints are then projected onto the stations still
    visible to other subproblems by a shortest-path closure.  Subproblems are
    joined one at a time on these tiny projected systems, so long chained
    batches keep a compact frontier instead of branching exponentially.

    Every role-to-workstation binding, every slot-to-record binding and every
    join of two partial matchings counts as one attempt, including attempts
    that fail.  The search never exceeds *budget* attempts; if it runs out
    before either confirming a match or exhausting the whole search space, the
    result is ``"inconclusive"`` and never claims a decision.

    Parameters
    ----------
    G : NetworkX MultiDiGraph
        The directed multigraph holding the original receipts.
    checklist : HandoverChecklist
        The checklist to verify.
    budget : int, optional
        Maximum number of candidate attempts (default 40000).

    Returns
    -------
    HandoverCheckResult
        ``"matched"`` with the concrete nodes, edge endpoint/key pairs and a
        feasible offset assignment, ``"infeasible"`` when the whole search
        space is provably empty, or ``"inconclusive"`` when the budget was
        exhausted before either conclusion was reached.

    Examples
    --------
    One station sends to and receives from one batch node; the two receipts
    must time-align after applying the station clock offset.

    >>> G = nx.MultiDiGraph()
    >>> G.add_edge(
    ...     "station",
    ...     "batch",
    ...     0,
    ...     station="q",
    ...     categories=("send",),
    ...     time=Fraction(5),
    ... )
    0
    >>> G.add_edge(
    ...     "station",
    ...     "batch",
    ...     1,
    ...     station="q",
    ...     categories=("recv",),
    ...     time=Fraction(7),
    ... )
    1
    >>> checklist = nx.HandoverChecklist(
    ...     roles={"role": ("station",), "batch": ("batch",)},
    ...     slots={
    ...         "send": ("role", "batch", "q", ("send",)),
    ...         "recv": ("role", "batch", "q", ("recv",)),
    ...     },
    ... )
    >>> checklist.add_time_difference("recv", "send", 2, 2)
    >>> result = nx.check_handover_checklist(G, checklist)
    >>> result.status
    'matched'
    >>> result.edge_mapping["recv"]
    ('station', 'batch', 1)
    """
    if not G.is_multigraph() or not G.is_directed():
        raise nx.NetworkXError(
            "check_handover_checklist requires a directed multigraph"
        )
    budget = int(budget)
    if budget < 1:
        raise ValueError("budget must be a positive integer")

    meter = _AttemptMeter(budget)
    search = _Search(G, checklist, meter)
    status, node_mapping, edge_mapping, offsets = search.run()
    return HandoverCheckResult(
        status, node_mapping, edge_mapping, offsets, meter.attempts, budget
    )


class _BudgetExhausted(Exception):
    pass


class _AttemptMeter:
    """Counts candidate attempts and stops the search once the budget is hit."""

    def __init__(self, budget):
        self.budget = budget
        self.attempts = 0

    def tick(self):
        self.attempts += 1
        if self.attempts > self.budget:
            raise _BudgetExhausted


def _floyd_warshall(nodes, edges):
    """All-pairs shortest paths on a small difference-constraint graph.

    Returns the distance matrix aligned with *nodes*, or ``None`` when a
    negative cycle makes the system infeasible.
    """
    index = {node: i for i, node in enumerate(nodes)}
    n = len(nodes)
    dist = [[_INF] * n for _ in range(n)]
    for i in range(n):
        dist[i][i] = Fraction(0)
    for src, dst, bound in edges:
        i, j = index[src], index[dst]
        if dist[i][j] is _INF or bound < dist[i][j]:
            dist[i][j] = bound
    for k in range(n):
        row_k = dist[k]
        for i in range(n):
            via = dist[i][k]
            if via is _INF:
                continue
            row_i = dist[i]
            for j in range(n):
                through = row_k[j]
                if through is _INF:
                    continue
                candidate = via + through
                if row_i[j] is _INF or candidate < row_i[j]:
                    row_i[j] = candidate
    for i in range(n):
        if dist[i][i] < 0:
            return None
    return dist


def _closure_edges(nodes, matrix):
    """Turn a closure matrix back into explicit constraint edges."""
    edges = []
    for i, src in enumerate(nodes):
        for j, dst in enumerate(nodes):
            if i != j and matrix[i][j] is not _INF:
                edges.append((src, dst, matrix[i][j]))
    return edges


def _has_negative_cycle(nodes, edges):
    """Early-stopping Bellman-Ford feasibility test on a tiny graph."""
    graph = {node: [] for node in nodes}
    for src, dst, bound in edges:
        graph[src].append((dst, bound))
    dist = {node: Fraction(0) for node in nodes}
    for _ in range(len(nodes)):
        changed = False
        for src in nodes:
            base = dist[src]
            for dst, bound in graph[src]:
                candidate = base + bound
                if candidate < dist[dst]:
                    dist[dst] = candidate
                    changed = True
        if not changed:
            return False
    return True


class _LocalMatching:
    """One complete feasible matching of a single role component."""

    __slots__ = (
        "node_mapping",
        "edge_mapping",
        "used_nodes",
        "used_edges",
        "fragments",
        "closure_nodes",
        "closure",
    )

    def __init__(
        self,
        node_mapping,
        edge_mapping,
        used_nodes,
        used_edges,
        fragments,
        closure_nodes,
        closure,
    ):
        self.node_mapping = node_mapping
        self.edge_mapping = edge_mapping
        self.used_nodes = used_nodes
        self.used_edges = used_edges
        # Difference-constraint edges contributed by this matching.
        self.fragments = fragments
        # Projected shortest-path closure over origin + interface stations.
        self.closure_nodes = closure_nodes
        self.closure = closure


class _JoinedState:
    """A feasible prefix state kept on the join frontier."""

    __slots__ = ("locals", "used_nodes", "used_edges", "closure_nodes", "closure")

    def __init__(self, locals_, used_nodes, used_edges, closure_nodes, closure):
        self.locals = locals_
        self.used_nodes = used_nodes
        self.used_edges = used_edges
        self.closure_nodes = closure_nodes
        self.closure = closure


class _Search:
    """Local enumeration followed by budgeted joining of closures."""

    def __init__(self, G, checklist, meter):
        self.G = G
        self.checklist = checklist
        self.meter = meter
        self.time_attr = checklist.time_attr
        self.edge_attr = checklist.edge_attr
        self.station_attr = checklist.station_attr
        self.slot_station = {slot: spec[2] for slot, spec in checklist.slots.items()}
        self.origin = object()
        self._edge_cache = {}

    def run(self):
        try:
            components = self._role_components()
            interfaces, boundaries = self._interfaces(components)
            partials = []
            for component, interface in zip(components, interfaces):
                local = self._enumerate_component(component, interface)
                if not local:
                    return "infeasible", {}, {}, {}
                partials.append(local)
            joined = self._join_all(partials, boundaries)
        except _BudgetExhausted:
            return "inconclusive", {}, {}, {}
        if joined is None:
            return "infeasible", {}, {}, {}
        node_mapping, edge_mapping, offsets = self._witness(joined)
        return "matched", node_mapping, edge_mapping, offsets

    # -- Component construction ---------------------------------------------

    def _role_components(self):
        """Group roles linked by a slot or by a time difference."""
        parent = {role: role for role in self.checklist.roles}

        def find(role):
            while parent[role] != role:
                parent[role] = parent[parent[role]]
                role = parent[role]
            return role

        def union(a, b):
            parent[find(a)] = find(b)

        for u_role, v_role, _, _ in self.checklist.slots.values():
            union(u_role, v_role)
        for a, b, _, _ in self.checklist.time_differences:
            for role_a in self.checklist.slots[a][:2]:
                for role_b in self.checklist.slots[b][:2]:
                    union(role_a, role_b)

        groups = {}
        for role in sorted(parent, key=str):
            groups.setdefault(find(role), []).append(role)
        components = []
        for roles in groups.values():
            role_set = set(roles)
            slots = sorted(
                (
                    slot
                    for slot, spec in self.checklist.slots.items()
                    if spec[0] in role_set
                ),
                key=str,
            )
            components.append((tuple(sorted(roles, key=str)), tuple(slots)))
        components.sort(key=lambda component: tuple(map(str, component[0])))
        return components

    def _interfaces(self, components):
        """Stations shared with other components, and prefix boundaries."""
        component_stations = []
        for _, slots in components:
            component_stations.append({self.slot_station[slot] for slot in slots})
        interfaces = []
        for index, stations in enumerate(component_stations):
            shared = set()
            for other, other_stations in enumerate(component_stations):
                if other != index:
                    shared |= stations & other_stations
            interfaces.append(self._node_tuple(shared))
        boundaries = []
        suffix = set()
        # suffix_sets[index] is the union of stations on components index+1
        # and onwards, i.e. everything still unseen while prefixing index.
        suffix_sets = [None] * len(components)
        for index in range(len(components) - 1, -1, -1):
            suffix_sets[index] = set(suffix)
            suffix |= component_stations[index]
        prefix = set()
        for index, stations in enumerate(component_stations):
            prefix |= stations
            boundaries.append(self._node_tuple(prefix & suffix_sets[index]))
        return interfaces, boundaries

    def _node_tuple(self, stations):
        return (self.origin,) + tuple(sorted(stations, key=str))

    # -- Local enumeration ---------------------------------------------------

    def _enumerate_component(self, component, interface):
        roles, slots = component
        local_stations = {self.slot_station[slot] for slot in slots}
        base_edges = self._base_edges(local_stations)
        role_candidates = {
            role: sorted(self.checklist.roles[role], key=str) for role in roles
        }
        results = []
        seen = set()

        def bind_role(
            index,
            node_mapping,
            used_nodes,
            edge_mapping,
            used_edges,
            slot_times,
            fragments,
        ):
            if index == len(roles):
                local = self._build_local(
                    node_mapping,
                    edge_mapping,
                    used_nodes,
                    used_edges,
                    fragments,
                    interface,
                    base_edges,
                )
                if local is not None:
                    key = (local.used_nodes, local.used_edges)
                    if key not in seen:
                        seen.add(key)
                        results.append(local)
                return
            role = roles[index]
            for node in role_candidates[role]:
                self.meter.tick()
                if node in used_nodes or node not in self.G:
                    continue
                node_mapping[role] = node
                used_nodes.add(node)
                pending = [
                    slot
                    for slot in slots
                    if slot not in edge_mapping
                    and all(
                        bound in node_mapping
                        for bound in self.checklist.slots[slot][:2]
                    )
                ]
                fill_slots(
                    pending,
                    0,
                    node_mapping,
                    used_nodes,
                    edge_mapping,
                    used_edges,
                    slot_times,
                    fragments,
                    index,
                )
                used_nodes.discard(node)
                del node_mapping[role]

        def fill_slots(
            pending,
            depth,
            node_mapping,
            used_nodes,
            edge_mapping,
            used_edges,
            slot_times,
            fragments,
            role_index,
        ):
            if depth == len(pending):
                bind_role(
                    role_index + 1,
                    node_mapping,
                    used_nodes,
                    edge_mapping,
                    used_edges,
                    slot_times,
                    fragments,
                )
                return
            slot = pending[depth]
            for u, v, key, edge_data in self._candidate_edges(slot, node_mapping):
                self.meter.tick()
                identity = (u, v, key)
                if identity in used_edges:
                    continue
                new_edges = self._fragment_edges(slot, edge_data, slot_times)
                if _has_negative_cycle(
                    self._node_tuple(local_stations),
                    base_edges + fragments + new_edges,
                ):
                    continue
                edge_mapping[slot] = identity
                used_edges.add(identity)
                slot_times[slot] = _rational(edge_data[self.time_attr])
                fragments.extend(new_edges)
                fill_slots(
                    pending,
                    depth + 1,
                    node_mapping,
                    used_nodes,
                    edge_mapping,
                    used_edges,
                    slot_times,
                    fragments,
                    role_index,
                )
                for _ in new_edges:
                    fragments.pop()
                del slot_times[slot]
                used_edges.discard(identity)
                del edge_mapping[slot]

        bind_role(0, {}, set(), {}, set(), {}, [])
        return results

    def _build_local(
        self,
        node_mapping,
        edge_mapping,
        used_nodes,
        used_edges,
        fragments,
        interface,
        base_edges,
    ):
        stations = {self.slot_station[slot] for slot in edge_mapping}
        nodes = self._node_tuple(stations)
        matrix = _floyd_warshall(nodes, base_edges + fragments)
        if matrix is None:
            return None
        projected = self._project(nodes, matrix, interface)
        return _LocalMatching(
            dict(node_mapping),
            dict(edge_mapping),
            frozenset(used_nodes),
            frozenset(used_edges),
            tuple(fragments),
            interface,
            projected,
        )

    def _project(self, nodes, matrix, target_nodes):
        """Extract the closure submatrix over *target_nodes*."""
        index = {node: i for i, node in enumerate(nodes)}
        projected = []
        for src in target_nodes:
            row = []
            i = index[src]
            for dst in target_nodes:
                row.append(matrix[i][index[dst]])
            projected.append(tuple(row))
        return tuple(projected)

    def _base_edges(self, stations):
        edges = []
        for station in stations:
            if station in self.checklist.station_ranges:
                lower, upper = self.checklist.station_ranges[station]
                edges.append((self.origin, station, upper))
                edges.append((station, self.origin, -lower))
        return edges

    def _fragment_edges(self, slot, edge_data, slot_times):
        """Difference-constraint edges added by binding one slot."""
        checklist = self.checklist
        station = self.slot_station[slot]
        slot_time = _rational(edge_data[self.time_attr])
        edges = []
        if slot in checklist.time_windows:
            lower, upper = checklist.time_windows[slot]
            edges.append((self.origin, station, upper - slot_time))
            edges.append((station, self.origin, -(lower - slot_time)))
        for a, b, lower, upper in checklist.time_differences:
            if slot not in (a, b):
                continue
            other = b if slot == a else a
            if other not in slot_times:
                continue
            sa = self.slot_station[a]
            sb = self.slot_station[b]
            if slot == a:
                delta = slot_time - slot_times[other]
            else:
                delta = slot_times[other] - slot_time
            edges.append((sb, sa, upper - delta))
            edges.append((sa, sb, -(lower - delta)))
        return edges

    def _candidate_edges(self, slot, node_mapping):
        u_role, v_role, station, categories = self.checklist.slots[slot]
        u = node_mapping[u_role]
        v = node_mapping[v_role]
        cache_key = (slot, u, v)
        cached = self._edge_cache.get(cache_key)
        if cached is not None:
            return cached
        matches = []
        if self.G.has_edge(u, v):
            for key, edge_data in self.G.get_edge_data(u, v).items():
                if edge_data.get(self.station_attr) != station:
                    continue
                edge_categories = edge_data.get(self.edge_attr, ())
                if not any(category in edge_categories for category in categories):
                    continue
                if self.time_attr not in edge_data:
                    continue
                matches.append((u, v, key, edge_data))
        self._edge_cache[cache_key] = matches
        return matches

    # -- Joining of projected closures ---------------------------------------

    def _join_all(self, component_partials, boundaries):
        # The first component's locals were already metered during
        # enumeration, so the initial frontier costs no extra attempts.
        first = component_partials[0]
        frontier = [
            _JoinedState(
                (local,),
                local.used_nodes,
                local.used_edges,
                local.closure_nodes,
                local.closure,
            )
            for local in first
        ]
        for index in range(1, len(component_partials)):
            target_nodes = boundaries[index]
            future_nodes, future_endpoints = self._future_conflicts(
                component_partials, index
            )
            next_states = []
            seen = set()
            for left in frontier:
                for right in component_partials[index]:
                    self.meter.tick()
                    if left.used_nodes & right.used_nodes:
                        continue
                    if left.used_edges & right.used_edges:
                        continue
                    merged = self._merge_closures(
                        left.closure_nodes,
                        left.closure,
                        right.closure_nodes,
                        right.closure,
                        target_nodes,
                    )
                    if merged is None:
                        continue
                    used_nodes = left.used_nodes | right.used_nodes
                    used_edges = left.used_edges | right.used_edges
                    key = (
                        merged,
                        frozenset(used_nodes & future_nodes),
                        frozenset(
                            edge
                            for edge in used_edges
                            if edge[0] in future_endpoints
                            and edge[1] in future_endpoints
                        ),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    next_states.append(
                        _JoinedState(
                            left.locals + (right,),
                            used_nodes,
                            used_edges,
                            target_nodes,
                            merged,
                        )
                    )
            if not next_states:
                return None
            frontier = next_states
        return frontier[0]

    def _merge_closures(
        self, left_nodes, left_matrix, right_nodes, right_matrix, target_nodes
    ):
        nodes = self._union_nodes(left_nodes, right_nodes)
        edges = _closure_edges(left_nodes, left_matrix) + _closure_edges(
            right_nodes, right_matrix
        )
        matrix = _floyd_warshall(nodes, edges)
        if matrix is None:
            return None
        full_nodes = nodes
        return self._project(full_nodes, matrix, target_nodes)

    def _union_nodes(self, left_nodes, right_nodes):
        ordered = [self.origin]
        seen = {self.origin}
        for node in tuple(left_nodes) + tuple(right_nodes):
            if node not in seen:
                seen.add(node)
                ordered.append(node)
        ordered[1:] = sorted(ordered[1:], key=str)
        return tuple(ordered)

    def _future_conflicts(self, component_partials, index):
        nodes = set()
        endpoints = set()
        for partials in component_partials[index + 1 :]:
            for local in partials:
                nodes |= local.used_nodes
                for u, v, _ in local.used_edges:
                    endpoints.add(u)
                    endpoints.add(v)
        return nodes, endpoints

    # -- Witness reconstruction ----------------------------------------------

    def _witness(self, state):
        node_mapping = {}
        edge_mapping = {}
        fragments = []
        stations = set()
        for local in state.locals:
            node_mapping.update(local.node_mapping)
            edge_mapping.update(local.edge_mapping)
            fragments.extend(local.fragments)
            stations.update(self.slot_station[slot] for slot in local.edge_mapping)
        graph = {node: [] for node in self._node_tuple(stations)}
        for src, dst, bound in self._base_edges(stations):
            graph[src].append((dst, bound))
        for src, dst, bound in fragments:
            graph.setdefault(src, []).append((dst, bound))
            graph.setdefault(dst, [])
        labels = self._feasible_label(graph)
        base = labels[self.origin]
        offsets = {}
        for station in self.checklist.stations():
            if station in labels:
                offsets[station] = labels[station] - base
            else:
                # Unconstrained stations admit any offset; zero is a witness.
                offsets[station] = Fraction(0)
        return node_mapping, edge_mapping, offsets

    def _feasible_label(self, graph):
        """Virtual-super-source Bellman-Ford; None iff a negative cycle."""
        dist = {node: Fraction(0) for node in graph}
        n_nodes = len(graph)
        for _ in range(n_nodes):
            changed = False
            for src, edges in graph.items():
                base = dist[src]
                for dst, bound in edges:
                    candidate = base + bound
                    if candidate < dist[dst]:
                        dist[dst] = candidate
                        changed = True
            if not changed:
                return dist
        return None
