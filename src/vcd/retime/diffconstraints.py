"""Difference-constraint machinery.

Every scheduling restriction in a work order is a linear inequality of the
form ``x_dst - x_src <= weight`` between integer edge-tick variables:

* a ticket ``[lo, hi]`` becomes anchor edges ``a -> i`` (weight ``hi``) and
  ``i -> a`` (weight ``-lo``), with the anchor pinned at zero;
* an ordered signature (``b`` at least one tick after ``a``) becomes the
  edge ``b -> a`` with weight ``-1``;
* a same-tick signature becomes two zero-weight edges in both directions.

Such a system is feasible exactly when its weighted directed graph has no
negative cycle (shortest-path Bellman--Ford convention). Shortest-path
propagation gives the componentwise largest feasible schedule; propagating
the reversed inequalities over in-edges gives the smallest one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Edge:
    """One inequality ``x_dst - x_src <= weight``."""

    src: int
    dst: int
    weight: int
    label: str


class DifferenceSystem:
    """Weighted graph of ``x_dst - x_src <= weight`` inequalities."""

    def __init__(self, variable_count: int, anchor: int = 0) -> None:
        self.variable_count = variable_count
        self.anchor = anchor
        self.edges: list[Edge] = []
        self._out: list[list[int]] = [[] for _ in range(variable_count)]
        self._in: list[list[int]] = [[] for _ in range(variable_count)]

    def add(self, src: int, dst: int, weight: int, label: str = "") -> None:
        """Add ``x_dst - x_src <= weight``."""
        edge_index = len(self.edges)
        self.edges.append(Edge(src, dst, weight, label))
        self._out[src].append(edge_index)
        self._in[dst].append(edge_index)

    def negative_cycle(self) -> list[int] | None:
        """Return the variables on a negative-weight cycle, if one exists.

        A virtual super-source reaches every variable at distance zero, so
        the Bellman--Ford scan starts from all-zero distances and relaxes
        shortest-path style. A relaxation still happening on the final pass
        proves a negative cycle; predecessor links then isolate it.
        """

        count = self.variable_count
        distance = [0] * count
        predecessor = [-1] * count
        relaxed = -1
        for _ in range(count):
            relaxed = -1
            for edge in self.edges:
                candidate = distance[edge.src] + edge.weight
                if candidate < distance[edge.dst]:
                    distance[edge.dst] = candidate
                    predecessor[edge.dst] = edge.src
                    relaxed = edge.dst
            if relaxed == -1:
                return None

        # Walk back enough times to guarantee we are on the cycle, then
        # collect the simple cycle itself.
        for _ in range(count):
            relaxed = predecessor[relaxed]
        cycle = [relaxed]
        current = predecessor[relaxed]
        while current != relaxed:
            cycle.append(current)
            current = predecessor[current]
        return cycle

    def is_feasible(self) -> bool:
        return self.negative_cycle() is None

    def minimum_solution(self, lower_bounds: list[int]) -> list[int]:
        """Componentwise smallest feasible values.

        Edge ``src -> dst`` of weight ``w`` implies
        ``x_src >= x_dst - w``, so lower bounds propagate over in-edges.
        Ticket lower bounds seed the real variables; the anchor stays at zero.
        Requires the system to be feasible.
        """

        negative_infinity = -(10**18)
        values = [negative_infinity] * self.variable_count
        values[self.anchor] = 0
        for index, bound in enumerate(lower_bounds):
            if index != self.anchor:
                values[index] = bound
        queue: deque[int] = deque(
            index for index in range(self.variable_count) if index != self.anchor
        )
        while queue:
            dst = queue.popleft()
            for edge_index in self._in[dst]:
                edge = self.edges[edge_index]
                if edge.src == self.anchor:
                    continue
                candidate = values[dst] - edge.weight
                if candidate > values[edge.src]:
                    values[edge.src] = candidate
                    queue.append(edge.src)
        return values

    def maximum_solution(self, upper_bounds: list[int]) -> list[int]:
        """Componentwise largest feasible values.

        Edge ``src -> dst`` of weight ``w`` implies
        ``x_dst <= x_src + w``, so upper bounds propagate over out-edges.
        Ticket upper bounds seed the real variables; the anchor stays at zero.
        """

        positive_infinity = 10**18
        values = [positive_infinity] * self.variable_count
        values[self.anchor] = 0
        for index, bound in enumerate(upper_bounds):
            if index != self.anchor:
                values[index] = bound
        queue: deque[int] = deque(
            index for index in range(self.variable_count) if index != self.anchor
        )
        while queue:
            src = queue.popleft()
            for edge_index in self._out[src]:
                edge = self.edges[edge_index]
                if edge.dst == self.anchor:
                    continue
                candidate = values[src] + edge.weight
                if candidate < values[edge.dst]:
                    values[edge.dst] = candidate
                    queue.append(edge.dst)
        return values
