"""Serialize solver reports to JSON and render a human-readable Markdown memo."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict


def write_json(report: Dict[str, Any], path: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=False)
        handle.write("\n")
    return target


def _choice_brief(choices: Dict[str, str]) -> str:
    return "; ".join(f"{key}={value!r}" for key, value in choices.items())


def render_markdown(report: Dict[str, Any]) -> str:
    lines = []
    task_id = report.get("task_id") or "shift-handover"
    status = report.get("status", "unknown")
    summary = report.get("summary", {})

    lines.append(f"# 换班备注起算迁移检查与改写报告 — {task_id}")
    lines.append("")
    status_cn = "有合法方案（已按最小成本改写）" if status == "solved" else "无合法方案（卡住）"
    lines.append(f"- 状态：**{status_cn}** (`{status}`)")
    lines.append(
        f"- 枚举改写方案：{summary.get('assignment_count')} 个；"
        f"合法：{summary.get('legal_assignment_count')} 个；"
        f"最优总成本：{summary.get('best_total_cost')}"
    )
    lines.append(
        f"- 采集器：`{report.get('collector', {}).get('call')}` "
        f"(parsedatetime {report.get('collector', {}).get('version')})"
    )
    lines.append("")

    if status == "solved" and report.get("best_assignment"):
        best = report["best_assignment"]
        lines.append("## 最优改写（全部方案成本比较后的最小合法成本）")
        lines.append("")
        lines.append(f"- 方案：`{best['assignment_id']}`，总成本 `{best['total_cost']}`")
        lines.append(f"- 选择：{_choice_brief(best['choices'])}")
        lines.append("")

    lines.append("## 每条备注：原文 → 改完备注（含新旧位置对应与两回日期/分组核对）")
    lines.append("")
    for note in report.get("notes", []):
        lines.append(f"### 备注 `{note['note_id']}`" + (f" — {note.get('title')}" if note.get("title") else ""))
        lines.append("")
        lines.append(f"- 原起算（old anchor）：`{note['old_anchor']}`")
        lines.append(f"- 新起算（new anchor）：`{note['new_anchor']}`")
        lines.append(f"- 原备注：`{note['original']}`")
        lines.append(f"- 改完备注：`{note['rewritten']}`")
        lines.append(f"- 本条校验：{'通过' if note['legal'] else '不通过'}")
        if note.get("reasons"):
            for reason in note["reasons"]:
                lines.append(f"  - 拒绝原因 `{reason['code']}`：{reason['message']}")
        lines.append("")

        lines.append("位置对应（仅获准位置可改）：")
        lines.append("")
        lines.append("| 出现位置 | 口令组 | 旧区间 | 原文 | 新区间 | 改写文 | 成本 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for edit in note["position_map"]["edits"]:
            lines.append(
                f"| `{edit['occurrence_id']}` | "
                f"{edit.get('passphrase') or '—'} | "
                f"[{edit['old_span'][0]}, {edit['old_span'][1]}) | "
                f"`{edit['old_text']}` | "
                f"[{edit['new_span'][0]}, {edit['new_span'][1]}) | "
                f"`{edit['new_text']}` | {edit['cost']} |"
            )
        lines.append("")

        lines.append("真实解析分组核对（第一次：原文@旧起算；第二次：改写@新起算）：")
        lines.append("")
        lines.append("| # | 原文真实解析 | 原解析时点 | 原文跨度 | 改写真实解析 | 改写解析时点 | 新跨度 | 日期一致 | 分组对应 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for pair in note.get("correspondence", []):
            old_g = pair["original"]
            new_g = pair["rewritten"]
            lines.append(
                f"| {pair['index']} | `{old_g['matched']}` | "
                f"{old_g['resolved']} | `[{old_g['span'][0]}, {old_g['span'][1]})` | "
                f"`{new_g['matched']}` | {new_g['resolved']} | "
                f"`[{new_g['span'][0]}, {new_g['span'][1]})` | "
                f"{'✅' if pair['date_ok'] else '❌'} | "
                f"{'✅' if pair['grouping_ok'] else '❌'} |"
            )
        if not note.get("correspondence"):
            lines.append("| — | （采集器未返回分组） | | | | | | | |")
        lines.append("")

    naive = report.get("naive_independent_plan") or {}
    if naive:
        lines.append("## 逐条省成本但破坏同一口令的诱惑方案（必须排除）")
        lines.append("")
        lines.append(f"- 独立最便宜选择：{_choice_brief(naive.get('choices', {}))}")
        lines.append(f"- 合计成本：`{naive.get('total_cost')}`；整体合法：{naive.get('legal')}")
        if naive.get("warning"):
            lines.append(f"- 警告：{naive['warning']}")
        evaluation = naive.get("evaluation")
        if evaluation:
            for reason in evaluation.get("reasons", []):
                lines.append(f"  - `{reason['code']}`：{reason['message']}")
        lines.append("")

    lines.append("## 全部改写方案成本比较")
    lines.append("")
    lines.append("| 方案 | 选择 | 总成本 | 口令一致 | 合法 | 拒绝代码 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for item in report.get("cost_comparison", []):
        codes = ", ".join(sorted({reason["code"] for reason in item["reasons"]})) or "—"
        choices = "; ".join(
            f"{key}→{value!r}" for key, value in item["choices"].items()
        )
        lines.append(
            f"| `{item['assignment_id']}` | {choices} | {item['total_cost']} | "
            f"{'是' if item['passphrase_ok'] else '否'} | "
            f"{'✅' if item['legal'] else '❌'} | {codes} |"
        )
    lines.append("")

    blockers = report.get("blockers") or []
    if blockers:
        lines.append("## 卡住的实际口令与原文")
        lines.append("")
        for blocker in blockers:
            kind = blocker.get("kind")
            if kind == "passphrase":
                lines.append(
                    f"- 口令组 `{blocker['passphrase_id']}` 的实际口令："
                    f"`{blocker['actual_passphrase']}`"
                )
                for copy in blocker.get("copies", []):
                    lines.append(
                        f"  - 位置 `{copy['occurrence_id']}`（备注 `{copy['note_id']}`，"
                        f"旧区间 {copy['old_span']}）原文：`{copy['note_original']}`"
                    )
                for option in blocker.get("shared_writing_options", []):
                    lines.append(
                        f"  - 共同写法 `{option['writing']!r}`（组成本 {option['group_cost']}）"
                        f"：{'合法' if option['legal'] else '失败'}"
                    )
                    for failure in option.get("failures", []):
                        for reason in failure.get("reasons", []):
                            lines.append(f"    - `{reason['code']}`：{reason['message']}")
            elif kind == "note":
                lines.append(
                    f"- 备注 `{blocker['note_id']}` 无法在获准位置内保持原解析："
                    f"`{blocker['original']}`"
                )
                lines.append(f"  - {blocker.get('message', '')}")
            elif kind == "best_passphrase_consistent_attempt":
                lines.append(
                    f"- 最省的口令一致尝试 `{blocker.get('assignment_id')}` "
                    f"（成本 {blocker.get('total_cost')}，选择 "
                    f"{_choice_brief(blocker.get('choices', {}))}）仍失败："
                )
                for reason in blocker.get("reasons", []):
                    lines.append(f"  - `{reason['code']}`：{reason['message']}")
            else:
                lines.append(f"- {kind}: {blocker.get('message', blocker.get('reasons', ''))}")
        lines.append("")

    lines.append("## 结论")
    lines.append("")
    if status == "solved" and report.get("best_assignment"):
        best = report["best_assignment"]
        rewritten = [note["rewritten"] for note in report.get("notes", [])]
        lines.append(
            "所有合法方案已比较成本，最小成本方案为 "
            f"`{best['assignment_id']}`（总成本 {best['total_cost']}）。"
        )
        for note, text in zip(report.get("notes", []), rewritten):
            lines.append(
                f"- `{note['note_id']}`：`{note['original']}` → `{text}`；"
                f"重读结果与原真实解析一致（{', '.join(g['resolved'] for g in note['original_groups'])}）。"
            )
    else:
        lines.append(
            "不存在满足全部约束的合法改写；请按上面“卡住的实际口令与原文”"
            "补充获准候选或调整起算/口令登记后重跑。"
        )
    lines.append("")
    return "\n".join(lines)


def write_markdown(report: Dict[str, Any], path: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown(report), encoding="utf-8")
    return target
