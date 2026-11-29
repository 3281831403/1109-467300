=====
PSI
=====

.. autosummary::
    :nosignatures:

    agate.PsiReporter
    agate.PsiReport
    agate.PsiBatchResult
    agate.PsiError
    agate.PsiBatchError
    agate.RevisionConflictError

.. autoclass:: agate.PsiReporter
    :members:

.. autoclass:: agate.PsiReport
    :members:

.. autoclass:: agate.PsiBatchResult
    :members:

.. autoclass:: agate.PsiError

.. autoclass:: agate.PsiBatchError

.. autoclass:: agate.RevisionConflictError

Example
=======

.. code-block:: python

    import agate

    reporter = agate.PsiReporter(
        reference_start='2026-06-01',
        reference_end='2026-06-02',
    )

    reporter.ingest(orders_table)

    report = reporter.latest_report('2026-06-03')

    report.daily_counts
    report.reference_counts
    report.daily_proportions
    report.reference_proportions
    report.contributions
    report.psi

    reporter.save('psi-state.json')
    reporter = agate.PsiReporter.load('psi-state.json')

The input table has six columns: text order id, positive integer revision,
operation, text buyer id, business date and channel. Common English and
Chinese column names are detected automatically, or pass ``column_names``
to map them explicitly.

Each batch is atomic. Once a batch is applied, affected reports are
published automatically. A report whose counts have not changed is not
re-published, and every published report remains available by its numeric
``report_id``.
