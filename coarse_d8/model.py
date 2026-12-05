"""Coarse-grid D8 co-design: integer elevations whose pysheds D8 read-back
equals the delivered coarse arrow table.

Mixed-integer program (scipy.optimize.milp / HiGHS). Every flow rule mirrors
``pysheds.Grid._d8_flowdir`` / ``_d8_diff``:

* a coarse arrow may only use a neighbor edge that genuinely carries fine-grid
  flow (the work order's ``fine_edges``) and lands inside the mask;
* a chosen edge must be a strictly downward slope (integer drop >= 1) and must
  dominate the slope toward every *other in-mask* neighbor, because the
  handed-over DEM is one surface and pysheds compares all eight neighbors;
* equal-slope ties keep the library's own pick (``np.argmax`` over slopes in
  dirmap order, earliest slot wins): an earlier slot must be strictly beaten;
* masked / outside cells never take part in a comparison;
* cells marked NONE (or that choose no direction) may have no strictly lower
  in-mask neighbor, so pysheds labels them flats/pits.

Cells with an explicit DIR/OUT/NONE arrow have it forced; cells left unsigned
choose one fine-edge arrow or no direction. A cell owns exactly one elevation
variable, so the same value explains its incoming and outgoing edges: a middle
cell cannot be assigned two different heights. When the signed arrows cannot
all be realized at once the work order is rejected with cell-level diagnostics
rather than relaxed.

Lexicographic preference among feasible deliveries: first minimize the number
of cells whose arrow differs from the previous issue, then minimize the sum of
absolute elevation changes.
"""

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import milp, LinearConstraint, Bounds
from scipy.sparse import lil_matrix

# pysheds d8 neighbor order: N, NE, E, SE, S, SW, W, NW
_DROW = (-1, -1, 0, 1, 1, 1, 0, -1)
_DCOL = (0, 1, 1, 1, 0, -1, -1, -1)

OUT = "out"
NONE = "none"
DIR = "dir"
AUTO = "auto"   # no fine edge and no signed arrow: read back whatever pysheds gives

# strict-slope guard, expressed on the cross-multiplied slope comparison and
# scaled by the two unit distances so it lands ~1e-3 on ordinary pixel sizes:
# well above the HiGHS feasibility tolerance (~1e-6) yet negligible against
# the smallest genuine integer slope gap (~0.29 for a unit drop).
_EPS_REL = 1e-3


@dataclass
class Arrow:
    kind: str               # DIR / OUT / NONE
    direction: int = None   # dirmap slot 0..7 when kind == DIR


@dataclass
class SolveResult:
    feasible: bool
    elevations: dict = None
    arrows: dict = None
    changed_arrow_count: int = None
    total_abs_elev_change: int = None
    status: str = ""
    diagnostics: list = field(default_factory=list)


@dataclass
class WorkOrder:
    name: str
    shape: tuple                       # (rows, cols)
    dirmap: tuple                      # 8 codes in order [N,NE,E,SE,S,SW,W,NW]
    dx: float                          # actual pixel width
    dy: float                          # actual pixel height
    mask: np.ndarray                   # bool, True = cell participates
    bounds: dict                       # cell -> (lo, hi) inclusive integer range
    fixed: dict = field(default_factory=dict)        # cell -> signed elevation
    arrows: dict = field(default_factory=dict)       # cell -> Arrow (may be sparse)
    fine_edges: set = field(default_factory=set)     # (cell, slot) allowed arrows
    forbidden: set = field(default_factory=set)      # cells never entered
    routes: list = field(default_factory=list)       # [[entry, stations..., exit]]
    prev_elev: dict = field(default_factory=dict)    # cell -> previous elevation
    prev_arrow: dict = field(default_factory=dict)   # cell -> Arrow
    nodata: int = -9999

    def __post_init__(self):
        rows, cols = self.shape
        self.mask = np.asarray(self.mask, dtype=bool)
        for cell, value in self.fixed.items():
            self.bounds[cell] = (int(value), int(value))
        self.bounds = {c: (int(lo), int(hi)) for c, (lo, hi) in self.bounds.items()}
        self._rc = {r * cols + c: (r, c) for r in range(rows) for c in range(cols)}
        ref = min(abs(self.dx), abs(self.dy))
        raw = tuple(
            abs(self.dy) if k in (0, 4) else abs(self.dx) if k in (2, 6)
            else math.hypot(abs(self.dx), abs(self.dy)) for k in range(8)
        )
        # unit-scaled distances: cardinal distances are O(1); only slope
        # orderings matter, so the common scaling is immaterial
        self.unit_dist = tuple(d / ref for d in raw)

    def rc(self, cell):
        return self._rc[cell]

    def neighbor(self, cell, k):
        r, c = self._rc[cell]
        nr, nc = r + _DROW[k], c + _DCOL[k]
        if not (0 <= nr < self.shape[0] and 0 <= nc < self.shape[1]):
            return None
        n = nr * self.shape[1] + nc
        return n if self.mask.flat[n] else None

    def cells(self):
        return [c for c in self._rc if self.mask.flat[c]]

    def eligible_slots(self, cell):
        """Fine-edge arrows from cell that land on a participating neighbor."""
        return [k for k in range(8)
                if (cell, k) in self.fine_edges and self.neighbor(cell, k) is not None]

    def inmask_slots(self, cell):
        return [k for k in range(8) if self.neighbor(cell, k) is not None]

    def is_exit(self, cell):
        arrow = self.arrows.get(cell)
        return arrow is not None and arrow.kind == OUT


class _ModelBuilder:
    def __init__(self, wo: WorkOrder):
        self.wo = wo
        self.vars = {}
        self.lb = []
        self.ub = []
        self.integrality = []
        self.rows = []
        self.choices = {}      # cell -> {"slots": [k...], "none": xname or None}

    def add_var(self, name, lb, ub, integer=True):
        idx = len(self.lb)
        self.vars[name] = idx
        self.lb.append(lb)
        self.ub.append(ub)
        self.integrality.append(1 if integer else 0)
        return idx

    def add_row(self, coeffs, lb, ub):
        self.rows.append((coeffs, lb, ub))

    def _witness(self, i, k, x_name, big_m):
        """Constraints making x_{i,k} imply the exact pysheds D8 pick."""
        wo = self.wo
        z = f"z_{i}_{k}"
        self.add_var(z, 0, 1)
        self.add_row({x_name: 1, z: -1}, None, 0)   # picking needs the witness
        j = wo.neighbor(i, k)
        # strict descent on the picked edge
        self.add_row(
            {f"h_{i}": 1, f"h_{j}": -1, z: -big_m}, 1 - big_m, None)
        # slope dominance over every other in-mask neighbor
        for n in wo.inmask_slots(i):
            if n == k:
                continue
            t = wo.neighbor(i, n)
            dk, dn = wo.unit_dist[k], wo.unit_dist[n]
            # earlier dirmap slot wins equal-slope ties (np.argmax), so it
            # must be beaten strictly; later slots may be matched
            eps = _EPS_REL * dk * dn if n < k else 0.0
            # dn*(h_i-h_j) - dk*(h_i-h_t) >= eps when witnessed
            self.add_row(
                {f"h_{i}": dn - dk, f"h_{j}": -dn, f"h_{t}": dk,
                 z: -big_m},
                eps - big_m, None)

    def build(self):
        wo = self.wo
        cells = wo.cells()
        for c in cells:
            lo, hi = wo.bounds[c]
            self.add_var(f"h_{c}", lo, hi)

        span = max(hi - lo for lo, hi in wo.bounds.values())
        big_m = 10 * max(span, 1) + 10

        for i in cells:
            if wo.is_exit(i):
                continue
            arrow = wo.arrows.get(i)
            forced_dir = arrow.direction if arrow is not None and arrow.kind == DIR else None
            forced_none = arrow is not None and arrow.kind == NONE
            slots = wo.eligible_slots(i)
            choice = {"slots": slots, "none": None}
            self.choices[i] = choice

            if forced_dir is not None:
                if forced_dir not in slots:
                    self.choices[i] = {"slots": [], "none": None}
                    self.add_row({}, 1, 0)    # signed arrow not realizable
                    continue
                x = f"x_{i}_{forced_dir}"
                self.add_var(x, 1, 1)         # the signed arrow is forced
                self._witness(i, forced_dir, x, big_m)
                self.choices[i] = {"slots": [forced_dir], "none": None}
                continue

            # A cell with no fine edges carries no coarse arrow obligation:
            # its D8 read-back is reported but never constrained.
            if not slots and not forced_none:
                self.choices[i] = {"slots": [], "none": None, "auto": True}
                continue

            x_names = []
            for k in slots:
                x = f"x_{i}_{k}"
                self.add_var(x, 0, 1)
                self._witness(i, k, x, big_m)
                x_names.append(x)
            none_name = f"xn_{i}"
            self.add_var(none_name, 0, 1)
            choice["none"] = none_name
            if forced_none:
                self.add_row({none_name: 1}, 1, 1)
            # exactly one outcome: an arrow or no direction
            self.add_row({n: 1 for n in x_names + [none_name]}, 1, 1)
            # choosing no direction: no strictly lower in-mask neighbor
            for n in wo.inmask_slots(i):
                t = wo.neighbor(i, n)
                self.add_row(
                    {f"h_{t}": 1, f"h_{i}": -1, none_name: -big_m},
                    -big_m, None)

        self._forbidden_entries(cells)
        self._routes(cells)
        return big_m

    def _x_name(self, cell, slot):
        return f"x_{cell}_{slot}"

    def _forbidden_entries(self, cells):
        wo = self.wo
        if not wo.forbidden:
            return
        incoming = {c: [] for c in wo.forbidden}
        for i in cells:
            if wo.is_exit(i):
                continue
            for k in self.choices.get(i, {}).get("slots", []):
                if wo.neighbor(i, k) in incoming:
                    incoming[wo.neighbor(i, k)].append(self._x_name(i, k))
        for c, names in incoming.items():
            if names:
                self.add_row({n: 1 for n in names}, None, 0)

    def _routes(self, cells):
        """Signed inlets walk the chosen arrows through registered stations in
        order and finish at the named exit. Strict D8 descent makes the arrow
        graph acyclic, so the walk from an inlet is one unique path.
        """
        wo = self.wo
        horizon = len(cells) + 1
        for route_idx, route in enumerate(wo.routes):
            entry, exit_cell = route[0], route[-1]
            tag = f"r{route_idx}"
            for v in cells:
                self.add_var(f"R_{tag}_{v}", 0, 1)
                self.add_var(f"T_{tag}_{v}", 0, horizon)
            for required in route:
                self.add_row({f"R_{tag}_{required}": 1}, 1, 1)
            for v in cells:
                if v == exit_cell or wo.is_exit(v):
                    continue
                choice = self.choices.get(v)
                if choice is None:
                    continue
                # a reached cell must leave through one of its arrows rather
                # than stall with no direction
                x_names = [self._x_name(v, k) for k in choice["slots"]]
                if x_names:
                    self.add_row(
                        {**{n: 1 for n in x_names}, f"R_{tag}_{v}": -1},
                        0, None)
                for k in choice["slots"]:
                    w = wo.neighbor(v, k)
                    xk = self._x_name(v, k)
                    self.add_row(
                        {f"R_{tag}_{w}": 1, f"R_{tag}_{v}": -1, xk: -1},
                        -1, None)
                    self.add_row(
                        {f"T_{tag}_{w}": 1, f"T_{tag}_{v}": -1, xk: -horizon},
                        1 - horizon, None)
            for a, b in zip(route[:-1], route[1:]):
                self.add_row(
                    {f"T_{tag}_{b}": 1, f"T_{tag}_{a}": -1}, 1, None)

    def arrow_change_auxiliaries(self):
        """w_i = 1 when the delivered arrow of cell i differs from previous."""
        wo = self.wo
        names = []
        for i, choice in self.choices.items():
            arrow = wo.arrows.get(i)
            prev = wo.prev_arrow.get(i)
            name = f"w_{i}"
            self.add_var(name, 0, 1)
            names.append(name)
            if arrow is not None and arrow.kind == DIR:
                # forced cell: difference is a constant
                same = prev is not None and prev.kind == DIR \
                    and prev.direction == arrow.direction
                self.add_row({name: 1}, 0 if same else 1, 1)
                continue
            if arrow is not None and arrow.kind == NONE:
                same = prev is not None and prev.kind == NONE
                self.add_row({name: 1}, 0 if same else 1, 1)
                continue
            if choice.get("auto"):
                # no fine edge -> no coarse arrow entry to compare
                self.add_row({name: 1}, 0, 0)
                continue
            # free cell: w must cover every outcome that differs from previous
            if prev is not None and prev.kind == DIR:
                for k in choice["slots"]:
                    if k != prev.direction:
                        self.add_row({name: 1, self._x_name(i, k): -1}, 0, None)
                self.add_row({name: 1, choice["none"]: -1}, 0, None)
            else:
                # previous was NONE/absent: any chosen direction is a change
                self.add_row(
                    {name: 1, **{self._x_name(i, k): -1 for k in choice["slots"]}},
                    0, None)
        return names

    def abs_change_auxiliaries(self):
        """Auxiliaries for sum |h - previous elevation|."""
        wo = self.wo
        names = []
        for c, old in wo.prev_elev.items():
            if f"h_{c}" not in self.vars:
                continue
            name = f"a_{c}"
            width = max(abs(wo.bounds[c][0] - old), abs(wo.bounds[c][1] - old))
            self.add_var(name, 0, max(width, 1))
            self.add_row({name: 1, f"h_{c}": -1}, -old, None)
            self.add_row({name: 1, f"h_{c}": 1}, old, None)
            names.append(name)
        return names

    def matrix(self):
        n = len(self.lb)
        a = lil_matrix((len(self.rows), n))
        lb = np.full(len(self.rows), -np.inf)
        ub = np.full(len(self.rows), np.inf)
        for r, (coeffs, lo, hi) in enumerate(self.rows):
            for name, val in coeffs.items():
                a[r, self.vars[name]] = val
            if lo is not None:
                lb[r] = lo
            if hi is not None:
                ub[r] = hi
        return a.tocsr(), lb, ub

    def solve_milp(self, objective_names):
        a, lb, ub = self.matrix()
        c = np.zeros(len(self.lb))
        for name in objective_names:
            c[self.vars[name]] = 1
        return milp(
            c,
            integrality=np.array(self.integrality),
            bounds=Bounds(np.array(self.lb, dtype=float),
                          np.array(self.ub, dtype=float)),
            constraints=LinearConstraint(a, lb, ub),
        )


def solve(wo: WorkOrder):
    """Lexicographic solve: minimize arrows differing from the previous issue,
    then the sum of absolute elevation changes.
    """
    builder = _ModelBuilder(wo)
    builder.build()
    change_vars = builder.arrow_change_auxiliaries()
    res1 = builder.solve_milp(change_vars)
    if res1.x is None:
        return SolveResult(False, status=res1.message, diagnostics=diagnose(wo))
    min_changed = int(round(sum(res1.x[builder.vars[n]] for n in change_vars)))

    pin = _ModelBuilder(wo)
    pin.build()
    change_vars2 = pin.arrow_change_auxiliaries()
    pin.add_row({n: 1 for n in change_vars2}, min_changed, min_changed)
    abs_vars = pin.abs_change_auxiliaries()
    res2 = pin.solve_milp(abs_vars)
    if res2.x is None:
        return SolveResult(False, status=res2.message, diagnostics=diagnose(wo))

    elevations = {c: int(round(res2.x[pin.vars[f"h_{c}"]])) for c in wo.cells()}
    arrows = {}
    for i in wo.cells():
        signed = wo.arrows.get(i)
        if signed is not None:
            arrows[i] = Arrow(signed.kind, signed.direction)
            continue
        if wo.is_exit(i):
            arrows[i] = Arrow(OUT)
            continue
        choice = pin.choices.get(i)
        if choice is not None and choice.get("auto"):
            # no fine edge: report the arrow pysheds itself produces
            arrows[i] = Arrow(AUTO)
            continue
        picked = [k for k in choice["slots"]
                  if res2.x[pin.vars[pin._x_name(i, k)]] > 0.5]
        if picked:
            arrows[i] = Arrow(DIR, picked[0])
        else:
            arrows[i] = Arrow(NONE)
    total_abs = int(round(sum(res2.x[pin.vars[n]] for n in abs_vars)))
    return SolveResult(
        True, elevations=elevations, arrows=arrows,
        changed_arrow_count=min_changed, total_abs_elev_change=total_abs,
        status=res2.message,
    )


def independent_arrow_feasibility(wo: WorkOrder):
    """Necessary per-signed-arrow check on the elevation ranges alone.

    Returns ``{cell: (ok, reasons)}`` naming original neighbor cells whose
    ranges make the signed arrow impossible regardless of other choices.
    """
    report = {}
    for i, arrow in wo.arrows.items():
        if arrow.kind != DIR:
            continue
        lo_i, hi_i = wo.bounds[i]
        k0 = arrow.direction
        if k0 not in wo.eligible_slots(i):
            j = wo.neighbor(i, k0)
            report[i] = (False, [
                f"signed slot {k0} is not a fine-grid edge landing inside the "
                f"mask (target cell {j})"])
            continue
        j = wo.neighbor(i, k0)
        lo_j, hi_j = wo.bounds[j]
        blockers = set()
        works = False
        for hi in range(lo_i, hi_i + 1):
            for hj in range(lo_j, hi_j + 1):
                if hi <= hj:
                    continue
                s0 = (hi - hj) / wo.unit_dist[k0]
                blocked = False
                for n in wo.inmask_slots(i):
                    if n == k0:
                        continue
                    t = wo.neighbor(i, n)
                    ht = wo.bounds[t][0]      # neighbor at its lowest
                    s_n = (hi - ht) / wo.unit_dist[n]
                    # earlier dirmap slots win equal-slope ties (np.argmax);
                    # later slots only steal when strictly steeper
                    steals = (s_n >= s0 - 1e-12) if n < k0 \
                        else (s_n > s0 + 1e-12)
                    if steals:
                        blockers.add((t, n))
                        blocked = True
                        break
                if not blocked:
                    works = True
                    break
            if works:
                break
        reasons = [
            f"neighbor cell {t} (row {wo.rc(t)[0]}, col {wo.rc(t)[1]}, slot "
            f"{n}, range {wo.bounds[t]}) can draw flow away from target "
            f"cell {j}" for t, n in sorted(blockers)]
        report[i] = (works, reasons)
    return report


def diagnose(wo: WorkOrder):
    """Explain infeasibility down to the original cells and ranges."""
    notes = []
    for cell, (ok, reasons) in independent_arrow_feasibility(wo).items():
        if not ok:
            r, c = wo.rc(cell)
            notes.append(
                f"cell {cell} (row {r}, col {c}) range {wo.bounds[cell]}: "
                f"signed arrow cannot be produced; " + "; ".join(reasons))
    # shared-cell conflicts: one cell serving incoming and outgoing edges with
    # no common elevation (the 乙 stalemate)
    touched = {}
    for i, arrow in wo.arrows.items():
        if arrow.kind != DIR or arrow.direction not in wo.eligible_slots(i):
            continue
        j = wo.neighbor(i, arrow.direction)
        touched.setdefault(i, set()).add(("out", i, j))
        touched.setdefault(j, set()).add(("in", i, j))
    for cell, incidences in touched.items():
        if len(incidences) < 2:
            continue
        lo, hi = wo.bounds[cell]
        feasible_heights = set(range(lo, hi + 1))
        for kind, src, dst in incidences:
            if kind == "out":
                target_lo = wo.bounds[dst][0]
                feasible_heights &= {h for h in feasible_heights if h > target_lo}
            else:
                source_hi = wo.bounds[src][1]
                feasible_heights &= {h for h in feasible_heights if h < source_hi}
        if not feasible_heights:
            r, c = wo.rc(cell)
            notes.append(
                f"cell {cell} (row {r}, col {c}) range {wo.bounds[cell]} has "
                f"no single elevation satisfying both its incoming and "
                f"outgoing signed edges {sorted(incidences)}: one height "
                f"receipt cannot be split between upstream and downstream.")
    for c in wo.forbidden:
        sources = [i for i in wo.cells()
                   if (i in wo.arrows and wo.arrows[i].kind == DIR
                       and wo.neighbor(i, wo.arrows[i].direction) == c)]
        if sources:
            r, cc = wo.rc(c)
            notes.append(
                f"forbidden cell {c} (row {r}, col {cc}) is the forced next "
                f"cell of signed arrows from {sources}; the fine edge entering "
                f"it is banned, so the signed route cannot reach its exit.")
    notes.extend(_route_diagnostics(wo))
    return notes


def _route_diagnostics(wo):
    """Structural reachability of each signed route over fine-edge graph."""
    notes = []
    graph = {}
    for cell in wo.cells():
        graph[cell] = [wo.neighbor(cell, k) for k in wo.eligible_slots(cell)]
    for route in wo.routes:
        entry, exit_cell = route[0], route[-1]
        reachable, frontier = {entry}, [entry]
        while frontier:
            cur = frontier.pop()
            for nxt in graph.get(cur, []):
                if nxt is not None and nxt not in reachable and nxt not in wo.forbidden:
                    reachable.add(nxt)
                    frontier.append(nxt)
        for required in route:
            if required not in reachable:
                r, c = wo.rc(required)
                notes.append(
                    f"route {[wo.rc(x) for x in route]}: required cell "
                    f"{required} (row {r}, col {c}) is not reachable from the "
                    f"inlet using fine-grid edges without entering a forbidden "
                    f"cell; no elevation assignment can complete this walk.")
    return notes
