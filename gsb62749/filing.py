"""Write all xlsx artefacts with pyexcel-xlsx (forward-only append writer).

The acceptance books are assembled in one forward pass per page from the
computed slot layout: header row first, then every planned coordinate row in
order.  Adopted reserve slots that no realized result uses are emitted as
empty rows so their 格号 stays at the exact planned coordinate (and they count
only against the 接收单 quota).  No row is ever rewritten or moved after a
page is saved.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import pyexcel_xlsx
from pyexcel_xlsx.book import Book

from .case import HEADER, N_COLS
from .engine import scenario_key
from .model import Case, Cell, ReceiptRow

OUT_SUBDIRS = ("inputs", "books", "trace")

DISPLAY = {
    "F01": ("动力煤 Q5500", "1200 吨"),
    "F02": ("动力煤 Q5000", "860 吨"),
    "F03": ("铁矿石 62%", "3200 吨"),
    "F04": ("小麦 三等", "2100 吨"),
    "F05": ("车用汽油 92#", "480 千升"),
    "R01": ("动力煤 Q5500", "960 吨"),
    "R02": ("动力煤 Q5000", "740 吨"),
    "R03": ("铁矿石 62%", "1500 吨"),
    "R04": ("铁矿石 65%", "1100 吨"),
    "R05": ("车用柴油 0#", "620 千升"),
    "R06": ("球团矿", "980 吨"),
    "R07": ("航空煤油", "300 千升"),
    "R08": ("玉米 二等", "1750 吨"),
    "R09": ("车用汽油 95#", "540 千升"),
    "R10": ("车用汽油 92#", "700 千升"),
}

ACCEPTANCE_BOOK_IDS = ["DA", "DB", "DC", "DD", "DE"]


def ensure_out_dirs(out_dir: Path) -> Dict[str, Path]:
    dirs = {name: out_dir / name for name in OUT_SUBDIRS}
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs


def save_book(path: Path, sheets: Dict[str, List[List[Any]]]) -> None:
    pyexcel_xlsx.save_data(str(path), sheets)


# ---------------------------------------------------------------------------
# Input workbooks (the incoming dossier)
# ---------------------------------------------------------------------------

def write_input_workbooks(dirs: Dict[str, Path], case: Case) -> Dict[str, Path]:
    inputs = dirs["inputs"]
    paths: Dict[str, Path] = {}

    # 01 one-pass stream -----------------------------------------------------
    stream_rows: List[List[Any]] = [[
        "流水位置", "事件类型", "对象编号", "原行号", "货种", "携带候选部门",
        "携带候选格", "复核批", "复核行实到结果", "备注",
    ]]
    for event in sorted(case.events, key=lambda e: e.pos):
        if event.kind == "fixed":
            fixed = case.fixed_by_id(event.ref)
            stream_rows.append([
                event.pos, "已出货固定行", fixed.fid, fixed.receipt_no,
                case.cargo_names[fixed.cargo], case.departments[fixed.dept],
                fixed.cell.page_ref, "（出货前固定）", "", "业务固定格号，审计引用",
            ])
        elif event.kind == "row":
            row = case.row_by_id(event.ref)
            depts = " / ".join(dict.fromkeys(
                case.departments[option.dept] for option in row.candidates))
            cells = " / ".join(option.cell.page_ref for option in row.candidates)
            stream_rows.append([
                event.pos, "原始收据行", row.rid, row.receipt_no,
                case.cargo_names[row.cargo], depts, cells,
                row.batch or "无", "", row.note,
            ])
        else:
            batch = case.batches[event.ref]
            outcome = batch.outcome(event.actual_oid) if event.actual_oid else None
            stream_rows.append([
                event.pos, "复核行", batch.bid, f"复核批 {batch.title}", "",
                "", "", batch.bid, event.actual_oid or "",
                f"结果仅在本行到达时可读：{outcome.label if outcome else ''}",
            ])
    path_flow = inputs / f"{case.books['FLOW']}.xlsx"
    save_book(path_flow, {"一次性流水": stream_rows})
    paths["flow"] = path_flow

    # 02 incoming handover list ----------------------------------------------
    batch_rows: List[List[Any]] = [[
        "复核批", "批次说明", "复核行在流水的确切位置", "有限结果数",
    ]]
    outcome_rows: List[List[Any]] = [[
        "复核批", "结果编号", "有限复核结果说明", "批准部门", "撤销部门",
        "顺延安排", "实际批准页",
    ]]
    for bid, batch in case.batches.items():
        batch_rows.append([bid, batch.title, batch.review_pos, len(batch.outcomes)])
        for outcome in batch.outcomes:
            depts = " / ".join(sorted({case.departments[d] for d in outcome.assign.values()}))
            revokes = " / ".join(sorted(case.departments[d] for d in outcome.revokes))
            defer = " / ".join(f"{rid}->{target}" for rid, target in outcome.defer.items())
            page = case.departments.get(
                {"DA": "D_A", "DB": "D_B", "DC": "D_C", "DD": "D_D", "DE": "D_E"}.get(
                    outcome.approved_page or "", ""), outcome.approved_page or "")
            outcome_rows.append([
                bid, outcome.oid, outcome.label, depts, revokes, defer, page,
            ])
    path_hand = inputs / f"{case.books['HAND']}.xlsx"
    save_book(path_hand, {"批次": batch_rows, "有限复核结果": outcome_rows})
    paths["handover"] = path_hand

    # 03 external audit table (old references) -------------------------------
    audit_rows: List[List[Any]] = [[
        "引用编号", "考核批", "应指原行号", "目标格", "引用公式（旧审计表）",
        "目标簿", "目标页",
    ]]
    for ref in case.audit_refs:
        audit_rows.append([
            ref.aid, ref.assessment_batch, ref.expected_receipt_no, ref.target.a1,
            ref.formula, ref.target.book + ".xlsx", ref.target.sheet,
        ])
    path_audit = inputs / f"{case.books['AUD']}.xlsx"
    save_book(path_audit, {"考核引用": audit_rows,
                           "审计说明": [["旧外部审计表引用保持原样；成品凑齐后逐格实测解析"]]})
    paths["audit"] = path_audit

    # 04 receiving list with exact reserve cap --------------------------------
    receiving_rows: List[List[Any]] = [
        ["接收单项目", "值", "说明"],
        ["预留格上限_Q", case.quota, "接收单上的确切上限：提前选好的无内容预留格总数不得超过"],
        ["空预留格计量", "只占限额", "空预留格不计入同时暂存原始收据行数"],
        ["已固定格号", len(case.fixed), "已出货格号与旧审计引用，任何结果下不得移动"],
        ["案例编号", case.cid, case.title],
    ]
    path_rec = inputs / f"{case.books['REC']}.xlsx"
    save_book(path_rec, {"接收单": receiving_rows})
    paths["receiving"] = path_rec

    # 05 contradictory signature dossier -------------------------------------
    dossier_rows: List[List[Any]] = [[
        "档别", "复核批", "签页名称", "签页所在簿", "签格页", "签格坐标",
        "档载复核位置", "档载批准结果", "档表原文",
    ]]
    for claim in case.dossier:
        dossier_rows.append([
            claim.side, claim.batch, claim.signature_page,
            claim.signature_book + ".xlsx", claim.signature_sheet,
            claim.signature_coord, claim.claimed_pos, claim.claimed_oid, claim.text,
        ])
    path_dos = inputs / f"{case.books['DOS']}.xlsx"
    save_book(path_dos, {"两边签格": dossier_rows})
    paths["dossier"] = path_dos
    return paths


# ---------------------------------------------------------------------------
# Finished acceptance workbooks (one per department book)
# ---------------------------------------------------------------------------

def _receipt_values(case: Case, rid: str, cell: Cell, status: str) -> List[Any]:
    row = case.row_by_id(rid)
    spec, qty = DISPLAY.get(rid, ("", ""))
    dept_ids = list(dict.fromkeys(o.dept for o in row.candidates if o.cell.key == cell.key))
    if not dept_ids:
        dept_ids = [o.dept for o in row.candidates]
    dept_text = " / ".join(case.departments[d] for d in dept_ids)
    candidate_text = " / ".join(dict.fromkeys(
        case.departments[o.dept] for o in row.candidates))
    return [
        row.receipt_no, case.cargo_names[row.cargo], spec, qty,
        candidate_text, row.batch or "无", cell.page_ref, status,
    ]


def _fixed_values(case: Case, fixed) -> List[Any]:
    spec, qty = DISPLAY.get(fixed.fid, ("", ""))
    cited = any(ref.target.key == fixed.cell.key for ref in case.audit_refs)
    status = "已出货·业务固定格号" + ("·旧审计引用目标" if cited else "")
    return [
        fixed.receipt_no, case.cargo_names[fixed.cargo], spec, qty,
        case.departments[fixed.dept], "出货前固定", fixed.cell.page_ref, status,
    ]


def _signature_sheet_rows(case: Case, book_id: str) -> List[List[Any]]:
    book_stem = case.books[book_id]
    if book_id == "DD":
        return [
            ["验收签认页（签格固定在 B4）", None],
            ["关联复核批", "B3（油品撤销复核）"],
            ["流水复核行位置", "第13位 B4 撤销丁处；第17位 B3 接续批准"],
            ["签格（签字/盖章）", None],
            ["签页编号", case.shelved_signature_page],
            ["裁定", "搁置：实到结果为 B3-approve-de，丁处签格 B4 无有效签署；"
                       "丁处验收表内 F05 固定行与 AR-04 旧引用仍原样保留"],
        ]
    if book_id == "DE":
        return [
            ["验收签认页（签格固定在 B4）", None],
            ["关联复核批", "B3（油品接续批准）"],
            ["流水复核行位置", 17],
            ["签格（签字/盖章）", "戊验收处 核准签认 GSB62749/B3（实到 B3-approve-de）"],
            ["签页编号", case.preserved_signature_page],
            ["裁定", "保住：与第17位实到复核结果及凑齐成品一致，B4 签格有效"],
        ]
    batch_map = {"DA": ("B1", "甲验收处 签认 GSB62749/B1 煤炭整批"),
                 "DB": ("B2", "乙验收处 签认 GSB62749/B2 矿石确认批"),
                 "DC": ("R08/固定", "丙验收处 签认 GSB62749/粮食到件即发")}
    bid, sign_text = batch_map[book_id]
    return [
        ["验收签认页（签格固定在 B4）", None],
        ["关联复核批", bid],
        ["签格（签字/盖章）", sign_text],
        ["签页编号", f"签页_{book_id}_常规"],
        ["裁定", "保住：固定格与先发格在任何批准结果下均不移动"],
    ]


def build_acceptance_books(
    dirs: Dict[str, Path],
    case: Case,
    optimization: Dict[str, Any],
) -> Dict[str, Path]:
    books_dir = dirs["books"]
    realized_key = scenario_key(case.realized_scenario())
    realized_sim = optimization["realized_sim"]
    placements: Dict[str, Cell] = realized_sim.placements[realized_key]
    early_set = set(optimization["optimal_early"])
    reserve_cells: List[Cell] = optimization["reserve_cells"]
    adopted_keys = set(optimization["adopted_reserves"])

    paths: Dict[str, Path] = {}
    for book_id in ACCEPTANCE_BOOK_IDS:
        book_stem = case.books[book_id]
        data_sheet = case.sheets[book_id]
        content_by_row: Dict[int, List[Any]] = {}

        for fixed in case.fixed:
            if fixed.cell.book == book_stem and fixed.cell.sheet == data_sheet:
                content_by_row[fixed.cell.row] = _fixed_values(case, fixed)

        for rid, cell in placements.items():
            if cell.book != book_stem or cell.sheet != data_sheet:
                continue
            status = ("到件先发：候选部门在全部批准结果下不变"
                      if rid in early_set else "复核行到达后整批原子落格")
            content_by_row[cell.row] = _receipt_values(case, rid, cell, status)

        planned_rows = [1] + list(content_by_row.keys())
        for cell in reserve_cells:
            if cell.book == book_stem and cell.sheet == data_sheet and cell.key in adopted_keys:
                planned_rows.append(cell.row)
        max_row = max(planned_rows)

        data_rows: List[List[Any]] = [HEADER]
        for row_index in range(2, max_row + 1):
            if row_index in content_by_row:
                data_rows.append(content_by_row[row_index])
            else:
                data_rows.append([None] * N_COLS)

        sheets = {data_sheet: data_rows, "签认页": _signature_sheet_rows(case, book_id)}
        path = books_dir / f"{book_stem}.xlsx"
        save_book(path, sheets)
        paths[book_id] = path
    return paths


def read_cell(path: Path, sheet: str, coord: str) -> Any:
    book = Book(str(path))
    try:
        return book[sheet][coord].value
    finally:
        book.close()
