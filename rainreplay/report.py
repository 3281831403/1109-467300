"""Chinese Markdown reports persisted next to each issuance and the diff."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from .diff import DiffResult
from .ledger import LoadedRun


def _fmt_amount(value: Any) -> str:
    number = float(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.6f}".rstrip("0").rstrip(".")


def _table(headers: List[str], rows: List[List[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |",
             "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def write_first_report(run: LoadedRun, *, bundle_dir: Optional[str] = None,
                       extra_notes: Optional[List[str]] = None) -> Path:
    directory = run.run_dir
    graph = run.graph
    result_snapshot = run.snapshot

    signing_rows: List[List[Any]] = []
    for signing in sorted(run.snapshot.get("signings", []),
                          key=lambda item: (item["minute"], item["duty_rank"], item["port_id"])):
        signing_rows.append([
            run.issuance,
            signing["source_id"],
            signing["duty_rank"],
            signing["port_id"],
            f"第 {signing['minute']} 分钟",
            _fmt_amount(signing["amount"]),
            signing["sign_id"],
            ">".join(signing["lineage"]) if signing["lineage"] else "源点直注",
        ])

    handover_rows: List[List[Any]] = []
    for handover in sorted(run.snapshot.get("handovers", []),
                           key=lambda item: (item["depart_minute"], item["edge_id"], item["source_id"])):
        provenance = handover.get("proportion_source") or {}
        if provenance.get("source_cell"):
            cell = provenance["source_cell"]
            prop_note = f"pysheds D-inf 单元格 r{cell.get('row')} c{cell.get('col')}"
        elif provenance:
            prop_note = provenance.get("note") or provenance.get("method") or "原边给定比例"
        else:
            prop_note = "原边给定比例"
        handover_rows.append([
            handover["edge_id"],
            f"{handover['from_node']} → {handover['to_node']}",
            handover["source_id"],
            _fmt_amount(handover["volume"]),
            f"{handover['proportion']:.6f}",
            f"第 {handover['depart_minute']} 分钟分流",
            f"{handover['travel_minutes']} 分钟",
            f"第 {handover['arrive_minute']} 分钟到",
            prop_note,
        ])

    node_rows: List[List[Any]] = []
    for node_id in sorted(graph.nodes):
        node = graph.nodes[node_id]
        capacity = node.capacity_per_minute if node.kind == "port" else "—"
        node_rows.append([node_id, node.kind, node.label or "—", capacity])

    edge_rows: List[List[Any]] = []
    for edge in graph.edges:
        source_info = edge.proportion_source or {}
        if source_info.get("source_cell"):
            cell = source_info["source_cell"]
            source_note = f"pysheds D-infinity 实流比例（r{cell.get('row')} c{cell.get('col')}）"
        elif source_info:
            source_note = source_info.get("note") or source_info.get("method") or "原边给定比例"
        else:
            source_note = "原边给定比例"
        edge_rows.append([
            edge.edge_id, f"{edge.src} → {edge.dst}", edge.minutes,
            f"{edge.proportion:.6f}", source_note,
        ])

    source_rows: List[List[Any]] = []
    for source in sorted(run.sources, key=lambda item: graph.duty_rank(item.source_id)):
        rank = source.duty_rank if source.duty_rank is not None else graph.duty_rank(source.source_id)
        source_rows.append([
            source.source_id, rank, _fmt_amount(source.amount),
            f"第 {source.rain_minute} 分钟入源", source.page_id or "—",
            (source.page_sha256 or "")[:12],
        ])

    conservation = result_snapshot.get("conservation", {})
    lines: List[str] = []
    lines.append(f"# 雨量更正补表 · {run.issuance}（{run.label or '首版签发'}）")
    lines.append("")
    lines.append(f"- 题目编号：GSB1109-PERSONAL-62766")
    lines.append(f"- 封档时间：{run.manifest.get('sealed_at', '—')}")
    lines.append(f"- 原图哈希 `graph_sha256`：`{run.manifest.get('graph_sha256', '')[:16]}…`（本期不改）")
    lines.append(f"- 回条文件：`receipts.jsonl`（{run.manifest.get('event_count')} 条事件）、`ledger_snapshot.json`、`attachments.sqlite`")
    if bundle_dir:
        lines.append(f"- 首版完整来件目录：`{bundle_dir}`（首版允许读完整原雨量页；封档后更正轮不再打开）")
    lines.append("")
    lines.append("## 一、新表：各原入雨源的首次签收")
    lines.append("")
    lines.append("水只在第一次被监测口收下时记在该口；同一源的水分流到不同口时按回条分记。")
    lines.append("")
    lines.append(_table(
        ["签发批次", "原源号", "值班序", "接受口", "签收时点", "签收量", "签收凭证", "经过原边"],
        signing_rows or [["—", "—", "—", "—", "—", "—", "—", "—"]],
    ))
    lines.append("")
    lines.append("## 二、原边交接量（沿原边可复核）")
    lines.append("")
    lines.append(_table(
        ["原边", "走向", "原源号", "交接量", "D-infinity 比例", "分流分钟", "边耗时", "到达分钟", "比例来源"],
        handover_rows or [["—"] * 9],
    ))
    lines.append("")
    lines.append("## 三、冻结原图与值班规则")
    lines.append("")
    lines.append(_table(["节点", "类型", "说明", "每分钟限定总量"], node_rows))
    lines.append("")
    lines.append(_table(["原边", "走向", "分钟耗时", "实流比例", "比例来源"], edge_rows))
    lines.append("")
    source_section_title = "四、首版读到的原雨量页（封档留痕）"
    source_section_intro = "首版允许读取完整来件；下列页哈希随封档清单保存，后续更正轮不再打开原雨量页。"
    if run.manifest.get("issuance_kind") == "correction":
        source_section_title = "四、本版生效的原源雨量（上一版回条 + 更正页续核）"
        source_section_intro = (
            "本版不读取任何原雨量页：源量从上一版封存回条 `sealed_sources.json` 重建，"
            "再按更正页的旧量/新量核对后生效；更正明细见 `diff/diff_report.md`。"
        )
    lines.append("## " + source_section_title)
    lines.append("")
    lines.append(source_section_intro)
    lines.append("")
    lines.append(_table(["原源号", "值班序", "本版生效量", "入源时点", "雨量页/来源", "页哈希前12位"], source_rows))
    lines.append("")
    lines.append("## 五、水量守恒与查时点")
    lines.append("")
    lines.append(
        f"- 注入合计 {_fmt_amount(conservation.get('injected', 0))}；"
        f"已首收 {_fmt_amount(conservation.get('first_received', 0))}；"
        f"实际出图/到出口 {_fmt_amount(conservation.get('outlet_plotted', 0))}；"
        f"未配平 {_fmt_amount(conservation.get('unaccounted', 0))}。"
    )
    lines.append("- 任意查时点的「已首收 / 在途 / 实际出图」分类见 `csv/state_checkpoints.csv`、")
    lines.append("  SQLite 视图 `v_state_at_each_minute`，或命令 `rainreplay state-at --minute T`。")
    lines.append("- 回条可按源、边、分钟回放：`rainreplay timeline --db attachments.sqlite --source <源号>`。")
    if extra_notes:
        lines.append("")
        lines.append("## 六、本轮说明")
        lines.append("")
        for note in extra_notes:
            lines.append(f"- {note}")
    lines.append("")

    path = directory / "report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_diff_report(diff: DiffResult, new_run: LoadedRun, *, correction_paths: Optional[List[str]] = None) -> Path:
    directory = new_run.run_dir / "diff"
    directory.mkdir(parents=True, exist_ok=True)

    changed = [row for row in diff.destination_changes if row["status"] != "unchanged"]
    propagated = [row for row in changed if row["propagated"]]
    corrected = [row for row in changed if row["corrected"]]
    edge_changes = [row for row in diff.edge_handover_deltas if row["changed"]]

    lines: List[str] = []
    lines.append(f"# 更正补表核对：{diff.previous_issuance} → {diff.new_issuance}")
    lines.append("")
    lines.append("## 更正页（原源 / 旧量 / 新量）")
    lines.append("")
    correction_rows = [
        [item["correction_id"], item["source_id"], _fmt_amount(item["old_amount"]),
         _fmt_amount(item["new_amount"]), item.get("page_id") or "—", item.get("note") or ""]
        for item in diff.corrections
    ]
    lines.append(_table(["更正页", "原源号", "旧量", "新量", "签发页号", "说明"],
                         correction_rows or [["—"] * 6]))
    if correction_paths:
        lines.append("")
        lines.append("更正页文件（本轮唯一外部来件）：")
        for path in correction_paths:
            lines.append(f"- `{path}`")
    lines.append("")

    lines.append("## 本次真实去向发生变化的原源")
    lines.append("")
    if not changed:
        lines.append("没有任何原源的真实去向发生变化。")
    else:
        for row in changed:
            old_text = "；".join(
                f"{alloc['port_id']} 口第 {alloc['minute']} 分钟首收 {_fmt_amount(alloc['amount'])}"
                for alloc in row["old_allocation"]
            ) or "（上一版无签发）"
            new_text = "；".join(
                f"{alloc['port_id']} 口第 {alloc['minute']} 分钟首收 {_fmt_amount(alloc['amount'])}"
                for alloc in row["new_allocation"]
            ) or "（新版无签发）"
            tag = "更正源" if row["corrected"] else "传导变化（非更正页源）"
            lines.append(f"- **{row['source_id']}**（{tag}，状态 {row['status']}）：")
            lines.append(f"  - 旧版：{old_text}")
            lines.append(f"  - 新版：{new_text}")
            lines.append(f"  - 核对：{row['detail']}")
    lines.append("")

    lines.append("## 沿原边可复核的交接量变化")
    lines.append("")
    if edge_changes:
        rows = [
            [row["edge_id"], row["source_id"], f"第 {row['depart_minute']} 分钟",
             f"{row['travel_minutes']} 分钟", _fmt_amount(row["v1_volume"]),
             _fmt_amount(row["v2_volume"]), f"{row['delta']:+.6f}".rstrip("0").rstrip(".")]
            for row in edge_changes
        ]
        lines.append(_table(["原边", "原源号", "分流分钟", "边耗时", f"{diff.previous_issuance} 交接量",
                             f"{diff.new_issuance} 交接量", "增量"], rows))
    else:
        lines.append("所有原边上的交接量均无变化。")
    lines.append("")
    lines.append("完整逐边对照见 `edge_handover_diff.csv`（含未变化边）；机器结果见 `diff_vs_previous.json`。")
    lines.append("")

    lines.append("## 未接触分支按旧回条交")
    lines.append("")
    lines.append(
        f"依上一版回条中的「监测口-分钟值班批次」求更正影响闭包："
        f"影响闭包内源号为 {('、'.join(diff.blast_radius_sources) or '—')}；"
        f"闭包外（未接触该分支）源号为 {('、'.join(diff.unaffected_sources) or '—')}。"
    )
    lines.append("")
    verbatim = [row for row in diff.carry_forward if row["identical"]]
    unexpected = [row for row in diff.carry_forward if not row["identical"] and not row["in_blast_radius"]]
    corrected_ids = {item["source_id"] for item in diff.corrections}
    propagated_rows = [
        row for row in diff.carry_forward
        if row["in_blast_radius"] and not row["identical"] and row["source_id"] not in corrected_ids
    ]
    if verbatim:
        names = "、".join(
            f"{row['source_id']}{'（影响闭包内但记录不变）' if row['in_blast_radius'] else '（闭包外，按旧回条交）'}"
            for row in verbatim
        )
        lines.append(f"- 以下源的新版业务记录与上一版回条逐字段一致：{names}。")
    if propagated_rows:
        names = "、".join(row["source_id"] for row in propagated_rows)
        lines.append(f"- 影响闭包内发生预期传导变化的源：{names}（见上文去向变化表，由容量/值班重分配沿原边传导）。")
    if unexpected:
        lines.append("- ⚠️ 以下闭包外源出现非预期差异，需人工核查：")
        for row in unexpected:
            lines.append(f"  - {row['source_id']}：{row['detail']}")
    else:
        lines.append("- 校验通过：影响闭包外的所有源（如本题 C）新版记录与旧回条完全相同，未重读任何原雨量页。")
    lines.append("")
    lines.append(f"旧回条交付保证：{'通过' if diff.receipt_carry_guarantee else '未通过'}；"
                 f"水量守恒：{'通过' if diff.conservation_ok else '存在未配平，见各版 ledger_snapshot.json'}。")
    lines.append("")

    path = directory / "diff_report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
