.. _selection_trace_docs:

Selection Tracing (选集留痕)
===========================

TinyDB's ordinary :meth:`~tinydb.table.Table.search` returns the matching
documents and caches results by query hash.  The hash of a logical ``OR``
uses an unordered frozenset, so the two writings
``approved OR quantity > 0`` and ``quantity > 0 OR approved`` share one
cache key even though they read fields in a different order and may stop at
different first errors (for example when an explicit ``null`` is compared
with ``>``).

The :mod:`tinydb.trace` module adds an auditable selection trail:

- every atomic field condition actually evaluated is recorded in the order
  the writing was written, including the resolved value and result;
- conditions skipped by ``and``/``or`` short-circuiting are recorded as
  skipped (conditions never read are otherwise simply absent);
- the scan walks the table in its true stored row order and stops at the
  first error, recording the original row, field, operator and error;
- a :class:`~tinydb.trace.TableContract` fingerprints the exact table rows,
  values and order;
- selections are shared between writings only when the same contract proves
  identical hits and an identical first error, while each writing keeps its
  own verification passage;
- :class:`~tinydb.trace.CorrectionReceipt` applies several
  row/column/new-value changes as one confirmed whole-sheet version, keyed by
  original row id regardless of the paper order of the receipt;
- traces and receipts can be archived in TinyDB tables so an old receipt can
  be reopened together with its old selection and the conditions actually
  traversed at the time.

Ordered writings
----------------

Build an explicit ordered plan with :class:`~tinydb.trace.Writing`,
:class:`~tinydb.trace.Predicate` and the :func:`~tinydb.trace.OR` /
:func:`~tinydb.trace.AND` helpers:

.. code-block:: python

    from tinydb.trace import Writing, Predicate, OR

    approval_first = Writing("approval_first", OR(
        Predicate("approved", "truthy", label="approved"),
        Predicate("quantity", ">", 0, label="quantity_gt_0"),
    ))
    quantity_first = Writing("quantity_first", OR(
        Predicate("quantity", ">", 0, label="quantity_gt_0"),
        Predicate("approved", "truthy", label="approved"),
    ))

    trace = table.trace_search(approval_first, receipt_id="R-001")
    trace.selection          # [8, 2]
    trace.status             # "completed"
    trace.first_error        # None
    table_trace = trace.document(8)
    table_trace.read_fields()  # [('approved',)]  (quantity short-circuited)

Stock TinyDB queries are traced as well through the observation hook in
:mod:`tinydb.queries`; the recorded leaf steps follow real evaluation order:

.. code-block:: python

    from tinydb import Query

    query = (Query().approved == True) | (Query().quantity > 0)  # noqa: E712
    trace = table.search(query, trace=True, writing_id="approval_first")

First errors and true stopping positions
----------------------------------------

When a receipt writes explicit ``null`` values and the contract allows
explicit nulls, ``None > 0`` raises ``TypeError`` exactly as in plain
Python.  The traced scan catches it at the failing original row and stops:

- approval-first on rows ``8=(approved=True, quantity=None)`` and
  ``2=(approved=False, quantity=None)`` short-circuits at row 8 (quantity is
  not read) and reports the first error at row 2;
- quantity-first evaluates ``quantity > 0`` at row 8 first and reports the
  error on the spot at row 8.

The returned :class:`~tinydb.trace.SelectionTrace` carries
``status == "error"``, the prefix of hits collected before the stop and a
:class:`~tinydb.trace.FirstError` with the exact row and condition.  The
stock :meth:`~tinydb.table.Table.search` behavior and exception semantics are
unchanged.

Receipts and atomic whole-sheet updates
---------------------------------------

A correction receipt may list several original rows in paper order that
differs from the table order:

.. code-block:: python

    from tinydb.trace import CorrectionReceipt, apply_receipt

    receipt = CorrectionReceipt.create(
        "R-OLD-NULL",
        [
            (2, "quantity", None),   # paper writes row 2 first
            (8, "quantity", None),
        ],
        allow_explicit_null=True,   # this old receipt permits explicit nulls
        version="old-v1",
    )
    application = apply_receipt(table, receipt)
    application.paper_rows            # [2, 8]
    application.rows_in_table_order() # [8, 2]

All changes are validated first and then committed in a single table update;
rows not named by the receipt are untouched.  A receipt containing nulls
without ``allow_explicit_null=True`` raises
:class:`~tinydb.trace.NullNotAllowed` before any write.

Sharing selections
------------------

Register traces with a :class:`~tinydb.trace.SelectionLedger`.  The outcome
key is ``(table contract key, hit ids, first error)``; a later writing with
the same key reuses the canonical :class:`~tinydb.trace.SelectionRecord`
(``trace.share.shared is True``) but keeps its own ``documents`` trails:

.. code-block:: python

    from tinydb.trace import SelectionLedger, AuditWarehouse

    ledger = SelectionLedger()
    warehouse = AuditWarehouse(table, ledger=ledger)
    first = warehouse.run_writing(approval_first, receipt_id="R-001")
    second = warehouse.run_writing(quantity_first, receipt_id="R-001")
    first.selection_id == second.selection_id  # True on identical outcomes

A different table fingerprint (for example after changing row 8's quantity)
or a different first-error position (row 2 versus row 8) never shares a
selection.

Persistence and reopening old receipts
---------------------------------------

:class:`~tinydb.trace.TinyDBTraceStore` archives receipts and traces in
dedicated TinyDB tables.  Reopening the archive with a fresh ``TinyDB``
instance restores the old selection and every recorded step:

.. code-block:: python

    from tinydb import TinyDB
    from tinydb.trace import TinyDBTraceStore

    archive = TinyDB("trace_archive.json")
    store = TinyDBTraceStore(archive)
    store.save_receipt(receipt)
    store.save_trace(trace)
    archive.close()

    reopened = TinyDB("trace_archive.json")
    old_traces = TinyDBTraceStore(reopened).traces_for_receipt("R-OLD-NULL")

A runnable end-to-end replay of the GSB1109-PERSONAL-62802 scenario,
including the row-provenance report, lives in
``scripts/gsb62802_audit.py``; its assertions are covered by
``tests/test_selection_trace.py``.
"""
