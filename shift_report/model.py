"""Domain model for an offline shift report with root-pool sampling stats.

A *pool* is a fixed set of sampling roots (Elastic APM root traces).  The
retained statistics are linear constraints on the distribution
``x[S] = P(the archived roots are exactly the subset S)`` over all
``2**len(roots)`` subsets.  A report *entry* is one measured work-hours row
whose collection condition is a Boolean event over that subset
(``all`` / ``any`` / ``exactly k`` roots admitted).
"""

import json
import os
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Dict, List, Optional, Sequence, Tuple

F = Fraction


def as_fraction(value: Any) -> F:
    """Parse a probability/hours value into an exact Fraction.

    Accepts ``int``, ``Fraction``, decimal ``float`` (interpreted via its
    shortest decimal spelling so JSON ``0.2`` becomes ``1/5``, not
    ``3602879701896397/...``) and strings such as ``"1/5"`` or ``"0.2"``.
    """
    if isinstance(value, F):
        return value
    if isinstance(value, int):
        return F(value)
    if isinstance(value, float):
        return F(str(value))
    if isinstance(value, str):
        text = value.strip()
        if "/" in text:
            num, _, den = text.partition("/")
            return F(int(num.strip()), int(den.strip()))
        return F(text)
    raise TypeError("cannot convert %r (%s) to Fraction" % (value, type(value)))


@dataclass(frozen=True)
class Condition:
    """A root-admission event for one report entry or one statistic."""

    type: str  # "all" | "any" | "exactly"
    roots: Tuple[str, ...]
    k: Optional[int] = None

    def __post_init__(self) -> None:
        if self.type not in ("all", "any", "exactly"):
            raise ValueError("unsupported condition type %r" % self.type)
        if not self.roots:
            raise ValueError("condition requires at least one root")
        if self.type == "exactly":
            if self.k is None or self.k < 0 or self.k > len(self.roots):
                raise ValueError("'exactly' condition needs k in [0, %d]" % len(self.roots))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Condition":
        ctype = data.get("type", "any")
        roots = tuple(data.get("roots", []))
        k = data.get("k")
        return cls(type=ctype, roots=roots, k=int(k) if k is not None else None)

    def describe(self, root_labels: Optional[Dict[str, str]] = None) -> str:
        labels = [root_labels.get(r, r) if root_labels else r for r in self.roots]
        if self.type == "all":
            return "全部入档: %s" % ", ".join(labels)
        if self.type == "any":
            return "至少一个入档: %s" % ", ".join(labels)
        return "恰好 %d 根入档: %s" % (self.k, ", ".join(labels))


def condition_mask(condition: Condition, root_index: Dict[str, int], n_roots: int) -> Tuple[int, ...]:
    """Return the 0/1 event vector over subset bitmasks (bit i = root i)."""
    bits = [1 << root_index[r] for r in condition.roots]
    k = len(condition.roots) if condition.type == "all" else condition.k
    row = []
    for mask in range(1 << n_roots):
        selected = 0
        for bit in bits:
            if mask & bit:
                selected += 1
        if condition.type == "all":
            row.append(1 if all(mask & b for b in bits) else 0)
        elif condition.type == "any":
            row.append(1 if selected >= 1 else 0)
        else:  # exactly
            row.append(1 if selected == k else 0)
    return tuple(row)


@dataclass
class Constraint:
    """One retained statistic as a linear constraint on subset probabilities.

    ``row`` is a 0/1 coefficient vector over the ``2**n`` outcomes; the
    constraint is ``sum(row[j] * x[j]) <op> rhs`` with ``op`` in
    ``{"eq", "le", "ge"}``.  ``label`` is the human-readable retained table
    entry used in conflict reports.
    """

    label: str
    row: Tuple[int, ...]
    op: str
    rhs: F
    kind: str = "event"
    refs: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.op not in ("eq", "le", "ge"):
            raise ValueError("constraint op must be eq/le/ge, got %r" % self.op)
        if self.rhs < 0 or self.rhs > 1:
            # Probability-style statistics; keep the engine general but flag
            # obviously malformed public numbers early.
            raise ValueError("statistic %r has out-of-range value %s" % (self.label, self.rhs))

    def statement(self) -> str:
        sym = {"eq": "=", "le": "<=", "ge": ">="}[self.op]
        return "%s %s %s" % (self.label, sym, format_fraction(self.rhs))


def format_fraction(value: F) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return "%d/%d" % (value.numerator, value.denominator)


@dataclass
class Entry:
    """One collected work-hours row of the shift report."""

    id: str
    hours: F
    condition: Condition
    event_row: Tuple[int, ...] = field(default=())
    desc: str = ""
    min_probability: Optional[F] = None

    def __post_init__(self) -> None:
        if self.hours <= 0:
            raise ValueError("entry %s hours must be positive" % self.id)

    def label(self) -> str:
        return self.desc or "entry %s (%.6g h)" % (self.id, float(self.hours))


@dataclass
class PoolSpec:
    name: str
    roots: List[str]
    constraints: List[Constraint]
    entries: List[Entry]
    trace_records: Optional[str] = None
    root_trace_map: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if len(set(self.roots)) != len(self.roots):
            raise ValueError("pool %s has duplicate roots" % self.name)
        for entry in self.entries:
            missing = [r for r in entry.condition.roots if r not in self.roots]
            if missing:
                raise ValueError("entry %s references unknown roots %s" % (entry.id, missing))
        for con in self.constraints:
            if len(con.row) != 1 << len(self.roots):
                raise ValueError("constraint %r row width mismatch for pool %s" % (con.label, self.name))
        for entry in self.entries:
            if len(entry.event_row) != 1 << len(self.roots):
                raise ValueError("entry %s event row width mismatch" % entry.id)

    @property
    def root_index(self) -> Dict[str, int]:
        return {r: i for i, r in enumerate(self.roots)}

    def outcome_labels(self) -> List[str]:
        """Human-readable label for each subset outcome mask."""
        labels = []
        for mask in range(1 << len(self.roots)):
            members = [self.roots[i] for i in range(len(self.roots)) if mask & (1 << i)]
            labels.append("{" + ",".join(members) + "}" if members else "∅")
        return labels


@dataclass
class ReportSpec:
    report_id: str
    title: str
    pools: List[PoolSpec]

    def require_pool(self, name: str) -> PoolSpec:
        for pool in self.pools:
            if pool.name == name:
                return pool
        raise KeyError("unknown pool %r" % name)


def _constraint_from_dict(data: Dict[str, Any], root_index: Dict[str, int], n: int) -> Constraint:
    label = data.get("label") or data.get("kind", "constraint")
    op = {
        "=": "eq",
        "==": "eq",
        "eq": "eq",
        "<=": "le",
        "le": "le",
        ">=": "ge",
        "ge": "ge",
    }.get(str(data.get("op", "eq")), str(data.get("op", "eq")))
    value = as_fraction(data.get("value"))
    kind = data.get("kind", "event")
    refs: Tuple[str, ...] = ()

    if "event" in data:
        condition = Condition.from_dict(data["event"])
        row = condition_mask(condition, root_index, n)
        refs = condition.roots
        if not data.get("label"):
            label = condition.describe()
    elif kind == "marginal" or ("root" in data and "roots" not in data):
        root = data["root"]
        condition = Condition(type="all", roots=(root,))
        row = condition_mask(condition, root_index, n)
        refs = (root,)
        if not data.get("label"):
            label = "P(%s 入档)" % root
    elif kind in ("joint", "joint_cap", "joint_floor") or "roots" in data:
        roots = tuple(data["roots"])
        condition = Condition(type="all", roots=roots)
        row = condition_mask(condition, root_index, n)
        refs = roots
        if not data.get("label"):
            label = "P(%s 一起入档)" % "∩".join(roots)
        if kind == "joint_cap" and "op" not in data:
            op = "le"
        if kind == "joint_floor" and "op" not in data:
            op = "ge"
        if kind == "joint" and "op" not in data:
            op = "eq"
    else:
        raise ValueError("cannot interpret constraint: %r" % data)

    return Constraint(label=label, row=row, op=op, rhs=value, kind=kind, refs=refs)


def _entry_from_dict(data: Dict[str, Any], root_index: Dict[str, int], n: int) -> Entry:
    condition = Condition.from_dict(data["condition"])
    event_row = condition_mask(condition, root_index, n)
    min_prob = data.get("min_probability")
    return Entry(
        id=str(data["id"]),
        hours=as_fraction(data["hours"]),
        condition=condition,
        event_row=event_row,
        desc=data.get("desc", ""),
        min_probability=as_fraction(min_prob) if min_prob is not None else None,
    )


def parse_spec_dict(payload: Dict[str, Any], base_dir: Optional[str] = None) -> ReportSpec:
    pools: List[PoolSpec] = []
    for pool_data in payload.get("pools", []):
        roots = list(pool_data["roots"])
        root_index = {r: i for i, r in enumerate(roots)}
        n = len(roots)
        constraints = [_constraint_from_dict(c, root_index, n) for c in pool_data.get("constraints", [])]
        entries = [_entry_from_dict(e, root_index, n) for e in pool_data.get("entries", [])]
        trace_records = pool_data.get("trace_records")
        if trace_records and base_dir and not os.path.isabs(trace_records):
            trace_records = os.path.join(base_dir, trace_records)
        pools.append(
            PoolSpec(
                name=pool_data.get("name", "pool-%d" % (len(pools) + 1)),
                roots=roots,
                constraints=constraints,
                entries=entries,
                trace_records=trace_records,
                root_trace_map=dict(pool_data.get("root_trace_map", {})),
            )
        )
    return ReportSpec(
        report_id=str(payload.get("report_id", "shift-report")),
        title=payload.get("title", "Offline shift report"),
        pools=pools,
    )


def load_spec(path: str) -> ReportSpec:
    """Load a report specification from a JSON file."""
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return parse_spec_dict(payload, base_dir=os.path.dirname(os.path.abspath(path)))
