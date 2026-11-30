"""精确两阶段单纯形求解器（有理数运算）。

只依赖标准库 fractions，避免浮点误差把"恰好相等"的账判成区间。
求解标准形：minimize c·x，x >= 0，约束为 (coeffs, sense, rhs)。
"""

from fractions import Fraction

LE = "<="
GE = ">="
EQ = "="


class LPInfeasible(Exception):
    """约束组无解（证据互相矛盾或超出真实容量）。"""


class LPUnbounded(Exception):
    """目标无界；本核账模型的变量均有容量上界，不应出现。"""


def frac(value):
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    return Fraction(str(value))


def linprog(objective, rows):
    """最小化 objective·x。

    objective: dict（变量下标 -> 系数）或列表。
    rows: [(coeffs, sense, rhs)]，coeffs 为 dict 或列表；
          sense 取 "<="、">="、"="。
    返回 (目标值, 各变量取值列表)；无解抛 LPInfeasible。
    """
    constraints = []
    n_vars = 0
    for coeffs, sense, rhs in rows:
        row = {}
        items = coeffs.items() if isinstance(coeffs, dict) else enumerate(coeffs)
        for idx, coef in items:
            coef = frac(coef)
            if coef != 0:
                row[idx] = coef
                n_vars = max(n_vars, idx + 1)
        rhs = frac(rhs)
        if rhs < 0:
            row = {idx: -coef for idx, coef in row.items()}
            rhs = -rhs
            sense = {LE: GE, GE: LE, EQ: EQ}[sense]
        constraints.append((row, sense, rhs))

    n_slack = sum(1 for _, sense, _ in constraints if sense in (LE, GE))
    n_art = sum(1 for _, sense, _ in constraints if sense in (GE, EQ))
    n_cols = n_vars + n_slack + n_art
    width = n_cols + 1  # 最后一列放 rhs

    tableau = []
    basis = []
    slack_col = n_vars
    art_col = n_vars + n_slack
    artificial_cols = set()
    for row, sense, rhs in constraints:
        line = [Fraction(0)] * width
        for idx, coef in row.items():
            line[idx] = coef
        line[-1] = rhs
        if sense == LE:
            line[slack_col] = Fraction(1)
            basis.append(slack_col)
            slack_col += 1
        elif sense == GE:
            line[slack_col] = Fraction(-1)
            slack_col += 1
            line[art_col] = Fraction(1)
            basis.append(art_col)
            artificial_cols.add(art_col)
            art_col += 1
        else:
            line[art_col] = Fraction(1)
            basis.append(art_col)
            artificial_cols.add(art_col)
            art_col += 1
        tableau.append(line)

    def pivot(obj_idx, eligible):
        while True:
            entering = next((j for j in eligible if tableau[obj_idx][j] < 0), None)
            if entering is None:
                return
            leaving = None
            best_ratio = None
            for i in range(obj_idx):
                coef = tableau[i][entering]
                if coef <= 0:
                    continue
                ratio = tableau[i][-1] / coef
                if best_ratio is None or ratio < best_ratio:
                    best_ratio, leaving = ratio, i
            if leaving is None:
                raise LPUnbounded("entering column has no leaving row")
            pivot_el = tableau[leaving][entering]
            tableau[leaving] = [v / pivot_el for v in tableau[leaving]]
            for i in range(len(tableau)):
                if i == leaving or tableau[i][entering] == 0:
                    continue
                factor = tableau[i][entering]
                tableau[i] = [
                    v - factor * p
                    for v, p in zip(tableau[i], tableau[leaving], strict=True)
                ]
            basis[leaving] = entering

    phase1 = [Fraction(0)] * width
    for i, col in enumerate(basis):
        if col in artificial_cols:
            phase1 = [v - p for v, p in zip(phase1, tableau[i], strict=True)]
    tableau.append(phase1)
    eligible = [j for j in range(n_cols) if j not in artificial_cols]
    pivot(len(tableau) - 1, eligible)
    if tableau[-1][-1] != 0:
        raise LPInfeasible(f"phase I artificial sum = {tableau[-1][-1]}")

    for i, col in enumerate(basis):
        if col not in artificial_cols:
            continue
        swapped = next(
            (
                j
                for j in range(n_cols)
                if j not in artificial_cols and tableau[i][j] != 0
            ),
            None,
        )
        if swapped is None:
            tableau[i] = None
            basis[i] = None
            continue
        pivot_el = tableau[i][swapped]
        tableau[i] = [v / pivot_el for v in tableau[i]]
        for k, line in enumerate(tableau):
            if k != i and line is not None and line[swapped] != 0:
                factor = line[swapped]
                tableau[k] = [
                    v - factor * p for v, p in zip(line, tableau[i], strict=True)
                ]
        basis[i] = swapped

    live_rows = [i for i, col in enumerate(basis) if col is not None]
    keep_cols = [j for j in range(n_cols) if j not in artificial_cols]
    new_index = {old: new for new, old in enumerate(keep_cols)}
    basis = [new_index[basis[i]] for i in live_rows]
    tableau = [[tableau[i][j] for j in keep_cols + [n_cols]] for i in live_rows]
    n_cols2 = len(keep_cols)

    phase2 = [Fraction(0)] * (n_cols2 + 1)
    for j in range(n_vars):
        if isinstance(objective, dict):
            phase2[j] = frac(objective.get(j, 0))
        else:
            phase2[j] = frac(objective[j])
    for i, col in enumerate(basis):
        factor = phase2[col]
        if factor != 0:
            phase2 = [v - factor * p for v, p in zip(phase2, tableau[i], strict=True)]
    tableau.append(phase2)
    pivot(len(tableau) - 1, range(n_cols2))

    values = [Fraction(0)] * n_vars
    for i, col in enumerate(basis):
        if col < n_vars:
            values[col] = tableau[i][-1]
    return -tableau[-1][-1], values
