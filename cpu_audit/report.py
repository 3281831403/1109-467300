"""把核账结果转成可直接读的中文台账文本。"""

from fractions import Fraction

from .model import Range


def fmt(value):
    """有理数 -> 紧凑十进制（能整除就显示小数，否则保留分数）。"""
    if not isinstance(value, Fraction):
        value = Fraction(str(value))
    if value.denominator == 1:
        return str(value.numerator)
    decimal = float(value)
    if Fraction(str(decimal)) == value:
        return str(decimal)
    return f"{value.numerator}/{value.denominator}"


def fmt_range(rng):
    if isinstance(rng, Range):
        low, high = rng.low, rng.high
    else:
        low, high = rng
    if low == high:
        return fmt(low)
    return f"[{fmt(low)}, {fmt(high)}]"


def _proc_label(proc):
    base = f"pid={proc.pid}/启动={fmt(proc.start_time)}"
    if proc.name:
        base = f"{proc.name}（{base}）"
    return base


def render_ledger(audit, title="班组 CPU 账"):
    ledger = audit.ledger()
    lines = [f"== {title} =="]
    lines.append("")
    lines.append("班组合计（可实现共同情况下的可证明范围，单位 CPU 秒）：")
    for team, rng in sorted(ledger["teams"].items()):
        tag = "  已确知" if rng.exact else "  仅区间"
        lines.append(f"  班 {team}: {fmt_range(rng)}{tag}")

    lines.append("")
    lines.append("单项账（进程化身 × 班组）：")
    for item in ledger["items"]:
        proc = item["process"]
        lines.append(f"  {_proc_label(proc)}")
        for team, rng in sorted(item["per_team"].items()):
            tag = "已确知" if rng.exact else "不确定"
            lines.append(f"    班 {team}: {fmt_range(rng)}  ({tag})")
        unobserved = item["unobserved"]
        if unobserved.high > 0:
            lines.append(
                "    末轮之后无退出证据，未观测部分仅可证明上界: "
                f"{fmt_range(unobserved)}"
            )
    return "\n".join(lines)


def render_witnesses(audit, w):
    lines = [
        f"== {w['label']} 的两套可实现分配 ==",
        f"下界 {fmt(w['low'])} / 上界 {fmt(w['high'])}",
    ]
    for label, key in (("取下界时", "min_allocation"), ("取上界时", "max_allocation")):
        lines.append(f"  {label}：")
        for (pid, start, cell_idx), amount in sorted(
            w[key].items(), key=lambda kv: (kv[0][2], kv[0][0])
        ):
            left, right = audit.cells[cell_idx]
            owner = audit._ownership[(pid, start, cell_idx)]
            lines.append(
                f"    t={fmt(left)}..{fmt(right)} pid={pid} "
                f"(归属班 {owner}): {fmt(amount)}"
            )
    return "\n".join(lines)


def render_diff(before, after, title="补证据前后实际更改的账"):
    """只列出范围真正变化的单项；班组合计不变也要显式说明。"""
    old = {i["key"]: i for i in before.ledger()["items"]}
    new = {i["key"]: i for i in after.ledger()["items"]}
    lines = [f"== {title} =="]
    changed = False
    for key, new_item in new.items():
        old_item = old.get(key)
        proc = new_item["process"]
        for team, rng in sorted(new_item["per_team"].items()):
            old_rng = old_item["per_team"].get(team) if old_item else None
            if old_rng is None or (old_rng.low, old_rng.high) != (rng.low, rng.high):
                changed = True
                before_txt = "无此账" if old_rng is None else fmt_range(old_rng)
                lines.append(
                    f"  {_proc_label(proc)} 班 {team}: {before_txt} -> {fmt_range(rng)}"
                )
    if not changed:
        lines.append("  单项范围均未变化。")
    old_teams = before.ledger()["teams"]
    for team, rng in sorted(after.ledger()["teams"].items()):
        old_rng = old_teams[team]
        state = (
            "不变（合计本就确知）"
            if (old_rng.low, old_rng.high) == (rng.low, rng.high)
            else "变化"
        )
        lines.append(f"  班 {team} 合计 {fmt_range(rng)}：{state}")
    return "\n".join(lines)
