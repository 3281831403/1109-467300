"""Tabular and Markdown rendering for the collection audit reconstruction.

The renderer turns a :class:`~audit.engine.Reconstruction` into queryable
ledgers without touching the source ODM:

* ``finding_rows`` - one row per audited form/field carrying both the
  as-entered and the current-preview judgment and the definition/action
  evidence behind each judgment;
* ``unprovable_rows`` - forms whose display cannot be proven for an actual
  visit occurrence;
* ``unprovable_publication_rows`` - one row per published ODM record for each
  unprovable occurrence, mapping the record to the actual visit and the
  condition result;
* ``published_state_rows`` - the replayed ODM record chain.
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from audit.engine import (
    DisplayStatus,
    Reconstruction,
)

FINDING_COLUMNS = [
    "subject_key",
    "study_event_oid",
    "study_event_repeat_key",
    "scope",
    "form_oid",
    "form_repeat_key",
    "item_group_oid",
    "item_oid",
    "condition_oid",
    "condition_expression",
    "controller_item_oid",
    "as_entered_controller_value",
    "as_entered_status",
    "as_entered_evaluated_at",
    "as_entered_reference_file",
    "current_controller_value",
    "current_status",
    "form_ever_present",
    "form_currently_present",
    "evidence_summary",
]

UNPROVABLE_COLUMNS = [
    "subject_key",
    "study_event_oid",
    "study_event_repeat_key",
    "form_oid",
    "form_repeat_key",
    "condition_oid",
    "condition_expression",
    "reason",
]

PUBLICATION_COLUMNS = [
    "subject_key",
    "study_event_oid",
    "study_event_repeat_key",
    "form_oid",
    "form_repeat_key",
    "file_oid",
    "creation_datetime",
    "condition_result",
    "status",
]

PUBLISHED_STATE_COLUMNS = [
    "file_oid",
    "prior_file_oid",
    "file_type",
    "creation_datetime",
    "as_of_datetime",
    "transaction_count",
]


def _evidence_summary(finding: Any) -> str:
    parts = []
    for evidence in finding.evidence:
        stamp = f"@{evidence.timestamp} " if evidence.timestamp else ""
        ref = f"[{evidence.ref}] " if evidence.ref else ""
        parts.append(f"{evidence.kind}: {stamp}{ref}{evidence.detail}")
    return " | ".join(parts)


def finding_rows(reconstruction: Reconstruction) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for finding in reconstruction.findings:
        rows.append(
            {
                "subject_key": finding.subject_key,
                "study_event_oid": finding.study_event_oid,
                "study_event_repeat_key": finding.study_event_repeat_key or "",
                "scope": finding.scope,
                "form_oid": finding.form_oid,
                "form_repeat_key": finding.form_repeat_key or "",
                "item_group_oid": finding.item_group_oid or "",
                "item_oid": finding.item_oid or "",
                "condition_oid": finding.condition_oid or "",
                "condition_expression": finding.condition_expression or "",
                "controller_item_oid": finding.controller_item_oid or "",
                "as_entered_controller_value": finding.as_entered_controller_value or "",
                "as_entered_status": finding.as_entered_status.value,
                "as_entered_evaluated_at": finding.as_entered_evaluated_at or "",
                "as_entered_reference_file": finding.as_entered_reference_file or "",
                "current_controller_value": finding.current_controller_value or "",
                "current_status": finding.current_status.value,
                "form_ever_present": str(finding.form_ever_present).lower(),
                "form_currently_present": str(finding.form_currently_present).lower(),
                "evidence_summary": _evidence_summary(finding),
            }
        )
    return rows


def unprovable_rows(reconstruction: Reconstruction) -> list[dict[str, Any]]:
    return [
        {
            "subject_key": row.subject_key,
            "study_event_oid": row.study_event_oid,
            "study_event_repeat_key": row.study_event_repeat_key or "",
            "form_oid": row.form_oid,
            "form_repeat_key": row.form_repeat_key or "",
            "condition_oid": row.condition_oid or "",
            "condition_expression": row.condition_expression or "",
            "reason": row.reason,
        }
        for row in reconstruction.unprovable_rows
    ]


def unprovable_publication_rows(reconstruction: Reconstruction) -> list[dict[str, Any]]:
    """One long-format row per (unprovable occurrence, published ODM record)."""
    rows: list[dict[str, Any]] = []
    for row in reconstruction.unprovable_rows:
        for result in row.published_state_results:
            rows.append(
                {
                    "subject_key": row.subject_key,
                    "study_event_oid": row.study_event_oid,
                    "study_event_repeat_key": row.study_event_repeat_key or "",
                    "form_oid": row.form_oid,
                    "form_repeat_key": row.form_repeat_key or "",
                    "file_oid": result["file_oid"],
                    "creation_datetime": result["creation_datetime"] or "",
                    "condition_result": ""
                    if result["condition_result"] is None
                    else str(result["condition_result"]).lower(),
                    "status": result["status"],
                }
            )
    return rows


def published_state_rows(reconstruction: Reconstruction) -> list[dict[str, Any]]:
    return [
        {
            "file_oid": state.file_oid,
            "prior_file_oid": state.prior_file_oid or "",
            "file_type": state.file_type or "",
            "creation_datetime": state.creation_datetime or "",
            "as_of_datetime": state.as_of_datetime or "",
            "transaction_count": state.transaction_count,
        }
        for state in reconstruction.published_states
    ]


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def write_csv_bundle(reconstruction: Reconstruction, output_dir: str | Path) -> list[Path]:
    """Write the four ledgers as UTF-8 CSV files and return their paths."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    bundles = [
        ("collection_audit_findings.csv", FINDING_COLUMNS, finding_rows(reconstruction)),
        ("collection_audit_unprovable.csv", UNPROVABLE_COLUMNS, unprovable_rows(reconstruction)),
        (
            "collection_audit_unprovable_by_publication.csv",
            PUBLICATION_COLUMNS,
            unprovable_publication_rows(reconstruction),
        ),
        (
            "collection_audit_published_states.csv",
            PUBLISHED_STATE_COLUMNS,
            published_state_rows(reconstruction),
        ),
    ]
    paths = []
    for filename, columns, rows in bundles:
        path = directory / filename
        _write_csv(path, columns, rows)
        paths.append(path)
    return paths


_STATUS_LABEL = {
    DisplayStatus.DISPLAYABLE: "可填(displayable)",
    DisplayStatus.HIDDEN: "不显示(hidden)",
    DisplayStatus.UNPROVABLE: "无法证明(unprovable)",
}


def render_markdown(reconstruction: Reconstruction) -> str:
    """Human-readable Chinese audit ledger in Markdown."""
    lines: list[str] = []
    lines.append("# 合成研究采集稽核底账")
    lines.append("")
    lines.append("## 发布记录链（按 PriorFileOID / 时间回放）")
    lines.append("")
    lines.append("| FileOID | PriorFileOID | 类型 | CreationDateTime | 事务数 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for state in reconstruction.published_states:
        lines.append(
            f"| {state.file_oid} | {state.prior_file_oid or ''} | "
            f"{state.file_type or ''} | {state.creation_datetime or ''} | "
            f"{state.transaction_count} |"
        )
    lines.append("")
    lines.append("## 双视角稽核明细（当时能填 / 补更后再打开）")
    lines.append("")
    lines.append(
        "| 访视(重复键) | 层级 | 表/栏 | 条件 | 当时控制值 | 当时判定 | 参照时点(文件) | "
        "当前控制值 | 当前预览 | 表曾存在 | 表现存 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for finding in reconstruction.findings:
        target = (
            f"{finding.form_oid}#{finding.form_repeat_key or ''}/"
            f"{finding.item_oid or ''}".rstrip("/")
        )
        lines.append(
            f"| {finding.study_event_oid}#{finding.study_event_repeat_key or ''} | "
            f"{finding.scope} | {target} | {finding.condition_oid or '无条件'} | "
            f"{finding.as_entered_controller_value or ''} | "
            f"{_STATUS_LABEL[finding.as_entered_status]} | "
            f"{finding.as_entered_evaluated_at or ''} ({finding.as_entered_reference_file or ''}) | "
            f"{finding.current_controller_value or ''} | "
            f"{_STATUS_LABEL[finding.current_status]} | "
            f"{finding.form_ever_present} | {finding.form_currently_present} |"
        )
    lines.append("")
    lines.append("## 无法证明是否显示过的表（不允许凭空出现）")
    lines.append("")
    if not reconstruction.unprovable_rows:
        lines.append("无。")
    for row in reconstruction.unprovable_rows:
        lines.append(
            f"### {row.study_event_oid}#{row.study_event_repeat_key or ''} / "
            f"{row.form_oid}#{row.form_repeat_key or ''}"
        )
        lines.append("")
        lines.append(f"- 条件：{row.condition_oid or '无'} {row.condition_expression or ''}")
        lines.append(f"- 结论：{row.reason}")
        lines.append("- 每个已发布状态对本次实际访视的回算：")
        lines.append("")
        lines.append("| FileOID | CreationDateTime | 条件结果 | 判定 |")
        lines.append("| --- | --- | --- | --- |")
        for result in row.published_state_results:
            condition_result = (
                "无法证明" if result["condition_result"] is None
                else str(result["condition_result"]).lower()
            )
            lines.append(
                f"| {result['file_oid']} | {result['creation_datetime'] or ''} | "
                f"{condition_result} | {_STATUS_LABEL[DisplayStatus(result['status'])]} |"
            )
        lines.append("")
    lines.append("## 异常（无落点的 Update/Context 等）")
    lines.append("")
    if reconstruction.anomalies:
        lines.extend(f"- {anomaly}" for anomaly in reconstruction.anomalies)
    else:
        lines.append("无。")
    lines.append("")
    return "\n".join(lines)
