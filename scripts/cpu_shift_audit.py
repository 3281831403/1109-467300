#!/usr/bin/env python3
"""两班 CPU 账区间核账演示。

数据是题面那台限定一核的采集机：进程 W、V 同生存期，t=0/4 的累计
分别为 4->6、10->12；t=2 由班 A 一起交给班 B。之后演示：
  1) 只有首尾证据时，单项只能给区间，但班组合计已确知；
  2) 班组账下界/上界对应的两套可实现分配；
  3) 补到 W 在 t=2 = 5.25 的确凿读数后，哪些账真正被改死；
  4) t=4 之后 PID 52 被新进程复用，启动时刻不同，不进旧账；
  5) 没有退出证据的尾部只给可证明上界并标出未观测；
  6) 证据超过真实容量时判冲突。
"""

from fractions import Fraction as F
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cpu_audit import (
    Audit,
    AuditConflict,
    CapacitySegment,
    Handoff,
    Process,
    Reading,
)
from cpu_audit.report import render_diff, render_ledger, render_witnesses


def build_base():
    # start_time 取 -1 仅为表达"t=0 之前进程已在跑"；t=0 的 initial
    # 读数把此前累计钉死，不进本账。
    processes = [
        Process(pid=51, start_time=-1, name="W"),
        Process(pid=52, start_time=-1, name="V"),
    ]
    readings = [
        Reading(51, -1, 0, 4, kind="initial"),
        Reading(52, -1, 0, 10, kind="initial"),
        Reading(51, -1, 4, 6),
        Reading(52, -1, 4, 12),
    ]
    handoffs = [Handoff(0, "A"), Handoff(2, "B")]
    capacity = [CapacitySegment(0, None, 1)]  # 一核：1 CPU 秒/墙秒
    return Audit(processes, readings, handoffs, capacity, horizon=4)


def main():
    print("# 场景一：只有首尾轮询，t=2 交班瞬间没有累计快照")
    base = build_base()
    print(render_ledger(base, "补证据前"))
    print()
    w_proc = next(p for p in base.processes if p.name == "W")
    print(render_witnesses(base, base.item_witnesses(w_proc, "A")))
    print()

    print("# 场景二：补到 W 在 t=2 的真实累计 5.25")
    refined = base.add_reading(Reading(51, -1, 2, F(21, 4)))
    print(render_ledger(refined, "补证据后"))
    print()
    print(render_diff(base, refined))
    print()

    print("# 场景三：t=4 之后 PID 52 被新进程复用（启动时刻不同）")
    processes = [
        Process(51, -1, "W"),
        Process(52, -1, "V"),
        Process(52, 5, "W2"),
    ]
    readings = [
        Reading(51, -1, 0, 4, kind="initial"),
        Reading(52, -1, 0, 10, kind="initial"),
        Reading(51, -1, 4, 6),
        Reading(52, -1, 4, 12, kind="exit"),  # 旧 V 退出，PID 才可能被复用
        Reading(52, 5, 6, F(1, 2)),  # 新化身自己的累计，与旧 V 无关
    ]
    handoffs = [
        Handoff(0, "A"),
        Handoff(2, "B"),
        Handoff(5, "C", pid=52, start_time=5),
    ]
    reused = Audit(
        processes, readings, handoffs, [CapacitySegment(0, None, 1)], horizon=6
    )
    print(render_ledger(reused, "PID 复用"))
    print()

    print("# 场景四：无退出证据的尾部 + 容量在 t=5 从一核切到半核")
    processes = [Process(7, 0, "P")]
    readings = [Reading(7, 0, 4, 3)]  # 之后无退出、无轮询
    handoffs = [Handoff(0, "A"), Handoff(4, "B")]
    capacity = [
        CapacitySegment(0, 5, 1),
        CapacitySegment(5, None, F(1, 2)),
    ]
    open_tail = Audit(processes, readings, handoffs, capacity, horizon=8)
    print(render_ledger(open_tail, "尾部未观测"))
    print()

    print("# 场景五：证据与真实容量冲突（4 秒内两进程共耗 5 秒 > 容量 4 秒）")
    bad_readings = [
        Reading(51, -1, 0, 4, kind="initial"),
        Reading(52, -1, 0, 10, kind="initial"),
        Reading(51, -1, 4, 7),  # W 增 3
        Reading(52, -1, 4, 12),  # V 增 2，合计 5 > 4
    ]
    try:
        Audit(
            [Process(51, -1, "W"), Process(52, -1, "V")],
            bad_readings,
            [Handoff(0, "A"), Handoff(2, "B")],
            [CapacitySegment(0, None, 1)],
            horizon=4,
        ).check_feasible()
    except AuditConflict as exc:
        print(f"  判为冲突，无共同可实现情况：{exc}")
    print()

    print("# 场景六：班组自报账与可证明区间对账")
    base = build_base()
    claims = {"A": 2, "B": 4}  # B 若把两个单项上界 2+2 直接相加
    for team, (status, rng) in base.reconcile_team_claims(claims).items():
        label = {
            "exact": "等于确知值",
            "within": "落在区间内但未锁死",
            "conflict": "超出可证明区间，判冲突",
        }[status]
        print(f"  班 {team} 自报 {claims[team]}，可证明 {rng.low}..{rng.high}：{label}")


def run_from_file(path):
    from cpu_audit.io import load_audit

    audit = load_audit(path)
    print(render_ledger(audit, f"来自 {os.path.basename(path)} 的核账"))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_from_file(sys.argv[1])
    else:
        main()
