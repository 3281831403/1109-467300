"""Data model for the VCD re-timing work order.

An original 1 ns VCD records one value change per edge. The operator
attaches a closed integer interval (a "ticket") to every edge saying where
the edge may move on the coarser grid, plus a set of signed constraints
between edges: some pairs must stay at least one output tick apart, others
must land on the same output tick.

Every edge keeps its original signal, its original 1 ns timestamp, and the
ordinal of the change within that signal (the "same-time ordinal"). The
original value is handed through verbatim, so the original waveform is never
rewritten.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

#: Output grid tick size, in the original VCD time unit (ns).
GRID_NS = 10


class Relation(str, Enum):
    """Signed relation between two edges on the output grid."""

    #: ``a`` must be scheduled at least one output tick before ``b``.
    ORDERED = "ordered"
    #: Both edges must be scheduled on the same output tick.
    SAME_TICK = "same_tick"


@dataclass(frozen=True)
class EdgeId:
    """Immutable identity of one original level change.

    The triple (signal, original 1 ns timestamp, same-time ordinal) uniquely
    identifies an edge even when a signal changes several times within one
    original nanosecond.
    """

    signal: str
    original_ns: int
    ordinal: int

    def __str__(self) -> str:
        return f"{self.signal}@{self.original_ns}ns#{self.ordinal}"


@dataclass(frozen=True)
class Ticket:
    """Closed interval of allowed output ticks, in ns.

    ``lo_ns`` and ``hi_ns`` are inclusive bounds expressed in the original
    nanosecond unit. Only grid-aligned values inside the interval are legal
    placements.
    """

    lo_ns: int
    hi_ns: int

    def __post_init__(self) -> None:
        if self.lo_ns > self.hi_ns:
            raise ValueError(f"empty ticket interval [{self.lo_ns}, {self.hi_ns}]")

    @property
    def lo_tick(self) -> int:
        """First grid tick inside the interval."""
        return _ceil_div(self.lo_ns, GRID_NS)

    @property
    def hi_tick(self) -> int:
        """Last grid tick inside the interval."""
        return self.hi_ns // GRID_NS

    def feasible(self) -> bool:
        """Whether the interval contains at least one grid-aligned tick."""
        return self.lo_tick <= self.hi_tick


@dataclass(frozen=True)
class Edge:
    """One original value change and everything known about it."""

    edge_id: EdgeId
    ticket: Ticket
    value: object
    var_type: str
    size: int | tuple[int, ...]
    scope: tuple[str, ...]
    bit_index: None | int | tuple[int, int]


@dataclass(frozen=True)
class Constraint:
    """A signed relation between two edges."""

    relation: Relation
    a: EdgeId
    b: EdgeId


@dataclass
class WorkOrder:
    """Everything the dispatcher signed off on for one roll."""

    timescale: tuple[int, str]
    edges: list[Edge] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    index: dict[EdgeId, int] = field(default_factory=dict)

    def add_edge(self, edge: Edge) -> None:
        if edge.edge_id in self.index:
            raise KeyError(f"duplicate edge {edge.edge_id}")
        self.index[edge.edge_id] = len(self.edges)
        self.edges.append(edge)

    def edge_index(self, edge_id: EdgeId) -> int:
        try:
            return self.index[edge_id]
        except KeyError:
            raise KeyError(f"unknown edge {edge_id}") from None


@dataclass(frozen=True)
class Placement:
    """Where one edge landed on the output grid."""

    edge: Edge
    original_ns: int
    actual_ns: int
    ticket: Ticket

    @property
    def movement_ns(self) -> int:
        return abs(self.actual_ns - self.original_ns)


@dataclass(frozen=True)
class Roll:
    """A feasible roll: one placement per edge and the total movement."""

    placements: tuple[Placement, ...]
    total_movement_ns: int


class InfeasibleWorkOrder(Exception):
    """Raised when no roll can satisfy every ticket and every signature.

    :param edges: the smallest set of mutually exclusive physical edges the
        checker could isolate. Each entry is the identity of one original
        edge that participates in the contradiction.
    """

    def __init__(self, edges: tuple[EdgeId, ...], reason: str = "") -> None:
        self.edges = edges
        self.reason = reason
        joined = ", ".join(str(edge) for edge in edges)
        message = f"no feasible roll; mutually exclusive physical edges: {joined}"
        if reason:
            message = f"{message} ({reason})"
        super().__init__(message)


def _ceil_div(value: int, divisor: int) -> int:
    """Ceiling of ``value / divisor`` for a positive divisor."""
    return -((-value) // divisor)
