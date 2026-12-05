"""Joint nightly re-test boards ("两榜一起出").

Two leaderboards (榜) are published together tonight and share the two
calibration duty approval sheets (批准单 甲/乙):

* A device group (小组) must commit to a single approval sheet (批准盘);
  some devices are on sheet 甲, some only on sheet 乙.
* Across all truly claimed rounds, a device is sampled at most once
  (a device that is a candidate on both boards may only be admitted once).
* Each board has per-group quotas (小组名额), a fixed publishing order
  (固定出榜次序), ties keep the original arrival order (平分原来件顺序),
  and an allowed backfill score range (允许的回补分数区间).
* Already-issued pre-review rows (已发预审行) must all be kept, cannot
  change groups, and their relative order within a board is fixed.
* For every not-yet-issued device that finally makes a board, displacement
  (移位) = |original candidate rank in its group on that board
            - actual admitted rank|.
  A valid plan minimises the sum of displacements over both boards;
  ties are broken by the overall original candidate order of both boards
  (prefer plans that admit earlier candidates first).

Candidate order per group is derived with the genuine pyjanitor
``groupby_topk`` from this repository, and the final result is signed off
(核签) against a fresh recomputation of those orders.

Run:  python3 joint_boards.py
"""

from __future__ import annotations

import importlib.util
import sys
import types
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
SHEETS = ("甲", "乙")


def load_pyjanitor_groupby_topk():
    """Load the repo's real ``groupby_topk`` without optional deps.

    Only ``pandas_flavor`` is stubbed (a pass-through decorator); the
    implementation executed is the unmodified
    ``janitor/functions/groupby_topk.py`` from this repository.
    """
    pf = types.ModuleType("pandas_flavor")
    pf.register_dataframe_method = lambda func: func
    sys.modules.setdefault("pandas_flavor", pf)
    if "janitor" not in sys.modules:
        pkg = types.ModuleType("janitor")
        pkg.__path__ = [str(ROOT / "janitor")]
        sys.modules["janitor"] = pkg
    if "janitor.utils" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "janitor.utils", ROOT / "janitor" / "utils.py"
        )
        utils = importlib.util.module_from_spec(spec)
        sys.modules["janitor.utils"] = utils
        spec.loader.exec_module(utils)
    spec = importlib.util.spec_from_file_location(
        "janitor.functions.groupby_topk",
        ROOT / "janitor" / "functions" / "groupby_topk.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.groupby_topk


groupby_topk = load_pyjanitor_groupby_topk()


@dataclass
class Board:
    """One leaderboard's fixed configuration."""

    name: str
    publish_order: list  # 固定出榜次序: groups in publishing order
    quotas: dict  # 小组名额: group -> max rows
    metric: dict  # group -> metric (指标) column used for ranking
    backfill: tuple  # 允许的回补分数区间 (lo, hi), applies to new rows
    pools: list = field(default_factory=list)  # 统一名额: [(frozenset(groups), Q)]


@dataclass
class Plan:
    """One feasible joint plan."""

    admissions: dict  # (board, group) -> [row indices in admitted order]
    sheet_map: dict  # group -> chosen approval sheet
    displacement: int
    key: tuple


def candidate_orders(cands: pd.DataFrame, board: Board) -> dict:
    """Per-group candidate order on one board, via real pyjanitor groupby_topk.

    k equals the group size so the full ordered candidate list is returned;
    groupby_topk keeps the original (arrival) order for tied scores.
    """
    orders = {}
    for group in board.publish_order:
        sub = cands[(cands["board"] == board.name) & (cands["group"] == group)]
        ranked = groupby_topk(
            sub,
            by="group",
            column=board.metric[group],
            k=len(sub),
            ascending=False,
            ignore_index=False,
        )
        orders[(board.name, group)] = list(ranked.index)
    return orders


def naive_topk_then_dedup(cands: pd.DataFrame, boards: list) -> pd.DataFrame:
    """Today's broken approach: groupby_topk per board, then drop duplicates."""
    frames = []
    for board in boards:
        for group in board.publish_order:
            sub = cands[(cands["board"] == board.name) & (cands["group"] == group)]
            frames.append(
                groupby_topk(
                    sub,
                    by="group",
                    column=board.metric[group],
                    k=board.quotas[group],
                    ascending=False,
                    ignore_index=False,
                )
            )
    return pd.concat(frames).drop_duplicates("device")


def solve(cands: pd.DataFrame, boards: list):
    """Jointly optimise both boards. Returns (Plan | None, report dict)."""
    orders = {}
    for board in boards:
        orders.update(candidate_orders(cands, board))

    groups = sorted({group for _, group in orders})
    preissued = {
        key: [i for i in idxs if cands.loc[i, "preissued"]] for key, idxs in orders.items()
    }

    # A group's sheet must cover every pre-issued device of that group
    # (pre-issued rows cannot change groups and must all be kept).
    feasible_sheets = {}
    for group in groups:
        pre_devices = [
            cands.loc[i, "device"]
            for (board_name, g), idxs in preissued.items()
            if g == group
            for i in idxs
        ]
        ok = [
            sheet
            for sheet in SHEETS
            if all(
                sheet in cands.loc[cands["device"] == d, "approvals"].iloc[0]
                for d in pre_devices
            )
        ]
        feasible_sheets[group] = ok

    blocked = [g for g in groups if not feasible_sheets[g]]
    if blocked:
        return None, {"kind": "sheet_mutex", "groups": blocked, "orders": orders}

    board_by_name = {b.name: b for b in boards}
    quota_ok = all(
        len(preissued[(b.name, g)]) <= b.quotas[g] for b in boards for g in b.publish_order
    )
    if not quota_ok:
        return None, {"kind": "preissued_over_quota", "orders": orders}

    # Devices that are candidates on more than one board ("设备出现两次"):
    # each may be admitted to at most one board.
    device_boards = {}
    for (board_name, _), idxs in orders.items():
        for i in idxs:
            device_boards.setdefault(cands.loc[i, "device"], set()).add(board_name)
    multi_devices = sorted(d for d, bs in device_boards.items() if len(bs) > 1)

    # 统一名额 pools: enumerate capacity splits per pool (sum <= Q).
    pool_options = []
    for board in boards:
        for pool_groups, cap in board.pools:
            pool_groups = sorted(pool_groups)
            splits = [
                split
                for split in product(
                    *[range(min(board.quotas[g], cap) + 1) for g in pool_groups]
                )
                if sum(split) <= cap
            ]
            pool_options.append((board.name, pool_groups, splits))

    def fill(board, group, sheet_map, device_home, pool_caps):
        key = (board.name, group)
        cap = min(board.quotas[group], pool_caps.get(key, board.quotas[group]))
        admitted = list(preissued[key])
        used = {cands.loc[i, "device"] for i in admitted}
        metric = board.metric[group]
        lo, hi = board.backfill
        for idx in orders[key]:
            if len(admitted) >= cap:
                break
            row = cands.loc[idx]
            if row["preissued"]:
                continue
            if not (lo <= row[metric] <= hi):
                continue
            if sheet_map[group] not in row["approvals"]:
                continue
            device = row["device"]
            if device in device_home and device_home[device] != board.name:
                continue
            if device in used:
                continue
            admitted.append(idx)
            used.add(device)
        return admitted

    def displacement(key, admitted):
        order = orders[key]
        total = 0
        for admitted_rank, idx in enumerate(admitted, start=1):
            if cands.loc[idx, "preissued"]:
                continue  # 移位 only counts not-yet-issued devices
            candidate_rank = order.index(idx) + 1
            total += abs(candidate_rank - admitted_rank)
        return total

    def plan_key(admissions, sheet_map):
        # Tie-break: scan the overall original candidate order of both
        # boards; prefer the plan that admits earlier candidates (0 < 1).
        indicator = []
        for board in boards:
            for group in board.publish_order:
                chosen = set(admissions[(board.name, group)])
                indicator.extend(
                    0 if idx in chosen else 1 for idx in orders[(board.name, group)]
                )
        return tuple(indicator), tuple(sheet_map[g] for g in groups)

    best = None
    sheet_choices = [feasible_sheets[g] for g in groups]
    device_choices = [[None, *sorted(device_boards[d])] for d in multi_devices]
    pool_choice_lists = [splits for _, _, splits in pool_options]

    for sheets in product(*sheet_choices):
        sheet_map = dict(zip(groups, sheets))
        for homes in product(*device_choices):
            device_home = dict(zip(multi_devices, homes))
            for split_combo in product(*pool_choice_lists):
                pool_caps = {}
                for (board_name, pool_groups, _), split in zip(
                    pool_options, split_combo
                ):
                    for g, cap in zip(pool_groups, split):
                        pool_caps[(board_name, g)] = cap
                admissions = {}
                for board in boards:
                    for group in board.publish_order:
                        admissions[(board.name, group)] = fill(
                            board, group, sheet_map, device_home, pool_caps
                        )
                total = sum(
                    displacement(key, idxs) for key, idxs in admissions.items()
                )
                key = (total, *plan_key(admissions, sheet_map))
                if best is None or key < best.key:
                    best = Plan(admissions, sheet_map, total, key)

    return best, {"kind": "ok", "orders": orders}


def sign_off(cands: pd.DataFrame, boards: list, plan: Plan) -> list:
    """核签: re-derive per-group candidate orders with pyjanitor and verify."""
    checks = []

    def record(label, ok):
        checks.append((label, ok))

    fresh_orders = {}
    for board in boards:
        fresh_orders.update(candidate_orders(cands, board))

    seen_devices = set()
    dup = False
    for board in boards:
        for group in board.publish_order:
            key = (board.name, group)
            admitted = plan.admissions[key]
            order = fresh_orders[key]
            # admitted sequence is a subsequence of the pyjanitor candidate order
            positions = [order.index(i) for i in admitted]
            record(f"{board.name}/{group}: 录取顺序符合 pyjanitor 候选顺序", positions == sorted(positions))
            # quota respected
            record(f"{board.name}/{group}: 小组名额 {len(admitted)} <= {board.quotas[group]}", len(admitted) <= board.quotas[group])
            # sheet coverage
            sheet = plan.sheet_map[group]
            record(
                f"{board.name}/{group}: 批准盘 {sheet} 覆盖全部录取设备",
                all(sheet in cands.loc[i, "approvals"] for i in admitted),
            )
            # pre-issued rows all kept, relative order fixed
            pre = [i for i in order if cands.loc[i, "preissued"]]
            kept = [i for i in admitted if cands.loc[i, "preissued"]]
            record(f"{board.name}/{group}: 已发预审行全部保住且相对先后固定", kept == pre)
            # device uniqueness across boards
            for i in admitted:
                d = cands.loc[i, "device"]
                if d in seen_devices:
                    dup = True
                seen_devices.add(d)
    record("所有已领赛次中每个设备只被抽一次", not dup)

    # unified pools
    for board in boards:
        for pool_groups, cap in board.pools:
            total = sum(len(plan.admissions[(board.name, g)]) for g in pool_groups)
            record(f"{board.name}: 统一名额 {total} <= {cap}", total <= cap)

    # displacement recomputed from fresh orders matches the plan
    total = 0
    for board in boards:
        for group in board.publish_order:
            key = (board.name, group)
            order = fresh_orders[key]
            for rank, idx in enumerate(plan.admissions[key], start=1):
                if not cands.loc[idx, "preissued"]:
                    total += abs(order.index(idx) + 1 - rank)
    record(f"两榜移位之和复核一致 (= {total})", total == plan.displacement)
    return checks


def infeasible_report(cands: pd.DataFrame, boards: list, report: dict) -> str:
    """Report the prior items, approval sheets and the two station files."""
    lines = ["无法同时办到 —— 整组批准互斥:"]
    for group in report["groups"]:
        pre_rows = cands[cands["preissued"] & (cands["group"] == group)]
        lines.append(f"  小组 {group} 的实际前件 (已发预审行, 必须全部保住):")
        for _, row in pre_rows.iterrows():
            lines.append(
                f"    设备 {row['device']} | 榜 {row['board']} | 站 {row['station']} "
                f"| 分数 {row['score']} | 许可 {''.join(sorted(row['approvals']))}"
            )
        lines.append("  两张批准单:")
        for sheet in SHEETS:
            covered = [
                row["device"]
                for _, row in pre_rows.iterrows()
                if sheet in row["approvals"]
            ]
            missing = [
                row["device"]
                for _, row in pre_rows.iterrows()
                if sheet not in row["approvals"]
            ]
            lines.append(f"    批准单{sheet}: 覆盖 {covered or '无'}, 不覆盖 {missing or '无'}")
        stations = list(dict.fromkeys(pre_rows["station"]))
        lines.append(f"  无法同时办到的两处站档: {stations}")
    return "\n".join(lines)


def show_plan(cands: pd.DataFrame, boards: list, plan: Plan) -> str:
    lines = []
    for board in boards:
        lines.append(f"{board.name} (出榜次序: {' -> '.join(board.publish_order)}):")
        for group in board.publish_order:
            key = (board.name, group)
            order = candidate_orders(cands, board)[key]
            for rank, idx in enumerate(plan.admissions[key], start=1):
                row = cands.loc[idx]
                tag = "已发预审" if row["preissued"] else "回补"
                shift = row["shift"] if isinstance(row["shift"], str) else "待定班"
                note = ""
                if not row["preissued"]:
                    note = f", 移位 {abs(order.index(idx) + 1 - rank)}"
                lines.append(
                    f"  {group} 第{rank}位: 设备 {row['device']} "
                    f"({tag}, 站 {row['station']}, {shift}, "
                    f"分数 {row[board.metric[group]]}{note})"
                )
    lines.append(f"批准盘选择: {plan.sheet_map}")
    lines.append(f"两榜移位之和: {plan.displacement}")
    return "\n".join(lines)


def build_main_candidates(preissued_high: bool) -> pd.DataFrame:
    """Minimal local table for the two shared-sheet boards.

    preissued_high=False: feasible joint plan (group G1 locks to 乙, board 1
    backfills). preissued=True: board 1's two high-score 甲-only items are
    also pre-issued, so group G1's approvals are truly mutually exclusive.
    """
    rows = [
        # board, group, device, station, shift, score, arrival, preissued, approvals
        ("榜一", "G1", "D1", "ST-01", "早班", 98, 1, preissued_high, {"甲"}),
        ("榜一", "G1", "D2", "ST-01", "早班", 95, 2, preissued_high, {"甲"}),
        ("榜一", "G1", "D3", "ST-03", "早班", 95, 3, False, {"甲", "乙"}),
        ("榜一", "G1", "D5", "ST-03", "早班", 80, 4, False, {"乙"}),
        ("榜一", "G2", "D6", "ST-04", None, 88, 1, False, {"甲", "乙"}),
        ("榜一", "G2", "D7", "ST-05", "早班", 70, 2, False, {"甲", "乙"}),
        ("榜二", "G1", "D4", "ST-02", "晚班", 88, 1, True, {"乙"}),
        ("榜二", "G2", "D6", "ST-04", None, 88, 1, False, {"甲", "乙"}),
        ("榜二", "G2", "D8", "ST-06", "晚班", 65, 2, False, {"甲", "乙"}),
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "board", "group", "device", "station", "shift",
            "score", "arrival", "preissued", "approvals",
        ],
    )


def main_boards() -> list:
    return [
        Board("榜一", ["G1", "G2"], {"G1": 2, "G2": 1},
              {"G1": "score", "G2": "score"}, (60, 100)),
        Board("榜二", ["G1", "G2"], {"G1": 1, "G2": 1},
              {"G1": "score", "G2": "score"}, (60, 100)),
    ]


def unified_quota_case() -> None:
    """统一名额 covering two groups ranked by different metrics (不同指标)."""
    print("== 核验三: 统一名额盖两组不同指标的来件 ==")
    cands = pd.DataFrame(
        [
            ("榜U", "GX", "U1", 50, None),
            ("榜U", "GX", "U2", 40, None),
            ("榜U", "GY", "V1", None, 9),
            ("榜U", "GY", "V2", None, 8),
        ],
        columns=["board", "group", "device", "m1", "m2"],
    )
    for col, default in [("station", "ST-U"), ("shift", "早班"),
                         ("score", 0), ("arrival", 1), ("preissued", False)]:
        cands[col] = default
    cands["approvals"] = [{"甲", "乙"}] * len(cands)
    board = Board(
        "榜U", ["GX", "GY"], {"GX": 2, "GY": 2},
        {"GX": "m1", "GY": "m2"}, (0, 100),
        pools=[(frozenset({"GX", "GY"}), 3)],
    )
    plan, _ = solve(cands, [board])
    assert plan is not None
    gx = [cands.loc[i, "device"] for i in plan.admissions[("榜U", "GX")]]
    gy = [cands.loc[i, "device"] for i in plan.admissions[("榜U", "GY")]]
    print(f"  GX (指标 m1) 录取: {gx}; GY (指标 m2) 录取: {gy}; 统一名额 3")
    assert gx == ["U1", "U2"] and gy == ["V1"]
    assert len(gx) + len(gy) <= 3
    for label, ok in sign_off(cands, [board], plan):
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
        assert ok
    print()


def main() -> None:
    boards = main_boards()

    print("== 对照: 先 groupby_topk 后去重 (今天的做法, 会少报) ==")
    cands = build_main_candidates(preissued_high=False)
    naive = naive_topk_then_dedup(cands, boards)
    want = sum(b.quotas[g] for b in boards for g in b.publish_order)
    print(f"  各榜名额合计 {want} 行, 实际只得 {len(naive)} 行: "
          f"{sorted(naive['device'])} (去重丢掉重复设备, 且无回补)")
    assert len(naive) < want
    print()

    print("== 核验一: 设备出现两次 (非整组互斥) ==")
    plan, report = solve(cands, boards)
    assert plan is not None
    homes = {
        cands.loc[i, "device"]: b
        for (b, _), idxs in plan.admissions.items()
        for i in idxs
    }
    print(f"  设备 D6 同时是两榜候选, 只被抽一次, 落在: {homes['D6']}")
    assert list(homes.values()).count("榜一") >= 1
    assert sum(1 for (b, _), idxs in plan.admissions.items()
               for i in idxs if cands.loc[i, "device"] == "D6") == 1
    print()

    print("== 两榜一起出: 最优联合方案 ==")
    print(show_plan(cands, boards, plan))
    print()
    print("核签 (用 pyjanitor 各组实际候选顺序复核):")
    for label, ok in sign_off(cands, boards, plan):
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
        assert ok
    # expected optimum: G1 locks to 乙; 榜一 backfills D3 (rank 3->1) and
    # D5 (rank 4->2); D6 goes to 榜一 by the candidate-order tie-break.
    assert plan.sheet_map["G1"] == "乙"
    assert plan.displacement == 5
    print()

    unified_quota_case()

    print("== 核验二: 整组批准真的互斥 (不行时的呈报) ==")
    cands_mutex = build_main_candidates(preissued_high=True)
    plan2, report2 = solve(cands_mutex, boards)
    assert plan2 is None and report2["kind"] == "sheet_mutex"
    print(infeasible_report(cands_mutex, boards, report2))


if __name__ == "__main__":
    main()
