"""
Tests for TinyDB's selection tracing (选集留痕), GSB1109-PERSONAL-62802.

The scenarios are the ones encoded in the task prompt:

* the original material truly walks original rows 8, 2, 5 (neither numeric
  order nor the paper order of a reversed correction receipt);
* ``approved OR quantity > 0`` selects only 8 and 2 under both written orders;
* traced steps record exactly the fields actually read in written order and
  omit conditions skipped by short-circuiting;
* selection sharing is allowed only under the same table contract with equal
  hits and equal first error, while each writing keeps its own trail;
* a receipt updates rows by original row/column/new value as one whole sheet;
* an old receipt allowing explicit nulls changes 8 and 2 to null (paper writes
  2 first): approval-first stops at row 2, quantity-first stops at row 8;
* archived receipts reopen their old selection and the traversed conditions.
"""

import json

import pytest

from tinydb import TinyDB, Query
from tinydb.storages import MemoryStorage
from tinydb.table import Document
from tinydb.trace import (
    AND,
    OR,
    AuditWarehouse,
    CorrectionReceipt,
    MissingOriginalRow,
    NullNotAllowed,
    Predicate,
    SelectionLedger,
    TinyDBTraceStore,
    Writing,
    apply_receipt,
    trace_search,
)


ORIGINAL_ROWS = [
    (8, {"approved": True, "quantity": 0}),
    (2, {"approved": False, "quantity": 3}),
    (5, {"approved": False, "quantity": 0}),
]


def approval_first_writing():
    return Writing(
        "approval_first",
        OR(
            Predicate("approved", "truthy", label="approved"),
            Predicate("quantity", ">", 0, label="quantity_gt_0"),
        ),
        description="批准优先：先查批准，再查数量大于零",
    )


def quantity_first_writing():
    return Writing(
        "quantity_first",
        OR(
            Predicate("quantity", ">", 0, label="quantity_gt_0"),
            Predicate("approved", "truthy", label="approved"),
        ),
        description="数量优先：先查数量大于零，再查批准",
    )


@pytest.fixture
def table():
    db = TinyDB(storage=MemoryStorage)
    table = db.table("核仓")
    for doc_id, document in ORIGINAL_ROWS:
        table.insert(Document(dict(document), doc_id=doc_id))
    return table


@pytest.fixture
def writings():
    return [approval_first_writing(), quantity_first_writing()]


class CountingMemoryStorage(MemoryStorage):
    def __init__(self):
        super().__init__()
        self.write_count = 0

    def write(self, data):
        self.write_count += 1
        super().write(data)


def test_true_table_order_follows_original_number_sequence(table):
    assert [doc.doc_id for doc in table] == [8, 2, 5]
    contract = table.trace_search(approval_first_writing()).contract
    assert contract.row_order == (8, 2, 5)
    assert contract.table == "核仓"
    assert len(contract.fingerprint) == 64


def test_both_writings_select_only_rows_8_and_2(table, writings):
    for writing in writings:
        trace = table.trace_search(writing, receipt_id="R-BASE")
        assert trace.status == "completed"
        assert trace.completed is True
        assert trace.selection == [8, 2]
        assert trace.first_error is None
        assert [doc.doc_id for doc in trace.documents] == [8, 2, 5]


def test_approval_first_records_written_field_order_and_short_circuit(table):
    trace = table.trace_search(approval_first_writing(), receipt_id="R-BASE")

    doc8 = trace.document(8)
    assert doc8.matched is True
    assert doc8.read_fields() == [("approved",)]
    assert [step.result for step in doc8.steps] == [True]
    assert [item.field for item in doc8.skipped] == [["quantity"]]
    assert doc8.skipped[0].reason == "or_short_circuit"

    doc2 = trace.document(2)
    assert doc2.read_fields() == [("approved",), ("quantity",)]
    assert [step.result for step in doc2.steps] == [False, True]
    assert doc2.skipped == []

    doc5 = trace.document(5)
    assert doc5.read_fields() == [("approved",), ("quantity",)]
    assert [step.result for step in doc5.steps] == [False, False]


def test_quantity_first_records_written_field_order_and_short_circuit(table):
    trace = table.trace_search(quantity_first_writing(), receipt_id="R-BASE")

    doc8 = trace.document(8)
    assert doc8.read_fields() == [("quantity",), ("approved",)]
    assert [step.actual for step in doc8.steps] == [0, True]
    assert [step.result for step in doc8.steps] == [False, True]

    doc2 = trace.document(2)
    assert doc2.matched is True
    assert doc2.read_fields() == [("quantity",)]
    assert doc2.steps[0].actual == 3
    assert doc2.steps[0].result is True
    assert [item.field for item in doc2.skipped] == [["approved"]]

    doc5 = trace.document(5)
    assert doc5.read_fields() == [("quantity",), ("approved",)]
    assert [step.result for step in doc5.steps] == [False, False]


def test_identical_contract_and_outcome_shares_selection_but_keeps_trails(
    table, writings
):
    ledger = SelectionLedger()
    first = table.trace_search(writings[0], receipt_id="R-BASE", ledger=ledger)
    second = table.trace_search(
        writings[1], receipt_id="R-BASE", ledger=ledger
    )

    assert first.selection_id == second.selection_id
    assert first.share.shared is False
    assert second.share.shared is True
    assert second.share.canonical_trace_id == first.trace_id
    assert "same_table_contract" in second.share.reason

    assert len(ledger.selections) == 1
    shared_record = ledger.selections[first.selection_id]
    assert shared_record.selection == [8, 2]

    # Each writing keeps its own verification passage.
    assert first.trace_id != second.trace_id
    assert first.document(8).read_fields() == [("approved",)]
    assert second.document(8).read_fields() == [("quantity",), ("approved",)]


def test_different_contract_does_not_share_selection_even_if_hits_equal(table):
    ledger = SelectionLedger()
    before = table.trace_search(
        quantity_first_writing(), receipt_id="R-BASE", ledger=ledger
    )

    receipt = CorrectionReceipt.create("R-Q1", [(8, "quantity", 1)])
    application = apply_receipt(table, receipt)
    after = table.trace_search(
        quantity_first_writing(),
        receipt_id="R-Q1",
        contract=application.contract,
        ledger=ledger,
    )

    assert application.contract.fingerprint != before.contract.fingerprint
    assert after.selection == [8, 2]
    assert after.share.shared is False
    assert len(ledger.selections) == 2


def test_single_row_change_makes_quantity_first_at_8_read_only_quantity(table):
    receipt = CorrectionReceipt.create("R-Q1", [(8, "quantity", 1)])
    application = apply_receipt(table, receipt)
    trace = table.trace_search(
        quantity_first_writing(),
        receipt_id="R-Q1",
        contract=application.contract,
    )

    assert trace.selection == [8, 2]
    doc8 = trace.document(8)
    assert doc8.read_fields() == [("quantity",)]
    assert doc8.steps[0].actual == 1
    assert doc8.steps[0].result is True
    assert [item.field for item in doc8.skipped] == [["approved"]]


def test_receipt_applies_row_column_value_despite_swapped_paper_order(
    table,
):
    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
        version="old-v1",
    )

    application = apply_receipt(table, receipt)

    # Paper order writes row 2 first; application reports table order.
    assert application.paper_rows == [2, 8]
    assert application.rows_in_table_order() == [8, 2]
    assert [item.row for item in application.applied] == [8, 2]

    assert table.get(doc_id=8)["quantity"] is None
    assert table.get(doc_id=2)["quantity"] is None
    assert table.get(doc_id=2)["approved"] is False
    untouched = table.get(doc_id=5)
    assert dict(untouched) == {"approved": False, "quantity": 0}

    changes_by_row = {item.row: item for item in application.applied}
    assert changes_by_row[8].old_value == 0
    assert changes_by_row[8].new_value is None
    assert changes_by_row[2].old_value == 3
    assert changes_by_row[2].new_value is None


def test_receipt_without_null_permission_is_rejected_and_leaves_material(
    table,
):
    receipt = CorrectionReceipt.create("R-BAD-NULL", [(8, "quantity", None)])
    with pytest.raises(NullNotAllowed):
        apply_receipt(table, receipt)
    assert table.get(doc_id=8)["quantity"] == 0


def test_receipt_unknown_original_row_is_rejected(table):
    receipt = CorrectionReceipt.create("R-UNKNOWN", [(99, "quantity", 1)])
    with pytest.raises(MissingOriginalRow):
        apply_receipt(table, receipt)
    assert len(table) == 3


def test_receipt_application_is_one_atomic_storage_write():
    storage = CountingMemoryStorage()
    db = TinyDB(storage=lambda *args, **kwargs: storage)
    table = db.table("核仓")
    for doc_id, document in ORIGINAL_ROWS:
        table.insert(Document(dict(document), doc_id=doc_id))
    storage.write_count = 0

    receipt = CorrectionReceipt.create(
        "R-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
    )
    apply_receipt(table, receipt)

    assert storage.write_count == 1
    assert table.get(doc_id=8)["quantity"] is None
    assert table.get(doc_id=2)["quantity"] is None


def test_null_receipt_approval_first_skips_quantity_at_8_and_first_error_at_2(
    table,
):
    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
        version="old-v1",
    )
    application = apply_receipt(table, receipt)
    trace = table.trace_search(
        approval_first_writing(),
        receipt_id=receipt.receipt_id,
        contract=application.contract,
    )

    assert trace.status == "error"
    assert trace.selection == [8]
    assert trace.first_error is not None
    assert trace.first_error.doc_id == 2
    assert trace.first_error.field == ["quantity"]
    assert trace.first_error.operator == ">"
    assert trace.first_error.error.type == "TypeError"
    assert "NoneType" in trace.first_error.error.message

    assert [doc.doc_id for doc in trace.documents] == [8, 2]
    doc8 = trace.document(8)
    assert doc8.matched is True
    assert doc8.read_fields() == [("approved",)]
    assert [item.field for item in doc8.skipped] == [["quantity"]]

    doc2 = trace.document(2)
    assert doc2.stopped is True
    assert doc2.error.type == "TypeError"
    assert [step.field for step in doc2.steps] == [["approved"], ["quantity"]]
    assert doc2.steps[-1].error is not None
    assert doc2.steps[-1].actual is None


def test_null_receipt_quantity_first_errors_on_the_spot_at_8(table):
    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
        version="old-v1",
    )
    application = apply_receipt(table, receipt)
    trace = table.trace_search(
        quantity_first_writing(),
        receipt_id=receipt.receipt_id,
        contract=application.contract,
    )

    assert trace.status == "error"
    assert trace.selection == []
    assert trace.first_error is not None
    assert trace.first_error.doc_id == 8
    assert trace.first_error.field == ["quantity"]
    assert trace.first_error.error.type == "TypeError"
    assert [doc.doc_id for doc in trace.documents] == [8]
    doc8 = trace.document(8)
    assert doc8.stopped is True
    assert doc8.steps[0].actual is None
    assert doc8.steps[0].error.type == "TypeError"


def test_swapped_paper_order_does_not_change_true_first_error_position(table):
    # The receipt paper lists row 2 before row 8, but the audit must follow
    # the original table order 8, 2, 5.
    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
    )
    application = apply_receipt(table, receipt)

    approval = table.trace_search(
        approval_first_writing(), contract=application.contract
    )
    quantity = table.trace_search(
        quantity_first_writing(), contract=application.contract
    )

    assert approval.first_error.doc_id == 2
    assert quantity.first_error.doc_id == 8
    assert application.paper_rows == [2, 8]
    assert application.contract.row_order == (8, 2, 5)


def test_different_first_errors_never_share_selection(table, writings):
    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
    )
    application = apply_receipt(table, receipt)
    ledger = SelectionLedger()

    first = table.trace_search(
        writings[0],
        receipt_id=receipt.receipt_id,
        contract=application.contract,
        ledger=ledger,
    )
    second = table.trace_search(
        writings[1],
        receipt_id=receipt.receipt_id,
        contract=application.contract,
        ledger=ledger,
    )

    assert first.status == "error"
    assert second.status == "error"
    assert first.first_error.doc_id == 2
    assert second.first_error.doc_id == 8
    assert first.selection_id != second.selection_id
    assert first.share.shared is False
    assert second.share.shared is False
    assert len(ledger.selections) == 2


def test_trace_and_ledger_json_roundtrip(table, writings):
    ledger = SelectionLedger()
    first = table.trace_search(writings[0], receipt_id="R-BASE", ledger=ledger)
    second = table.trace_search(
        writings[1], receipt_id="R-BASE", ledger=ledger
    )

    payload = json.dumps(ledger.to_dict(), ensure_ascii=False)
    restored = SelectionLedger.from_dict(json.loads(payload))

    reopened = restored.for_receipt("R-BASE")
    assert [trace.trace_id for trace in reopened] == [
        first.trace_id,
        second.trace_id,
    ]
    assert reopened[1].share.shared is True
    assert reopened[1].selection_id == reopened[0].selection_id
    assert reopened[0].document(8).read_fields() == [("approved",)]
    assert reopened[1].document(2).read_fields() == [("quantity",)]

    # Every trace is independently JSON-serializable.
    assert json.loads(json.dumps(first.to_dict(), ensure_ascii=False))[
        "selection"
    ] == [8, 2]


def test_tinydb_store_reopens_old_receipt_selection_and_traversed_conditions(
    tmp_path, table
):
    archive_path = tmp_path / "trace_archive.json"
    archive_db = TinyDB(str(archive_path))
    store = TinyDBTraceStore(archive_db)

    base_traces = [
        table.trace_search(
            writing, receipt_id="R-BASE", ledger=SelectionLedger()
        )
        for writing in [approval_first_writing(), quantity_first_writing()]
    ]
    for trace in base_traces:
        store.save_trace(trace)

    null_receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
        version="old-v1",
    )
    application = apply_receipt(table, null_receipt)
    null_traces = [
        table.trace_search(
            writing,
            receipt_id=null_receipt.receipt_id,
            contract=application.contract,
        )
        for writing in [approval_first_writing(), quantity_first_writing()]
    ]
    store.save_receipt(null_receipt)
    for trace in null_traces:
        store.save_trace(trace)
    archive_db.close()

    # Reopen the archive with a brand-new TinyDB instance, as a later audit
    # session would.
    reopened_db = TinyDB(str(archive_path))
    reopened_store = TinyDBTraceStore(reopened_db)

    old_receipt = reopened_store.get_receipt("R-OLD-NULL")
    assert old_receipt is not None
    assert old_receipt.paper_row_order() == [2, 8]
    assert old_receipt.allow_explicit_null is True

    old_base = reopened_store.traces_for_receipt("R-BASE")
    assert {trace.writing_id: trace.selection for trace in old_base} == {
        "approval_first": [8, 2],
        "quantity_first": [8, 2],
    }
    approval = next(
        trace for trace in old_base if trace.writing_id == "approval_first"
    )
    assert approval.document(8).read_fields() == [("approved",)]
    assert approval.document(2).read_fields() == [("approved",), ("quantity",)]

    old_null = reopened_store.traces_for_receipt("R-OLD-NULL")
    by_writing = {trace.writing_id: trace for trace in old_null}
    assert by_writing["approval_first"].first_error.doc_id == 2
    assert by_writing["approval_first"].document(2).steps[-1].field == [
        "quantity"
    ]
    assert by_writing["quantity_first"].first_error.doc_id == 8
    assert (
        by_writing["quantity_first"].document(8).steps[0].error.type
        == "TypeError"
    )
    reopened_db.close()


def test_audit_warehouse_reopen_from_store(table, tmp_path):
    archive_db = TinyDB(str(tmp_path / "warehouse_trace.json"))
    store = TinyDBTraceStore(archive_db)
    warehouse = AuditWarehouse(table, store=store)

    receipt = CorrectionReceipt.create("R-1", [(8, "quantity", 1)])
    run = warehouse.process_receipt(receipt, [quantity_first_writing()])
    assert run.traces[0].selection == [8, 2]

    reopened = warehouse.reopen_receipt("R-1")
    assert reopened.receipt.receipt_id == "R-1"
    assert len(reopened.traces) == 1
    assert reopened.traces[0].document(8).read_fields() == [("quantity",)]
    archive_db.close()


def test_plain_tinydb_query_traces_match_the_ordered_plan(table):
    query_approval_first = (Query().approved == True) | (Query().quantity > 0)  # noqa: E712
    query_quantity_first = (Query().quantity > 0) | (Query().approved == True)  # noqa: E712

    approval = table.trace_search(
        query_approval_first,
        writing_id="query_approval_first",
        receipt_id="Q-BASE",
    )
    quantity = table.trace_search(
        query_quantity_first,
        writing_id="query_quantity_first",
        receipt_id="Q-BASE",
    )

    assert approval.selection == [8, 2]
    assert quantity.selection == [8, 2]
    assert approval.document(8).read_fields() == [("approved",)]
    assert quantity.document(2).read_fields() == [("quantity",)]

    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
    )
    application = apply_receipt(table, receipt)
    null_approval = table.trace_search(
        query_approval_first,
        writing_id="q-ap",
        receipt_id=receipt.receipt_id,
        contract=application.contract,
    )
    null_quantity = table.trace_search(
        query_quantity_first,
        writing_id="q-qt",
        receipt_id=receipt.receipt_id,
        contract=application.contract,
    )

    assert null_approval.status == "error"
    assert null_approval.first_error.doc_id == 2
    assert null_quantity.status == "error"
    assert null_quantity.first_error.doc_id == 8


def test_stock_search_behavior_and_cache_remain_unchanged(table):
    query = (Query().approved == True) | (Query().quantity > 0)  # noqa: E712
    assert [doc.doc_id for doc in table.search(query)] == [8, 2]

    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [(2, "quantity", None), (8, "quantity", None)],
        allow_explicit_null=True,
    )
    apply_receipt(table, receipt)
    with pytest.raises(TypeError):
        table.search(query)


def test_trace_search_unified_entry_accepts_plan_and_query(table):
    plan_trace = trace_search(table, approval_first_writing())
    assert plan_trace.kind == "plan"
    assert plan_trace.selection == [8, 2]

    query_trace = trace_search(table, Query().quantity > 0, writing_id="gt")
    assert query_trace.kind == "query"
    assert query_trace.selection == [2]

    with pytest.raises(TypeError):
        trace_search(table, "not a query")


def test_contract_fingerprint_distinguishes_row_order(table):
    other_db = TinyDB(storage=MemoryStorage)
    other = other_db.table("核仓")
    for doc_id, document in [
        (8, dict(ORIGINAL_ROWS[0][1])),
        (5, dict(ORIGINAL_ROWS[2][1])),
        (2, dict(ORIGINAL_ROWS[1][1])),
    ]:
        other.insert(Document(document, doc_id=doc_id))

    assert [doc.doc_id for doc in other] == [8, 5, 2]
    first_contract = table.trace_search(approval_first_writing()).contract
    second_contract = other.trace_search(approval_first_writing()).contract
    assert first_contract.row_order == (8, 2, 5)
    assert second_contract.row_order == (8, 5, 2)
    assert first_contract.fingerprint != second_contract.fingerprint


def test_and_plan_short_circuits_and_records_skips(table):
    writing = Writing(
        "and_qty_then_approval",
        AND(
            Predicate("quantity", ">", 100, label="large_quantity"),
            Predicate("approved", "truthy", label="approved"),
        ),
    )
    trace = table.trace_search(writing)
    assert trace.selection == []
    doc2 = trace.document(2)
    assert doc2.read_fields() == [("quantity",)]
    assert [item.field for item in doc2.skipped] == [["approved"]]


def test_table_search_trace_keyword_returns_trace(table):
    trace = table.search(
        quantity_first_writing(),
        trace=True,
        receipt_id="R-SEARCH-TRACE",
    )
    assert trace.trace_id == "R-SEARCH-TRACE:quantity_first"
    assert trace.selection == [8, 2]

    docs = table.search(Query().quantity > 0)
    assert [doc.doc_id for doc in docs] == [2]
    assert all(hasattr(doc, "doc_id") for doc in docs)
