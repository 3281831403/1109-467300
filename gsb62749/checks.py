"""Independent on-disk verification and the contradictory-signature verdict.

Every check re-opens the artefacts that :mod:`gsb62749.filing` wrote with
pyexcel-xlsx (grid reader plus the package's coordinate-accurate ``Book``
wrapper).  The audit test resolves each old reference formula/target to the
exact original receipt row inside the assembled finished books.  The dossier
adjudication cross-checks the two conflicting signature cells against the
exact stream position and the result that was actually readable there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pyexcel_xlsx

from .engine import evaluate_policy, scenario_key
from .filing import read_cell
from .model import Case

FORMULA_RE = re.compile(r"\'\[([^\]]+)\]([^!']+)'!([A-Z]+\d+)")


@dataclass
class CheckItem:
    cid: str
    name: str
    passed: bool
    detail: str


@dataclass
class CheckReport:
    ok: bool
    items: List[CheckItem] = field(default_factory=list)
    audit_results: List[Dict[str, Any]] = field(default_factory=list)
    adjudication: Dict[str, Any] = field(default_factory=dict)
    robustness: Dict[str, Any] = field(default_factory=dict)

    def add(self, cid: str, name: str, passed: bool, detail: str) -> None:
        self.items.append(CheckItem(cid, name, bool(passed), detail))
        if not passed:
            self.ok = False


def _grid(path: Path) -> Dict[str, List[List[Any]]]:
    return pyexcel_xlsx.get_data(str(path))


def _rows(path: Path, sheet: str) -> List[List[Any]]:
    return _grid(path)[sheet]


def verify_artifacts(out_dir: Path, case: Case, optimization: Dict[str, Any]) -> CheckReport:
    report = CheckReport(ok=True)
    inputs = out_dir / "inputs"
    books = out_dir / "books"

    flow_path = inputs / f"{case.books['FLOW']}.xlsx"
    hand_path = inputs / f"{case.books['HAND']}.xlsx"
    audit_path = inputs / f"{case.books['AUD']}.xlsx"
    rec_path = inputs / f"{case.books['REC']}.xlsx"
    dos_path = inputs / f"{case.books['DOS']}.xlsx"
    for path in (flow_path, hand_path, audit_path, rec_path, dos_path):
        report.add("I0", f"输入工作簿存在：{path.name}", path.exists(),
                   f"inputs/{path.name}")
    for book_id in ("DA", "DB", "DC", "DD", "DE"):
        path = books / f"{case.books[book_id]}.xlsx"
        report.add("I1", f"成品簿存在：{path.name}", path.exists(),
                   f"books/{path.name}")

    # ---- stream exact positions / readable results -----------------------
    flow_rows = _rows(flow_path, "一次性流水")
    flow_by_pos: Dict[int, List[Any]] = {}
    for row in flow_rows[1:]:
        if row and isinstance(row[0], int):
            flow_by_pos[row[0]] = row
    positions = sorted(flow_by_pos)
    contiguous = positions == list(range(1, len(positions) + 1))
    report.add("S1", "流水位置连续且与来件交接表一致",
               contiguous and len(positions) == len(case.events),
               f"共 {len(positions)} 个位置，范围 {positions[0] if positions else '-'}.."
               f"{positions[-1] if positions else '-'}")
    expected_review = {bid: (batch.review_pos, case.realized[bid])
                       for bid, batch in case.batches.items()}
    stream_facts_ok = True
    stream_fact_detail = []
    for bid, (pos, oid) in expected_review.items():
        row = flow_by_pos.get(pos)
        actual_oid = row[8] if row and len(row) > 8 else None
        ok = row is not None and row[2] == bid and actual_oid == oid
        stream_facts_ok = stream_facts_ok and ok
        stream_fact_detail.append(f"{bid}@第{pos}位 实到={actual_oid}（期望 {oid}）{'✓' if ok else '✗'}")
    report.add("S2", "各批复核行确切位置与实到结果可读", stream_facts_ok,
               "；".join(stream_fact_detail))

    # ---- handover list -----------------------------------------------------
    batch_rows = _rows(hand_path, "批次")[1:]
    hand_pos = {row[0]: int(row[2]) for row in batch_rows if row}
    hand_ok = hand_pos == {bid: b.review_pos for bid, b in case.batches.items()}
    outcome_rows = _rows(hand_path, "有限复核结果")[1:]
    outcome_count = len([r for r in outcome_rows if r])
    expected_count = sum(len(b.outcomes) for b in case.batches.values())
    report.add("H1", "来件交接表列出每批有限结果与位置",
               hand_ok and outcome_count == expected_count,
               f"位置表={hand_pos}；有限结果行数={outcome_count}（期望 {expected_count}）")

    # ---- receiving cap ------------------------------------------------------
    rec_rows = _rows(rec_path, "接收单")
    cap_value = None
    for row in rec_rows[1:]:
        if row and row[0] == "预留格上限_Q":
            cap_value = int(row[1])
    adopted = list(optimization["adopted_reserves"])
    cap_ok = cap_value == case.quota and len(adopted) <= case.quota
    report.add("R1", "预留格数量遵守接收单确切上限", cap_ok,
               f"接收单 Q={cap_value}；策略采用预留格 {len(adopted)} 个；"
               f"约束 |R|≤Q={case.quota}")

    # ---- old audit references -> exact original rows -----------------------
    audit_rows = _rows(audit_path, "考核引用")[1:]
    audit_results: List[Dict[str, Any]] = []
    audit_all_ok = True
    case_ref_by_aid = {ref.aid: ref for ref in case.audit_refs}
    for index, row in enumerate(audit_rows, start=2):  # spreadsheet row
        if not row:
            continue
        aid, assess_batch, expected_no, target_coord, _grid_formula, target_book, target_sheet = row[:7]
        # The grid reader opens with data_only=True, so a freshly written
        # cross-book formula (no cached value) appears blank; read the audit
        # formula cell through pyexcel-xlsx's coordinate-accurate Book wrapper
        # (openpyxl formula view), which is the same package's own Book API.
        formula = read_cell(audit_path, "考核引用", f"E{index}") or ""
        expected_formula = case_ref_by_aid[aid].formula
        m = FORMULA_RE.search(str(formula))
        formula_parse_ok = bool(m) and m.group(1) == target_book and m.group(2) == target_sheet and m.group(3) == target_coord
        formula_stored_ok = formula == expected_formula
        target_path = books / target_book
        actual_no = read_cell(target_path, target_sheet, target_coord)
        resolved = actual_no == expected_no
        audit_all_ok = audit_all_ok and (formula_parse_ok and formula_stored_ok and resolved)
        audit_results.append({
            "aid": aid, "assessment_batch": assess_batch,
            "audit_formula_cell": f"考核引用!E{index}",
            "formula": formula, "formula_parsed": formula_parse_ok,
            "formula_stored_at_audit_cell": formula_stored_ok,
            "target": f"{target_book}/{target_sheet}!{target_coord}",
            "expected_receipt_no": expected_no,
            "actual_cell_value": actual_no,
            "resolved_to_exact_original_row": resolved,
        })
    report.audit_results = audit_results
    report.add("A1", "旧审计表每条引用实测解析到凑齐成品的确切原行", audit_all_ok,
               f"{sum(1 for r in audit_results if r['resolved_to_exact_original_row'])}"
               f"/{len(audit_results)} 条引用全部命中原行号；公式与审计格存储一致")

    # ---- business-fixed cells ----------------------------------------------
    fixed_ok = True
    fixed_detail = []
    for fixed in case.fixed:
        path = books / f"{fixed.cell.book}.xlsx"
        value = read_cell(path, fixed.cell.sheet, fixed.cell.a1)
        ok = value == fixed.receipt_no
        fixed_ok = fixed_ok and ok
        fixed_detail.append(f"{fixed.fid}@{fixed.cell.page_ref}={value}{'✓' if ok else '✗'}")
    report.add("F1", "已出货固定格号在成品中原位保留", fixed_ok, "；".join(fixed_detail))

    # ---- realized placements land at planned anchor cells ------------------
    realized_key = scenario_key(case.realized_scenario())
    placements = optimization["realized_sim"].placements[realized_key]
    place_ok = True
    place_detail = []
    for rid, cell in sorted(placements.items()):
        path = books / f"{cell.book}.xlsx"
        value = read_cell(path, cell.sheet, cell.a1)
        expected_no = case.row_by_id(rid).receipt_no
        ok = value == expected_no
        place_ok = place_ok and ok
        place_detail.append(f"{rid}->{cell.page_ref}={value}{'✓' if ok else '✗'}")
    report.add("P1", "实到结果下每行落在策略分配的确切格号", place_ok,
               f"{len(placements)} 行全部就位；" + "；".join(place_detail))

    # ---- unused adopted reserves are genuinely empty -----------------------
    used_keys = {cell.key for cell in placements.values()}
    empty_checks = []
    empty_ok = True
    for key in adopted:
        book_stem, sheet, a1 = key.split("|")
        if key in used_keys:
            continue
        value = read_cell(books / f"{book_stem}.xlsx", sheet, a1)
        is_empty = value is None or value == ""
        empty_ok = empty_ok and is_empty
        empty_checks.append(f"{sheet}!{a1}={value!r}{'空✓' if is_empty else '非空✗'}")
    report.add("E1", "未被实到结果使用的预留格保持无内容（只占限额）", empty_ok,
               f"{len(empty_checks)} 个空预留格：" + "；".join(empty_checks))

    # ---- contradictory signature dossier adjudication ----------------------
    dos_rows = _rows(dos_path, "两边签格")[1:]
    claims = []
    for row in dos_rows:
        if not row:
            continue
        claims.append({
            "side": row[0], "batch": row[1], "signature_page": row[2],
            "signature_book": row[3], "signature_sheet": row[4],
            "signature_coord": row[5], "claimed_pos": int(row[6]),
            "claimed_oid": row[7], "text": row[8],
            "signature_cell_value": None, "matches_arrival": False, "cell_present": False,
        })
    realized_oid_b3 = case.realized["B3"]
    for claim in claims:
        sign_path = books / claim["signature_book"]
        value = read_cell(sign_path, claim["signature_sheet"], claim["signature_coord"])
        claim["signature_cell_value"] = value
        claim["cell_present"] = bool(value)
        claim["matches_arrival"] = (
            claim["batch"] == "B3"
            and claim["claimed_pos"] == case.batches["B3"].review_pos
            and claim["claimed_oid"] == realized_oid_b3
            and stream_facts_ok
        )
    valid = [c for c in claims if c["matches_arrival"] and c["cell_present"]]
    contradictory = [c for c in claims if not (c["matches_arrival"] and c["cell_present"])]
    verdict_page = contradictory[0]["signature_page"] if contradictory else None
    preserved_page = valid[0]["signature_page"] if valid else None
    adjudication_ok = (
        len(valid) == 1 and len(contradictory) == 1
        and verdict_page == case.shelved_signature_page
        and preserved_page == case.preserved_signature_page
    )
    dd_f05 = read_cell(books / f"{case.books['DD']}.xlsx", "油品验收", "A2")
    integrity_separated = dd_f05 == "YS-62749-F05"
    report.adjudication = {
        "rule": "签格有效性 = 档载(复核位置,结果编号)与该复核行到达时实到结果一致，"
                "且所声称签页的签格在凑齐成品中确有有效签署；两者矛盾时，"
                "与实到流水/成品不一致的一方签页应搁置。",
        "realized_B3": realized_oid_b3,
        "B3_position": case.batches["B3"].review_pos,
        "claims": claims,
        "shelved_signature_page": verdict_page,
        "preserved_signature_page": preserved_page,
        "DD_fixed_row_still_resolved": dd_f05,
        "fixed_reference_intact_after_shelving": integrity_separated,
    }
    report.add("D1", "两边签格矛盾档表裁定实际搁置页", adjudication_ok and integrity_separated,
               f"搁置={verdict_page}；保住={preserved_page}；"
               f"搁置丁处签页后 DD!A2 旧引用仍指向 {dd_f05}")

    # ---- policy robustness re-evaluation from disk-independent engine call -
    re_eval = evaluate_policy(case, set(optimization["optimal_early"]), set(adopted))
    scenario_report = []
    all_scenarios_ok = True
    for key, sim in re_eval.results.items():
        all_scenarios_ok = all_scenarios_ok and sim.feasible
        scenario_report.append({"scenario": key, "feasible": sim.feasible, "peak": sim.peak})
    robustness_ok = (
        re_eval.feasible and all_scenarios_ok
        and re_eval.worst_peak == optimization["best_peak"] == 4
        and optimization["realized_sim"].peak == 4
    )
    report.robustness = {
        "worst_peak": re_eval.worst_peak,
        "optimal_early": list(optimization["optimal_early"]),
        "adopted_reserve_count": len(adopted),
        "scenarios": scenario_report,
        "naive_violations": optimization.get("naive", {}).get("violations", []),
    }
    report.add("P0", "同一策略对全部8种批准结果可行且最坏峰值=4", robustness_ok,
               f"重算 W={re_eval.worst_peak}；8 情景全部 feasible；"
               f"最优先发集={list(optimization['optimal_early'])}")

    # ---- atomic batch timing evidence --------------------------------------
    dispatch_pos = optimization["realized_sim"].dispatch_pos
    atomic_ok = (
        dispatch_pos.get("R01") == 9 and dispatch_pos.get("R02") == 9
        and dispatch_pos.get("R05") == 17 and dispatch_pos.get("R07") == 17
    )
    naive = optimization.get("naive", {})
    report.add("B1", "共享备选格整批原子验、先到不抢占", atomic_ok and bool(naive.get("violations")),
               f"R01/R02 均在第9位 B1 到达后同批发掉；R07 撤销顺延至第17位与 B3 同批；"
               f"朴素先到策略复现 {len(naive.get('violations', []))} 起抢占冲突")

    report.ok = all(item.passed for item in report.items)
    return report
