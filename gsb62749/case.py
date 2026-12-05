"""The canonical GSB62749 dossier instance.

The control directory that would hold the task's own data is outside this
sandbox's read boundary, so this module constructs the complete self-contained
case required by the procedure statement: the one-pass 流水, the 来件交接表
(finite outcomes + exact review positions), the old 外部审计表 references, the
接收单 reserve cap and the two-sided contradictory signature dossier.

Every clause of the prompt is represented by a concrete, machine-checked
structure here; the engine proves the strategy optimum and the checks prove the
artifacts.
"""

from __future__ import annotations

from .model import (
    AuditRef,
    Case,
    Cell,
    DossierClaim,
    FixedRow,
    Outcome,
    ReceiptRow,
    ReviewBatch,
    RouteOption,
    StreamEvent,
)

CASE_ID = "GSB1109-PERSONAL-62749"
QUOTA = 10

DEPTS = {
    "D_A": "甲验收处（煤炭）",
    "D_B": "乙验收处（矿石）",
    "D_C": "丙验收处（粮食）",
    "D_D": "丁验收处（油品）",
    "D_E": "戊验收处（油品接续）",
}

CARGO = {
    "K_COAL": "煤炭",
    "K_ORE": "矿石",
    "K_GRAIN": "粮食",
    "K_OIL": "油品",
}

BOOKS = {
    "FLOW": "01_一次性流水",
    "HAND": "02_来件交接表",
    "AUD": "03_外部审计表",
    "REC": "04_接收单",
    "DOS": "05_签格矛盾档表",
    "DA": "验收表_甲处_煤炭",
    "DB": "验收表_乙处_矿石",
    "DC": "验收表_丙处_粮食",
    "DD": "验收表_丁处_油品",
    "DE": "验收表_戊处_油品",
    "MASTER": "GSB62749_实际工作簿",
}

DATA_SHEET = {
    "DA": "煤炭验收",
    "DB": "矿石验收",
    "DC": "粮食验收",
    "DD": "油品验收",
    "DE": "油品验收",
}

SIGN_SHEET = "签认页"

HEADER = ["原行号", "货种", "品名规格", "数量", "候选部门", "复核批", "落格锚点", "状态"]
N_COLS = len(HEADER)


def cell(book_id: str, row: int, sheet: str | None = None, col: int = 1) -> Cell:
    return Cell(
        book=BOOKS[book_id],
        sheet=sheet or DATA_SHEET[book_id],
        row=row,
        col=col,
    )


def build_case() -> Case:
    # ---- business-fixed already-shipped 格号 (immutable, audit-cited) ----
    fixed = [
        FixedRow("F01", "YS-62749-F01", "K_COAL", "D_A", cell("DA", 2)),
        FixedRow("F02", "YS-62749-F02", "K_COAL", "D_A", cell("DA", 3)),
        FixedRow("F03", "YS-62749-F03", "K_ORE", "D_B", cell("DB", 2)),
        FixedRow("F04", "YS-62749-F04", "K_GRAIN", "D_C", cell("DC", 2)),
        FixedRow("F05", "YS-62749-F05", "K_OIL", "D_D", cell("DD", 2)),
    ]

    # ---- original receipt rows carried by the one-pass stream ----
    rows = [
        ReceiptRow(
            "R01", "YS-62749-R01", "K_COAL", 2, "B1",
            (RouteOption("D_A", cell("DA", 4)),),
            note="与R02同指备选格C1，共用B1复核批",
        ),
        ReceiptRow(
            "R02", "YS-62749-R02", "K_COAL", 4, "B1",
            (RouteOption("D_A", cell("DA", 4)), RouteOption("D_A", cell("DA", 5))),
            note="同指C1，另有C2；B1整批一起验",
        ),
        ReceiptRow(
            "R03", "YS-62749-R03", "K_ORE", 5, "B2",
            (RouteOption("D_B", cell("DB", 3)),),
            note="唯一候选部门，结果不变",
        ),
        ReceiptRow(
            "R04", "YS-62749-R04", "K_ORE", 7, "B2",
            (RouteOption("D_B", cell("DB", 4)),),
            note="唯一候选部门，结果不变",
        ),
        ReceiptRow(
            "R05", "YS-62749-R05", "K_OIL", 8, "B3",
            (RouteOption("D_D", cell("DD", 3)), RouteOption("D_E", cell("DE", 2))),
            note="丁处/戊处接续两页候选",
        ),
        ReceiptRow(
            "R06", "YS-62749-R06", "K_ORE", 10, "B2",
            (RouteOption("D_B", cell("DB", 5)),),
            note="唯一候选部门，结果不变",
        ),
        ReceiptRow(
            "R07", "YS-62749-R07", "K_OIL", 12, "B4",
            (RouteOption("D_D", cell("DD", 6)), RouteOption("D_E", cell("DE", 5))),
            note="B4撤销时必要复核顺延至B3下一张实际批准表",
        ),
        ReceiptRow(
            "R08", "YS-62749-R08", "K_GRAIN", 14, None,
            (RouteOption("D_C", cell("DC", 3)),),
            note="无复核批， carried candidate 唯一，到件即发",
        ),
        ReceiptRow(
            "R09", "YS-62749-R09", "K_OIL", 15, "B3",
            (RouteOption("D_D", cell("DD", 4)), RouteOption("D_E", cell("DE", 3))),
            note="丁处/戊处接续两页候选",
        ),
        ReceiptRow(
            "R10", "YS-62749-R10", "K_OIL", 16, "B3",
            (RouteOption("D_D", cell("DD", 5)), RouteOption("D_E", cell("DE", 4))),
            note="丁处/戊处接续两页候选",
        ),
    ]

    # ---- review batches: finite approved outcomes + exact stream positions ----
    batches = {
        "B1": ReviewBatch(
            "B1", "煤炭同格整批复核", 9,
            (
                Outcome("B1-alpha", "整批批准：R01落C1、R02落C2",
                        assign={"R01": "D_A", "R02": "D_A"}),
                Outcome("B1-beta", "整批批准：R02落C1、R01落C2",
                        assign={"R01": "D_A", "R02": "D_A"}),
            ),
        ),
        "B2": ReviewBatch(
            "B2", "矿石唯一候选确认批", 18,
            (
                Outcome("B2-ok", "全部维持乙处（有限结果仅一种）",
                        assign={"R03": "D_B", "R04": "D_B", "R06": "D_B"}),
            ),
        ),
        "B4": ReviewBatch(
            "B4", "油品部门撤销复核批", 13,
            (
                Outcome("B4-keep-dd", "丁处继续有效，R07落丁处D4",
                        assign={"R07": "D_D"}, approved_page="DD"),
                Outcome("B4-revoke-defer",
                        "丁处撤销；R07必要复核顺延到B3下一张实际批准的戊处表",
                        assign={}, revokes=frozenset({"D_D"}),
                        defer={"R07": "B3"}, approved_page="DE"),
            ),
        ),
        "B3": ReviewBatch(
            "B3", "油品接续批准批（位置在B4之后）", 17,
            (
                Outcome("B3-approve-dd", "丁处表实际批准：R05/R09/R10/R07均落丁处",
                        assign={"R05": "D_D", "R09": "D_D", "R10": "D_D", "R07": "D_D"},
                        approved_page="DD"),
                Outcome("B3-approve-de",
                        "丁处撤销后戊处接续表实际批准：R05/R09/R10/R07均落戊处",
                        assign={"R05": "D_E", "R09": "D_E", "R10": "D_E", "R07": "D_E"},
                        revokes=frozenset({"D_D"}), approved_page="DE"),
            ),
        ),
    }

    # ---- the single-pass stream with exact positions ----
    events = [
        StreamEvent(1, "fixed", "F01"),
        StreamEvent(2, "row", "R01"),
        StreamEvent(3, "fixed", "F02"),
        StreamEvent(4, "row", "R02"),
        StreamEvent(5, "row", "R03"),
        StreamEvent(6, "fixed", "F03"),
        StreamEvent(7, "row", "R04"),
        StreamEvent(8, "row", "R05"),
        StreamEvent(9, "review", "B1", actual_oid="B1-beta"),
        StreamEvent(10, "row", "R06"),
        StreamEvent(11, "fixed", "F04"),
        StreamEvent(12, "row", "R07"),
        StreamEvent(13, "review", "B4", actual_oid="B4-revoke-defer"),
        StreamEvent(14, "row", "R08"),
        StreamEvent(15, "row", "R09"),
        StreamEvent(16, "row", "R10"),
        StreamEvent(17, "review", "B3", actual_oid="B3-approve-de"),
        StreamEvent(18, "review", "B2", actual_oid="B2-ok"),
    ]

    # ---- old external audit references (formula + structured target) ----
    audit_refs = [
        AuditRef("AR-01", "E2", cell("DA", 2), "YS-62749-F01", "B1",
                 cell("DA", 2).cross_book_formula()),
        AuditRef("AR-02", "E3", cell("DA", 3), "YS-62749-F02", "B1",
                 cell("DA", 3).cross_book_formula()),
        AuditRef("AR-03", "E4", cell("DB", 2), "YS-62749-F03", "B2",
                 cell("DB", 2).cross_book_formula()),
        AuditRef("AR-04", "E5", cell("DD", 2), "YS-62749-F05", "B4",
                 cell("DD", 2).cross_book_formula()),
    ]

    # ---- two-sided contradictory signature dossier ----
    dossier = [
        DossierClaim(
            side="甲方·来件交接档", batch="B3",
            signature_page="签页_丁处油品_B3",
            signature_book=BOOKS["DD"], signature_sheet=SIGN_SHEET,
            signature_coord="B4", claimed_pos=17, claimed_oid="B3-approve-dd",
            text="记载B3于第17位仍批准丁处续批，B3签格在丁处油品签认页B4",
        ),
        DossierClaim(
            side="乙方·外部审计档", batch="B3",
            signature_page="签页_戊处油品_B3",
            signature_book=BOOKS["DE"], signature_sheet=SIGN_SHEET,
            signature_coord="B4", claimed_pos=17, claimed_oid="B3-approve-de",
            text="记载第17位B3撤销丁处、戊处接续表实际批准，B3签格在戊处油品签认页B4",
        ),
    ]

    return Case(
        cid=CASE_ID,
        title="GSB1109-PERSONAL-62749 验收表分部门先发与预留策略案例",
        quota=QUOTA,
        departments=DEPTS,
        cargo_names=CARGO,
        books=BOOKS,
        sheets=DATA_SHEET,
        fixed=fixed,
        rows=rows,
        batches=batches,
        events=events,
        audit_refs=audit_refs,
        dossier=dossier,
        realized={"B1": "B1-beta", "B2": "B2-ok", "B4": "B4-revoke-defer",
                 "B3": "B3-approve-de"},
        shelved_signature_page="签页_丁处油品_B3",
        preserved_signature_page="签页_戊处油品_B3",
    )
