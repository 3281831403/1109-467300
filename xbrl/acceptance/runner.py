"""End-to-end runner: build the dual-caliber acceptance report and artifacts."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xbrl.acceptance.engine import EvaluationResult, evaluate_document
from xbrl.acceptance.extractor import extract_ixbrl_file, extract_xbrl_file
from xbrl.acceptance.handoff import HandoffCatalog, load_handoff, load_json
from xbrl.acceptance.ledger import SubmissionLedger, add_historical_signoffs, apply_correction, issue_round1_receipts
from xbrl.acceptance.model import dumps_json

TASK_ID = "GSB1109-PERSONAL-59434"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE_DIR = REPO_ROOT / "tests" / "data" / "acceptance"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "acceptance-output"

ROUND1_ISSUED_AT = "2026-12-04T09:30:00Z"
CORRECTION_ISSUED_AT = "2026-12-04T11:00:00Z"

SOURCE_SPECS = (
    ("xbrl", "xbrl/report-ordinary.xml", "gsb59434-xbrl"),
    ("ixbrl", "ixbrl/report-inline.html", "gsb59434-ixbrl"),
)


@dataclass
class ReportBundle:
    report: dict[str, Any]
    ledger: SubmissionLedger
    results: dict[str, dict[str, EvaluationResult]]
    plans: dict[str, Any]
    fixture_dir: Path
    output_dir: Path | None = None


def _signature(result: EvaluationResult) -> list[dict[str, Any]]:
    """Format-independent signature used to prove XBRL/iXBRL parity."""
    signature: list[dict[str, Any]] = []
    for view in result.views:
        signature.append(
            {
                "order": view.fact.ordinal,
                "concept": view.fact.concept.resolved,
                "context": view.fact.context_ref,
                "status": view.status,
                "missing": list(view.missing_dimensions),
                "assignments": sorted((assignment.table, assignment.row_id) for assignment in view.assignments),
                "adopted_rows": sorted(
                    (decision.table, decision.row_id) for decision in view.row_decisions if decision.adopted
                ),
                "prohibition_hits": sorted(
                    (hit.prohibition_row_id, hit.resolved, hit.shadowed) for hit in view.prohibition_hits
                ),
                "blocked": sorted((item["table"], item["prohibition_row"]) for item in view.blocked_tables),
            }
        )
    return signature


def _correction_signature(plan_dict: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "order": event["fact_order"],
            "concept": event["concept"],
            "action": event["action"],
            "table": event["table"],
            "old_row": event["old_row"],
            "new_row": event["new_row"],
            "is_new": event["is_new_occurrence"],
        }
        for event in plan_dict["events"]
    ]


def _parity(run_artifacts: dict[str, dict[str, Any]], plans: dict[str, Any]) -> dict[str, Any]:
    xbrl_v1 = run_artifacts["xbrl"]["round1"]["_signature"]
    ixbrl_v1 = run_artifacts["ixbrl"]["round1"]["_signature"]
    xbrl_v2 = run_artifacts["xbrl"]["corrected"]["_signature"]
    ixbrl_v2 = run_artifacts["ixbrl"]["corrected"]["_signature"]
    correction_x = _correction_signature(plans["xbrl"])
    correction_i = _correction_signature(plans["ixbrl"])
    checks = {
        "round1_fact_routing": xbrl_v1 == ixbrl_v1,
        "corrected_fact_routing": xbrl_v2 == ixbrl_v2,
        "correction_events": correction_x == correction_i,
    }
    differences: list[str] = []
    for name, identical in checks.items():
        if not identical:
            differences.append(name)
    return {"identical": not differences, "checks": checks, "differences": differences}


def build_report(
    fixture_dir: str | Path = DEFAULT_FIXTURE_DIR,
    *,
    round1_at: str = ROUND1_ISSUED_AT,
    correction_at: str = CORRECTION_ISSUED_AT,
) -> ReportBundle:
    """Build the full dual-format report bundle (report dict + ledger + results)."""
    fixture_root = Path(fixture_dir)
    catalog_v1: HandoffCatalog = load_handoff(fixture_root / "handoff-v1.json")
    catalog_v2: HandoffCatalog = load_handoff(fixture_root / "handoff-v2-corrected.json")
    correction = load_json(fixture_root / "correction.json")
    history = load_json(fixture_root / "filing-history.json")

    ledger = SubmissionLedger()
    add_historical_signoffs(ledger, history, round1_at)

    results: dict[str, dict[str, EvaluationResult]] = {}
    run_artifacts: dict[str, dict[str, Any]] = {}
    plans: dict[str, Any] = {}

    for source_kind, relative_path, source_id in SOURCE_SPECS:
        document_path = fixture_root / relative_path
        if source_kind == "xbrl":
            document = extract_xbrl_file(document_path, source_id=source_id)
        else:
            document = extract_ixbrl_file(document_path, source_id=source_id)

        result_v1 = evaluate_document(document, catalog_v1)
        result_v2 = evaluate_document(document, catalog_v2)
        results[source_kind] = {"round1": result_v1, "corrected": result_v2}

        issue_round1_receipts(ledger, result_v1, round1_at)
        plan = apply_correction(ledger, result_v1, result_v2, correction, correction_at)
        plans[source_kind] = plan.to_dict()

        run_artifacts[source_kind] = {
            "source": document.to_dict(),
            "round1": {
                "handoff": {"handoff_id": catalog_v1.handoff_id, "version": catalog_v1.version},
                "counts": result_v1.counts(),
                "facts": [view.to_dict() for view in result_v1.views],
                "_signature": _signature(result_v1),
            },
            "corrected": {
                "handoff": {"handoff_id": catalog_v2.handoff_id, "version": catalog_v2.version},
                "counts": result_v2.counts(),
                "facts": [view.to_dict() for view in result_v2.views],
                "_signature": _signature(result_v2),
            },
        }

    parity = _parity(run_artifacts, plans)

    # Signatures are engine-internal comparison material; keep them out of the
    # shipped per-round fact arrays but retain them inside parity evidence.
    parity["round1_signature_xbrl"] = run_artifacts["xbrl"]["round1"].pop("_signature")
    parity["round1_signature_ixbrl"] = run_artifacts["ixbrl"]["round1"].pop("_signature")
    parity["corrected_signature_xbrl"] = run_artifacts["xbrl"]["corrected"].pop("_signature")
    parity["corrected_signature_ixbrl"] = run_artifacts["ixbrl"]["corrected"].pop("_signature")

    report = {
        "task_id": TASK_ID,
        "title": "两套口径 XBRL/iXBRL 分表验收与更正汇总报表",
        "generated_at": correction_at,
        "fixture_dir": str(fixture_root),
        "handoffs": {"round1": catalog_v1.to_dict(), "corrected": catalog_v2.to_dict()},
        "correction_instruction": correction,
        "filing_history": history,
        "runs": run_artifacts,
        "corrections": plans,
        "parity": parity,
        "receipt_ledger": ledger.to_dict(),
        "reread_guide": {
            "fact_view_path": "runs.<xbrl|ixbrl>.<round1|corrected>.facts[*]",
            "actual_subtables_field": "actual_subtables[*].table",
            "adopted_row_field": "adopted_acceptance_rows[*].row_id",
            "active_prohibition_field": "active_prohibitions[*].prohibition_row",
            "missing_dimensions_field": "missing_dimensions",
            "correction_events_field": "corrections.<xbrl|ixbrl>.events[*]",
            "receipts_field": "receipt_ledger.receipts[*]",
        },
    }
    return ReportBundle(report=report, ledger=ledger, results=results, plans=plans, fixture_dir=fixture_root)


def render_markdown(bundle: ReportBundle) -> str:
    report = bundle.report
    lines: list[str] = []
    lines.append(f"# {report['title']}")
    lines.append("")
    lines.append(f"- 任务编号：`{report['task_id']}`")
    lines.append(f"- 更正编号：`{report['correction_instruction']['correction_id']}`")
    lines.append(
        f"- 口径版本：首轮 `{report['handoffs']['round1']['version']}` → "
        f"更正 `{report['handoffs']['corrected']['version']}`"
    )
    lines.append(
        f"- 双格式一致性：{'通过（普通 XBRL 与 iXBRL 逐事实一致）' if report['parity']['identical'] else '存在差异：' + ', '.join(report['parity']['differences'])}"
    )
    lines.append("")

    for source_kind, label in (("xbrl", "普通事实 XBRL（XML）"), ("ixbrl", "内联事实 iXBRL（HTML）")):
        lines.append(f"## {label}")
        lines.append("")
        for round_key, round_label in (("round1", "首轮验收"), ("corrected", "更正后验收")):
            run = report["runs"][source_kind][round_key]
            lines.append(f"### {round_label}（handoff {run['handoff']['version']}）")
            lines.append("")
            lines.append("| # | 概念 | context | 状态 | 实际分表（采用验收行） | 起作用禁止条件 | 缺失维度 |")
            lines.append("|---|------|---------|------|------------------------|----------------|----------|")
            for fact in run["facts"]:
                fact_dto = fact["fact"]
                concept = fact_dto["concept"]["lexical"]
                tables = (
                    "<br>".join(f"`{item['table']}` ← `{item['adopted_row']}`" for item in fact["actual_subtables"])
                    or "—"
                )
                prohibitions = (
                    "<br>".join(
                        f"`{hit['prohibition_row']}`：{hit['lexical']} → `{hit['resolved']}`"
                        for hit in fact["active_prohibitions"]
                    )
                    or "—"
                )
                missing = ", ".join(f"`{item}`" for item in fact["missing_dimensions"]) or "—"
                lines.append(
                    f"| {fact_dto['ordinal']} | `{concept}` | `{fact_dto['context_ref']}` | "
                    f"{fact['status']} | {tables} | {prohibitions} | {missing} |"
                )
            counts = run["counts"]
            lines.append("")
            lines.append(
                f"原发生事实 {counts['distinct_original_occurrences']} 条；"
                f"分表依据 {counts['assignment_bases']} 条（同一事实多表各留依据，不重复计数）；"
                f"放行 {counts['released_facts']}，隔离 {counts['quarantined_facts']}，"
                f"缺维失败 {counts['incomplete_facts']}，禁止命中 {counts['prohibition_hits']}。"
            )
            lines.append("")

        plan = report["corrections"][source_kind]
        lines.append(f"### 更正事件（{plan['correction_id']}，仅作用于 {', '.join(plan['scope_concepts'])}）")
        lines.append("")
        lines.append("| 顺序 | 事实序 | 概念 | 动作 | 分表 | 旧验收行 | 新验收行 | 原出现 id | 报为期内新增 |")
        lines.append("|------|--------|------|------|------|----------|----------|-----------|--------------|")
        for event in plan["events"]:
            lines.append(
                f"| {event['sequence']} | {event['fact_order']} | `{event['concept']}` | "
                f"{event['action']} | `{event['table']}` | "
                f"`{event['old_row'] or '—'}` | `{event['new_row'] or '—'}` | "
                f"`{event['original_occurrence_id']}` | {event['reported_as_period_new']} |"
            )
        lines.append("")
        lines.append(
            f"期内新增原出现：**{plan['new_in_period_occurrences']}**；"
            f"重发回条：{', '.join(f'`{rid}`' for rid in plan['resent_receipt_ids'])}。"
        )
        lines.append("")

    lines.append("## 回条（Receipts，追加存储）")
    lines.append("")
    lines.append("| 回条号 | 轮次 | 格式 | 事实序 | 概念 | 类型 | 动作 | 分表 | 验收行 | 关联更正 | 取代 |")
    lines.append("|--------|------|------|--------|------|------|------|------|--------|----------|------|")
    for receipt in report["receipt_ledger"]["receipts"]:
        lines.append(
            f"| `{receipt['receipt_id']}` | {receipt['round']} | {receipt['source_kind']} | "
            f"{receipt['fact_order']} | `{receipt['concept']}` | {receipt['item_type']} | "
            f"{receipt['action'] or '—'} | `{receipt['table'] or '—'}` | "
            f"`{receipt['adopted_row'] or '—'}` | `{receipt['correction_id'] or '—'}` | "
            f"`{receipt['supersedes'] or '—'}` |"
        )
    lines.append("")
    lines.append("机器可读完整出件：`acceptance-report.json`；回条台账：`receipt-ledger.json`。")
    return "\n".join(lines) + "\n"


def build_readback_records(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Flat per-fact re-read records: sub-tables, adopted rows, prohibitions, gaps."""
    records: list[dict[str, Any]] = []
    for source_kind in ("xbrl", "ixbrl"):
        for round_key, round_label in (("round1", "initial"), ("corrected", "correction")):
            for view in report["runs"][source_kind][round_key]["facts"]:
                fact = view["fact"]
                records.append(
                    {
                        "task_id": report["task_id"],
                        "source_kind": source_kind,
                        "round": round_label,
                        "handoff_version": report["runs"][source_kind][round_key]["handoff"]["version"],
                        "ordinal": fact["ordinal"],
                        "occurrence_id": fact["occurrence_id"],
                        "concept": fact["concept"]["lexical"],
                        "concept_resolved": fact["concept"]["resolved"],
                        "context_id": fact["context_ref"],
                        "status": view["status"],
                        "actual_subtables": [
                            {"table": item["table"], "table_label": item["table_label"]}
                            for item in view["actual_subtables"]
                        ],
                        "adopted_acceptance_rows": view["adopted_acceptance_rows"],
                        "active_prohibitions": [
                            {
                                "prohibition_row": hit["prohibition_row"],
                                "lexical": hit["lexical"],
                                "resolved": hit["resolved"],
                                "target": hit["target"],
                                "truly_points_to_target": hit["truly_points_to_target"],
                                "shadowed_prefix": hit["shadowed_prefix"],
                            }
                            for hit in view["active_prohibitions"]
                        ],
                        "missing_dimensions": view["missing_dimensions"],
                        "blocked_tables": view["blocked_tables"],
                    }
                )
    return records


def write_artifacts(bundle: ReportBundle, output_dir: str | Path = DEFAULT_OUTPUT_DIR) -> dict[str, Path]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    report_path = out / "acceptance-report.json"
    ledger_path = out / "receipt-ledger.json"
    markdown_path = out / "acceptance-report.md"
    readback_path = out / "fact-readback.jsonl"
    report_path.write_text(dumps_json(bundle.report), encoding="utf-8")
    bundle.ledger.save(ledger_path)
    markdown_path.write_text(render_markdown(bundle), encoding="utf-8")
    readback_records = build_readback_records(bundle.report)
    readback_path.write_text(
        "".join(json.dumps(record, ensure_ascii=False, default=str) + "\n" for record in readback_records),
        encoding="utf-8",
    )
    bundle.output_dir = out
    return {"report": report_path, "ledger": ledger_path, "markdown": markdown_path, "readback": readback_path}


def load_report(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fact_views(report: dict[str, Any], source_kind: str = "xbrl", round_key: str = "round1") -> list[dict[str, Any]]:
    return report["runs"][source_kind][round_key]["facts"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the GSB1109 dual-caliber acceptance report")
    parser.add_argument("--fixture-dir", default=str(DEFAULT_FIXTURE_DIR))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    args = parser.parse_args(argv)

    bundle = build_report(args.fixture_dir)
    paths = write_artifacts(bundle, args.output_dir)
    report = bundle.report

    print(f"task={TASK_ID}")
    for kind in SOURCE_SPECS:
        key = kind[0]
        r1 = report["runs"][key]["round1"]["counts"]
        r2 = report["runs"][key]["corrected"]["counts"]
        plan = report["corrections"][key]
        print(
            f"[{key}] round1 occurrences={r1['distinct_original_occurrences']} "
            f"bases={r1['assignment_bases']} released={r1['released_facts']} "
            f"quarantined={r1['quarantined_facts']} incomplete={r1['incomplete_facts']} "
            f"hits={r1['prohibition_hits']}"
        )
        print(
            f"[{key}] corrected occurrences={r2['distinct_original_occurrences']} "
            f"bases={r2['assignment_bases']} correction_events={len(plan['events'])} "
            f"new_in_period={plan['new_in_period_occurrences']}"
        )
    print(f"parity identical={report['parity']['identical']} checks={report['parity']['checks']}")
    for label, path in paths.items():
        print(f"wrote {label}: {path}")

    if not report["parity"]["identical"]:
        print("PARITY CHECK FAILED", report["parity"]["differences"])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
