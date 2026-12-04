"""Render reconciliation CaseResult objects into the Chinese review memo."""

from __future__ import annotations

from typing import Any

from x12.reconcile.mapper import CaseResult, ReturnResult


def _component_line(evidence: dict[str, Any]) -> str:
    vector = evidence.get("component_vector") or []
    if not vector:
        return ""
    slots = []
    for index, value in enumerate(vector, start=1):
        shown = "（明确空位，相邻分隔符之间）" if value == "" else f"`{value}`"
        slots.append(f"成分{index}={shown}")
    serialized = len(vector)
    cited_no = evidence.get("component_no")
    if cited_no and cited_no > serialized:
        slots.append(f"成分{cited_no}=缺席（字节中无该成分位置）")
    else:
        slots.append(
            f"成分{serialized + 1}及以后=缺席（序列化仅 {serialized} 个成分，"
            "段尾无尾部分隔符，与明确空位不同）"
        )
    return "；".join(slots)


def _format_candidate(candidate: dict[str, Any], index: int) -> list[str]:
    lines = [
        f"  - 可行映射 {index}：新版退件位置 → **原发生 #{candidate['original_occurrence']}**"
        f"（匹配依据：{candidate['match_kind']}）",
        f"    - 原字节：`{candidate['original_segment_raw']}`",
        f"    - 新版字节：`{candidate['resend_segment_raw']}`",
    ]
    evidence = candidate.get("evidence") or {}
    original_field = evidence.get("original_field") or {}
    comp_line = _component_line(original_field)
    if comp_line:
        lines.append(f"    - 原字段成分槽：{comp_line}")
    for reason in candidate.get("rationale", []):
        lines.append(f"    - 理由：{reason}")
    return lines


def render_return_section(result: ReturnResult) -> list[str]:
    citation = result.citation
    lines = [
        f"### 退件 `{result.notice_id}`（组 `{result.group}`，到达序 {result.arrival_order}）",
        "",
        "- 退件声明："
        f"段名 `{citation['claim_segment']}`，收件方按其实际收到的 ST 起算的"
        f"新版段次 **#{citation['new_st_ordinal']}**"
        + (
            f"，定位元素 `{citation['element_tag']}`"
            + (f" 第 {citation['component_no']} 成分" if citation.get("component_no") else "")
            if citation.get("element_tag")
            else ""
        )
        + (f"，引文 `{citation['quoted_text']}`" if citation.get("quoted_text") else ""),
    ]

    if result.cited_segment:
        cited = result.cited_segment
        loop_path = cited.get("loop_path") or []
        loop_text = "；schema 循环路径：`" + "/".join(loop_path) + "`" if loop_path else ""
        lines.append(
            f"- 真实物理段（新版 #{cited['st_seq']}，全局段序 {cited['global_index']}）："
            f"`{cited['raw']}`{loop_text}"
        )
        if result.evidence and result.evidence.get("component_vector"):
            lines.append(f"- 成分证据（空位保留）：{_component_line(result.evidence)}")

    if result.conflict:
        conflict = result.conflict
        lines.extend(
            [
                "- **冲突单列**：退件所称段名与真实位置不一致，"
                f"位置 #{conflict.cited_ordinal} 的真实段是 "
                f"`{conflict.actual_segment_id}`（`{conflict.actual_raw}`），"
                f"并非 `{conflict.claimed_segment}`；"
                f"其后下一个同名段在 #{conflict.next_same_name_ordinal}，"
                "按规则**不滑动**到该段，本退件不据此自动归属。",
            ]
        )

    if result.lookalike_ordinals:
        lines.append(
            f"- 同字面 LOOKALIKE 新版段次：{result.lookalike_ordinals}（仅作陷阱证据，"
            "不按字面/路径/段名认身份）"
        )

    if result.candidates:
        lines.append(f"- 可行映射（共 {len(result.candidates)} 个）：")
        for index, candidate in enumerate(
            [
                {
                    "original_occurrence": item.original_occurrence,
                    "original_segment_raw": item.original_segment_raw,
                    "resend_segment_raw": item.resend_segment_raw,
                    "match_kind": item.match_kind,
                    "evidence": item.evidence,
                    "rationale": item.rationale,
                }
                for item in result.candidates
            ],
            start=1,
        ):
            lines.extend(_format_candidate(candidate, index))

    status_text = {
        "mapped_unique": "唯一归属（签署发生号）",
        "ambiguous": "双可行映射（待整组重算）",
        "group_resolved": "整组重算后归属确定",
        "named_anchor_confirmed": "点名原发生锚定并经整组确认",
        "conflict": "段名/位置冲突，单列待核",
        "inserted_segment": "引用的是重发插入段，无原发生身份",
        "unresolved": "无法归属",
        "cited_position_missing": "引用位置在新版中不存在",
    }.get(result.status, result.status)
    attributed = (
        f"原发生 #{result.attributed_occurrence}"
        if result.attributed_occurrence is not None
        else "—"
    )
    lines.append(f"- **结论状态**：`{result.status}`（{status_text}）；最终归属：{attributed}")

    if result.rationale:
        lines.append("- 映射/变更理由链：")
        for reason in result.rationale:
            lines.append(f"  - {reason}")
    lines.append("")
    return lines


def render_markdown(result: CaseResult) -> str:
    lines: list[str] = [
        f"# X12 退件核回报告 · {result.case_id}",
        "",
        f"- 案例目录：`{result.case_dir}`",
        f"- 批准单制度：`{result.approval_regime}`",
        "- 分隔符：原发 "
        f"段 `{result.separators['original']['segment']}` / 元素 "
        f"`{result.separators['original']['element']}` / 成分 "
        f"`{result.separators['original']['component']}`；重发 "
        f"段 `{result.separators['resend']['segment']}` / 元素 "
        f"`{result.separators['resend']['element']}` / 成分 "
        f"`{result.separators['resend']['component']}`",
        "- 身份还原依据：真实物理段序号 + ST 块循环结构 + 批准单签署对应；"
        "不使用当前循环路径或段名作为原身份；普通 `x12.parser.parse` 输出保留为基线，未被替换。",
        "",
        "## 普通 parse 基线（未替换）",
        "",
        "```json",
        _json_dumps(result.ordinary_parse_baseline),
        "```",
        "",
        "## 循环还原佐证（schema parse 路径，不作原身份键）",
        "",
        _render_loop_table("原发 original", result.loop_evidence.get("original_refs", [])),
        "",
        _render_loop_table("重发 resend", result.loop_evidence.get("resend_refs", [])),
        "",
        "> 循环路径由 `x12.parser` 按案例 schema 重建；重发获准“调循环”，"
        "故路径只用于结构佐证，身份认定仍以物理段次 + 批准单签署对应 + 成分证据为准。",
        "",
        "## 逐张退件回看",
        "",
    ]

    for return_result in result.returns:
        lines.extend(render_return_section(return_result))

    lines.append("## 整组归属重算")
    lines.append("")
    for group in result.groups:
        lines.append(f"### 组 `{group.group}` — 状态 `{group.status}`")
        lines.append("")
        lines.append("- 重算前候选域：" + _format_domains(group.before_domains))
        if group.solution and group.solution.assignment:
            assignment = group.solution.assignment
            lines.append(
                "- 重算后唯一归属："
                + ", ".join(
                    f"`{rid}` → 原发生 #{occ}"
                    for rid, occ in sorted(assignment.items(), key=lambda kv: kv[0])
                )
            )
        for note in group.notes:
            lines.append(f"- {note}")
        if group.solution and len(group.solution.solutions) > 1:
            lines.append("- 仍存解：")
            for solution in group.solution.solutions:
                lines.append(
                    "  - "
                    + ", ".join(
                        f"{rid}->#{occ}" for rid, occ in sorted(solution.items())
                    )
                )
        lines.append("")

    lines.append("## 冲突清单（单列，不滑动）")
    lines.append("")
    if not result.conflicts:
        lines.append("- 本案例无段名/真实位置冲突。")
    else:
        for conflict in result.conflicts:
            lines.append(
                f"- `{conflict.return_id}`（组 `{conflict.group}`）：退件称 "
                f"`{conflict.claimed_segment}` @ 新版 #{conflict.cited_ordinal}，"
                f"物理实段为 `{conflict.actual_segment_id}`；"
                f"下一同名段 #{conflict.next_same_name_ordinal} 未被采用。"
            )
    lines.append("")
    return "\n".join(lines)


def _render_loop_table(title: str, refs: list[dict[str, Any]]) -> str:
    if not refs:
        return f"**{title}**：无 REF 段。"
    rows = [f"**{title}**", "", "| ST 段次 | REF 原字节 | schema 循环路径 |", "| --- | --- | --- |"]
    for ref in refs:
        path = "/".join(ref.get("loop_path") or []) or "（未标注）"
        raw = ref["raw"].replace("|", "\\|")
        rows.append(f"| #{ref['st_seq']} | `{raw}` | `{path}` |")
    return "\n".join(rows)


def _format_domains(domains: dict[str, list[int]]) -> str:
    parts = []
    for rid, occurrences in domains.items():
        if occurrences:
            parts.append(f"`{rid}` → " + "、".join(f"原发生#{item}" for item in occurrences))
        else:
            parts.append(f"`{rid}` → （无候选/冲突）")
    return "；".join(parts)


def render_suite_markdown(results: list[CaseResult]) -> str:
    """Render the top-level suite memo covering every case in the batch."""

    lines = [
        "# GSB1109-PERSONAL-59501 · X12 退件柜两次发送核回原字段总报告",
        "",
        "本报告由 `reconcile_returns.py` 基于 `x12/reconcile/` 核对层生成："
        "物理段与成分槽证据来自真实存档字节，普通 `x12.parser.parse` 输出原样保留为基线；"
        "身份认定只依据 ST 内真实物理段次、循环结构与批准单签署对应，"
        "不把当前循环路径或段名当作原身份。",
        "",
        "## 结论速览",
        "",
    ]
    for result in results:
        lines.append(f"### {result.case_id}（批准制度：`{result.approval_regime}`）")
        lines.append("")
        for item in result.returns:
            attributed = (
                f"原发生 #{item.attributed_occurrence}"
                if item.attributed_occurrence is not None
                else "无归属（冲突/插入段/未决）"
            )
            candidate_occurrences = [candidate.original_occurrence for candidate in item.candidates]
            lines.append(
                f"- 退件 `{item.notice_id}`：状态 `{item.status}`；"
                f"候选映射 {candidate_occurrences or '—'}；最终归属 **{attributed}**"
            )
        for conflict in result.conflicts:
            lines.append(
                f"- 冲突 `{conflict.return_id}`：称 `{conflict.claimed_segment}` "
                f"@#{conflict.cited_ordinal}，实段 `{conflict.actual_segment_id}`；"
                f"下一同名段 #{conflict.next_same_name_ordinal} 未滑动采用。"
            )
        lines.append("")
    lines.append("## 分案例详报")
    lines.append("")
    for result in results:
        lines.append(f"- `{result.case_dir}/RECONCILIATION_REPORT.md` — 逐张退件证据链、候选映射与组重算")
        lines.append(f"- `{result.case_dir}/mapping_results.json` — 机器可读完整结果")
    lines.append("")
    return "\n".join(lines)


def _json_dumps(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, indent=2)
