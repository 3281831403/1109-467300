Reconcile compact integer sequences
===================================

The :mod:`rdata.compact_intseq` module rebuilds a single R
``compact_intseq`` ALTREP from fixed output windows and source tickets.
Windows are positions and lengths in output coordinates; tickets carry an
original column, the origin and step of the original sequence, the inclusive
original-position range, and the version number of the signing group.

Everything is lazy arithmetic. Windows covering billions of positions are
never expanded for reconciliation or provenance.

Signing rules
-------------

- All output positions must be covered by non-overlapping windows, starting
  at position ``0``. Any explicit gap blocks sign-off.
- All windows must produce one common arithmetic sequence
  (``start`` and ``step``). If legal versions produce different sequences
  the artifact is refused.
- Windows in the same signing group must use one common version number,
  whether or not they are adjacent.
- A reachable true R integer ``NA`` blocks delivery. A signed sample cell can
  rule out an NA alternative by requiring a concrete value.
- The result is only signed if the current :mod:`rdata` reader expands it
  back without truncation. This matters for negative steps, where the
  current reader drops the final positions.

Provenance
----------

Provenance is reported in output order. A determined interval gives one
column and original position per output position. When several tickets
produce identical values, only that window is marked ambiguous and its
alternatives are listed. The same original position used by two windows
produces two occurrences.

Writing and querying
--------------------

.. code:: python

    import rdata

    windows = [
        rdata.Window(
            position=0,
            length=2,
            group=7,
            tickets=(
                rdata.SourceTicket(
                    column="A",
                    origin=101,
                    step=2,
                    position_start=0,
                    position_end=1,
                    version=7,
                ),
            ),
        ),
    ]

    result = rdata.reconcile(windows, samples=[rdata.SampleCell(0, 101)])

Handoffable results are written as a true ``compact_intseq`` RDS:

.. code:: python

    rdata.write_compact_intseq_rds("sequence.rds", result)

Results that cannot be signed are filed in a query directory. Values and
provenance are evaluated on demand:

.. code:: python

    path = rdata.write_unsigned_catalog("unsigned", result)
    catalog = rdata.UnsignedCatalog("unsigned", catalog_id=...)
    catalog.value_at(position)
    catalog.provenance_at(position)

Use :func:`rdata.deliver` to route automatically: it writes an RDS when the
result is handoffable and a catalog entry otherwise.
