#!/usr/bin/env python3
"""
End-to-end scenario driver for GSB1109-PERSONAL-62802 (TinyDB 选集留痕).

It replays the corrected-receipt story exactly as specified:

1. The original material walks original rows 8, 2, 5 with
   (approved=true, quantity=0), (approved=false, quantity=3),
   (approved=false, quantity=0).
2. The query ``approved OR quantity > 0`` is checked in both written orders;
   both select only 8 and 2 and the two writings share one selection under
   the same table contract while keeping separate trails.
3. A current receipt changes only row 8's quantity to 1: the selection stays
   [8, 2] and quantity-first at row 8 reads only ``quantity``.
4. An old-version receipt allowing explicit nulls changes rows 8 and 2 to null;
   its paper order writes row 2 first.  Applied by original row as one whole
   sheet, approval-first stops at row 2 (first error) and quantity-first stops
   at row 8.  The two outcomes are different, so no selection is shared.
5. The trace archive is reopened from a fresh TinyDB instance: the old receipt
   still yields its old selection and the exact conditions traversed.

Outputs (under ``artifacts/gsb62802/``):

- ``material.json``        the updated material table (whole confirmed version)
- ``receipt-old-null.json`` the old-version null receipt as fetched on paper
- ``trace_archive.json``   TinyDB archive of receipts + selection traces
- ``report.json``          full structured report incl. row provenance

Run with the workspace virtualenv::

    .venv/bin/python scripts/gsb62802_audit.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tinydb import TinyDB, Query  # noqa: E402
from tinydb.table import Document  # noqa: E402
from tinydb.trace import (  # noqa: E402
    OR,
    AuditWarehouse,
    CorrectionReceipt,
    Predicate,
    SelectionLedger,
    TinyDBTraceStore,
    Writing,
)

OUT_DIR = ROOT / "artifacts" / "gsb62802"
MATERIAL_PATH = OUT_DIR / "material.json"
ARCHIVE_PATH = OUT_DIR / "trace_archive.json"
OLD_RECEIPT_PATH = OUT_DIR / "receipt-old-null.json"
REPORT_PATH = OUT_DIR / "report.json"

ORIGINAL_ROWS = [
    (8, {"approved": True, "quantity": 0}),
    (2, {"approved": False, "quantity": 3}),
    (5, {"approved": False, "quantity": 0}),
]


def approval_first() -> Writing:
    return Writing(
        "approval_first",
        OR(
            Predicate("approved", "truthy", label="批准"),
            Predicate("quantity", ">", 0, label="数量大于零"),
        ),
        description="批准优先：批准 OR 数量大于零",
    )


def quantity_first() -> Writing:
    return Writing(
        "quantity_first",
        OR(
            Predicate("quantity", ">", 0, label="数量大于零"),
            Predicate("approved", "truthy", label="批准"),
        ),
        description="数量优先：数量大于零 OR 批准",
    )


def trace_brief(trace: Any) -> Dict[str, Any]:
    return {
        "trace_id": trace.trace_id,
        "writing_id": trace.writing_id,
        "kind": trace.kind,
        "status": trace.status,
        "selection": list(trace.selection),
        "first_error": trace.first_error.to_dict()
        if trace.first_error
        else None,
        "selection_id": trace.selection_id,
        "share": trace.share.to_dict() if trace.share else None,
        "documents": [
            {
                "doc_id": doc.doc_id,
                "matched": doc.matched,
                "stopped": doc.stopped,
                "fields_read": [list(step.field) for step in doc.steps],
                "operator_order": [step.operator for step in doc.steps],
                "actuals": [step.actual for step in doc.steps],
                "results": [step.result for step in doc.steps],
                "errors": [
                    step.error.to_dict() if step.error else None
                    for step in doc.steps
                ],
                "skipped": [item.to_dict() for item in doc.skipped],
                "document_error": doc.error.to_dict() if doc.error else None,
            }
            for doc in trace.documents
        ],
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for path in (MATERIAL_PATH, ARCHIVE_PATH, REPORT_PATH):
        if path.exists():
            path.unlink()

    report: Dict[str, Any] = {
        "scenario": "GSB1109-PERSONAL-62802",
        "stages": {},
    }

    # --- 0. Original material, true order 8, 2, 5 -----------------------
    material_db = TinyDB(str(MATERIAL_PATH))
    table = material_db.table("核仓")
    for doc_id, document in ORIGINAL_ROWS:
        table.insert(Document(dict(document), doc_id=doc_id))
    true_order = [doc.doc_id for doc in table]
    assert true_order == [8, 2, 5], true_order

    archive_db = TinyDB(str(ARCHIVE_PATH))
    store = TinyDBTraceStore(archive_db)
    ledger = SelectionLedger()
    warehouse = AuditWarehouse(table, store=store, ledger=ledger)

    writings = [approval_first(), quantity_first()]

    # --- 1. Baseline: both writings collect only 8 and 2 -----------------
    base_receipt = CorrectionReceipt.create(
        "R-BASE", [], title="原表首次核对底单（无更正）"
    )
    store.save_receipt(base_receipt)
    base_traces = warehouse.check_material(writings, receipt_id="R-BASE")
    assert [trace.selection for trace in base_traces] == [[8, 2], [8, 2]]
    assert base_traces[1].share.shared is True
    assert base_traces[1].selection_id == base_traces[0].selection_id

    report["stages"]["baseline_original"] = {
        "true_table_order": true_order,
        "contract": base_traces[0].contract.to_dict(),
        "traces": [trace_brief(trace) for trace in base_traces],
        "sharing": {
            "shared_selection_id": base_traces[0].selection_id,
            "canonical_trace_id": base_traces[0].trace_id,
            "second_writing_shares": base_traces[1].share.shared,
            "rule": "same table contract with equal hits and first error",
        },
    }

    # --- 2. Current correction: only row 8 quantity -> 1 ------------------
    receipt_q1 = CorrectionReceipt.create(
        "R-Q1",
        [(8, "quantity", 1)],
        title="本次更正回单：单改原行 8 的数量为 1",
    )
    run_q1 = warehouse.process_receipt(receipt_q1, [quantity_first()])
    q1_trace = run_q1.traces[0]
    assert q1_trace.selection == [8, 2]
    doc8_q1 = q1_trace.document(8)
    assert doc8_q1.read_fields() == [("quantity",)]
    assert doc8_q1.steps[0].actual == 1

    report["stages"]["single_row_change_8_quantity_1"] = {
        "application": run_q1.application.to_dict(),
        "trace": trace_brief(q1_trace),
        "note": "选择不变 [8,2]；数量优先在原行 8 已因 quantity=1 短路，只查数量",
    }

    # --- 3. Old-version null receipt, paper order 2 first, then 8 --------
    old_null_receipt_dict = {
        "receipt_id": "R-OLD-NULL",
        "title": "旧版回单：允许明确空值，同时把 8、2 的数量改成 null（纸上先写 2）",
        "allow_explicit_null": True,
        "version": "old-v1",
        "changes": [
            {"row": 2, "field": "quantity", "value": None, "paper_order": 0},
            {"row": 8, "field": "quantity", "value": None, "paper_order": 1},
        ],
    }
    OLD_RECEIPT_PATH.write_text(
        json.dumps(old_null_receipt_dict, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    old_receipt = CorrectionReceipt.from_dict(
        json.loads(OLD_RECEIPT_PATH.read_text(encoding="utf-8"))
    )
    assert old_receipt.paper_row_order() == [2, 8]
    assert old_receipt.allow_explicit_null is True

    run_null = warehouse.process_receipt(old_receipt, writings)
    null_ap, null_qt = run_null.traces
    assert null_ap.status == "error" and null_ap.first_error.doc_id == 2
    assert null_qt.status == "error" and null_qt.first_error.doc_id == 8
    assert null_ap.selection == [8]
    assert null_qt.selection == []
    assert null_ap.share.shared is False and null_qt.share.shared is False

    # Same story through ordinary stock TinyDB queries (hooked tracing).
    query_ap = (Query().approved == True) | (Query().quantity > 0)  # noqa: E712
    query_qt = (Query().quantity > 0) | (Query().approved == True)  # noqa: E712
    plain_ap = warehouse.run_query(
        query_ap,
        writing_id="plain_approval_first",
        receipt_id="R-OLD-NULL",
        contract=run_null.application.contract,
    )
    plain_qt = warehouse.run_query(
        query_qt,
        writing_id="plain_quantity_first",
        receipt_id="R-OLD-NULL",
        contract=run_null.application.contract,
    )
    assert plain_ap.first_error.doc_id == 2
    assert plain_qt.first_error.doc_id == 8

    final_material = {
        str(doc_id): dict(document)
        for doc_id, document in table._read_table().items()
    }
    report["stages"]["old_null_receipt_whole_sheet"] = {
        "receipt_source_file": str(OLD_RECEIPT_PATH.relative_to(ROOT)),
        "paper_row_order": old_receipt.paper_row_order(),
        "application": run_null.application.to_dict(),
        "final_material_version": final_material,
        "plan_traces": [trace_brief(trace) for trace in run_null.traces],
        "plain_query_traces": [trace_brief(plain_ap), trace_brief(plain_qt)],
        "delivery": "两种写法都按真正停下的位置交；未产生只改一条的中间回执",
    }

    material_db.close()
    archive_db.close()

    # --- 4. Reopen the old receipt from the persisted archive -------------
    reopen_db = TinyDB(str(ARCHIVE_PATH))
    reopen_store = TinyDBTraceStore(reopen_db)
    reopened_receipt = reopen_store.get_receipt("R-OLD-NULL")
    reopened_base = reopen_store.traces_for_receipt("R-BASE")
    reopened_q1 = reopen_store.traces_for_receipt("R-Q1")
    reopened_null = reopen_store.traces_for_receipt("R-OLD-NULL")
    reopen_db.close()

    assert reopened_receipt is not None
    assert reopened_receipt.paper_row_order() == [2, 8]
    assert {t.writing_id: t.selection for t in reopened_base} == {
        "approval_first": [8, 2],
        "quantity_first": [8, 2],
    }
    reopened_ap = next(
        t for t in reopened_base if t.writing_id == "approval_first"
    )
    assert reopened_ap.document(8).read_fields() == [("approved",)]
    assert reopened_ap.document(2).read_fields() == [
        ("approved",),
        ("quantity",),
    ]
    reopened_null_by_writing = {t.writing_id: t for t in reopened_null}
    assert reopened_null_by_writing["approval_first"].first_error.doc_id == 2
    assert reopened_null_by_writing["quantity_first"].first_error.doc_id == 8
    assert len(reopened_q1) == 1

    report["reopened_from_archive"] = {
        "archive_file": str(ARCHIVE_PATH.relative_to(ROOT)),
        "receipts_reopened": ["R-BASE", "R-Q1", "R-OLD-NULL"],
        "old_receipt_paper_rows": reopened_receipt.paper_row_order(),
        "R-BASE_old_selection": {
            t.writing_id: list(t.selection) for t in reopened_base
        },
        "R-BASE_traversed_conditions": {
            t.writing_id: [
                {
                    "doc_id": doc.doc_id,
                    "fields_read": [list(f) for f in doc.read_fields()],
                    "results": [step.result for step in doc.steps],
                    "skipped": [list(item.field) for item in doc.skipped],
                }
                for doc in t.documents
            ]
            for t in reopened_base
        },
        "R-OLD-NULL_true_stops": {
            t.writing_id: {
                "status": t.status,
                "selection_prefix": list(t.selection),
                "first_error": t.first_error.to_dict()
                if t.first_error
                else None,
            }
            for t in reopened_null
        },
    }

    # --- 5. Explicit row provenance: live rows vs reopened old material --
    live_visited = {}
    for stage in (
        "baseline_original",
        "single_row_change_8_quantity_1",
        "old_null_receipt_whole_sheet",
    ):
        stage_report = report["stages"][stage]
        stage_traces = list(stage_report.get("traces", []))
        if stage_report.get("trace"):
            stage_traces.append(stage_report["trace"])
        stage_traces.extend(stage_report.get("plain_query_traces", []))
        for trace in stage_traces:
            live_visited[trace["trace_id"]] = [
                doc["doc_id"] for doc in trace["documents"]
            ]

    report["row_provenance"] = {
        "this_run_live_from_material": {
            "true_table_order_walked": [8, 2, 5],
            "receipt_target_rows": {
                "R-Q1": {
                    "paper_rows": [8],
                    "applied_table_order": [8],
                    "columns": {"quantity": 1},
                },
                "R-OLD-NULL": {
                    "paper_rows": [2, 8],
                    "applied_table_order": [8, 2],
                    "columns": {"quantity": None},
                    "allow_explicit_null": True,
                    "source": "旧版回单 receipt-old-null.json",
                },
            },
            "rows_visited_per_live_trace": live_visited,
            "note": "回单按原行/原栏/新值整单一次更新；未列名的原行不重取、不改动",
        },
        "reopened_along_old_materials": {
            "archive_file": str(ARCHIVE_PATH.relative_to(ROOT)),
            "rows_referenced_by_reopened_R-BASE": [8, 2, 5],
            "rows_referenced_by_reopened_R-OLD-NULL": [8, 2],
            "old_selection_R-BASE": {
                "approval_first": [8, 2],
                "quantity_first": [8, 2],
            },
            "old_traversal_preserved": True,
            "note": "重开旧回单只读取存档选集与当时真实走过的条件，不重新查询当前材料",
        },
    }

    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("=== GSB1109-PERSONAL-62802 选集留痕场景回放 ===")
    print(
        "原表真实顺序:",
        true_order,
        "| 行: 8=(批准真,数量0) 2=(批准假,数量3) 5=(批准假,数量0)",
    )
    print(
        "基线两种写法选集:",
        base_traces[0].selection,
        base_traces[1].selection,
        "| 共用选集:",
        base_traces[1].selection_id,
    )
    print(
        "R-Q1 单改 8.quantity=1 后选集:",
        q1_trace.selection,
        "| 数量优先在 8 实读字段:",
        doc8_q1.read_fields(),
    )
    print("旧空值回单(纸上先写2):")
    print(
        "  批准优先 -> 状态",
        null_ap.status,
        "| 命中前缀",
        null_ap.selection,
        "| 首错: 原行",
        null_ap.first_error.doc_id,
        null_ap.first_error.field,
        null_ap.first_error.error.type,
    )
    print(
        "  数量优先 -> 状态",
        null_qt.status,
        "| 命中前缀",
        null_qt.selection,
        "| 首错: 原行",
        null_qt.first_error.doc_id,
        null_qt.first_error.field,
        null_qt.first_error.error.type,
    )
    print("  两种首错不同 -> 不共用选集；均按真正停下位置交，无中间回执")
    print(
        "重开存档 R-BASE 旧选集:",
        {t.writing_id: t.selection for t in reopened_base},
    )
    print(
        "重开存档 R-OLD-NULL 首错位置:",
        {
            w: (t.first_error.doc_id if t.first_error else None)
            for w, t in reopened_null_by_writing.items()
        },
    )
    print(
        "本次实时取用原行: R-Q1 改 [8]；R-OLD-NULL 按原行整单改 [8,2]（纸序 [2,8]）；"
        "基线遍历 [8,2,5]，空值趟分别止于 [8,2] 与 [8]"
    )
    print(
        "沿旧材料重开: 存档 R-BASE 旧选集 [8,2] 及逐字段核对经过；"
        "R-OLD-NULL 当时两条错误轨迹（首错 2 / 8）"
    )
    print("报告已写入:", REPORT_PATH.relative_to(ROOT))
    print("档案已写入:", ARCHIVE_PATH.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
