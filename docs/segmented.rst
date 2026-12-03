Segmented, break-preserving reports
===================================

:mod:`mdfreader.segmented` adds a read-only view for bench reports that need
MDF4 pressure and switch channels on one target time grid without joining
across device restarts.

Why not ``resample``
--------------------

The existing :meth:`~mdfreader.Mdf.resample` / :meth:`~mdfreader.Mdf.resample_group`
path removes invalid samples before interpolation.  When a device restarts and
the master clock returns to zero, that can silently interpolate across a gap
that was never measured.

The segmented view keeps:

* the device-restart segment number of every sample;
* the original occurrence order inside ``(channel, segment)``;
* each signal's own validity bit, independently of other channels.

Sample semantics
----------------

At a target time ``t`` and segment ``s``:

* Samples outside segment ``s`` are never used.
* Several original records at the same time collapse to the **last**
  occurrence, including when that later record is invalid.  An invalid later
  record blocks the value; the earlier same-time value is not resurrected.
* **linear** (pressure-like): an exact valid sample returns its value.  Strictly
  between two adjacent effective samples, both endpoints must be valid and in
  segment ``s``; the value is the linear interpolation.  An invalid endpoint
  ends the interpolatable interval.  No extrapolation is performed.
* **hold** (switch-like): an exact valid sample returns its state.  Between
  samples, the last valid state of the segment is carried forward.  An invalid
  effective sample ends the carried interval; the state resumes only at the
  next valid sample.

Every row reports ``segment``, target ``time``, each channel's value, the
original source samples used (``s=segment,o=order,t=time``), and, when a value
cannot be computed, a reason such as ``invalid_next_sample``,
``invalid_previous_sample`` or ``invalid_at_target``.

Using an MDF object
-------------------

.. code-block:: python

   report = m.segmented_view(
       channels=['Pressure', 'Switch'],
       segment_channel='Segment',
       modes={'Pressure': 'linear', 'Switch': 'hold'},
   )
   table = report.table([(1, 0.5), (2, 1.0)])
   table[0].values          # {'Pressure': None, 'Switch': 1}
   table[0].reasons         # {'Pressure': 'invalid_next_sample', 'Switch': None}
   table[0].sources         # original sample references per channel

The input MDF object is not modified.  The normal ``resample_group`` API is
unchanged.

Validity channels
-----------------

MDF4 invalid bits read as ``numpy.ma.MaskedArray`` are used automatically.
Separate validity channels can be supplied per report channel:

.. code-block:: python

   m.segmented_view(
       channels=['Pressure'],
       validity_channels={'Pressure': 'PressureValid'},
       validity_inverted={'Pressure': False},  # True for an *invalid* flag
   )

A channel whose name contains ``invalid`` is treated as an invalid flag by
default.

Amendments (retest orders)
--------------------------

.. code-block:: python

   report.amend([
       mdfreader.Amendment('Pressure', segment=2, order=1,
                           time=0.0, valid=True, value=40),
   ], note='retest order R1')
   report.table([(2, 1.0)])[0]['Pressure']  # 50.0

The identity of a source sample is ``(channel, segment, order)`` from the real
segment list and original acquisition order.  An amendment changes at most one
signed sample version and invalidates only that channel/segment's evaluation
cache.  Unaffected segments are not requested from the source again.  A later
amendment may invalidate an earlier one; edits never resurrect an earlier
same-time record.

Amendments can also be read from CSV with
:func:`~mdfreader.segmented.amendments_from_csv` (columns ``channel``,
``segment``, ``order``, and optional ``time``, ``valid``, ``value``, ``note``,
``ticket``).

Published versions and block export
-----------------------------------

.. code-block:: python

   original = report.table(targets)
   report.publish(original, 'original')
   report.amend(order1)
   report.publish(report.table(targets), 'after retest 1')

``report.blocks(targets, sizes=[n1, n2], executor=thread_pool)`` evaluates
independent windows that may be dispatched to report threads.  All blocks share
one signed sample cache, so one block may read a same-segment endpoint needed
by a seam target in the other block.  ``combine_tables(blocks).equals_data(
report.table(targets))`` must hold for the same report version.

Source-read accounting
----------------------

``report.source_reads()`` returns the actual requests that reached the source:
``total``, ``by_channel``, ``by_segment``, ``by_key`` and the request list.
Cache hits are not logged.  ``report.cached_segments()`` lists the signed
sample versions currently held.

CSV export
----------

.. code-block:: python

   mdfreader.export_segmented(report, 'report.csv', targets=[(1, 0.5)])

The CSV contains ``segment``, ``time``, ``block``, then ``<channel>``,
``<channel>_source`` and ``<channel>_reason`` columns.
