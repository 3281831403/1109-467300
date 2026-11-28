"""值班诊断入口：复现两种现象并给出可放行前缀与阻断证据。

运行：.venv/bin/python -m warehouse_diagnostic.run_diagnostic
"""

from __future__ import annotations

import attrs

from attr._cmp import cmp_using

from .engine import DiagnosticEngine
from .scenario import INPUT_ORDERS, MANIFESTS, TICKETS

BUDGET = 16000


def mini_first_ticket_demo() -> None:
    """两票最小对照：跨实现无任何证据时，首票随车道次序翻转。"""
    calls = {"n": 0}

    def _lt(a, b):
        calls["n"] += 1
        return NotImplemented

    def _eq(a, b):
        calls["n"] += 1
        return NotImplemented

    undecidable = cmp_using(
        eq=_eq, lt=_lt, require_same_type=False, class_name="UndecidableKey"
    )

    @attrs.define(frozen=True, hash=False, eq=True, order=True)
    class MiniTicket:
        ticket_id: str = attrs.field(eq=False, order=False)
        weight: object = attrs.field(eq=undecidable, order=undecidable)
        station: int = attrs.field()

    lanes = {
        "L1": [MiniTicket("U", undecidable(100), 11)],
        "L2": [MiniTicket("V", undecidable(100), 21)],
    }

    def first_of(order):
        incumbent = lanes[order[0]][0]
        for lane in order[1:]:
            try:
                if lanes[lane][0] < incumbent:
                    incumbent = lanes[lane][0]
            except TypeError:
                continue
        return incumbent.ticket_id

    print("  最小机理对照（独立比较器，不计入主批次预算）：")
    print(
        f"    车道次序 (L1,L2) 首批放行={first_of(['L1', 'L2'])}；"
        f"对调 (L2,L1) 首批放行={first_of(['L2', 'L1'])}"
    )
    print(
        f"    两次比较都抛 TypeError（跨实现比较调用 {calls['n']} 次均 NotImplemented），"
        "系统只能保留先输入车道队首，首票号随次序翻转。"
    )
    print(
        "    主批次里 A、B 有 O1 担保可排序，机理被证据压制，首票恒为 A；"
        "同样的机理在无证据的 X/Y 边界生效，造成边界票号漂移。"
    )


def hr(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def print_scenario() -> None:
    hr("一、批次与清单概览（十万张票中被清单点名的票据）")
    for spec in TICKETS.values():
        print(
            f"  {spec.ticket_id}: 分区 {spec.partition} / {spec.impl} / "
            f"{spec.kg}kg / 到站 {spec.station} / {spec.grade}"
        )
    print("\n  先后关系清单：")
    for group in MANIFESTS.order_groups:
        relations = "; ".join(
            f"{e.left} {e.kind} {e.right}" for e in group.relations
        ) or "（无担保关系，整组待核对）"
        print(f"    {group.name} 成员{group.members}: {relations}")
    print("  同票关系清单：")
    for group in MANIFESTS.identity_groups:
        kind = "担保同票" if group.guaranteed else "待核对（仅可能同票）"
        print(f"    {group.name} 成员{group.members}: {kind}")


def print_run(report) -> None:
    hr(f"二、{report.mode} / {report.label}")
    print(f"  摊平后的输入次序：{' '.join(report.flat_order)}")
    print(f"  供应商实际放行序列：{' '.join(report.vendor_sequence)}")
    if report.vendor_dropped:
        print("  供应商归并丢弃的票：")
        for item in report.vendor_dropped:
            print(f"    - {item}")
    else:
        print("  供应商归并丢弃的票：无")

    print("\n  两次输入次序都能确认的最长放行前缀（证据图驱动，与车道次序无关）：")
    for index, item in enumerate(report.confirmed_prefix, start=1):
        print(f"    第 {index} 张 代表票 {item.representative}，完整来源：")
        for source in item.sources:
            print(f"        · {source}")
        for evidence in item.order_evidence:
            print(f"        归并依据：{evidence}")

    blockage = report.blockage
    if blockage is None:
        print("\n  阻断：无（全批可放行）")
        return
    print("\n  阻断下一张的具体票据与关系：")
    print(f"    队首候选：{blockage.head}")
    print(f"    冲突票据：{blockage.against}")
    print(f"    诊断分类：【{blockage.classification}】")
    print(f"    关系：{blockage.relation}")
    print(f"    票据级证据：{blockage.detail}")


def print_probes(engine: DiagnosticEngine) -> None:
    hr("三、票据级探针（直接调用 attrs 生成的仓单比较）")
    strict = engine.strict

    cases = [
        ("A", "B", "百公斤核心：计量键由 O1 担保相等"),
        ("A", "C", "百公斤核心：计量键相等且同为正品"),
        ("B", "C", "百公斤核心：计量键相等，等级不同不并票"),
        ("B", "D", "换边可比：O2 只担保 B<D 这一个方向"),
        ("D", "B", "换边可比：反方向无直接证据，靠反射回退"),
        ("X", "Y", "待核对三角：跨实现无任何担保"),
        ("X", "E", "待核对三角 + 待核对同票组 I2"),
        ("Y", "E", "待核对三角：跨实现无任何担保"),
    ]
    print(f"{'票对':<7}{'计量键结论':<9}{'到站号是否走到':<16}{'排序结果':<10}{'反射':<6}分类")
    for left, right, comment in cases:
        probe = strict.probe(left, right)
        result = (
            f"{'成立 ' + str(probe.lt) if probe.decided else 'TypeError'}"
        )
        print(
            f"{left + '↔' + right:<7}{probe.weight.status:<9}"
            f"{('是' if probe.station_consulted else '否'):<16}"
            f"{result:<10}{('是' if probe.reflected else '否'):<6}"
            f"{probe.classification}  # {comment}"
        )
        print(f"        证据：{probe.weight.source}")
        print(f"        到站号：{probe.station_detail}")
        if probe.note:
            print(f"        备注：{probe.note}")

    print("\n  到站号比较是否真正发生、对放行的影响（按计量键结果分三类）：")
    print("    1) 计量键判等（A/B/C 三对）：元组第一段相等，确实回落至到站号，")
    print("       由到站 10<20<30 固定 A→B→C 的次序，直接支撑 A、B 进入可放行前缀。")
    print("    2) 计量键已分出大小（B↔D、D↔B）：元组在第一段短路，不会走到到站号；")
    print("       先后已由计量键唯一确定（B 先于 D），到站号对放行结论无额外影响。")
    print("    3) 计量键双向 NotImplemented（X↔Y、X↔E、Y↔E）：第一段即抛 TypeError，")
    print("       根本走不到到站号；这正是放行阻断点，下一张票无法确认先后或来源。")

    hr("四、候选先后声明检验（把输入次序隐含的「应先放行」交给 attrs 实测）")
    claim_cases = [
        ("B", "A", "对调次序把 B 车道放最前，隐含 B 先于 A"),
        ("D", "B", "若按车道位置声明 D 先于 B"),
        ("X", "Y", "原始次序隐含 X 先于 Y"),
        ("Y", "X", "对调次序隐含 Y 先于 X"),
    ]
    for earlier, later, comment in claim_cases:
        probe = strict.claim_check(earlier, later)
        print(f"  声明 {earlier} 先于 {later}：【{probe.classification}】 # {comment}")
        print(f"      计量键={probe.weight.status}，实测 {earlier}<{later}="
              f"{probe.lt if probe.decided else 'TypeError'}，{probe.station_detail}")
        print(f"      {probe.note}")

    hr("五、同票归并对照（attrs 原生 == 在两种比较器下的差异）")
    pairs = [("A", "C"), ("X", "E"), ("X", "Y")]
    for left, right in pairs:
        strict_eq = engine.strict.tickets[left] == engine.strict.tickets[right]
        optimistic_eq = (
            engine.optimistic.tickets[left] == engine.optimistic.tickets[right]
        )
        same, why = engine.strict.correct_same_item(left, right)
        print(
            f"  {left}=={right}: 严格比较器={strict_eq}  乐观比较器={optimistic_eq}"
            f"  | 正确归并结论={same}（{why}）"
        )


def print_phenomena(reports: dict) -> None:
    hr("六、两种现象的复现对照")
    strict_runs = [r for r in reports.values() if r.mode == "严格归并"]
    opt_runs = [r for r in reports.values() if r.mode == "乐观归并"]

    print("现象一：轮换分区输入次序后，放行边界上的首张票号随次序漂移")
    mini_first_ticket_demo()
    for report in strict_runs:
        print(
            f"  {report.label}: 供应商序列={' '.join(report.vendor_sequence)}，"
            f"越过安全前缀后的首张放行票={report.vendor_sequence[2]}"
        )
    boundary = {report.vendor_sequence[2] for report in strict_runs}
    print(
        f"  => 边界首票集合 {boundary}：X↔Y 双向 NotImplemented（TypeError），"
        "供应商在竞标时只能保留先输入车道的队首，车道一对调边界票号就翻转；"
        "而前缀内 A、B 由清单证据固定，两次次序完全一致。"
    )

    print("\n现象二：放行顺序看似相同，却少了一张票")
    for report in opt_runs:
        print(
            f"  {report.label}: 放行 {len(report.vendor_sequence)} 张，"
            f"丢弃 {len(report.vendor_dropped)} 张 -> "
            f"{'；'.join(report.vendor_dropped) or '无丢弃'}"
        )
    strict_seq = [report.vendor_sequence for report in strict_runs]
    print(
        "  => 乐观比较器把 NotImplemented 吞成「计量相等」，"
        "attrs 的 __eq__ 的 and 链只剩验货等级，待核对同票组被错误并票；"
        f"严格模式序列长度={[len(s) for s in strict_seq]}，一张不丢。"
    )


def print_budget(engine: DiagnosticEngine) -> None:
    hr("七、供应商比较器调用预算（上限 16000 次）")
    strict_calls = engine.strict.comparator.calls
    opt_calls = engine.optimistic.comparator.calls
    total = strict_calls + opt_calls
    print(f"  严格归并两次输入次序累计跨实现比较：{strict_calls} 次")
    print(f"  乐观归并两次输入次序累计跨实现比较：{opt_calls} 次")
    print(f"  整次诊断合计：{total} 次，预算 {BUDGET} 次，余量 {BUDGET - total} 次")
    assert total <= BUDGET, "比较调用超出预算"


def print_release_verdict(engine: DiagnosticEngine) -> None:
    hr("八、值班放行结论")
    reports = list(_build_reports(engine).values())
    prefixes = {
        tuple(item.representative for item in report.confirmed_prefix)
        for report in reports
    }
    assert len(prefixes) == 1, "不同模式/次序的确认前缀不一致"
    prefix = next(iter(prefixes))
    print(f"  两种输入次序、两种归并模式下都能确认的最长放行前缀：{' '.join(prefix)}")
    print("  每张保留票的完整来源：")
    for item in reports[0].confirmed_prefix:
        print(f"    {item.representative}:")
        for source in item.sources:
            print(f"      · {source}")

    print("\n  两种次序各自的阻断点（前缀之后第一张放不下的票）：")
    seen = set()
    for report in reports:
        if report.mode != "严格归并":
            continue
        blockage = report.blockage
        key = (blockage.head, blockage.against, blockage.classification)
        if key in seen:
            continue
        seen.add(key)
        print(
            f"    {report.label}：队首 {blockage.head} 对 {blockage.against}"
            f" -> 【{blockage.classification}】（{blockage.relation}）"
        )
        print(f"        {blockage.detail}")
    print(
        "\n  分类口径：排序不成立=计量大小已确认却与候选先后矛盾；"
        "同票归并有误=计量相等未确认就并票；比较证据不足=双向 NotImplemented。"
    )
    print(
        "  放行建议：本批只可放行 A（含来源 C）、B 两张；"
        "X/Y/E 必须等 O3 先后证据与 I2 同票核对补齐后才能继续。"
    )


def _build_reports(engine: DiagnosticEngine) -> dict:
    reports = {}
    for subengine in (engine.strict, engine.optimistic):
        for label, lane_order in INPUT_ORDERS.items():
            reports[(subengine.mode, label)] = subengine.run(label, lane_order)
    return reports


def main() -> None:
    engine = DiagnosticEngine()
    print_scenario()
    reports = _build_reports(engine)
    for report in reports.values():
        print_run(report)
    print_probes(engine)
    print_phenomena(reports)
    print_budget(engine)
    print_release_verdict(engine)


if __name__ == "__main__":
    main()
