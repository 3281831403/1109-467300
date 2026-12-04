"""Tight weighted-hours bounds over one common sampling distribution.

For a root pool with ``n`` roots the sampling distribution is a vector
``x[S] >= 0`` over the ``2**n`` archived subsets, normalized by
``sum_S x[S] = 1``.  Retained statistics are linear constraints on ``x``
(per-root marginals, pairwise/triple joints, caps and floors).  Every report
entry ``e`` admits the row with inclusion probability

    p_e(x) = sum_{S : condition_e(S)} x[S]

and contributes ``hours_e / p_e(x)`` to the weighted shift total

    W(x) = sum_e hours_e / p_e(x).

The report's tight range is ``[min_x W(x), max_x W(x)]`` over the SAME
feasible distribution for all entries (no per-record cherry-picking).

The equality constraints are reduced exactly (Fraction RREF) to an affine
parameterization of the feasible family.  For the common ``n = 3`` retained
table the equality system leaves one free parameter, so the whole problem
reduces to a one-dimensional convex function whose maximum is at a rational
interval endpoint and whose minimum is found by exact-sign bisection of the
derivative (the shipped instance has an exact radical minimum, documented in
``SHIFT_REPORT.md``).  Larger free dimensions fall back to exact vertex
enumeration for the maximum and a constraint-aware Nelder-Mead search for the
convex minimum; linear inclusion extrema and feasibility are always exact
via :mod:`shift_report.lp`.
"""

import itertools
import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .lp import LPInfeasible, lp_minimize, lp_maximize
from .model import Constraint, Entry, PoolSpec, ReportSpec, format_fraction
from .trace_link import RootResolution, load_records_jsonl, resolve_root_records

F = Fraction


# ---------------------------------------------------------------------------
# Result objects
# ---------------------------------------------------------------------------


@dataclass
class Conflict:
    reason: str
    constraints: List[Constraint]
    detail: str = ""

    def message(self) -> str:
        lines = [self.reason]
        if self.detail:
            lines.append(self.detail)
        for con in self.constraints:
            lines.append("  - 冲突留存统计: %s" % con.statement())
        return "\n".join(lines)


@dataclass
class EndpointDistribution:
    endpoint: str  # "minimum" or "maximum"
    weight_decimal: Optional[float]
    weight_exact: Optional[str]
    exact: bool
    parameter: Dict[str, Any]
    inclusion: Dict[str, Dict[str, Any]]
    distribution: List[Dict[str, Any]]  # one entry per outcome mask
    unbounded: bool = False

    def to_jsonable(self) -> Dict[str, Any]:
        return {
            "endpoint": self.endpoint,
            "weight": {
                "decimal": None if self.unbounded else self.weight_decimal,
                "exact": "∞" if self.unbounded else self.weight_exact,
                "exact_arithmetic": self.exact,
                "unbounded": self.unbounded,
            },
            "parameter": self.parameter,
            "inclusion_probability": self.inclusion,
            "distribution": self.distribution,
        }


@dataclass
class PoolResult:
    pool: PoolSpec
    feasible: bool
    conflicts: List[Conflict] = field(default_factory=list)
    per_entry_bounds: Dict[str, Dict[str, str]] = field(default_factory=dict)
    low: Optional[EndpointDistribution] = None
    high: Optional[EndpointDistribution] = None
    method: str = "none"
    resolution: Optional[RootResolution] = None

    def to_jsonable(self) -> Dict[str, Any]:
        return {
            "pool": self.pool.name,
            "roots": self.pool.roots,
            "feasible": self.feasible,
            "method": self.method,
            "conflicts": [
                {
                    "reason": c.reason,
                    "detail": c.detail,
                    "statistics": [con.statement() for con in c.constraints],
                }
                for c in self.conflicts
            ],
            "per_entry_inclusion_bounds": self.per_entry_bounds,
            "minimum_endpoint": self.low.to_jsonable() if self.low else None,
            "maximum_endpoint": self.high.to_jsonable() if self.high else None,
            "trace_resolution": _resolution_jsonable(self.resolution) if self.resolution else None,
        }


@dataclass
class ReportResult:
    spec: ReportSpec
    pools: List[PoolResult]

    @property
    def feasible(self) -> bool:
        return all(p.feasible for p in self.pools)

    def conflicts(self) -> List[Conflict]:
        out: List[Conflict] = []
        for pool in self.pools:
            out.extend(pool.conflicts)
        return out

    def total_range(self) -> Tuple[Optional[float], Optional[float], Optional[str], Optional[str]]:
        """Aggregate the pool ranges (pools use independent distributions).

        Returns ``(low_decimal, high_decimal, low_exact, high_exact)``.  When
        every pool endpoint weight is rational the exact sums are returned.
        A pool whose upper endpoint diverges makes the report upper bound ∞.
        """
        low_dec = 0.0
        high_dec = 0.0
        low_frac: Optional[F] = F(0)
        high_frac: Optional[F] = F(0)
        high_infinite = False
        for pool in self.pools:
            if not pool.low or not pool.high:
                return None, None, None, None
            low_dec += pool.low.weight_decimal or 0.0
            if pool.high.unbounded or pool.high.weight_decimal is None:
                high_infinite = True
            else:
                high_dec += pool.high.weight_decimal
            if pool.low.weight_exact is not None and low_frac is not None:
                low_frac += F(pool.low.weight_exact)
            else:
                low_frac = None
            if pool.high.weight_exact is not None and not pool.high.unbounded and high_frac is not None:
                high_frac += F(pool.high.weight_exact)
            else:
                high_frac = None
        return (
            low_dec,
            None if high_infinite else high_dec,
            format_fraction(low_frac) if low_frac is not None else None,
            "∞" if high_infinite else (format_fraction(high_frac) if high_frac is not None else None),
        )

    def to_jsonable(self) -> Dict[str, Any]:
        low_d, high_d, low_e, high_e = self.total_range()
        return {
            "report_id": self.spec.report_id,
            "title": self.spec.title,
            "feasible": self.feasible,
            "total_weighted_hours_range": {
                "low_decimal": low_d,
                "high_decimal": high_d,
                "low_exact": low_e,
                "high_exact": high_e,
            },
            "conflicts": [c.message() for c in self.conflicts()],
            "pools": [p.to_jsonable() for p in self.pools],
        }


def _resolution_jsonable(resolution: RootResolution) -> Dict[str, Any]:
    return {
        "row_root": resolution.row_root,
        "root_trace_ids": resolution.root_trace_ids,
        "inheritance_groups": resolution.inheritance_groups,
        "link_only_rows": resolution.link_only_rows,
        "malformed": resolution.malformed,
        "link_relations": [
            {
                "source_row": r.source_row,
                "linked_trace_id": r.linked_trace_id,
                "linked_span_id": r.linked_span_id,
                "same_root_as_source": r.same_root_as_source,
            }
            for r in resolution.link_relations
        ],
    }


# ---------------------------------------------------------------------------
# Constraint system helpers
# ---------------------------------------------------------------------------


def _build_system(pool: PoolSpec):
    """Return (n_outcomes, eq_rows, eq_rhs, ub_rows, ub_rhs) for the pool."""
    n = 1 << len(pool.roots)
    sum_row = tuple(1 for _ in range(n))
    eq_rows: List[Sequence[F]] = [sum_row]
    eq_rhs: List[F] = [F(1)]
    ub_rows: List[Sequence[F]] = []
    ub_rhs: List[F] = []
    for con in pool.constraints:
        if con.op == "eq":
            eq_rows.append([F(v) for v in con.row])
            eq_rhs.append(con.rhs)
        elif con.op == "le":
            ub_rows.append([F(v) for v in con.row])
            ub_rhs.append(con.rhs)
        else:  # ge -> -row <= -rhs
            ub_rows.append([-F(v) for v in con.row])
            ub_rhs.append(-con.rhs)
    return n, eq_rows, eq_rhs, ub_rows, ub_rhs


def _feasible(constraints: Sequence[Constraint], n: int) -> bool:
    eq_rows = [[F(1) for _ in range(n)]]
    eq_rhs = [F(1)]
    ub_rows: List[List[F]] = []
    ub_rhs: List[F] = []
    for con in constraints:
        if con.op == "eq":
            eq_rows.append([F(v) for v in con.row])
            eq_rhs.append(con.rhs)
        elif con.op == "le":
            ub_rows.append([F(v) for v in con.row])
            ub_rhs.append(con.rhs)
        else:
            ub_rows.append([-F(v) for v in con.row])
            ub_rhs.append(-con.rhs)
    try:
        lp_minimize([F(0) for _ in range(n)], eq_rows=eq_rows, eq_rhs=eq_rhs,
                    ub_rows=ub_rows, ub_rhs=ub_rhs, n_vars=n)
        return True
    except LPInfeasible:
        return False


def _greedy_iis(constraints: List[Constraint], n: int) -> List[Constraint]:
    """Return a minimal infeasible subset via greedy deletion.

    Structural normalization and non-negativity are always present and are not
    candidates; only the retained statistics are deleted.
    """
    remaining = list(constraints)
    for con in list(remaining):
        trial = [c for c in remaining if c is not con]
        if not _feasible(trial, n):
            remaining = trial
    return remaining


def _diagnose_conflicts(pool: PoolSpec) -> List[Conflict]:
    n = 1 << len(pool.roots)
    conflicts: List[Conflict] = []
    if not _feasible(pool.constraints, n):
        iis = _greedy_iis(list(pool.constraints), n)
        conflicts.append(
            Conflict(
                reason="留存统计互不相容：以下 %d 条统计（连同归一化 sum x=1 与 x>=0）无法同时成立"
                % len(iis),
                constraints=iis,
                detail="LP 两阶段求解判定不可行；按逐条删除得到最小冲突子集。",
            )
        )
    for entry in pool.entries:
        if entry.min_probability is None:
            continue
        _, max_p, _, _ = _event_extrema(pool, entry.event_row)
        if max_p < entry.min_probability:
            floor_con = Constraint(
                label="工单下限 %s: P(%s) >= %s"
                % (entry.id, entry.condition.describe(), format_fraction(entry.min_probability)),
                row=entry.event_row,
                op="ge",
                rhs=entry.min_probability,
                kind="entry_floor",
                refs=entry.condition.roots,
            )
            augmented = list(pool.constraints) + [floor_con]
            iis = _greedy_iis(augmented, n)
            conflicts.append(
                Conflict(
                    reason="笔 %s 的入档机会上限 %s 达不到记录下限 %s"
                    % (entry.id, format_fraction(max_p), format_fraction(entry.min_probability)),
                    constraints=iis,
                    detail="在全部留存统计下，该笔入档概率可达到的最大值由精确 LP 求得。",
                )
            )
    return conflicts


def _event_extrema(pool: PoolSpec, row: Sequence[int]):
    n, eq_rows, eq_rhs, ub_rows, ub_rhs = _build_system(pool)
    frow = [F(v) for v in row]
    min_res = lp_minimize(frow, eq_rows=eq_rows, eq_rhs=eq_rhs, ub_rows=ub_rows,
                          ub_rhs=ub_rhs, n_vars=n)
    max_res = lp_maximize(frow, eq_rows=eq_rows, eq_rhs=eq_rhs, ub_rows=ub_rows,
                          ub_rhs=ub_rhs, n_vars=n)
    return min_res.value, max_res.value, min_res.x, max_res.x


# ---------------------------------------------------------------------------
# Exact equality-space parameterization
# ---------------------------------------------------------------------------


def _rref(augmented: List[List[F]]) -> Tuple[List[List[F]], List[int]]:
    """Gauss-Jordan elimination over Fractions on an augmented matrix."""
    mat = [row[:] for row in augmented]
    m = len(mat)
    n_cols = len(mat[0]) - 1  # last column is rhs
    pivots: List[int] = []
    r = 0
    for c in range(n_cols):
        pivot = next((i for i in range(r, m) if mat[i][c] != 0), None)
        if pivot is None:
            continue
        mat[r], mat[pivot] = mat[pivot], mat[r]
        pv = mat[r][c]
        mat[r] = [v / pv for v in mat[r]]
        for i in range(m):
            if i != r and mat[i][c] != 0:
                factor = mat[i][c]
                mat[i] = [mat[i][k] - factor * mat[r][k] for k in range(len(mat[r]))]
        pivots.append(c)
        r += 1
        if r == m:
            break
    return mat, pivots


class Parametrization:
    """Affine representation x_j(t) = a0_j + sum_k beta[j][k] t_k."""

    def __init__(self, pool: PoolSpec):
        n = 1 << len(pool.roots)
        eq_cons = [c for c in pool.constraints if c.op == "eq"]
        rows = [[F(1) for _ in range(n)] + [F(1)]]
        for con in eq_cons:
            rows.append([F(v) for v in con.row] + [con.rhs])
        reduced, pivots = _rref(rows)
        self.n = n
        self.pivots = pivots
        self.free = [j for j in range(n) if j not in pivots]
        self.d = len(self.free)
        self.a0 = [F(0) for _ in range(n)]
        self.beta = [[F(0) for _ in range(self.d)] for _ in range(n)]
        for i, pcol in enumerate(pivots):
            rhs = reduced[i][n]
            self.a0[pcol] = rhs
            for k, fcol in enumerate(self.free):
                self.beta[pcol][k] = -reduced[i][fcol]
        for k, fcol in enumerate(self.free):
            self.a0[fcol] = F(0)
            self.beta[fcol][k] = F(1)

    def x_at(self, t: Sequence[F]) -> List[F]:
        return [self.a0[j] + sum(self.beta[j][k] * t[k] for k in range(self.d)) for j in range(self.n)]

    def affine_event(self, row: Sequence[int]) -> Tuple[F, List[F]]:
        alpha = sum(F(row[j]) * self.a0[j] for j in range(self.n))
        beta = [sum(F(row[j]) * self.beta[j][k] for j in range(self.n)) for k in range(self.d)]
        return alpha, beta


def _feasible_t_inequalities(pool: PoolSpec, par: Parametrization) -> List[Tuple[List[F], F]]:
    """Linear inequalities ``sum coeff_k t_k <= rhs`` describing the feasible t."""
    ineqs: List[Tuple[List[F], F]] = []
    # x_j >= 0 for every outcome.
    for j in range(par.n):
        coeff = [-b for b in par.beta[j]]
        ineqs.append((coeff, par.a0[j]))  # a0 + beta.t >= 0  <=>  -beta.t <= a0
    # Retained inequality statistics.
    for con in pool.constraints:
        if con.op == "eq":
            continue
        alpha, beta = par.affine_event(con.row)
        if con.op == "le":
            ineqs.append((beta, con.rhs - alpha))
        else:  # ge: alpha + beta.t >= rhs  <=>  (-beta).t <= alpha - rhs
            ineqs.append(([-b for b in beta], alpha - con.rhs))
    return ineqs


def _interval_bounds(ineqs: List[Tuple[List[F], F]]) -> Tuple[F, F]:
    lower = F(0)
    upper: Optional[F] = None
    for coeff, rhs in ineqs:
        if len(coeff) != 1:
            raise ValueError("interval reduction requires one free parameter")
        c = coeff[0]
        if c > 0:
            bound = rhs / c
            upper = bound if upper is None else min(upper, bound)
        elif c < 0:
            bound = rhs / c  # inequality flips when dividing by negative c
            lower = max(lower, bound)
        else:
            if rhs < 0:
                raise LPInfeasible("affine parameterization exposes a contradiction")
    if upper is None:
        raise LPInfeasible("parameter interval is unbounded (normalization missing?)")
    if lower > upper:
        raise LPInfeasible("parameter interval empty: %s > %s" % (lower, upper))
    return lower, upper


# ---------------------------------------------------------------------------
# Weight objective and endpoint construction
# ---------------------------------------------------------------------------


def _weight_at_t(pool: PoolSpec, par: Parametrization, t: Sequence[F]) -> F:
    total = F(0)
    for entry in pool.entries:
        alpha, beta = par.affine_event(entry.event_row)
        p = alpha + sum(beta[k] * t[k] for k in range(par.d))
        if p <= 0:
            raise ZeroDivisionError("entry %s inclusion probability is non-positive at t=%s" % (entry.id, t))
        total += entry.hours / p
    return total


def _weight_float(pool: PoolSpec, par: Parametrization, t_float: Sequence[float]) -> float:
    total = 0.0
    for entry in pool.entries:
        alpha, beta = par.affine_event(entry.event_row)
        p = float(alpha) + sum(float(beta[k]) * t_float[k] for k in range(par.d))
        total += float(entry.hours) / p
    return total


def _derivative_1d(pool: PoolSpec, par: Parametrization, t: float) -> float:
    total = 0.0
    for entry in pool.entries:
        alpha, beta = par.affine_event(entry.event_row)
        b = float(beta[0])
        p = float(alpha) + b * t
        h = float(entry.hours)
        total += -h * b / (p * p)
    return total


def _derivative_sign_1d(pool: PoolSpec, par: Parametrization, t: F) -> int:
    total = F(0)
    divergent_sign = 0
    for entry in pool.entries:
        alpha, beta = par.affine_event(entry.event_row)
        b = beta[0]
        p = alpha + b * t
        if p == 0:
            # Term -h*b/p^2 diverges; sign is sign(-h*b).
            numerator = -entry.hours * b
            if numerator > 0:
                divergent_sign = 1
            elif numerator < 0:
                divergent_sign = -1
            continue
        total += -entry.hours * b / (p * p)
    if divergent_sign != 0:
        return divergent_sign
    if total > 0:
        return 1
    if total < 0:
        return -1
    return 0


def _build_infinite_endpoint(pool: PoolSpec, par: Parametrization, t_end: F, endpoint: str,
                             parameter: Dict[str, Any]) -> EndpointDistribution:
    """Endpoint distribution at a boundary where an entry inclusion hits 0.

    The weighted total diverges there (the collected entry could not have been
    admitted under that exact distribution); the boundary distribution is
    still returned so the relationship is explicit.
    """
    x = par.x_at([t_end])
    labels = pool.outcome_labels()
    distribution = [
        {"outcome_mask": mask, "outcome": labels[mask],
         "probability_exact": format_fraction(prob), "probability_decimal": float(prob)}
        for mask, prob in enumerate(x)
    ]
    inclusion: Dict[str, Dict[str, Any]] = {}
    for entry in pool.entries:
        p = sum(F(entry.event_row[j]) * x[j] for j in range(1 << len(pool.roots)))
        inclusion[entry.id] = {
            "condition": entry.condition.describe(),
            "hours": format_fraction(entry.hours),
            "inclusion_probability_exact": format_fraction(p),
            "inclusion_probability_decimal": float(p),
            "contribution_exact": "∞" if p == 0 else format_fraction(entry.hours / p),
            "contribution_decimal": None if p == 0 else float(entry.hours / p),
        }
    return EndpointDistribution(
        endpoint=endpoint, weight_decimal=None, weight_exact="∞", exact=False,
        parameter=parameter, inclusion=inclusion, distribution=distribution, unbounded=True,
    )


def _build_endpoint(
    pool: PoolSpec,
    par: Parametrization,
    t_values: Sequence[F],
    endpoint: str,
    weight: Optional[F],
    exact: bool,
    parameter: Dict[str, Any],
    weight_decimal: Optional[float] = None,
) -> EndpointDistribution:
    x = par.x_at(list(t_values))
    labels = pool.outcome_labels()
    distribution: List[Dict[str, Any]] = []
    inclusion: Dict[str, Dict[str, Any]] = {}
    for mask, prob in enumerate(x):
        distribution.append(
            {
                "outcome_mask": mask,
                "outcome": labels[mask],
                "probability_exact": format_fraction(prob),
                "probability_decimal": float(prob),
            }
        )
    for entry in pool.entries:
        p = sum(F(entry.event_row[j]) * x[j] for j in range(1 << len(pool.roots)))
        inclusion[entry.id] = {
            "condition": entry.condition.describe(),
            "hours": format_fraction(entry.hours),
            "inclusion_probability_exact": format_fraction(p),
            "inclusion_probability_decimal": float(p),
            "contribution_exact": format_fraction(entry.hours / p),
            "contribution_decimal": float(entry.hours / p),
        }
    if weight is None:
        weight_dec = weight_decimal if weight_decimal is not None else _weight_float(
            pool, par, [float(t) for t in t_values]
        )
        weight_exact = None
    else:
        weight_dec = float(weight)
        weight_exact = format_fraction(weight)
    return EndpointDistribution(
        endpoint=endpoint,
        weight_decimal=weight_dec,
        weight_exact=weight_exact,
        exact=exact and weight_exact is not None,
        parameter=parameter,
        inclusion=inclusion,
        distribution=distribution,
    )


def _safe_weight_1d(pool: PoolSpec, par: Parametrization, t: F) -> Optional[F]:
    try:
        return _weight_at_t(pool, par, [t])
    except ZeroDivisionError:
        return None


def _solve_1d(pool: PoolSpec, par: Parametrization, ineqs) -> Tuple[EndpointDistribution, EndpointDistribution, str]:
    lower, upper = _interval_bounds(ineqs)
    w_lower = _safe_weight_1d(pool, par, lower)
    w_upper = _safe_weight_1d(pool, par, upper)
    interval_param = {"parameter": "t", "t_interval_exact": [format_fraction(lower), format_fraction(upper)]}

    # Maximum of a convex function on a compact interval is at an endpoint;
    # compare the rational endpoint values exactly.  A zero inclusion at an
    # endpoint makes W diverge there (unbounded upper endpoint).
    if w_upper is None and w_lower is None:
        high = _build_infinite_endpoint(
            pool, par, upper, "maximum",
            dict(interval_param, t_end_exact=format_fraction(upper), note="both boundaries singular"))
    elif w_upper is None:
        high = _build_infinite_endpoint(
            pool, par, upper, "maximum",
            dict(interval_param, t_end_exact=format_fraction(upper),
                 note="entry inclusion vanishes at this boundary; W diverges"))
    elif w_lower is None:
        high = _build_infinite_endpoint(
            pool, par, lower, "maximum",
            dict(interval_param, t_end_exact=format_fraction(lower),
                 note="entry inclusion vanishes at this boundary; W diverges"))
    elif w_upper >= w_lower:
        high = _build_endpoint(pool, par, [upper], "maximum", w_upper, True,
                               dict(interval_param, t_exact=format_fraction(upper), t_decimal=float(upper)))
    else:
        high = _build_endpoint(pool, par, [lower], "maximum", w_lower, True,
                               dict(interval_param, t_exact=format_fraction(lower), t_decimal=float(lower)))

    # Minimum: convex -> unique stationary root or an endpoint.  Decide with
    # exact derivative signs at the rational ends, then bisect in float.
    s_lo = _derivative_sign_1d(pool, par, lower)
    s_hi = _derivative_sign_1d(pool, par, upper)
    if s_lo >= 0 and w_lower is not None:
        low = _build_endpoint(pool, par, [lower], "minimum", w_lower, True,
                              dict(interval_param, t_exact=format_fraction(lower), t_decimal=float(lower),
                                   stationary=False))
    elif s_hi <= 0 and w_upper is not None:
        low = _build_endpoint(pool, par, [upper], "minimum", w_upper, True,
                              dict(interval_param, t_exact=format_fraction(upper), t_decimal=float(upper),
                                   stationary=False))
    else:
        lo_f, hi_f = float(lower), float(upper)
        for _ in range(70):
            mid = (lo_f + hi_f) / 2.0
            if _derivative_1d(pool, par, mid) < 0:
                lo_f = mid
            else:
                hi_f = mid
        t_star = (lo_f + hi_f) / 2.0
        w_star = _weight_float(pool, par, [t_star])
        low = _build_endpoint_float_t(
            pool, par, t_star, "minimum", w_star,
            dict(interval_param, t_decimal=t_star, stationary=True,
                 note="interior convex optimum; exact radical form for the GSB-62708 instance is documented in SHIFT_REPORT.md"))
    return low, high, "exact_1d_interval+derivative"


def _build_endpoint_float_t(pool, par, t_star: float, endpoint: str, w_star: float,
                            parameter: Dict[str, Any]) -> EndpointDistribution:
    x = par.x_at([F(repr(t_star))])  # exact rationalization of the decimal spelling
    labels = pool.outcome_labels()
    distribution = [
        {
            "outcome_mask": mask,
            "outcome": labels[mask],
            "probability_exact": None,
            "probability_decimal": float(prob),
        }
        for mask, prob in enumerate(x)
    ]
    inclusion = {}
    for entry in pool.entries:
        p = sum(F(entry.event_row[j]) * x[j] for j in range(1 << len(pool.roots)))
        inclusion[entry.id] = {
            "condition": entry.condition.describe(),
            "hours": format_fraction(entry.hours),
            "inclusion_probability_exact": None,
            "inclusion_probability_decimal": float(p),
            "contribution_exact": None,
            "contribution_decimal": float(entry.hours / p),
        }
    return EndpointDistribution(
        endpoint=endpoint, weight_decimal=w_star, weight_exact=None, exact=False,
        parameter=parameter, inclusion=inclusion, distribution=distribution,
    )


def _solve_unique(pool: PoolSpec, par: Parametrization) -> Tuple[EndpointDistribution, EndpointDistribution, str]:
    t: List[F] = []
    w = _weight_at_t(pool, par, t)
    param = {"parameter": "none", "note": "equality statistics determine the full distribution"}
    ep = _build_endpoint(pool, par, t, "minimum", w, True, param)
    ep_high = _build_endpoint(pool, par, t, "maximum", w, True, dict(param))
    return ep, ep_high, "unique_distribution"


def _nelder_mead(func, x0: List[float], max_iter: int = 400) -> List[float]:
    """Compact Nelder-Mead minimizer for the multidimensional fallback."""
    d = len(x0)
    simplex = [list(x0)]
    step = 0.05
    for i in range(d):
        point = list(x0)
        point[i] += step
        simplex.append(point)
    scores = [func(p) for p in simplex]

    def order():
        pairs = sorted(zip(scores, simplex), key=lambda kv: kv[0])
        return [s for _, s in pairs], [v for v, _ in pairs]

    for _ in range(max_iter):
        simplex, scores = order()
        if abs(scores[-1] - scores[0]) < 1e-12:
            break
        centroid = [sum(simplex[i][k] for i in range(d)) / d for k in range(d)]
        xr = [centroid[k] + 1.0 * (centroid[k] - simplex[-1][k]) for k in range(d)]
        fr = func(xr)
        if scores[0] <= fr < scores[-2]:
            simplex[-1], scores[-1] = xr, fr
            continue
        if fr < scores[0]:
            xe = [centroid[k] + 2.0 * (xr[k] - centroid[k]) for k in range(d)]
            fe = func(xe)
            if fe < fr:
                simplex[-1], scores[-1] = xe, fe
            else:
                simplex[-1], scores[-1] = xr, fr
            continue
        xc = [centroid[k] + 0.5 * (simplex[-1][k] - centroid[k]) for k in range(d)]
        fc = func(xc)
        if fc < scores[-1]:
            simplex[-1], scores[-1] = xc, fc
            continue
        for i in range(1, d + 1):
            simplex[i] = [simplex[0][k] + 0.5 * (simplex[i][k] - simplex[0][k]) for k in range(d)]
            scores[i] = func(simplex[i])
    simplex, scores = order()
    return simplex[0]


def _solve_multidim(pool: PoolSpec, par: Parametrization, ineqs) -> Tuple[EndpointDistribution, EndpointDistribution, str]:
    d = par.d

    def violation(t: Sequence[float]) -> float:
        total = 0.0
        for coeff, rhs in ineqs:
            val = sum(float(c) * t[k] for k, c in enumerate(coeff))
            total += max(0.0, val - float(rhs))
        return total

    def objective(t: List[float]) -> float:
        v = violation(t)
        if v > 1e-12:
            return _weight_float(pool, par, t) + 1e9 * v
        try:
            return _weight_float(pool, par, t)
        except ZeroDivisionError:
            return 1e18

    # Feasible starting point from an exact LP solution in outcome space.
    n, eq_rows, eq_rhs, ub_rows, ub_rhs = _build_system(pool)
    feasible_x = lp_minimize([F(0) for _ in range(n)], eq_rows=eq_rows, eq_rhs=eq_rhs,
                              ub_rows=ub_rows, ub_rhs=ub_rhs, n_vars=n).x
    t0 = [float(feasible_x[fcol]) for fcol in par.free]

    best_t = _nelder_mead(objective, t0)
    w_min = _weight_float(pool, par, best_t)
    low = _build_endpoint_float_t(
        pool, par, best_t[0] if d == 1 else 0.0, "minimum", w_min,
        {"parameter": "t_numeric", "t_decimal": best_t, "note": "multidimensional Nelder-Mead fallback"},
    ) if d == 1 else _endpoint_from_float_tvec(pool, par, best_t, "minimum", w_min,
                                                {"parameter": "t_numeric", "t_decimal": best_t})

    # Maximum of the convex weight over the polytope is attained at a vertex;
    # enumerate vertices by intersecting d active inequalities exactly.
    high: Optional[EndpointDistribution] = None
    best_w = -1.0
    combos = list(itertools.combinations(range(len(ineqs)), d)) if d <= 4 else []
    if len(combos) <= 200000:
        for combo in combos:
            matrix = [[ineqs[i][0][k] for k in range(d)] + [ineqs[i][1]] for i in combo]
            try:
                red, pivots = _rref([row[:] for row in matrix])
            except Exception:
                continue
            if len(pivots) != d:
                continue
            t = [F(0) for _ in range(d)]
            ok = True
            for r_i, pcol in enumerate(pivots):
                t[pcol] = red[r_i][d]
            for coeff, rhs in ineqs:
                if sum(coeff[k] * t[k] for k in range(d)) > rhs:
                    ok = False
                    break
            if not ok:
                continue
            try:
                w = _weight_at_t(pool, par, t)
            except ZeroDivisionError:
                continue
            if float(w) > best_w:
                best_w = float(w)
                high = _build_endpoint(pool, par, t, "maximum", w, True,
                                       {"parameter": "t_vertex", "t_exact": [format_fraction(v) for v in t]})
    if high is None:
        high = _endpoint_from_float_tvec(pool, par, best_t, "maximum", _weight_float(pool, par, best_t),
                                          {"parameter": "t_numeric", "note": "vertex enumeration unavailable"})
    return low, high, "numerical_multidim"


def _endpoint_from_float_tvec(pool, par, t_vec, endpoint, w, parameter):
    x = par.x_at([F(repr(v)) for v in t_vec])
    labels = pool.outcome_labels()
    distribution = [
        {"outcome_mask": mask, "outcome": labels[mask],
         "probability_exact": None, "probability_decimal": float(prob)}
        for mask, prob in enumerate(x)
    ]
    inclusion = {}
    for entry in pool.entries:
        p = sum(F(entry.event_row[j]) * x[j] for j in range(1 << len(pool.roots)))
        inclusion[entry.id] = {
            "condition": entry.condition.describe(),
            "hours": format_fraction(entry.hours),
            "inclusion_probability_exact": None,
            "inclusion_probability_decimal": float(p),
            "contribution_exact": None,
            "contribution_decimal": float(entry.hours / p),
        }
    return EndpointDistribution(endpoint=endpoint, weight_decimal=w, weight_exact=None,
                                exact=False, parameter=parameter, inclusion=inclusion,
                                distribution=distribution)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def solve_pool(pool: PoolSpec, load_trace: bool = True) -> PoolResult:
    n_outcomes = 1 << len(pool.roots)
    conflicts = _diagnose_conflicts(pool)
    stats_feasible = _feasible(pool.constraints, n_outcomes)
    result = PoolResult(pool=pool, feasible=stats_feasible, conflicts=conflicts)

    if not stats_feasible:
        result.method = "infeasible"
        return result

    # Exact per-entry inclusion-probability ranges (linear LPs).
    for entry in pool.entries:
        lo_p, hi_p, _, _ = _event_extrema(pool, entry.event_row)
        result.per_entry_bounds[entry.id] = {
            "inclusion_min": format_fraction(lo_p),
            "inclusion_max": format_fraction(hi_p),
        }

    par = Parametrization(pool)
    ineqs = _feasible_t_inequalities(pool, par)
    if par.d == 0:
        result.low, result.high, result.method = _solve_unique(pool, par)
    elif par.d == 1:
        result.low, result.high, result.method = _solve_1d(pool, par, ineqs)
    else:
        result.low, result.high, result.method = _solve_multidim(pool, par, ineqs)

    if load_trace and pool.trace_records:
        try:
            records = load_records_jsonl(pool.trace_records)
            result.resolution = resolve_root_records(records, pool.root_trace_map)
        except (OSError, ValueError) as exc:  # pragma: no cover - fixture path issues
            result.resolution = None
            result.conflicts.append(Conflict(
                reason="trace 记录读取失败: %s" % exc, constraints=[], detail=""))
    return result


def solve_report(spec: ReportSpec, load_trace: bool = True) -> ReportResult:
    return ReportResult(spec=spec, pools=[solve_pool(pool, load_trace=load_trace) for pool in spec.pools])


def render_text(result: ReportResult) -> str:
    """Render a concise Chinese human-readable班报核查文本."""
    lines: List[str] = []
    lines.append("=" * 72)
    lines.append("离线班报加权核查：%s" % result.spec.title)
    lines.append("报告编号 %s" % result.spec.report_id)
    lines.append("=" * 72)
    if not result.feasible:
        lines.append("【不相容】公开留存统计无法同时成立：")
        for conflict in result.conflicts():
            lines.append(conflict.message())
        return "\n".join(lines)

    low_d, high_d, low_e, high_e = result.total_range()
    low_text = low_e if low_e else ("%.12f" % low_d if low_d is not None else "?")
    high_text = high_e if high_e else ("%.12f" % high_d if high_d is not None else "?")
    if high_d is None:
        decimal_text = "(low decimal %.10f; upper unbounded)" % low_d
    else:
        decimal_text = "(decimal %.10f ~ %.10f)" % (low_d, high_d)
    lines.append("整班加权总工时 W = Σ 用时 / 真实入档概率（所有笔共用同一份抽样分布）")
    lines.append("紧范围: W ∈ [%s, %s]  %s" % (low_text, high_text, decimal_text))
    if result.conflicts():
        lines.append("")
        lines.append("【留存统计冲突 / 工单下限未达】")
        for conflict in result.conflicts():
            lines.append(conflict.message())
    lines.append("")
    for pool in result.pools:
        lines.append("-" * 72)
        lines.append("池 %s  roots=%s  求解方式=%s" % (pool.pool.name, ", ".join(pool.pool.roots), pool.method))
        lines.append("留存统计约束:")
        for con in pool.pool.constraints:
            lines.append("  * %s" % con.statement())
        lines.append("各笔入档概率的精确可达范围（单线性事件 LP）:")
        for entry in pool.pool.entries:
            bounds = pool.per_entry_bounds[entry.id]
            lines.append("  - %s [%s, %s]  用时=%s" % (
                entry.id, bounds["inclusion_min"], bounds["inclusion_max"], format_fraction(entry.hours)))
        for endpoint, ep in (("下限端点(最小 W)", pool.low), ("上限端点(最大 W)", pool.high)):
            if ep is None:
                continue
            lines.append("")
            lines.append("【%s】 W = %s%s" % (
                endpoint,
                ep.weight_exact or ("%.12f" % ep.weight_decimal),
                "" if ep.weight_exact else "  (数值近似)"))
            if ep.parameter:
                lines.append("  分布参数: %s" % json_dumps(ep.parameter, ensure_ascii=False))
            labels = pool.pool.outcome_labels()
            lines.append("  同一份抽样分布（可重算整张班报）:")
            for item in ep.distribution:
                prob_text = item["probability_exact"] if item["probability_exact"] is not None else "%.12f" % item["probability_decimal"]
                lines.append("    P(%-10s) = %-14s (%.9f)" % (
                    item["outcome"], prob_text, item["probability_decimal"]))
            for eid, info in ep.inclusion.items():
                p_text = info["inclusion_probability_exact"] if info["inclusion_probability_exact"] is not None else "%.12f" % info["inclusion_probability_decimal"]
                c_text = info["contribution_exact"] if info["contribution_exact"] is not None else "%.6f" % info["contribution_decimal"]
                lines.append("    笔 %s: P(入档)=%s (%.9f) -> 加权贡献 %s" % (
                    eid, p_text, info["inclusion_probability_decimal"], c_text))
        if pool.resolution is not None:
            lines.append("")
            lines.append("Trace 根辨认（traceparent/tracestate/links）:")
            for rline in pool.resolution.summary().splitlines():
                lines.append("  " + rline)
    lines.append("=" * 72)
    return "\n".join(lines)


def json_dumps(obj: Any, ensure_ascii: bool = False, indent: int = 2) -> str:
    import json
    return json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent, default=str)
