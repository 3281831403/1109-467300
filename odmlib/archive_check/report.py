"""Human-readable Chinese rendering of :class:`ArchiveReport`."""

from __future__ import annotations

from typing import Any

from .checker import (
    STATUS_NOT_REQUIRED,
    STATUS_PENDING,
    STATUS_REQUIRED,
    STATUS_REJECTED,
    ArchiveReport,
)

_STATUS_GLYPH = {
    STATUS_REQUIRED: "【需交】",
    STATUS_PENDING: "【只待输入】",
    STATUS_NOT_REQUIRED: "【确定不需】",
    STATUS_REJECTED: "【拒绝】",
}


def _format_cell_check(check: dict[str, Any]) -> str:
    value = check.get("value")
    if check.get("state") == "absent":
        shown = "<未读到>"
    elif check.get("state") == "null":
        shown = "<null>"
    elif value == "":
        shown = "<空字符串>"
    else:
        shown = repr(value)
    return f"{check['field']}={shown}[{check['state']}→{check['result']}]"


def _format_used_row(row: dict[str, Any], indent: str = "      ") -> list[str]:
    lines = [
        f"{indent}原行 visit={row['visit_oid']} form={row['form_oid']} "
        f"repeat={row['repeat_key']} 实例结论={row['instance_result']} "
        f"来源={','.join(row.get('sources', [])) or '?'}"
    ]
    for check in row.get("field_checks", []):
        lines.append(f"{indent}  · {_format_cell_check(check)}")
    for original in row.get("original_rows", []):
        values = original.get("values", {})
        lines.append(
            f"{indent}  · 原始记录 {original.get('source_id')} "
            f"提供列 {original.get('columns')}: {_compact_raw(values)}"
        )
    return lines


def _compact_raw(values: dict[str, Any]) -> str:
    parts = []
    for key, raw in values.items():
        if isinstance(raw, dict):
            if raw.get("is_null") and str(raw["is_null"]).lower() == "yes":
                parts.append(f"{key}=<IsNull:Yes>")
            elif raw.get("value") is None:
                parts.append(f"{key}=<无值>")
            else:
                parts.append(f"{key}={raw['value']!r}")
        else:
            parts.append(f"{key}={raw!r}")
    return "{" + ", ".join(parts) + "}"


def render_text(report: ArchiveReport) -> str:
    lines: list[str] = []
    lines.append("试验档案交齐核查报告")
    lines.append("=" * 72)
    lines.append(f"目录: {report.catalog_oid}" + (f"（{report.catalog_name}）" if report.catalog_name else ""))
    if report.template_info.get("path"):
        lines.append(
            f"模板: {report.template_info['path']} "
            f"study={report.template_info.get('study_oid')} mdv={report.template_info.get('mdv_oid')}"
        )
    if report.record_sources:
        lines.append("手工记录（按补单顺序）: " + ", ".join(s["source_id"] for s in report.record_sources))
    if report.receipts.get("received_locations") or report.receipts.get("received_attachments"):
        lines.append(
            "收件台账: 位置 "
            + ", ".join(report.receipts.get("received_locations", []))
            + (f"；附件 {', '.join(report.receipts.get('received_attachments', []))}"
               if report.receipts.get("received_attachments") else "")
        )
    summary = report.summary
    lines.append(
        "汇总: 需交 {required}（其中已收到 {received_required}，未齐 {missing}）；"
        "只待输入 {pending_input}；确定不需 {not_required}；拒绝 {rejected}".format(**summary)
    )
    if report.graph.get("cycles"):
        lines.append("依赖环: " + "；".join(" <-> ".join(cycle) for cycle in report.graph["cycles"]))
    lines.append("")

    for visit in report.visits:
        lines.append(f"■ 访视 {visit['visit_oid']}")
        for verdict in visit["verdicts"]:
            glyph = _STATUS_GLYPH.get(verdict["status"], verdict["status"])
            title = f" {verdict['title']}" if verdict.get("title") else ""
            lines.append(
                f"  {glyph} {verdict['attachment_id']}{title}  位置={verdict['location']}"
            )
            if verdict.get("reason_label_zh"):
                lines.append(f"    判定依据: {verdict['reason_label_zh']}（{verdict['reason']}）")
            if verdict["status"] == STATUS_REQUIRED:
                if verdict.get("received"):
                    lines.append("    收件状态: 已收到，该附件已交齐")
                else:
                    lines.append("    收件状态: 未收到 → 未齐项")
            elif verdict["status"] == STATUS_PENDING:
                lines.append("    收件状态: 尚不能判定是否需要，等待输入")
            elif verdict["status"] == STATUS_NOT_REQUIRED:
                lines.append("    收件状态: 规则确定不要求该附件")
            elif verdict["status"] == STATUS_REJECTED:
                for error in verdict.get("errors", []):
                    lines.append(f"    拒绝原因 [{error['code']}]: {error['message']}")

            for trace in verdict.get("traces", []):
                role_zh = {"positive": "正向规则", "exception": "豁免条件"}.get(trace["role"], trace["role"])
                participation = "" if trace.get("participates", True) else "（已豁免，不参与最终判定）"
                lines.append(
                    f"    · {role_zh} {trace['rule_oid']} "
                    f"context={trace['context']['visit_oid']}/{trace['context']['form_oid']}"
                    + (f"/repeat={trace['context']['repeat_key']}" if trace["context"].get("repeat_key") else "")
                    + f" 聚合={trace['aggregate']} 结果={trace['status']}{participation}"
                )
                for row in trace.get("used_rows", []):
                    lines.extend(_format_used_row(row))
                for blocker in trace.get("blockers", []):
                    lines.append(f"      ⏳ 待定: {blocker.get('message', blocker.get('code'))}")

            for dep in verdict.get("dependencies", []):
                if dep.get("status"):
                    lines.append(
                        f"    目录依赖: {dep['attachment_id']} -> {dep['status']} ({dep.get('reason')})"
                    )
            if verdict["status"] == STATUS_REJECTED and not verdict.get("traces"):
                pass
            lines.append("")

    if report.missing_items:
        lines.append("未齐项清单:")
        for item in report.missing_items:
            lines.append(
                f"  - [{item['visit_oid']}] {item['attachment_id']} "
                f"{item['location']}（规则 {', '.join(item['rule_oids'])} 为真但未收到）"
            )
        lines.append("")
    if report.pending_items:
        lines.append("只待输入清单:")
        for item in report.pending_items:
            blocker_text = "; ".join(b.get("message", b.get("code", "")) for b in item["blockers"][:4])
            lines.append(f"  - [{item['visit_oid']}] {item['attachment_id']} {item['location']} :: {blocker_text}")
        lines.append("")
    if report.rejected_items:
        lines.append("被拒绝的规则/附件（环或未受支持，不影响独立附件）:")
        for item in report.rejected_items:
            codes = ", ".join(e["code"] for e in item["errors"])
            lines.append(f"  - {item['attachment_id']} {item['location']} [{codes}]")
        lines.append("")
    return "\n".join(lines)
