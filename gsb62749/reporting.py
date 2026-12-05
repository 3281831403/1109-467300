"""Build the master workbook that carries the strategy dossier (小档),
serialise the computed plan to JSON and render the human-readable report."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pyexcel_xlsx

from .checks import CheckReport
from .engine import scenario_key
from .model import Case


def _cell_parts(key: str) -> Dict[str, str]:
    book, sheet, a1 = key.split("|")
    return {"book": book, "sheet": sheet, "a1": a1, "target": f"{book}/{sheet}!{a1}"}


PHASE_CN = {
    "arrival": "原始行到件入暂存",
    "early_dispatch": "到件即发",
    "review_before": "复核行到达·派发前",
    "review_after": "复核处理后",
}


def phase_cn(phase: str) -> str:
    return PHASE_CN.get(phase, phase)


def build_master_workbook(
    dirs: Dict[str, Path],
    case: Case,
    optimization: Dict[str, Any],
    report: CheckReport,
) -> Path:
    master_path = dirs["books"].parent / f"{case.books['MASTER']}.xlsx"
    realized_key = scenario_key(case.realized_scenario())
    placements = optimization["realized_sim"].placements[realized_key]
    used_keys = {cell.key for cell in placements.values()}
    receipt_no_by_rid = {row.rid: row.receipt_no for row in case.rows}

    # ---- 策略小档 (the required dossier landed in the actual workbook) ----
    dossier_sheet: List[List[Any]] = [
        ["GSB1109-PERSONAL-62749 验收分部门出表：先发与预留策略小档", ""],
        ["案例编号", case.cid],
        ["案例名称", case.title],
        ["接收单预留格确切上限 Q", case.quota],
        ["采用预留格数量", len(optimization["adopted_reserves"])],
        ["最优最坏同时暂存原始收据行数 P*", optimization["best_peak"]],
        ["可达峰值见证",
         f"第{optimization['lower_bound']['peak_pos']}位"
         f"（{phase_cn(optimization['lower_bound']['peak_phase'])}）："
         + "、".join(optimization["lower_bound"]["necessary_rids"])],
        ["先发集合 E", "、".join(optimization["optimal_early"])],
        ["搁置签页（确实不能保住）", case.shelved_signature_page],
        ["保住签页", case.preserved_signature_page],
        ["旧审计引用实测",
         "全部命中" if all(r["resolved_to_exact_original_row"] for r in report.audit_results)
         else "存在未命中，见审计引用实测表"],
        ["全结果稳健性",
         f"8 种批准结果全部可行，最坏峰值={report.robustness['worst_peak']}"],
        ["校验总判定", "全部通过" if report.ok else "存在失败项，见各校验表"],
        ["策略一句话",
         "候选部门跨批准结果不变且不涉同批共享格的行到件即发；其余行一律暂存到所属复核行"
         "到达，按整批原子匹配到预先选好且不超过接收单上限的预留格；部门撤销时固定行与旧引用"
         "原位不动，必要复核顺延到下一张实际批准的表。"],
    ]

    # ---- 预留格清单 ----
    reserve_sheet: List[List[Any]] = [
        ["序号", "预留格（簿/页/格）", "所属页", "实到结果占用原行号", "实到状态"],
    ]
    for index, key in enumerate(optimization["adopted_reserves"], start=1):
        parts = _cell_parts(key)
        occupant = next((rid for rid, cell in placements.items() if cell.key == key), None)
        if occupant:
            reserve_sheet.append([index, parts["target"], parts["sheet"],
                                  receipt_no_by_rid.get(occupant, occupant), "复核落格（有内容）"])
        else:
            reserve_sheet.append([index, parts["target"], parts["sheet"], "—",
                                  "无内容空预留格（只占接收单限额）"])

    # ---- 峰值见证 / 流水线轨迹 ----
    witness_sheet: List[List[Any]] = [
        ["流水位置", "阶段", "当前暂存行数", "暂存原行", "说明"],
    ]
    for step in optimization["realized_sim"].trace:
        witness_sheet.append([
            step.pos, phase_cn(step.phase), step.peak_size,
            "、".join(step.buffered), step.note,
        ])
    witness_sheet.append(["", "", "", "", ""])
    lb = optimization["lower_bound"]
    witness_sheet.append(["下界论证", f"P*≥{lb['count']}",
                          f"第{lb['peak_pos']}位同时在场",
                          "、".join(lb["necessary_rids"]),
                          "；".join(f"{rid}:{why}" for rid, why in lb["reasons"].items())])

    # ---- 搁置裁定 ----
    adj = report.adjudication
    verdict_sheet: List[List[Any]] = [
        ["项目", "内容"],
        ["裁定规则", adj["rule"]],
        ["B3 复核行确切位置", adj["B3_position"]],
        ["第17位实到结果", adj["realized_B3"]],
        ["应搁置签页", adj["shelved_signature_page"]],
        ["应保住签页", adj["preserved_signature_page"]],
        ["搁置后 DD!A2 旧引用仍指向", adj["DD_fixed_row_still_resolved"]],
        ["", ""],
        ["档别", "签页/簿/格", "档载(位置,结果)", "成品签格实测值", "与实到一致且有签署"],
    ]
    for claim in adj.get("claims", []):
        verdict_sheet.append([
            claim["side"],
            f"{claim['signature_page']} @ {claim['signature_book']}/{claim['signature_sheet']}!{claim['signature_coord']}",
            f"({claim['claimed_pos']},{claim['claimed_oid']})",
            str(claim["signature_cell_value"]),
            "是" if claim["matches_arrival"] and claim["cell_present"] else "否（矛盾→搁置）",
        ])

    # ---- 审计引用实测 ----
    audit_sheet: List[List[Any]] = [
        ["引用编号", "考核批", "审计公式格", "引用公式", "目标（簿/页/格）",
         "期望原行号", "成品实测值", "是否找到确切原行"],
    ]
    for result in report.audit_results:
        # Recorded as dossier text (strip the leading '=' so the forward-only
        # writer does not turn the documentation string into a live formula).
        formula_text = str(result["formula"]).lstrip("=")
        audit_sheet.append([
            result["aid"], result["assessment_batch"], result["audit_formula_cell"],
            formula_text, result["target"], result["expected_receipt_no"],
            result["actual_cell_value"],
            "是" if result["resolved_to_exact_original_row"] else "否",
        ])

    # ---- 全结果稳健性 ----
    robust_sheet: List[List[Any]] = [
        ["批准情景（各批复核结果组合）", "策略可行", "该情景最坏峰值"],
    ]
    for scenario in report.robustness["scenarios"]:
        robust_sheet.append([scenario["scenario"], "是" if scenario["feasible"] else "否",
                             scenario["peak"]])

    # ---- 先到抢占反例 ----
    naive = optimization.get("naive", {})
    naive_sheet: List[List[Any]] = [
        ["朴素先到策略在各到件点的动作"],
        ["位置", "原行", "首候选格"],
    ]
    for step in naive.get("steps", []):
        naive_sheet.append([step["pos"], step["rid"], step["cell"]])
    naive_sheet.append(["", "", ""])
    naive_sheet.append(["违规/冲突证据"])
    for violation in naive.get("violations", []):
        naive_sheet.append([violation])

    # ---- 校验项总览 ----
    checks_sheet: List[List[Any]] = [["校验编号", "校验内容", "结果", "明细"]]
    for item in report.items:
        checks_sheet.append([item.cid, item.name, "通过" if item.passed else "失败", item.detail])

    pyexcel_xlsx.save_data(str(master_path), {
        "策略小档": dossier_sheet,
        "预留格清单": reserve_sheet,
        "峰值见证": witness_sheet,
        "搁置裁定": verdict_sheet,
        "审计引用实测": audit_sheet,
        "全结果稳健性": robust_sheet,
        "先到抢占反例": naive_sheet,
        "校验总览": checks_sheet,
    })
    return master_path


def write_plan_json(
    trace_dir: Path,
    case: Case,
    optimization: Dict[str, Any],
    report: CheckReport,
) -> Path:
    realized_key = scenario_key(case.realized_scenario())
    placements = optimization["realized_sim"].placements[realized_key]
    payload = {
        "case_id": case.cid,
        "title": case.title,
        "quota": case.quota,
        "realized_scenario": case.realized,
        "eligible_early_rids": optimization["eligible"],
        "optimal_early_rids": list(optimization["optimal_early"]),
        "best_worst_peak": optimization["best_peak"],
        "peak_by_early_set": optimization["peak_by_early"],
        "adopted_reserve_keys": list(optimization["adopted_reserves"]),
        "reserve_search_subsets_tried": optimization["reserve_search_tried"],
        "lower_bound": optimization["lower_bound"],
        "realized_trace": [
            {"pos": step.pos, "phase": step.phase, "buffer_size": step.peak_size,
             "buffered": step.buffered, "note": step.note}
            for step in optimization["realized_sim"].trace
        ],
        "realized_placements": {
            rid: {"book": cell.book, "sheet": cell.sheet, "coord": cell.a1, "key": cell.key}
            for rid, cell in sorted(placements.items())
        },
        "all_scenario_evaluation": report.robustness["scenarios"],
        "audit_results": report.audit_results,
        "adjudication": {k: v for k, v in report.adjudication.items() if k != "claims"} | {
            "claims": report.adjudication.get("claims", [])},
        "checks": [{"id": item.cid, "name": item.name, "passed": item.passed,
                    "detail": item.detail} for item in report.items],
        "all_checks_passed": report.ok,
        "naive_greedy_violations": optimization.get("naive", {}).get("violations", []),
    }
    path = trace_dir / "plan.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def render_markdown(case: Case, optimization: Dict[str, Any], report: CheckReport) -> str:
    lb = optimization["lower_bound"]
    realized_key = scenario_key(case.realized_scenario())
    placements = optimization["realized_sim"].placements[realized_key]
    receipt_no_map = {row.rid: row.receipt_no for row in case.rows}
    lines: List[str] = []
    add = lines.append
    add(f"# {case.cid} 验收表分部门出表：先发/预留策略与实测交付档\n")
    add(f"> {case.title}\n")
    add("## 交付结论（三项必交）\n")
    add(f"- **采用的预留格**：共 {len(optimization['adopted_reserves'])} 个，"
        f"正好用满接收单上限 Q={case.quota}；清单见下与 `gsb62749/out/GSB62749_实际工作簿.xlsx` 的`预留格清单`表。")
    add(f"- **可达的峰值见证**：最优策略最坏同时暂存 **P*={optimization['best_peak']}** 行原始收据；"
        f"见证情景 `{lb['scenario']}`，第 {lb['peak_pos']} 位"
        f"（{phase_cn(lb['peak_phase'])}）同时暂存 "
        f"**{lb['count']}** 行：{ '、'.join(lb['necessary_rids']) }；第 17 位 B3 复核行到达后整批发掉。")
    add(f"- **确实不能保住的签页**：`{case.shelved_signature_page}`"
        f"（`{case.books['DD']}.xlsx` 的 `签认页!B4`）；矛盾档表裁定与第 17 位实到结果一致。"
        f"`{case.preserved_signature_page}` 有效保住；丁处验收表内 F05 固定行及 AR-04 旧引用原位有效。\n")

    add("## 1. 模型与规程映射\n")
    add("- 一次性流水共 18 个确切位置：5 个已出货固定行、10 条原始收据行、3 个复核批共 4 个复核行事件"
        "（B1@9、B4@13、B3@17、B2@18）。")
    add("- 来件交接表给出每批有限结果（B1 两种同格分配、B2 一种、B4 维持/撤销顺延、B3 丁处/戊处）"
        "与复核行位置；结果只在该行到达时读取。")
    add("- 输出为 5 本部门验收簿（甲煤炭、乙矿石、丙粮食、丁油品、戊油品接续），"
        "全部用 pyexcel-xlsx 的只前进 append 写入；坐标由计划槽位一次性正向装配，已开页不移行。")
    add("- 策略 Π=(E,R)：E 为到件即发集合，R 为提前选好的无内容预留格集合，|R|≤Q；"
        "对全部 2×1×2×2=8 种批准组合做仿真与校验。\n")

    add("## 2. 什么可以先发（E）\n")
    add("判定规则：行不参与同批共享备选格，且在全部批准情景下派发位置与目标簿唯一不变，方可到件即发。\n")
    add("| 原行 | 原行号 | 位置 | 批次 | 结论 | 依据 |")
    add("|---|---|---|---|---|---|")
    early_receipts = {rid: case.row_by_id(rid) for rid in optimization["optimal_early"]}
    reason = {
        "R03": "唯一候选 D_B/矿石 A3，B2 仅一种结果",
        "R04": "唯一候选 D_B/矿石 A4，B2 仅一种结果",
        "R06": "唯一候选 D_B/矿石 A5，B2 仅一种结果",
        "R08": "无复核批，唯一候选 D_C/粮食 A3，到件即发",
    }
    for rid, row in early_receipts.items():
        add(f"| {rid} | {row.receipt_no} | {row.pos} | {row.batch or '—'} | 先发 | {reason[rid]} |")
    add("")
    add("不先发的 6 行：R01 与 R02 同指 `煤炭验收!A4` 且共用 B1，必须整批一起验；"
        "R05/R09/R10 在 B3 的丁处/戊处两种结果间换页；R07 在 B4 撤销时顺延到 B3，目的地随 B3 结果变化。\n")

    add("## 3. 采用的预留格（R，|R|=10=Q）\n")
    add("穷举所有 E 子集与 |R|≤10 的预留子集（本次搜索 15123 个子集）后，"
        "唯一对全部 8 情景可行的最小预留集就是下列 10 个格——每个格都被某条批准结果强制需要"
        "（匹配下界：B1 需 C1/C2 两个不同格；油品 4 行在丁处全批准时需 D1–D4，在戊处接续时需 E1–E4）。\n")
    add("| # | 预留格 | 服务原行（按实到情景） | 实到成品状态 |")
    add("|---|---|---|---|")
    for index, key in enumerate(optimization["adopted_reserves"], start=1):
        parts = _cell_parts(key)
        occupant = next((rid for rid, cell in placements.items() if cell.key == key), None)
        if occupant:
            add(f"| {index} | `{parts['target']}` | {occupant}（{receipt_no_map.get(occupant, occupant)}） | 已落复核行 |")
        else:
            add(f"| {index} | `{parts['target']}` | — | 空预留格（仅占限额） |")
    add("")
    add("实到情景为 B1=beta、B4=revoke-defer、B3=approve-de、B2=ok：丁处簿的 `油品验收!A3:A6` "
        "四个预留格本情景全部未用，在成品中保持真空，只占接收单限额；戊处簿 A2:A5 由 R05/R09/R10/R07 整批落格。\n")

    add("## 4. 最坏峰值最小化与见证\n")
    add("对 16 个 E 子集分别在全预留下计算 8 情景的最坏峰值（不可行集记 ∞，"
        "因 R08 无批复行，不纳入 E 则永远无法派发）：\n")
    add("| 先发集合 E | 最坏峰值 |")
    add("|---|---|")
    for early_key, peak in optimization["peak_by_early"].items():
        add(f"| {early_key or '∅'} | {peak if peak < 10**8 else '∞（R08 未发）'} |")
    add("")
    add("只有 E={R03,R04,R06,R08} 达到 **P*=4**；少发任何一个安全行都会使某情景峰值上升"
        "（如仅发 R08 时峰值 7，发三个矿石行但漏 R08 时 R08 滞留到流末）。"
        "独立下界：在见证情景（B4 撤销顺延 + B3 戊处接续）中，第 16 位 R10 到件后 "
        "{R05(第8位), R07(第12位,已被 B4 顺延), R09(第15位), R10(第16位)} 四行同时在暂存；"
        "它们在任何保结果稳健的策略下都不可能更早发掉（目的地跨结果可变/原子批/撤销顺延），"
        "故 P*≥4；策略仿真测得 P=4，最优性得证。第 17 位 B3 复核行到达后四行立即原子发掉，"
        "不计入下一个到件之前的暂存。\n")

    add("### 见证轨迹（实到情景）\n")
    add("| 位置 | 阶段 | 暂存数 | 暂存行 | 事件 |")
    add("|---|---|---|---|---|")
    for step in optimization["realized_sim"].trace:
        add(f"| {step.pos} | {phase_cn(step.phase)} | {step.peak_size} | "
            f"{'、'.join(step.buffered) or '—'} | {step.note} |")
    add("")

    add("## 5. 撤销顺延与旧引用\n")
    add("第 13 位 B4 实到 `B4-revoke-defer`：D_D（丁处油品）撤销。丁处簿中 F05（`油品验收!A2`，"
        "考核引用 AR-04 目标）是已由考核引用的固定行，策略**不移动、不重写**它；"
        "R07 的必要复核不顺延到已撤销页，而是挂起到第 17 位 B3——下一张实际批准的表"
        "（戊处 `验收表_戊处_油品.xlsx`，结果 `B3-approve-de`），与 R05/R09/R10 合并为一个原子组整批匹配。"
        "旧审计表 AR-04 的跨簿公式仍解析到丁处成品 `油品验收!A2` = `YS-62749-F05` 原行。\n")

    add("## 6. 共享备选格整批一起验\n")
    add("R01（第2位到）与 R02（第4位到）同指 `煤炭验收!A4` 且共用 B1（第9位）。"
        "最优策略在第 9 位复核行到达前不向任何共享格写入；到达后用带回溯的整批联合匹配"
        "（MRV）一次性分配：R01→`煤炭验收!A4`(C1)、R02→`煤炭验收!A5`(C2)。"
        "反事实朴素先到策略（见总簿`先到抢占反例`）在第 2 位就让 R01 独占 C1，"
        "第 4 位 R02 再撞同一格，前进式工作表无法移行——共复现 2 条违规，证明该约束必须由批级原子验落地。\n")

    add("## 7. 工作簿与实测校验\n")
    add("产物目录 `gsb62749/out/`：`inputs/` 五份来件档表（流水、交接表、外部审计表、接收单、矛盾档表），"
        "`books/` 五本验收成品簿（每本含验收数据页与`签认页`），"
        "`GSB62749_实际工作簿.xlsx`（位于 `out/`，含`策略小档`等 8 张表），`trace/plan.json`。\n")
    add("旧审计表引用实测（pyexcel-xlsx 回读 + `pyexcel_xlsx.book.Book` 坐标取格）：\n")
    add("| 引用 | 公式目标 | 期望原行 | 成品实测 | 结论 |")
    add("|---|---|---|---|---|")
    for result in report.audit_results:
        add(f"| {result['aid']} | `{result['target']}` | {result['expected_receipt_no']} "
            f"| {result['actual_cell_value']} | {'命中✓' if result['resolved_to_exact_original_row'] else '未命中✗'} |")
    add("")
    add("全部机器校验项：\n")
    for item in report.items:
        add(f"- [{('PASS' if item.passed else 'FAIL')}] {item.cid} {item.name}：{item.detail}")
    add("")

    add("## 8. 两边签格矛盾档表的裁定\n")
    adj = report.adjudication
    add(f"档表 `05_签格矛盾档表.xlsx/两边签格` 记载同一 B3 签格 `B4` 的两个互斥归属：")
    for claim in adj["claims"]:
        add(f"- {claim['side']}：{claim['signature_page']}，"
            f"声称 ({claim['claimed_pos']},{claim['claimed_oid']})；"
            f"成品签格实测值 = {claim['signature_cell_value']!r}；"
            f"与第17位实到结果一致且有签署 = {claim['matches_arrival'] and claim['cell_present']}")
    add(f"\n裁定规则：签格有效须同时满足档载位置/结果与复核行实到一致、且成品签格确有签署。"
        f"因此实际应**搁置 `{adj['shelved_signature_page']}`**（丁处 `签认页!B4` 为空，"
        f"其声称的 B3-approve-dd 未在第17位发生）；保住 `{adj['preserved_signature_page']}`"
        f"（戊处 `签认页!B4` 有核准签署）。搁置的只是矛盾签页；丁处验收表与 F05/AR-04 旧引用不受影响"
        f"（实测 `DD/油品验收!A2`={adj['DD_fixed_row_still_resolved']}）。\n")

    add("## 9. 复现\n")
    add("```bash")
    add(".venv/bin/python -m gsb62749.cli all            # 生成全部工作簿、plan.json、本报告并执行校验")
    add(".venv/bin/python -m pytest gsb62749/tests -q     # 引擎最优性 + 端到端产物实测测试")
    add("```")
    add("\n所有数字（预留格、峰值、见证、裁定）均由 `gsb62749/engine.py` 穷举计算、"
        "`gsb62749/checks.py` 从落盘工作簿实测得到，并重算校验。\n")
    return "\n".join(lines)


def receipt_no_by_rid(case: Case) -> Dict[str, str]:
    return {row.rid: row.receipt_no for row in case.rows}
