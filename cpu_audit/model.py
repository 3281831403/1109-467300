"""班组 CPU 账核账模型。

证据是留存的 psutil 轮询：每条记录给出某进程化身（pid + 启动时刻）
在绝对时刻 t 的累计 CPU 秒数。进程创建时累计为 0，作为隐式锚点。

模型把时间线在所有轮询时刻、接班时刻、容量切换时刻上切分成单元，
每个"进程 × 单元"是一个非负变量，约束分三类：

1. 锚点等式：同一化身相邻两次累计读数之间，各单元变量之和恰好等于
   累计增量（累计计数器是单调精确的）。
2. 共享容量：同一单元内所有存活进程的变量之和 <= 真实容量 × 单元时长；
   单进程变量也不超过该容量（单机一核即 rate=1）。
3. 接班归属：单元按接班表（可按 pid 覆盖，pid=None 为全容器默认）
   归到具体班组，班组账与单项账都是变量的线性表达式，用线性规划
   求可实现的共同情况下的最小值/最大值。

没有退出证据时，最后一次轮询之后的单元只受容量约束、没有锚点等式，
单独标为"未观测"，只给可证明上界。
"""

from dataclasses import dataclass
from fractions import Fraction

from .simplex import LPInfeasible, frac, linprog


@dataclass(frozen=True)
class Process:
    """一个进程化身。PID 复用靠 start_time 区分。"""

    pid: int
    start_time: Fraction
    name: str | None = None


@dataclass(frozen=True)
class Reading:
    """一次 psutil 轮询或退出读数。

    cumulative 给定点值；也可给 (lo, hi) 表示留存快照本身只是不确定带，
    此时相邻锚点之间的单元和被双侧夹逼，而非钉成等式。
    """

    pid: int
    start_time: Fraction
    time: Fraction
    cumulative: object
    kind: str = "poll"  # "poll"、"exit" 或 "initial"（首个锚点，替代零基准）

    @property
    def lo(self):
        if isinstance(self.cumulative, tuple):
            return frac(self.cumulative[0])
        return frac(self.cumulative)

    @property
    def hi(self):
        if isinstance(self.cumulative, tuple):
            return frac(self.cumulative[1])
        return frac(self.cumulative)


@dataclass(frozen=True)
class Handoff:
    """接班记录。

    pid=None 表示全容器统一接班；给出 pid 时只作用于该进程号。
    PID 复用导致同号多化身时，用 start_time 钉到具体化身；不钉则
    只匹配接班时刻仍存活的那个化身。
    """

    time: Fraction
    to_team: str
    pid: int | None = None
    start_time: Fraction | None = None


@dataclass(frozen=True)
class CapacitySegment:
    """班组台账给出的真实共享容量，单位 CPU 秒/墙秒（一核=1）。"""

    start: Fraction
    end: Fraction | None
    rate: Fraction


@dataclass(frozen=True)
class Range:
    low: Fraction
    high: Fraction

    @property
    def exact(self):
        return self.low == self.high

    @property
    def width(self):
        return self.high - self.low

    def __eq__(self, other):
        if isinstance(other, Range):
            return self.low == other.low and self.high == other.high
        if isinstance(other, (tuple, list)) and len(other) == 2:
            return (self.low, self.high) == (frac(other[0]), frac(other[1]))
        return NotImplemented

    def __hash__(self):
        return hash((self.low, self.high))


class AuditConflict(Exception):
    """证据与容量/单调性矛盾，无任何可实现的共同情况。"""


class Audit:
    def __init__(self, processes, readings, handoffs, capacity_segments, horizon):
        self.processes = [self._norm_process(p) for p in processes]
        self.readings = [self._norm_reading(r) for r in readings]
        self.handoffs = [self._norm_handoff(h) for h in handoffs]
        self.capacity_segments = [
            (frac(s.start), None if s.end is None else frac(s.end), frac(s.rate))
            for s in capacity_segments
        ]
        self.horizon = frac(horizon)
        self._by_key = {(p.pid, p.start_time): p for p in self.processes}
        if len(self._by_key) != len(self.processes):
            raise ValueError("存在重复的 (pid, 启动时刻) 化身")
        self._validate_inputs()
        self.cells = self._build_cells()
        self._ownership = self._build_ownership()
        self.rows, self.var_index, self.vars = self._build_rows()
        self._expr_cache = {}
        self._witness = {}
        self._feasible = None

    # ------------------------------------------------------------------ #
    # 输入校验
    # ------------------------------------------------------------------ #
    @staticmethod
    def _norm_process(p):
        return Process(p.pid, frac(p.start_time), p.name)

    @staticmethod
    def _norm_reading(r):
        if isinstance(r.cumulative, tuple):
            cumulative = (frac(r.cumulative[0]), frac(r.cumulative[1]))
        else:
            cumulative = frac(r.cumulative)
        return Reading(
            r.pid,
            frac(r.start_time),
            frac(r.time),
            cumulative,
            r.kind,
        )

    @staticmethod
    def _norm_handoff(h):
        start = None if h.start_time is None else frac(h.start_time)
        return Handoff(frac(h.time), h.to_team, h.pid, start)

    def _validate_inputs(self):
        for r in self.readings:
            key = (r.pid, r.start_time)
            if key not in self._by_key:
                raise ValueError(f"读数属于未知化身 {key}")
            proc = self._by_key[key]
            if r.time < proc.start_time:
                raise ValueError(f"读数时刻早于进程启动：{key} t={r.time}")
            if r.kind not in ("poll", "exit", "initial"):
                raise ValueError(f"未知读数类型 {r.kind}")
        for proc in self.processes:
            seen = [
                r
                for r in self.readings
                if (r.pid, r.start_time) == (proc.pid, proc.start_time)
            ]
            seen.sort(key=lambda r: r.time)
            if any(r.lo > r.hi for r in seen):
                raise AuditConflict(f"化身 pid={proc.pid} 存在下限超过上限的读数")
            times = [r.time for r in seen]
            if len(set(times)) != len(times):
                raise ValueError(
                    f"化身 pid={proc.pid} 在同一时刻存在多条读数，无法定锚"
                )
            initial = next((r for r in seen if r.kind == "initial"), None)
            prev_t = initial.time if initial else proc.start_time
            prev_hi = initial.hi if initial else Fraction(0)
            for r in seen:
                if r.kind == "initial":
                    continue
                if r.time < prev_t:
                    raise ValueError(f"化身 {proc.pid} 读数时刻乱序")
                if r.lo < prev_hi:
                    raise AuditConflict(
                        f"化身 (pid={proc.pid}, start={proc.start_time}) "
                        f"累计 CPU 在 t={r.time} 可能回退：已观测到 {prev_hi}，"
                        f"新区间下限 {r.lo}"
                    )
                prev_t, prev_hi = r.time, r.hi
        by_pid = {}
        for proc in self.processes:
            key = (proc.pid, proc.start_time)
            exits = [r.time for r in self._readings_of(key) if r.kind == "exit"]
            window = (
                self._account_start(proc),
                min(exits) if exits else self.horizon,
            )
            by_pid.setdefault(proc.pid, []).append((window, proc))
        for pid, entries in by_pid.items():
            entries.sort(key=lambda e: e[0][0])
            for (w0, p0), (w1, p1) in zip(entries, entries[1:], strict=False):
                if w1[0] < w0[1]:
                    raise ValueError(
                        f"pid={pid} 的两个化身存活区间重叠："
                        f"启动 {p0.start_time} 与 {p1.start_time}"
                    )
        self._check_capacity_coverage()

    def _account_start(self, proc):
        """该化身进入本账的时刻：initial 读数优先，否则进程启动。"""
        key = (proc.pid, proc.start_time)
        initial = next((r for r in self._readings_of(key) if r.kind == "initial"), None)
        return initial.time if initial is not None else proc.start_time

    def _check_capacity_coverage(self):
        segs = sorted(self.capacity_segments, key=lambda s: s[0])
        window_start = min(self._account_start(p) for p in self.processes)
        if not segs or segs[0][0] > window_start:
            raise ValueError("容量段未覆盖核算窗口起点")
        for (_, s1, rate), (n0, _, _) in zip(segs, segs[1:], strict=False):
            if s1 != n0:
                raise ValueError(f"容量段在 {s1}..{n0} 之间有缺口或重叠")
            if rate < 0:
                raise ValueError("容量不能为负")
        last_end = segs[-1][1]
        if last_end is not None and last_end < self.horizon:
            raise ValueError("容量段未覆盖核算终点")

    def _rate_at(self, t):
        for start, end, rate in self.capacity_segments:
            if start <= t and (end is None or t < end):
                return rate
        raise ValueError(f"时刻 {t} 没有容量段覆盖")

    # ------------------------------------------------------------------ #
    # 时间单元与归属
    # ------------------------------------------------------------------ #
    def _build_cells(self):
        times = {self.horizon}
        for proc in self.processes:
            times.add(proc.start_time)
        for r in self.readings:
            times.add(r.time)
        for h in self.handoffs:
            times.add(h.time)
        for start, end, _ in self.capacity_segments:
            times.add(start)
            if end is not None:
                times.add(end)
        times = sorted(t for t in times if t <= self.horizon)
        cells = []
        for left, right in zip(times, times[1:], strict=False):
            if right > left:
                cells.append((left, right))
        return cells

    def _team_timeline(self, proc):
        """返回 [(cell_idx, team)]，只含进程在核算窗口内存活的单元。"""
        key = (proc.pid, proc.start_time)
        account_start = self._account_start(proc)
        exits = [r.time for r in self._readings_of(key) if r.kind == "exit"]
        end = min(exits) if exits else self.horizon
        events = []
        for h in self.handoffs:
            if h.pid is not None and h.pid != proc.pid:
                continue
            if h.start_time is not None and h.start_time != proc.start_time:
                continue
            if h.pid == proc.pid and not (account_start <= h.time < end):
                continue
            events.append((h.time, h.to_team))
        events.sort(key=lambda e: e[0])
        if not events or events[0][0] > account_start:
            raise ValueError(
                f"pid={proc.pid} 在入账时刻 {account_start} 没有班组归属证据"
            )
        timeline = []
        team = events[0][1]
        idx = 0
        for cell_idx, (left, right) in enumerate(self.cells):
            while idx < len(events) and events[idx][0] <= left:
                team = events[idx][1]
                idx += 1
            if right <= account_start or left >= end:
                continue
            timeline.append((cell_idx, team))
        return timeline

    def _build_ownership(self):
        ownership = {}
        for proc in self.processes:
            for cell_idx, team in self._team_timeline(proc):
                ownership[(proc.pid, proc.start_time, cell_idx)] = team
        return ownership

    # ------------------------------------------------------------------ #
    # 线性规划
    # ------------------------------------------------------------------ #
    def _alive_in_cell(self, proc, cell_idx):
        return (proc.pid, proc.start_time, cell_idx) in self._ownership

    def _build_rows(self):
        var_index = {}
        vars_list = []
        for proc in self.processes:
            for cell_idx, _ in enumerate(self.cells):
                if self._alive_in_cell(proc, cell_idx):
                    key = (proc.pid, proc.start_time, cell_idx)
                    var_index[key] = len(vars_list)
                    vars_list.append(key)

        # 锚点真值变量 C(proc, t)：进程在观测时刻 t 的真实累计。
        # 启动零基准或 initial 读数为常数；点值读数固定；区间读数自由。
        anchor_var = {}
        anchor_base = {}
        for proc in self.processes:
            key = (proc.pid, proc.start_time)
            initial = next(
                (r for r in self._readings_of(key) if r.kind == "initial"), None
            )
            if initial is not None:
                anchor_base[key] = (initial.time, initial)
                anchor_var[(key, initial.time)] = None
            else:
                anchor_base[key] = (proc.start_time, None)
                anchor_var[(key, proc.start_time)] = None
            for r in self._readings_of(key):
                if r.kind == "initial":
                    continue
                if r.lo == r.hi:
                    anchor_var[(key, r.time)] = None
                else:
                    anchor_var[(key, r.time)] = len(vars_list)
                    vars_list.append(("anchor", key, r.time))

        rows = []
        for (key, t), j in anchor_var.items():
            if j is None:
                continue
            reading = next(r for r in self._readings_of(key) if r.time == t)
            rows.append(({j: 1}, "<=", reading.hi))
            rows.append(({j: 1}, ">=", reading.lo))

        # 容量约束：逐单元
        for cell_idx, (left, right) in enumerate(self.cells):
            members = [var_index[key] for key in var_index if key[2] == cell_idx]
            if not members:
                continue
            duration = right - left
            rate = self._rate_at(left)
            rows.append(({j: 1 for j in members}, "<=", rate * duration))
            for j in members:
                rows.append(({j: 1}, "<=", rate * duration))

        # 锚点衔接：段内各单元之和 = C(后) - C(前)
        for proc in self.processes:
            key = (proc.pid, proc.start_time)
            base_time, base_reading = anchor_base[key]
            anchors = [(base_time, base_reading)]
            anchors.extend(
                (r.time, r) for r in self._readings_of(key) if r.kind != "initial"
            )
            for (t0, r0), (t1, r1) in zip(anchors, anchors[1:], strict=False):
                covered = [
                    var_index[k]
                    for k in var_index
                    if isinstance(k, tuple)
                    and len(k) == 3
                    and self.cells[k[2]][0] >= t0
                    and self.cells[k[2]][1] <= t1
                    and (k[0], k[1]) == key
                ]
                coeffs = {j: 1 for j in covered}
                rhs = Fraction(0)
                c1 = anchor_var[(key, t1)]
                c0 = anchor_var[(key, t0)]
                if c1 is None:
                    rhs += r1.lo
                else:
                    coeffs[c1] = -1
                if c0 is not None:
                    coeffs[c0] = 1
                elif r0 is not None:
                    rhs -= r0.lo
                rows.append((coeffs, "=", rhs))
        return rows, var_index, vars_list

    def _readings_of(self, key):
        return sorted(
            (r for r in self.readings if (r.pid, r.start_time) == key),
            key=lambda r: r.time,
        )

    # ------------------------------------------------------------------ #
    # 表达式极值
    # ------------------------------------------------------------------ #
    def _extremum(self, coeffs, maximize):
        key = (tuple(sorted(coeffs.items())), maximize)
        if key in self._expr_cache:
            return self._expr_cache[key]
        objective = {j: (-1 if maximize else 1) * c for j, c in coeffs.items()}
        try:
            value, solution = linprog(objective, self.rows)
        except LPInfeasible as exc:
            raise AuditConflict(str(exc)) from exc
        result = -value if maximize else value
        self._expr_cache[key] = result
        self._witness[(tuple(sorted(coeffs.items())), maximize)] = solution
        return result

    def range_of(self, coeffs):
        coeffs = {
            self.var_index[k] if isinstance(k, tuple) else k: frac(v)
            for k, v in coeffs.items()
        }
        return Range(self._extremum(coeffs, False), self._extremum(coeffs, True))

    def check_feasible(self):
        if self._feasible is None:
            try:
                self._extremum({0: 0}, False)
                self._feasible = True
            except AuditConflict:
                self._feasible = False
                raise
        return self._feasible

    def check_solution(self, solution):
        """独立核对一组完整变量取值是否满足全部约束，返回违例描述列表。"""
        violations = []
        for coeffs, sense, rhs in self.rows:
            lhs = sum(coef * solution[j] for j, coef in coeffs.items())
            violated = (
                (sense == "<=" and lhs > rhs)
                or (sense == ">=" and lhs < rhs)
                or (sense == "=" and lhs != rhs)
            )
            if violated:
                violations.append((coeffs, sense, rhs, lhs))
        if any(value < 0 for value in solution):
            violations.append("存在负变量")
        return violations

    def reconcile_team_claims(self, claims):
        """核对班组自报累计是否落在可证明区间内。

        claims: {班组: 自报 CPU 秒}。
        返回 {班组: (状态, 可证明 Range)}，状态取：
          "exact"    自报等于唯一确知值；
          "within"   单项/合计仍是区间，自报落在区间内，可实现但未锁死；
          "conflict" 自报在区间外，与留存证据矛盾。
        """
        result = {}
        for team, claimed in claims.items():
            claimed = frac(claimed)
            rng = self.range_of(self._team_expr(team))
            if claimed < rng.low or claimed > rng.high:
                status = "conflict"
            elif rng.exact:
                status = "exact"
            else:
                status = "within"
            result[team] = (status, rng)
        return result

    # ------------------------------------------------------------------ #
    # 账本组装
    # ------------------------------------------------------------------ #
    def _team_expr(self, team):
        return {
            self.var_index[k]: Fraction(1)
            for k, owner in self._ownership.items()
            if owner == team
        }

    def _item_expr(self, proc, team):
        key = (proc.pid, proc.start_time)
        return {
            self.var_index[k]: Fraction(1)
            for k, owner in self._ownership.items()
            if owner == team and (k[0], k[1]) == key
        }

    def _unobserved_expr(self, proc):
        """最后一次读数之后、无锚点等式覆盖的单元变量。"""
        key = (proc.pid, proc.start_time)
        own_readings = [r.time for r in self.readings if (r.pid, r.start_time) == key]
        last_seen = max(own_readings, default=proc.start_time)
        return {
            self.var_index[k]: Fraction(1)
            for k in self.var_index
            if (k[0], k[1]) == key
            and self.cells[k[2]][0] >= last_seen
            and self.cells[k[2]][0] > proc.start_time
        }

    def ledger(self):
        self.check_feasible()
        teams = sorted({h.to_team for h in self.handoffs})
        team_ranges = {team: self.range_of(self._team_expr(team)) for team in teams}
        items = []
        for proc in self.processes:
            key = (proc.pid, proc.start_time)
            per_team = {}
            for team in teams:
                expr = self._item_expr(proc, team)
                if expr:
                    per_team[team] = self.range_of(expr)
            unobserved = self._unobserved_expr(proc)
            unobserved_range = (
                self.range_of(unobserved)
                if unobserved
                else Range(Fraction(0), Fraction(0))
            )
            items.append(
                {
                    "process": proc,
                    "key": key,
                    "per_team": per_team,
                    "unobserved": unobserved_range,
                }
            )
        return {
            "teams": team_ranges,
            "items": items,
            "cells": list(self.cells),
            "ownership": dict(self._ownership),
        }

    def witnesses(self, team):
        """班组账取下界/上界时的两套完整可实现分配。"""
        expr = self._team_expr(team)
        return self._witnesses(expr, f"班 {team}")

    def item_witnesses(self, proc, team):
        """单项账（某化身在某班组名下）取下界/上界的两套完整分配。

        班组总额已确知时，班组级两套分配会重合；单项级极值仍不同，
        用它展示"单项虽不确定、合计已确知"是怎么被容量锁出来的。
        """
        expr = self._item_expr(proc, team)
        label = f"{proc.name or proc.pid} 在班 {team} 的单项账"
        return self._witnesses(expr, label)

    def _witnesses(self, expr, label):
        low = self._extremum(expr, False)
        high = self._extremum(expr, True)
        cache_key = tuple(sorted(expr.items()))
        lo_sol = self._witness[(cache_key, False)]
        hi_sol = self._witness[(cache_key, True)]

        def decode(solution):
            return {
                self.vars[j]: value
                for j, value in enumerate(solution)
                if value != 0
                and isinstance(self.vars[j], tuple)
                and isinstance(self.vars[j][0], int)
            }

        return {
            "label": label,
            "low": low,
            "high": high,
            "min_allocation": decode(lo_sol),
            "max_allocation": decode(hi_sol),
        }

    def add_reading(self, reading):
        """收到新的确凿读数后，用追加证据重建账本（旧账保留在旧实例上）。"""
        return Audit(
            self.processes,
            self.readings + [self._norm_reading(reading)],
            self.handoffs,
            [CapacitySegment(s, e, r) for s, e, r in self.capacity_segments],
            self.horizon,
        )
