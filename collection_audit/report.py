"""Build and render the three-list audit report (JSON + Chinese Markdown)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .classify import (
    CATEGORY_BEFORE,
    CATEGORY_EFFECTIVE,
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    CATEGORY_PENDING,
    CATEGORY_WITHDRAWN,
    Classification,
)
from .dates import iso_now

PRECISION_CN = {"day": "精确到日", "month": "只到年月", "year": "只到年份"}


def _deposit_label(deposit_ms: Any) -> str:
    if isinstance(deposit_ms, (int, float)):
        return datetime.fromtimestamp(deposit_ms / 1000, tz=timezone.utc).isoformat()
    return "deposit 时间未提供"


def _revision_detail(
    previous_evidence: list[dict[str, Any]],
    current_evidence: list[dict[str, Any]],
) -> str:
    """Describe field-level date revisions between two report versions."""

    previous_by_form = {item["form"]: item for item in previous_evidence}
    current_by_form = {item["form"]: item for item in current_evidence}
    changes: list[str] = []
    for form, current in current_by_form.items():
        prior = previous_by_form.get(form)
        form_cn = "在线版" if form == "online" else "印版"
        if prior is None:
            changes.append(
                f"{form_cn}新增日期表达 {current['raw_expression']}"
                f"（依据 {_deposit_label(current.get('deposited_ms'))} 的应答 "
                f"`{current.get('source', '')}`）"
            )
        elif prior.get("raw_expression") != current.get("raw_expression"):
            changes.append(
                f"{form_cn}日期由 {prior['raw_expression']} 修订为 "
                f"{current['raw_expression']}（新版本 deposit "
                f"{_deposit_label(current.get('deposited_ms'))}，来源 "
                f"`{current.get('source', '')}`）"
            )
    return "；".join(changes)


CATEGORY_TITLES = {
    CATEGORY_EFFECTIVE: "一、必在生效日当天或以后（生效名单）",
    CATEGORY_BEFORE: "二、必在生效日前（日前名单）",
    CATEGORY_PENDING: "三、现有日期还不能判断（待核名单）",
}


def build_report(
    *,
    label: str,
    title: str,
    effective_date: str,
    classifications: list[Classification],
    input_paths: list[str],
    source_count: int,
    errors: list[str],
    report_date: str | None = None,
    previous_report: dict[str, Any] | None = None,
    dataset_note: str | None = None,
) -> dict[str, Any]:
    """Assemble the machine-readable report structure."""

    grouped: dict[str, list[Classification]] = {
        category: [] for category in (*CATEGORY_ORDER, CATEGORY_WITHDRAWN)
    }
    for classification in classifications:
        grouped[classification.category].append(classification)

    for category in grouped:
        grouped[category].sort(key=lambda item: (item.doi, item.title))

    report: dict[str, Any] = {
        "report_kind": "collection-first-publication-effective-date-audit",
        "schema_version": 1,
        "label": label,
        "title": title,
        "report_date": report_date or iso_now()[:10],
        "generated_at": iso_now(),
        "effective_date": effective_date,
        "effective_side_rule": (
            "政策生效日当天计入生效一侧；同一作品 online/print 两类都声明时"
            "取更早一次首发；年月表示整月内有一天，年份表示全年内有一天。"
        ),
        "version_rule": (
            "同一 DOI 的多份保存应答按 Crossref message.deposited 时间"
            "（deposited.timestamp 毫秒，缺省回退 date-time）排序，较新 deposit "
            "的日期修订原证据；局部 select 应答未请求在线/印版日期时沿用原证据；"
            "明确声明撤回的作品移出三类名单并单列备查。"
        ),
        "inputs": [str(path) for path in input_paths],
        "saved_response_file_count": source_count,
        "counts": {
            "effective_on_or_after": len(grouped[CATEGORY_EFFECTIVE]),
            "before_effective": len(grouped[CATEGORY_BEFORE]),
            "undetermined": len(grouped[CATEGORY_PENDING]),
            "withdrawn_removed": len(grouped[CATEGORY_WITHDRAWN]),
            "total_in_three_lists": sum(
                len(grouped[category]) for category in CATEGORY_ORDER
            ),
        },
        "lists": {
            CATEGORY_EFFECTIVE: [
                item.to_entry() for item in grouped[CATEGORY_EFFECTIVE]
            ],
            CATEGORY_BEFORE: [item.to_entry() for item in grouped[CATEGORY_BEFORE]],
            CATEGORY_PENDING: [item.to_entry() for item in grouped[CATEGORY_PENDING]],
        },
        "withdrawn": [item.to_entry() for item in grouped[CATEGORY_WITHDRAWN]],
        "ingest_errors": list(errors),
    }

    if dataset_note:
        report["dataset_note"] = dataset_note

    if previous_report is not None:
        report["previous_report"] = {
            "label": previous_report.get("label"),
            "title": previous_report.get("title"),
            "report_date": previous_report.get("report_date"),
            "counts": previous_report.get("counts"),
            "json_path": previous_report.get("_path"),
        }
        report["carry_forward"] = _carry_forward(previous_report, report)

    return report


def _carry_forward(
    previous: dict[str, Any], current: dict[str, Any]
) -> list[dict[str, Any]]:
    """Preserve the previous report's status per DOI for traceability."""

    previous_entries: dict[str, dict[str, Any]] = {}
    for category in CATEGORY_ORDER:
        for entry in previous.get("lists", {}).get(category, []):
            previous_entries[entry["doi"]] = {
                "previous_category": category,
                "previous_category_label": CATEGORY_LABELS[category],
                "previous_basis": entry.get("decision_basis"),
                "previous_date_evidence": entry.get("date_evidence", []),
            }

    current_by_doi = {
        entry["doi"]: entry
        for category in CATEGORY_ORDER
        for entry in current["lists"][category]
    }
    carried: list[dict[str, Any]] = []
    for doi, prior in previous_entries.items():
        now_entry = current_by_doi.get(doi)
        if now_entry is None:
            withdrawn = next(
                (item for item in current.get("withdrawn", []) if item["doi"] == doi),
                None,
            )
            if withdrawn is not None:
                carried.append(
                    {
                        "doi": doi,
                        "title": withdrawn.get("title"),
                        **prior,
                        "current_category": CATEGORY_WITHDRAWN,
                        "current_category_label": CATEGORY_LABELS[CATEGORY_WITHDRAWN],
                        "change_note": "新版本明确声明撤回，移出三类名单。",
                    }
                )
            continue
        if now_entry["category"] != prior["previous_category"]:
            current_evidence = now_entry.get("date_evidence", [])
            carried.append(
                {
                    "doi": doi,
                    "title": now_entry.get("title"),
                    **prior,
                    "current_category": now_entry["category"],
                    "current_category_label": now_entry["category_label"],
                    "current_basis": now_entry.get("decision_basis"),
                    "current_date_evidence": current_evidence,
                    "revision_detail": _revision_detail(
                        prior["previous_date_evidence"], current_evidence
                    ),
                    "change_note": (
                        "保留上一报告的原判定状态与原日期表达供回查；"
                        "本报告依据更新的 deposit 应答重新判定。"
                    ),
                }
            )
    return carried


def render_markdown(report: dict[str, Any]) -> str:
    """Render the report dict as a Chinese Markdown document."""

    lines: list[str] = []
    lines.append(f"# {report['title']}")
    lines.append("")
    lines.append(
        f"- 报告标签：`{report['label']}`　报告日期：{report['report_date']}　"
        f"生成时间：{report['generated_at']}"
    )
    lines.append(
        f"- 政策生效日：**{report['effective_date']}**（生效当天计入生效一侧）"
    )
    lines.append(
        f"- 核对依据：{report['saved_response_file_count']} 份保存的 Crossref "
        f"`works` 应答；输入：" + "、".join(f"`{path}`" for path in report["inputs"])
    )
    lines.append("")
    lines.append("## 总数")
    lines.append("")
    counts = report["counts"]
    lines.append(f"- 必在生效日当天或以后：**{counts['effective_on_or_after']}** 条")
    lines.append(f"- 必在生效日前：**{counts['before_effective']}** 条")
    lines.append(f"- 现有日期还不能判断（待核）：**{counts['undetermined']}** 条")
    lines.append(f"- 三类名单合计：**{counts['total_in_three_lists']}** 条")
    if counts["withdrawn_removed"]:
        lines.append(
            f"- 明确声明撤回、移出名单并单列：**{counts['withdrawn_removed']}** 条"
        )
    lines.append("")
    lines.append(
        "> 判定口径：online 与 print 两类版型同时声明时取更早一次首发；"
        "日期只到年月表示该整月中某一天（区间首日~末日），只到年份表示全年中某一天；"
        "未声明的版型不作为另一次首发。版本以 Crossref `deposited` 时间比对；"
        "局部 `select` 应答未请求日期时沿用原证据。"
    )
    lines.append("")

    for category in CATEGORY_ORDER:
        entries = report["lists"][category]
        lines.append(f"## {CATEGORY_TITLES[category]}（{len(entries)}）")
        lines.append("")
        if not entries:
            lines.append("_本类暂无记录。_")
            lines.append("")
            continue
        for index, entry in enumerate(entries, start=1):
            title = entry.get("title") or ""
            if isinstance(title, list):
                title = "；".join(str(part) for part in title)
            lines.append(f"### {index}. {entry['doi']}　{title}")
            lines.append("")
            lines.append(f"- 判定：{entry['category_label']}")
            if entry.get("first_publication_interval"):
                interval = entry["first_publication_interval"]
                lines.append(
                    f"- 第一次可见出版的可能区间："
                    f"{interval['earliest_possible']} ~ {interval['latest_possible']}"
                )
            evidence = entry.get("date_evidence", [])
            if evidence:
                expr_bits = []
                for item in evidence:
                    form_cn = (
                        "在线版 online" if item["form"] == "online" else "印版 print"
                    )
                    inherited = (
                        "（select 未请求该日期，沿用原证据）"
                        if item.get("inherited_from_prior_evidence")
                        else ""
                    )
                    expr_bits.append(
                        f"{form_cn} 原日期表达 `{item['raw_expression']}`"
                        f"（{PRECISION_CN.get(item['precision'], item['precision'])}，"
                        f"区间 {item['interval_start']}~"
                        f"{item['interval_end']}，来源 `{item['source']}`）{inherited}"
                    )
                lines.append("- 支持判定的原日期表达：")
                for bit in expr_bits:
                    lines.append(f"  - {bit}")
            lines.append(f"- 判定依据：{entry['decision_basis']}")
            lines.append("")

    if report.get("withdrawn"):
        lines.append(f"## 附：已明确声明撤回（{len(report['withdrawn'])}）")
        lines.append("")
        for entry in report["withdrawn"]:
            lines.append(f"- `{entry['doi']}`　{entry.get('title', '')}")
            withdrawal = entry.get("withdrawal") or {}
            lines.append(
                f"  - 撤回声明：{withdrawal.get('statement', '')}；"
                f"来源 `{withdrawal.get('source', '')}`"
                + (
                    f"；原因：{withdrawal.get('reason')}"
                    if withdrawal.get("reason")
                    else ""
                )
            )
            if entry.get("date_evidence"):
                raws = "、".join(
                    f"{item['form']} `{item['raw_expression']}`"
                    for item in entry["date_evidence"]
                )
                lines.append(f"  - 撤回前在档原日期表达：{raws}")
        lines.append("")

    if report.get("carry_forward"):
        lines.append("## 版本回查：与上一报告的状态对照")
        lines.append("")
        previous = report.get("previous_report") or {}
        lines.append(
            f"上一报告：`{previous.get('json_path') or previous.get('label')}`"
            f"（{previous.get('report_date')}，"
            f"计数 {json.dumps(previous.get('counts', {}), ensure_ascii=False)}）。"
            "上一报告中的待核状态原样保留如下，供回查；本报告仅依据更新应答调整："
        )
        lines.append("")
        for carried in report["carry_forward"]:
            lines.append(f"- `{carried['doi']}`")
            lines.append(
                f"  - 上一报告状态：**{carried['previous_category_label']}**；"
                f"原判定依据：{carried.get('previous_basis', '')}"
            )
            prev_exprs = "、".join(
                f"{item['form']} `{item['raw_expression']}`"
                for item in carried.get("previous_date_evidence", [])
            )
            if prev_exprs:
                lines.append(f"  - 上一报告原日期表达：{prev_exprs}")
            lines.append(
                f"  - 本报告状态：**{carried['current_category_label']}**；"
                f"{carried.get('change_note', '')}"
            )
            if carried.get("revision_detail"):
                lines.append(f"  - 版本修订明细：{carried['revision_detail']}")
            cur_exprs = "、".join(
                f"{item['form']} `{item['raw_expression']}`"
                for item in carried.get("current_date_evidence", [])
            )
            if cur_exprs:
                lines.append(f"  - 本报告采用的原日期表达：{cur_exprs}")
        lines.append("")

    if report.get("ingest_errors"):
        lines.append("##  ingest 提示")
        lines.append("")
        for error in report["ingest_errors"]:
            lines.append(f"- {error}")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        "本报告由 `collection_audit` 依据保存的 Crossref `works` 应答离线生成，"
        "不发起网络请求。"
    )
    lines.append("")
    return "\n".join(lines)


def write_report(
    report: dict[str, Any], out_json: str | Path, out_md: str | Path
) -> tuple[Path, Path]:
    out_json = Path(out_json)
    out_md = Path(out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    out_md.write_text(render_markdown(report), encoding="utf-8")
    return out_json, out_md


def load_previous_report(path: str | Path | None) -> dict[str, Any] | None:
    if not path:
        return None
    previous_path = Path(path)
    if not previous_path.is_file():
        raise FileNotFoundError(f"previous report not found: {previous_path}")
    data = json.loads(previous_path.read_text(encoding="utf-8"))
    data["_path"] = str(previous_path)
    return data
