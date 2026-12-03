"""Difference-constraint (Simple Temporal Problem) engine.

Every timing rule is a pair of difference bounds on clock variables::

    lo <= x_j - x_i <= hi

encoded as two directed edges ``i -> j`` with weight ``hi`` and
``j -> i`` with weight ``-lo`` (constraint ``x_v - x_u <= w``).

With a zero anchor ``Z`` pinned to every registered clock, the tightest
achievable interval of a variable ``v`` is::

    latest(v) = shortest(Z -> v)
    earliest(v) = -shortest(v -> Z)

The shortest-path potential vector ``x[v] = shortest(Z -> v)`` is by
construction a single globally consistent timetable (unlike stitching
together independently favourable boundaries). A negative cycle means
the constraints are jointly unsatisfiable; cycle weight equals the
unresolved deficit in seconds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

INF = 10 ** 30

ANCHOR = "Z"


@dataclass
class Edge:
    u: Any
    v: Any
    weight: int
    kind: str
    origin: Dict[str, Any] = field(default_factory=dict)

    def constraint_text(self) -> str:
        return "x[{}] - x[{}] <= {}".format(self.v, self.u, self.weight)


@dataclass
class StpResult:
    nodes: List[Any]
    index: Dict[Any, int]
    dist: List[List[int]]
    inconsistent: bool
    negative_cycles: List[List[Edge]] = field(default_factory=list)

    def bounds(self, node: Any) -> Tuple[Optional[int], Optional[int]]:
        """Return ``(earliest, latest)`` for ``node`` relative to anchor Z."""
        idx = self.index[node]
        z = self.index[ANCHOR]
        latest = self.dist[z][idx]
        back = self.dist[idx][z]
        earliest = None if back >= INF else -back
        latest = None if latest >= INF else latest
        return earliest, latest

    def assignment(self) -> Dict[Any, int]:
        """Coherent latest-schedule potential vector (Z pinned to 0)."""
        z = self.index[ANCHOR]
        return {node: self.dist[z][self.index[node]] for node in self.nodes}


def build_index(nodes: Sequence[Any]) -> Dict[Any, int]:
    index: Dict[Any, int] = {}
    for node in nodes:
        if node not in index:
            index[node] = len(index)
    return index


def solve_stp(nodes: Sequence[Any], edges: Sequence[Edge]) -> StpResult:
    index = build_index(list(nodes))
    n = len(nodes)
    dist = [[INF] * n for _ in range(n)]
    for i in range(n):
        dist[i][i] = 0
    for edge in edges:
        ui = index[edge.u]
        vi = index[edge.v]
        if edge.weight < dist[ui][vi]:
            dist[ui][vi] = edge.weight

    for k in range(n):
        dk = dist[k]
        for i in range(n):
            dik = dist[i][k]
            if dik == INF:
                continue
            di = dist[i]
            for j in range(n):
                dkj = dk[j]
                if dkj == INF:
                    continue
                candidate = dik + dkj
                if candidate < di[j]:
                    di[j] = candidate

    inconsistent = any(dist[i][i] < 0 for i in range(n))
    cycles = find_negative_cycles(nodes, index, edges) if inconsistent else []
    return StpResult(
        nodes=list(nodes),
        index=index,
        dist=dist,
        inconsistent=inconsistent,
        negative_cycles=cycles,
    )


def find_negative_cycles(
    nodes: Sequence[Any], index: Dict[Any, int], edges: Sequence[Edge], max_cycles: int = 5
) -> List[List[Edge]]:
    """Bellman-Ford predecessor extraction of up to ``max_cycles`` cycles."""
    n = len(nodes)
    edge_list = [(index[e.u], index[e.v], e) for e in edges]
    dist = [0] * n
    pred: List[Optional[int]] = [None] * n
    pred_edge: List[Optional[Edge]] = [None] * n

    last_relaxed: Optional[int] = None
    for iteration in range(n):
        changed = False
        last_relaxed = None
        for ui, vi, edge in edge_list:
            if dist[ui] == INF:
                continue
            nd = dist[ui] + edge.weight
            if nd < dist[vi]:
                dist[vi] = nd
                pred[vi] = ui
                pred_edge[vi] = edge
                changed = True
                last_relaxed = vi
        if not changed:
            return []

    cycles: List[List[Edge]] = []
    seen: set = set()
    start = last_relaxed
    for _ in range(max_cycles * 3):
        if start is None:
            break
        cycle_nodes: List[int] = []
        cur = start
        while cur is not None and cur not in cycle_nodes:
            cycle_nodes.append(cur)
            cur = pred[cur]
        if cur is None:
            break
        cycle_start = cycle_nodes.index(cur)
        cycle_node_ids = cycle_nodes[cycle_start:]
        key = tuple(sorted(cycle_node_ids))
        if key in seen:
            break
        seen.add(key)
        cycle_edges: List[Edge] = []
        node = cycle_node_ids[0]
        for _ in range(len(cycle_node_ids)):
            edge = pred_edge[node]
            if edge is not None:
                cycle_edges.append(edge)
            node = pred[node]  # type: ignore[assignment]
        cycle_edges.reverse()
        cycles.append(cycle_edges)
        start = pred[cycle_node_ids[0]]
        if len(cycles) >= max_cycles:
            break
    return cycles


def validate_assignment(
    assignment: Dict[Any, int], edges: Sequence[Edge], tolerance: int = 0
) -> List[Tuple[Edge, int]]:
    """Return edges violated by ``assignment`` together with the breach seconds."""
    violations: List[Tuple[Edge, int]] = []
    for edge in edges:
        if edge.u not in assignment or edge.v not in assignment:
            continue
        breach = assignment[edge.v] - assignment[edge.u] - edge.weight
        if breach > tolerance:
            violations.append((edge, breach))
    return violations
