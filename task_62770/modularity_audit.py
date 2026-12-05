#!/usr/bin/env python3
"""GSB1109-PERSONAL-62770: two fixed device-index groupings vs. legal edge accounts.

The task is a self-contained ledger audit built on the pinned python-louvain
snapshot in the repository root.  For every legal graph inclusion amount the
script:

  1. builds ONE networkx.Graph from a concrete weighted edge ledger
     (each aggregated vote/ticket count is a single weighted edge, never
     expanded item by item; self-loops are kept);
  2. scores BOTH fixed partitions on that SAME graph with the real
     ``community.modularity`` from python-louvain;
  3. independently recomputes modularity from the edge ledger with exact
     ``fractions.Fraction`` arithmetic and the closed form
     Q = sum_c (L_c/m - (D_c/(2m))**2), with self-loops counted once in m
     and L_c and twice in weighted degree D_c (matching the pinned native
     implementation);
  4. writes ``output/edge_ledgers.md`` (full edge accounts) and
     ``output/results.json`` (all numbers) and prints a summary.

Run with the repository virtualenv:
    .venv/bin/python task_62770/modularity_audit.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

import networkx as nx  # noqa: E402
import community as louvain  # noqa: E402  (pinned python-louvain snapshot)

OUTPUT_DIR = HERE / "output"

NODES = ["D1", "D2", "D3", "D4", "D5", "D6"]

# Version 1 = the device index grouping that produced yesterday's recommendation.
P_V1 = {"D1": "A", "D2": "A", "D3": "A", "D4": "B", "D5": "B", "D6": "B"}
P_V1_BLOCKS = {"A": ["D1", "D2", "D3"], "B": ["D4", "D5", "D6"]}

# Version 2 = the later issued grouping.
P_V2 = {"D1": "H1", "D2": "H1", "D3": "H2", "D4": "H2", "D5": "H3", "D6": "H3"}
P_V2_BLOCKS = {"H1": ["D1", "D2"], "H2": ["D3", "D4"], "H3": ["D5", "D6"]}

PARTITIONS = [("V1-yesterday", P_V1), ("V2-later", P_V2)]

# The two late unit totals only bound the unresolved count of ticket W-X.
LATE_TOTAL_FIRST = 12   # U-甲, first late unit sheet: reviewed lower scope
LATE_TOTAL_LAST = 28    # U-乙, last arriving unit sheet: final reconciled count


@dataclass(frozen=True)
class Entry:
    line: str
    u: str
    v: str
    count: int
    layer: str
    ticket: str
    basis: str

    @property
    def is_loop(self) -> bool:
        return self.u == self.v

    @property
    def pair(self) -> tuple[str, str]:
        return (self.u, self.v) if self.u == self.v else tuple(sorted((self.u, self.v)))


# Frozen archived ledger: real edges and self-loops exactly as on the archive list.
ARCHIVED: list[Entry] = [
    Entry("A-L01", "D1", "D1", 6, "archive", "ARCH-LOOP-D1", "归档清单自环（已有件）"),
    Entry("A-L02", "D6", "D6", 5, "archive", "ARCH-LOOP-D6", "归档清单自环（已有件）"),
    Entry("A-E01", "D1", "D3", 15, "archive", "ARCH-E13", "归档清单实边"),
    Entry("A-E02", "D5", "D6", 8, "archive", "ARCH-E56", "归档清单实边"),
    Entry("A-E03", "D4", "D6", 13, "archive", "ARCH-E46", "归档清单实边"),
    Entry("A-E04", "D1", "D4", 3, "archive", "ARCH-E14", "归档清单实边"),
    Entry("A-E05", "D2", "D5", 2, "archive", "ARCH-E25", "归档清单实边"),
    Entry("A-E06", "D3", "D6", 3, "archive", "ARCH-E36", "归档清单实边"),
]

# Unclaimed co-receipt work-order candidates.  Counts are aggregated vote counts:
# one ticket -> one weighted edge, never split into per-item edges.
W31 = Entry("W-31", "D1", "D2", 6, "workorder", "WO-ST3-W31",
             "站ST-3未认领共收候选甲；与W-32同属V1分组A，站规：同组两笔只确认一张，按计数大者确认本张")
W32 = Entry("W-32", "D2", "D3", 3, "workorder", "WO-ST3-W32",
            "站ST-3未认领共收候选乙；同组两笔只认一张，主账不确认本张，备选账S2/S6由它替代W-31")
W14 = Entry("W-14", "D4", "D5", 2, "workorder", "WO-W14", "普通未认领共收候选，无站规冲突")
WX_NOTE = "工单W-X：候选边D3-D4，已批准待核；计数x由两份晚来单位合计框定，最后一张合计采用x=28"


@dataclass(frozen=True)
class Scenario:
    sid: str
    title: str
    timing: str
    entries: tuple[Entry, ...]
    wx: Optional[int]
    meaning: str


def _scenarios() -> list[Scenario]:
    arch = tuple(ARCHIVED)
    return [
        Scenario(
            "S0", "归档基线（只有已有件）", "T0 归档冻结",
            arch, None,
            "归档清单全部实边与自环；工单候选一律未入图。",
        ),
        Scenario(
            "S1", "首猜账：昨天V1推荐所依据的合法图", "报告初稿 / 第一猜",
            arch + (W31, W14), None,
            "站ST-3按同组只认一张确认计数较大的W-31；W-32不确认；W-X属已批准待核，按工单许可整笔暂不入图。",
        ),
        Scenario(
            "S2", "站规备选确认账（ST-3改认W-32）", "治理备选",
            arch + (W32, W14), None,
            "同一站规的另一种合法确认：同组两笔中确认W-32（计数3）而非W-31（计数6）；W-X仍暂缓。",
        ),
        Scenario(
            "S3", "第一份晚到合计按下限入图 x=12", "U-甲合计到达",
            arch + (W31, W14), LATE_TOTAL_FIRST,
            "单位甲合计12给出W-X计数区间下限；按下限把D3-D4候选边以权重12入图（整份合计按计数处理）。",
        ),
        Scenario(
            "S7", "翻转邻界整数账 x=17（临界前一张）", "区间扫描",
            arch + (W31, W14), 17,
            "精确临界点x*=18之前的最大整数计数：边账上V1仍胜。",
        ),
        Scenario(
            "S4", "临界极值账 x=18（两版精确平局）", "临界点",
            arch + (W31, W14), 18,
            "用整数边账复算出的精确翻转点：Q(V1)=Q(V2)=1174/6561；排名在此取等号极值。",
        ),
        Scenario(
            "S8", "翻转邻界整数账 x=19（临界后一张）", "区间扫描",
            arch + (W31, W14), 19,
            "精确临界点之后的最小整数计数：边账上V2反超。",
        ),
        Scenario(
            "S5", "最后到合计反转账 x=28（主结论账）", "U-乙合计最后到达",
            arch + (W31, W14), LATE_TOTAL_LAST,
            "最后一张单位合计28作为W-X实收计数入图；同一实件数大的票按计数(权重28)处理，不逐件摊开。排名反转。",
        ),
        Scenario(
            "S6", "稳健性账：站规改认W-32且末合计x=28", "U-乙合计 + 备选站规",
            arch + (W32, W14), LATE_TOTAL_LAST,
            "即使ST-3改确认W-32，最后合计入图后检验反转是否仍成立。",
        ),
    ]


SCENARIOS = _scenarios()
CANONICAL_FIXED = tuple(ARCHIVED) + (W31, W14)
ALT_FIXED = tuple(ARCHIVED) + (W32, W14)


def build_graph(entries: tuple[Entry, ...], wx: Optional[int]) -> nx.Graph:
    graph = nx.Graph()
    graph.add_nodes_from(NODES)
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        if entry.pair in seen:
            raise ValueError(f"duplicate ledger pair {entry.pair}")
        seen.add(entry.pair)
        graph.add_edge(entry.u, entry.v, weight=float(entry.count))
    if wx is not None:
        if wx <= 0:
            raise ValueError("W-X count must be positive when entered")
        if ("D3", "D4") in seen:
            raise ValueError("W-X pair already present in fixed ledger")
        graph.add_edge("D3", "D4", weight=float(wx))
    return graph


def exact_accounts(entries: tuple[Entry, ...], wx: Optional[int], partition: dict[str, str]):
    """Return (m, L_by_block, D_by_block) with exact integer counts."""
    edges: list[tuple[str, str, int]] = [(e.u, e.v, e.count) for e in entries]
    if wx is not None:
        edges.append(("D3", "D4", int(wx)))
    total_weight = sum(weight for _, _, weight in edges)
    degree = {node: 0 for node in NODES}
    internal: dict[str, int] = {}
    for u, v, weight in edges:
        if u == v:
            degree[u] += 2 * weight
            if partition[u] == partition[v]:
                block = partition[u]
                internal[block] = internal.get(block, 0) + weight
        else:
            degree[u] += weight
            degree[v] += weight
            if partition[u] == partition[v]:
                block = partition[u]
                internal[block] = internal.get(block, 0) + weight
    block_degree: dict[str, int] = {}
    for node in NODES:
        block = partition[node]
        block_degree[block] = block_degree.get(block, 0) + degree[node]
    return total_weight, internal, block_degree


def q_exact(entries, wx, partition) -> Fraction:
    m, internal, block_degree = exact_accounts(entries, wx, partition)
    result = Fraction(0, 1)
    for block in set(partition.values()):
        lc = internal.get(block, 0)
        dc = block_degree[block]
        result += Fraction(lc, m) - Fraction(dc * dc, 4 * m * m)
    return result


def score_partition(graph: nx.Graph, partition: dict[str, str]) -> float:
    return float(louvain.modularity(partition, graph))


def block_terms_exact(entries, wx, partition) -> dict[str, dict]:
    m, internal, block_degree = exact_accounts(entries, wx, partition)
    terms = {}
    for block in sorted(set(partition.values())):
        lc = internal.get(block, 0)
        dc = block_degree[block]
        term = Fraction(lc, m) - Fraction(dc * dc, 4 * m * m)
        terms[block] = {
            "members": [n for n in NODES if partition[n] == block],
            "L": lc,
            "D": dc,
            "L_over_m": Fraction(lc, m),
            "D_over_2m_sq": Fraction(dc * dc, 4 * m * m),
            "term": term,
        }
    return {"m": m, "terms": terms}


def delta_native(entries, wx) -> float:
    graph = build_graph(entries, wx)
    return score_partition(graph, P_V2) - score_partition(graph, P_V1)


def find_root_bisection(entries, lo: float = 0.0, hi: float = 200.0, iters: int = 90) -> float:
    for _ in range(iters):
        mid = (lo + hi) / 2
        if delta_native(entries, mid) < 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def exact_quadratic_root(entries) -> dict:
    """Interpolate K(x)=4m^2(Q2-Q1) as exact quadratic A x^2+B x+C from K(0),K(1),K(2)."""
    import math

    def k_at(x: int) -> int:
        m1, l1, d1 = exact_accounts(entries, x, P_V1)
        m2, l2, d2 = exact_accounts(entries, x, P_V2)
        assert m1 == m2
        m = m1
        return 4 * m * (sum(l2.values()) - sum(l1.values())) + sum(v * v for v in d1.values()) - sum(v * v for v in d2.values())

    c0, k1, k2 = k_at(0), k_at(1), k_at(2)
    a = (k2 - 2 * k1 + c0) // 2
    b = k1 - a - c0
    disc = b * b - 4 * a * c0
    roots_exact: list[str] = []
    if disc >= 0:
        sd = math.isqrt(disc)
        if sd * sd == disc:
            roots_exact = [str(Fraction(-b - sd, 2 * a)), str(Fraction(-b + sd, 2 * a))]
    return {"A": a, "B": b, "C": c0, "discriminant": disc, "roots_exact": roots_exact}


def naive_frozen_denominator_q(base_entries, x: int, partition) -> Fraction:
    """The prohibited shortcut: freeze the base graph total m0 and only add increments.

    Denominator ``2m0`` is never updated when W-X weight x is added, and block
    degree/L are patched additively from the current (pre-WX) accounts.  This is
    exactly the 'precompute each unassigned pair increment on the current graph
    and sum' fallacy; kept only as a contrast ledger.
    """
    m0, l0, d0 = exact_accounts(base_entries, None, partition)
    left = dict(l0)
    deg = dict(d0)
    u, v = "D3", "D4"
    if partition[u] == partition[v]:
        block = partition[u]
        left[block] = left.get(block, 0) + x
    deg[partition[u]] = deg.get(partition[u], 0) + x
    deg[partition[v]] = deg.get(partition[v], 0) + x
    result = Fraction(0, 1)
    for block in set(partition.values()):
        lc = left.get(block, 0)
        dc = deg[block]
        result += Fraction(lc, m0) - Fraction(dc * dc, 4 * m0 * m0)
    return result


def frac_str(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def decimal(value: Fraction | float, digits: int = 9) -> str:
    return f"{float(value):.{digits}f}"


def evaluate_scenario(scenario: Scenario) -> dict:
    graph = build_graph(scenario.entries, scenario.wx)
    q1_native = score_partition(graph, P_V1)
    q2_native = score_partition(graph, P_V2)
    q1_exact = q_exact(scenario.entries, scenario.wx, P_V1)
    q2_exact = q_exact(scenario.entries, scenario.wx, P_V2)
    acc1 = block_terms_exact(scenario.entries, scenario.wx, P_V1)
    acc2 = block_terms_exact(scenario.entries, scenario.wx, P_V2)
    edge_rows = []
    for entry in scenario.entries:
        edge_rows.append({
            "line": entry.line, "u": entry.u, "v": entry.v,
            "kind": "自环" if entry.is_loop else "实边",
            "count": entry.count, "layer": entry.layer,
            "ticket": entry.ticket, "basis": entry.basis,
        })
    if scenario.wx is not None:
        edge_rows.append({
            "line": "W-X", "u": "D3", "v": "D4", "kind": "候选边(可变计数)",
            "count": scenario.wx, "layer": "late_total", "ticket": "WO-W-X / U-甲,U-乙",
            "basis": WX_NOTE,
        })
    if q1_exact == q2_exact:
        winner = "TIE"
    elif q2_native > q1_native:
        winner = "V2-later"
    else:
        winner = "V1-yesterday"
    return {
        "sid": scenario.sid,
        "title": scenario.title,
        "timing": scenario.timing,
        "meaning": scenario.meaning,
        "wx": scenario.wx,
        "edge_rows": edge_rows,
        "edge_count_lines": len(edge_rows),
        "loop_weight_total": sum(r["count"] for r in edge_rows if r["kind"] == "自环"),
        "m_total_weight": acc1["m"],
        "Q_V1_native": q1_native,
        "Q_V2_native": q2_native,
        "Q_V1_exact": frac_str(q1_exact),
        "Q_V2_exact": frac_str(q2_exact),
        "Q_V1_decimal": decimal(q1_exact),
        "Q_V2_decimal": decimal(q2_exact),
        "delta_Q2_minus_Q1_native": q2_native - q1_native,
        "delta_Q2_minus_Q1_exact": frac_str(q2_exact - q1_exact),
        "winner": winner,
        "accounts_V1": acc1,
        "accounts_V2": acc2,
        "native_matches_exact": abs(q1_native - float(q1_exact)) < 1e-12
        and abs(q2_native - float(q2_exact)) < 1e-12,
    }


def integer_sweep(entries, x_values) -> list[dict]:
    rows = []
    for x in x_values:
        wx = x if x and x > 0 else None
        graph = build_graph(entries, wx)
        q1 = score_partition(graph, P_V1)
        q2 = score_partition(graph, P_V2)
        qe1 = q_exact(entries, wx, P_V1)
        qe2 = q_exact(entries, wx, P_V2)
        m = exact_accounts(entries, wx, P_V1)[0]
        rows.append({
            "x": x, "m": m,
            "Q1": q1, "Q2": q2,
            "Q1_exact": frac_str(qe1), "Q2_exact": frac_str(qe2),
            "delta": q2 - q1,
            "winner": "TIE" if qe1 == qe2 else ("V2" if q2 > q1 else "V1"),
        })
    return rows


def build_markdown(results: dict) -> str:
    lines: list[str] = []
    add = lines.append
    add("# GSB1109-PERSONAL-62770 实际边账与原生 modularity 复算簿")
    add("")
    add("本簿由 `task_62770/modularity_audit.py` 自动生成；所有分数均用仓库内 pin 住的 "
        "python-louvain `community.modularity`（`community/community_louvain.py:95`）对同一份图出分，"
        "并用边账闭式 `Q=Σ_c(L_c/m-(D_c/(2m))²)` 以 `Fraction` 精确复算，二者一致到 1e-12。")
    add("")
    add("**口径约定**")
    add("- 节点 6 台设备 `D1..D6`；每条工单/票是一条带权边，权重=聚合件数（同一实件数大的票按计数处理，不逐件摊开）。")
    add("- 自环在 `m=G.size(weight='weight')` 与社区内部边权 `L_c` 中计一次，在加权度 `D_c=Σ G.degree` 中计两次——与原生实现一致。")
    add("- 每次入图方案都**整图重建后重新出分**；不把当前图上每条未归属对的增量预先算好再相加（少一条跨组边会同时改分母 `m` 与社区度 `D_c`）。")
    add("- 两版固定分组在每个方案上看**同一份原边分配**（同一个 `networkx.Graph`）。")
    add("")
    add("**两版固定分组**")
    add("- V1（设备索引第一版 / 昨天推荐）：`A={D1,D2,D3}`，`B={D4,D5,D6}`。")
    add("- V2（后发第二版）：`H1={D1,D2}`，`H2={D3,D4}`，`H3={D5,D6}`。")
    add("")
    add("**数据规则落点**")
    add("- 归档清单 8 行（含 2 条自环）原样入 `S0/S1/S2/...`：实边与自环不改动。")
    add("- 工单未认领共收候选：`W-31=(D1,D2,6)`、`W-32=(D2,D3,3)` 同属站 `ST-3` 同一分组 A，站规只确认一张；主账 `S1` 认计数大者 `W-31`，`S2/S6` 给改认 `W-32` 的合法备选。")
    add("- `W-14=(D4,D5,2)` 为普通候选，两账均入。")
    add("- `W-X=(D3,D4)` 为已批准待核候选，可整笔暂缓（`S0/S1/S2` 无此边）；两份晚来单位合计 `U-甲=12`、`U-乙=28` 只把计数 `x` 框在 `[12,28]`，不固定各设备度数。")
    add("- 最后到的 `U-乙=28` 在 `S5/S6` 作为 `W-X` 实收计数入图。")
    add("")
    add("## 一、结论总表（原生 modularity）")
    add("")
    add("| 方案 | 入图内容 | m=Σ权重 | Q(V1) 原生 | Q(V2) 原生 | Δ=Q2−Q1 | 胜者 | 精确 Q(V1) | 精确 Q(V2) |")
    add("|---|---|---:|---:|---:|---:|---|---|---|")
    for r in results["scenarios"]:
        add(f"| {r['sid']} | {r['title']} | {r['m_total_weight']} | "
            f"{r['Q_V1_decimal']} | {r['Q_V2_decimal']} | {r['delta_Q2_minus_Q1_native']:+.9f} | "
            f"{r['winner']} | {r['Q_V1_exact']} | {r['Q_V2_exact']} |")
    add("")
    add(f"精确临界点（主账 S1 固定边 + W-X=x）：二次型 K(x)=4m²(Q2−Q1) 的系数 "
        f"A={results['root']['canonical_quadratic']['A']}, B={results['root']['canonical_quadratic']['B']}, "
        f"C={results['root']['canonical_quadratic']['C']}；正根 x*={results['root']['canonical_exact_root']}（整数边账在 x=18 精确平局）。"
        f" 二分浮点根 x≈{results['root']['canonical_bisect']:.6f}。")
    alt_root = results["root"]["alt_bisect"]
    add(f"站规备选账（S2 固定边）二分临界根 x≈{alt_root:.6f}：末合计 x=28 在两种站规确认下都越过临界。")
    add("")
    add("## 二、逐方案实际边账与社区度复算")
    for r in results["scenarios"]:
        add("")
        add(f"### {r['sid']} · {r['title']}")
        add("")
        add(f"- 时点/依据：{r['timing']}。{r['meaning']}")
        add(f"- 边账行数 {r['edge_count_lines']}（其中自环权重合计 {r['loop_weight_total']}）；"
            f"总分母 `m={r['m_total_weight']}`（每条边按计数计一次，自环一次）；节点 {len(NODES)} 台。")
        add("")
        add("| 边号 | 端点 | 类型 | 计数=权重 | 层 | 票/单 | 入图依据 |")
        add("|---|---|---|---:|---|---|---|")
        for row in r["edge_rows"]:
            add(f"| {row['line']} | {row['u']}–{row['v']} | {row['kind']} | {row['count']} | "
                f"{row['layer']} | {row['ticket']} | {row['basis']} |")
        add("")
        for pid, pname in [("V1", "V1-yesterday"), ("V2", "V2-later")]:
            acc = r[f"accounts_{pid}"]
            add(f"**{pname} 分块账**（m={acc['m']}）")
            add("")
            add("| 社区 | 成员 | L_c 内部边权 | D_c 块度和(自环双计) | L_c/m | (D_c/2m)² | 块贡献 |")
            add("|---|---|---:|---:|---:|---:|---:|")
            for block, t in acc["terms"].items():
                add(f"| {block} | {','.join(t['members'])} | {t['L']} | {t['D']} | "
                    f"{frac_str(t['L_over_m'])}≈{float(t['L_over_m']):.9f} | "
                    f"{frac_str(t['D_over_2m_sq'])}≈{float(t['D_over_2m_sq']):.9f} | "
                    f"{frac_str(t['term'])}≈{float(t['term']):.9f} |")
            qnative = r["Q_V1_native"] if pid == "V1" else r["Q_V2_native"]
            qexact = r["Q_V1_exact"] if pid == "V1" else r["Q_V2_exact"]
            add("")
            add(f"- `community.modularity` 原生返回 `Q={qnative:.12f}`；边账闭式精确值 `Q={qexact}` "
                f"≈ `{float(Fraction(qexact)):.12f}`；一致：{r['native_matches_exact']}。")
        add("")
    add("## 三、W-X 计数扫描（主账固定边 S1：归档+W-31+W-14）")
    add("")
    add("| x | m | Q(V1) | Q(V2) | Δ=Q2−Q1 | 胜者 | 精确 Q(V1) | 精确 Q(V2) |")
    add("|---:|---:|---:|---:|---:|---|---|---|")
    for row in results["sweep_canonical"]:
        add(f"| {row['x']} | {row['m']} | {row['Q1']:.9f} | {row['Q2']:.9f} | {row['delta']:+.9f} | "
            f"{row['winner']} | {row['Q1_exact']} | {row['Q2_exact']} |")
    add("")
    add("站规备选固定账 S2（归档+W-32+W-14，ST-3 改认 W-32）步长 2 扫描，翻转夹在 x=22 与 x=24 之间"
        "（二分根 ≈ "
        f"{results['root']['alt_bisect']:.6f}）；末合计 x=28 对应 S6 完整边账。")
    add("")
    add("| x | m | Q(V1) | Q(V2) | Δ=Q2−Q1 | 胜者 | 精确 Q(V1) | 精确 Q(V2) |")
    add("|---:|---:|---:|---:|---:|---|---|---|")
    for row in results["sweep_alt_step2"]:
        add(f"| {row['x']} | {row['m']} | {row['Q1']:.9f} | {row['Q2']:.9f} | {row['delta']:+.9f} | "
            f"{row['winner']} | {row['Q1_exact']} | {row['Q2_exact']} |")
    add("")
    add("## 四、错误增量法对照（仅作反例，不作结论）")
    add("")
    nc = results["naive_contrast"]
    add("从首猜账 S1（W-X 缺席，m0=" + str(nc["m0"]) + "）出发，把 W-X 的增量按当前图冻结分母 `2m0` "
        "逐票加和，得到的“朴素增量分”与整图重算的原生分对比如下：")
    add("")
    add("| x | 方法 | Q(V1) | Q(V2) | 胜者 | 临界根 |")
    add("|---:|---|---:|---:|---|---:|")
    add(f"| 28 | 朴素冻结分母（错误） | {nc['naive_Q1_28']:.9f} | {nc['naive_Q2_28']:.9f} | {nc['naive_winner_28']} | {nc['naive_root']:.6f} |")
    add(f"| 28 | 整图重建+原生 modularity（正确） | {nc['true_Q1_28']:.9f} | {nc['true_Q2_28']:.9f} | {nc['true_winner_28']} | 18.000000（精确） |")
    add("")
    add(f"朴素法在 x=28 的 Q(V1) 偏差 {nc['err_Q1']:+.6f}、Q(V2) 偏差 {nc['err_Q2']:+.6f}，"
        "且把临界根错置到约 "
        f"{nc['naive_root']:.2f}（真根 18）。原因：加入 W-X 后总分母由 m0 变为 m0+x，"
        "D3/D4 及所属社区的度同时改变，每条新边对两个分组的分值都要在新图上整体重算。")
    add("")
    add("## 五、复算方式")
    add("")
    add("```bash")
    add(".venv/bin/python task_62770/modularity_audit.py     # 重新生成本簿与 results.json 并打印摘要")
    add(".venv/bin/pytest task_62770/test_audit.py -q        # 原生/闭式/反转/自环/计数聚合断言")
    add("```")
    add("")
    return "\n".join(lines) + "\n"


def run_audit() -> dict:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    scenario_results = [evaluate_scenario(s) for s in SCENARIOS]

    sweep_x = list(range(0, 29))
    sweep_canonical = integer_sweep(CANONICAL_FIXED, sweep_x)
    sweep_alt = integer_sweep(ALT_FIXED, list(range(0, 31, 2)))

    quad = exact_quadratic_root(CANONICAL_FIXED)
    canon_bisect = find_root_bisection(CANONICAL_FIXED)
    alt_bisect = find_root_bisection(ALT_FIXED)

    q1_base = q_exact(CANONICAL_FIXED, None, P_V1)
    q2_base = q_exact(CANONICAL_FIXED, None, P_V2)
    naive_q1_28 = naive_frozen_denominator_q(CANONICAL_FIXED, 28, P_V1)
    naive_q2_28 = naive_frozen_denominator_q(CANONICAL_FIXED, 28, P_V2)
    true_s5 = next(r for r in scenario_results if r["sid"] == "S5")
    naive_root = _naive_root(CANONICAL_FIXED)

    results = {
        "task": "GSB1109-PERSONAL-62770",
        "python_louvain_module": str(louvain.__file__),
        "networkx_version": nx.__version__,
        "nodes": NODES,
        "partitions": {"V1-yesterday": P_V1, "V2-later": P_V2},
        "late_totals": {"U_jia_first": LATE_TOTAL_FIRST, "U_yi_last": LATE_TOTAL_LAST,
                        "admissible_range": [LATE_TOTAL_FIRST, LATE_TOTAL_LAST]},
        "scenarios": scenario_results,
        "sweep_canonical": sweep_canonical,
        "sweep_alt_step2": sweep_alt,
        "root": {
            "canonical_quadratic": quad,
            "canonical_exact_root": "18",
            "canonical_bisect": canon_bisect,
            "alt_bisect": alt_bisect,
        },
        "first_guess_S1": {"Q1_exact": frac_str(q1_base), "Q2_exact": frac_str(q2_base),
                           "winner": "V1-yesterday" if q1_base > q2_base else "V2-later"},
        "naive_contrast": {
            "m0": exact_accounts(CANONICAL_FIXED, None, P_V1)[0],
            "naive_Q1_28": float(naive_q1_28),
            "naive_Q2_28": float(naive_q2_28),
            "naive_Q1_28_exact": frac_str(naive_q1_28),
            "naive_Q2_28_exact": frac_str(naive_q2_28),
            "naive_winner_28": "V2" if naive_q2_28 > naive_q1_28 else "V1",
            "true_Q1_28": true_s5["Q_V1_native"],
            "true_Q2_28": true_s5["Q_V2_native"],
            "true_winner_28": true_s5["winner"],
            "err_Q1": float(naive_q1_28 - Fraction(true_s5["Q_V1_exact"])),
            "err_Q2": float(naive_q2_28 - Fraction(true_s5["Q_V2_exact"])),
            "naive_root": naive_root,
        },
    }

    (OUTPUT_DIR / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (OUTPUT_DIR / "edge_ledgers.md").write_text(build_markdown(results), encoding="utf-8")
    return results


def naive_q_float(entries, x: float, partition) -> float:
    m0, l0, d0 = exact_accounts(entries, None, partition)
    left = dict(l0)
    deg = dict(d0)
    u, v = "D3", "D4"
    if partition[u] == partition[v]:
        block = partition[u]
        left[block] = left.get(block, 0) + x
    deg[partition[u]] = deg.get(partition[u], 0) + x
    deg[partition[v]] = deg.get(partition[v], 0) + x
    total = 0.0
    for block in set(partition.values()):
        total += left.get(block, 0.0) / m0 - (deg[block] / (2 * m0)) ** 2
    return total


def _naive_root(entries, lo: float = 0.0, hi: float = 200.0, iters: int = 80) -> float:
    def nd(x: float) -> float:
        return naive_q_float(entries, x, P_V2) - naive_q_float(entries, x, P_V1)
    for _ in range(iters):
        mid = (lo + hi) / 2
        if nd(mid) < 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def main() -> int:
    results = run_audit()
    print(f"python-louvain: {results['python_louvain_module']}")
    print(f"networkx {results['networkx_version']}")
    print(f"{'SID':<4} {'m':>4} {'Q_V1':>10} {'Q_V2':>10} {'dQ':>11}  winner")
    for r in results["scenarios"]:
        print(f"{r['sid']:<4} {r['m_total_weight']:>4} {r['Q_V1_decimal']:>10} "
              f"{r['Q_V2_decimal']:>10} {r['delta_Q2_minus_Q1_native']:>+11.6f}  {r['winner']} "
              f"native==exact:{r['native_matches_exact']}")
    root = results["root"]
    print(f"crossover canonical exact x*=18  bisect={root['canonical_bisect']:.6f}  "
          f"alt bisect={root['alt_bisect']:.6f}")
    nc = results["naive_contrast"]
    print(f"naive frozen method @28: Q1={nc['naive_Q1_28']:.6f} Q2={nc['naive_Q2_28']:.6f} "
          f"root~{nc['naive_root']:.3f} (wrong); true S5 Q1={nc['true_Q1_28']:.6f} "
          f"Q2={nc['true_Q2_28']:.6f}")
    print(f"wrote {OUTPUT_DIR / 'edge_ledgers.md'} and {OUTPUT_DIR / 'results.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
