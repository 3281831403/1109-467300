"""Exact rational linear programming used by the shift-report bounds engine.

Only the small, structured LPs of this problem are solved here: variables are
the probabilities of the ``2**n`` archived-root subsets, constraints are the
retained statistics (marginals, joint rates, caps/floors) plus simplex
normalization and non-negativity.  A two-phase tableau simplex with
``fractions.Fraction`` arithmetic and Bland's anti-cycling rule keeps every
answer exact; no third-party solver is required.

Convention used by :func:`lp_minimize`:

    minimize   c . x
    subject to A_eq x = b_eq
               A_ub x <= b_ub
               x >= 0

with all right-hand sides expected to be non-negative (true for probability
constraints).  Returns an :class:`LPResult` with the exact optimum value and a
basic optimal point, or raises :class:`LPInfeasible` / :class:`LPUnbounded`.
"""

from fractions import Fraction
from typing import List, Optional, Sequence, Tuple

F = Fraction


class LPError(Exception):
    """Base class for LP failures."""


class LPInfeasible(LPError):
    """The constraint system has no feasible point."""


class LPUnbounded(LPError):
    """The objective can be driven to -infinity (or +infinity for max)."""


class LPResult:
    __slots__ = ("value", "x", "status")

    def __init__(self, value: F, x: List[F], status: str = "optimal") -> None:
        self.value = value
        self.x = x
        self.status = status

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "LPResult(value={!r}, status={})".format(self.value, self.status)


def _zero_row(width: int) -> List[F]:
    return [F(0) for _ in range(width)]


def _pivot(tableau: List[List[F]], pivot_row: int, pivot_col: int) -> None:
    """Normalize ``pivot_row`` on ``pivot_col`` and eliminate the column."""
    pivot_value = tableau[pivot_row][pivot_col]
    if pivot_value == 0:
        raise ValueError("cannot pivot on a zero element")
    pivot_row_values = tableau[pivot_row]
    tableau[pivot_row] = [v / pivot_value for v in pivot_row_values]
    for r, row in enumerate(tableau):
        if r == pivot_row:
            continue
        factor = row[pivot_col]
        if factor == 0:
            continue
        for c in range(len(row)):
            row[c] -= factor * tableau[pivot_row][c]


def _simplex(tableau: List[List[F]], n_vars: int, basis: List[int]) -> None:
    """Run the minimization simplex in place.

    The objective row is the last tableau row and stores the reduced costs in
    the convention ``row[j] = c_j - c_B B^{-1} A_j`` (so a negative entry is
    an entering column for a minimization).  ``basis[r]`` is the variable
    column basic in constraint row ``r``.
    """
    n_cols = len(tableau[0])
    obj_row = len(tableau) - 1
    while True:
        entering = -1
        for j in range(n_vars):  # Bland: smallest index first
            if tableau[obj_row][j] < 0:
                entering = j
                break
        if entering == -1:
            return  # optimal

        leaving = -1
        best_ratio: Optional[F] = None
        best_basic_col: Optional[int] = None
        for r in range(obj_row):
            coeff = tableau[r][entering]
            if coeff <= 0:
                continue
            rhs = tableau[r][n_cols - 1]
            ratio = rhs / coeff
            basic_col = basis[r]
            if (
                best_ratio is None
                or ratio < best_ratio
                or (ratio == best_ratio and (best_basic_col is None or basic_col < best_basic_col))
            ):
                best_ratio = ratio
                leaving = r
                best_basic_col = basic_col
        if leaving == -1:
            raise LPUnbounded("entering column %d has no positive pivot coefficient" % entering)

        _pivot(tableau, leaving, entering)
        basis[leaving] = entering


def lp_minimize(
    c: Sequence[F],
    eq_rows: Optional[Sequence[Sequence[F]]] = None,
    eq_rhs: Optional[Sequence[F]] = None,
    ub_rows: Optional[Sequence[Sequence[F]]] = None,
    ub_rhs: Optional[Sequence[F]] = None,
    n_vars: Optional[int] = None,
) -> LPResult:
    """Solve a rational LP in standard form; see module docstring."""
    c = [F(v) for v in c]
    n = n_vars if n_vars is not None else len(c)
    if len(c) != n:
        raise ValueError("objective length must equal n_vars")

    eq_rows = [list(r) for r in (eq_rows or [])]
    eq_rhs = [F(v) for v in (eq_rhs or [])]
    ub_rows = [list(r) for r in (ub_rows or [])]
    ub_rhs = [F(v) for v in (ub_rhs or [])]
    if len(eq_rows) != len(eq_rhs):
        raise ValueError("eq rows/rhs length mismatch")
    if len(ub_rows) != len(ub_rhs):
        raise ValueError("ub rows/rhs length mismatch")
    for r in eq_rows + ub_rows:
        if len(r) != n:
            raise ValueError("constraint row width %d != n_vars %d" % (len(r), n))
    # RHS values are normalized per row below; negative UB right-hand sides
    # are flipped into >= form with a surplus and an artificial variable.
    n_ub = len(ub_rows)
    n_eq = len(eq_rows)
    flipped_ub = [i for i, b in enumerate(ub_rhs) if b < 0]
    n_art_total = n_eq + len(flipped_ub)
    # Columns: original vars (n), one slack/surplus column per UB row
    # (n_ub), then artificial columns, then the RHS column.
    width = n + n_ub + n_art_total + 1
    rhs_col = width - 1
    art_columns: List[int] = []
    tableau: List[List[F]] = []
    basis: List[int] = []
    art_cursor = n + n_ub

    for i, row in enumerate(ub_rows):
        b = ub_rhs[i]
        t = _zero_row(width)
        if b >= 0:
            for j, v in enumerate(row):
                t[j] = F(v)
            t[n + i] = F(1)  # slack, initial basic variable
            t[rhs_col] = b
            basis.append(n + i)
        else:
            # a.x <= b (b<0)  <=>  (-a).x >= -b.  With surplus s >= 0 and
            # artificial a0 >= 0:  (-a).x - s + a0 = -b (>0).
            for j, v in enumerate(row):
                t[j] = -F(v)
            t[n + i] = F(-1)  # surplus
            art_col = art_cursor
            art_cursor += 1
            t[art_col] = F(1)
            t[rhs_col] = -b
            basis.append(art_col)
            art_columns.append(art_col)
        tableau.append(t)

    for j, row in enumerate(eq_rows):
        t = _zero_row(width)
        for k, v in enumerate(row):
            t[k] = F(v)
        art_col = art_cursor
        art_cursor += 1
        t[art_col] = F(1)  # artificial
        t[rhs_col] = eq_rhs[j]
        tableau.append(t)
        basis.append(art_col)
        art_columns.append(art_col)

    n_constraint_rows = len(tableau)
    art_set = set(art_columns)

    # ---- Phase 1: minimize sum of artificial variables -------------------
    phase1 = _zero_row(width)
    for col in art_columns:
        phase1[col] = F(1)
    tableau.append(phase1)
    obj_row = len(tableau) - 1
    # Zero the objective coefficients on the initial artificial basics.
    for r, basic_col in enumerate(basis):
        if basic_col in art_set:
            factor = tableau[obj_row][basic_col]
            if factor != 0:
                tableau[obj_row] = [
                    tableau[obj_row][k] - factor * tableau[r][k] for k in range(width)
                ]
    try:
        _simplex(tableau, n + n_ub + n_art_total, basis)
    except LPUnbounded:
        # Phase 1 objective is bounded below by 0; this cannot happen.
        raise

    phase1_value = -tableau[obj_row][rhs_col]  # see convention in _simplex
    if phase1_value > 0:
        raise LPInfeasible("phase-1 optimum sum of artificials = %s > 0" % phase1_value)

    # ---- Drive any zero-valued artificial basics out of the basis ---------
    real_cols = n + n_ub
    rows_to_keep: List[int] = []
    for r in range(n_constraint_rows):
        basic_col = basis[r]
        if basic_col in art_set and tableau[r][rhs_col] == 0:
            pivot_col = -1
            for j in range(real_cols):
                if tableau[r][j] != 0:
                    pivot_col = j
                    break
            if pivot_col == -1:
                # Redundant equality row (all real coefficients vanish).
                continue
            _pivot(tableau, r, pivot_col)
            basis[r] = pivot_col
        rows_to_keep.append(r)

    # Drop the phase-1 objective row, artificial columns and redundant rows.
    keep_rows = rows_to_keep
    new_tableau: List[List[F]] = []
    for r in keep_rows:
        new_tableau.append(tableau[r][:real_cols] + [tableau[r][rhs_col]])
    new_basis = [basis[r] for r in keep_rows]
    tableau = new_tableau
    width = real_cols + 1
    rhs_col = width - 1
    n_constraint_rows = len(tableau)

    # ---- Phase 2: optimize the original objective -------------------------
    phase2 = _zero_row(width)
    for j in range(n):
        phase2[j] = F(c[j])
    tableau.append(phase2)
    obj_row = len(tableau) - 1
    for r, basic_col in enumerate(new_basis):
        factor = tableau[obj_row][basic_col]
        if factor != 0:
            tableau[obj_row] = [
                tableau[obj_row][k] - factor * tableau[r][k] for k in range(width)
            ]

    _simplex(tableau, real_cols, new_basis)

    x = [F(0) for _ in range(n)]
    for r, basic_col in enumerate(new_basis):
        if basic_col < n:
            x[basic_col] = tableau[r][rhs_col]
    value = sum(F(c[j]) * x[j] for j in range(n))
    return LPResult(value=value, x=x)


def lp_maximize(
    c: Sequence[F], **kwargs
) -> LPResult:
    """Maximize ``c.x`` via :func:`lp_minimize` on the negated objective."""
    result = lp_minimize([-F(v) for v in c], **kwargs)
    return LPResult(value=-result.value, x=result.x, status=result.status)


def linear_extrema(
    row: Sequence[F],
    eq_rows: Sequence[Sequence[F]],
    eq_rhs: Sequence[F],
    ub_rows: Sequence[Sequence[F]],
    ub_rhs: Sequence[F],
    n_vars: int,
) -> Tuple[F, F, List[F], List[F]]:
    """Return ``(min, max, x_at_min, x_at_max)`` of ``row.x`` over the LP."""
    min_res = lp_minimize(row, eq_rows=eq_rows, eq_rhs=eq_rhs, ub_rows=ub_rows, ub_rhs=ub_rhs, n_vars=n_vars)
    max_res = lp_maximize(row, eq_rows=eq_rows, eq_rhs=eq_rhs, ub_rows=ub_rows, ub_rhs=ub_rhs, n_vars=n_vars)
    return min_res.value, max_res.value, min_res.x, max_res.x
