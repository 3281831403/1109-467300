Receipt reconciliation (camt)
=============================

.. py:currentmodule:: fints.reconciliation

The :mod:`fints.reconciliation` module turns bank lines fetched from the camt
volumes into auditable receipts (回执) applied to funds reservations
(原预留). It is deliberately *not* a de-duplication helper: a return slip can
be delivered twice as two physical lines while being one verified occurrence,
and a later slip with the same amount and the same print number can be a
genuinely separate occurrence.

The bank-verified *occurrence key* (the camt account servicer reference) is the
only identity used to merge lines. Amount and print number never identify an
occurrence.

Three layers
------------

* :class:`BankEntry` -- one physical line, tagged with the camt family
  (:data:`EntryVolume.BOOKED` for camt.053 / :data:`EntryVolume.PENDING` for
  camt.052), the period, the print number and any reversal targets.
* :class:`ReceiptVoucher` via :class:`ReceiptRegistry` -- one logical receipt.
  Lines sharing a verified occurrence key merge into one voucher; a reused
  print number stays a separate voucher and is discoverable with
  :meth:`ReceiptRegistry.find_by_print_number`.
* :class:`ReconciliationLedger` -- applies vouchers to :class:`Reservation`
  objects and maintains the booked and available balances plus a full audit
  trace.

Money and reservation rules
---------------------------

* A cover entry may settle one whole work-order allowed group
  (``allowed_groups``). A reservation already consumed cannot be claimed again.
* A return only touches the entry sources it names
  (:class:`ReversalTarget`). The money always returns; the named reservation
  becomes open (``RESTORED``) again only when restoration was explicitly
  approved on the target.
* Pending camt.052 entries never move the booked balance.
* An applied voucher can be :meth:`reopened <ReconciliationLedger.reopen>` with
  evidence received at a later close. A restored reservation that a real
  recovery entry has already consumed is skipped on re-application rather than
  claimed twice.

Parsing camt documents
----------------------

:class:`fints.camt.CamtParser` reads camt.053 and camt.052 XML documents from
several periods and emits :class:`BankEntry` objects without merging anything::

    from fints.camt import CamtParser

    parser = CamtParser(
        reservation_resolver=lambda data: ('B',),      # work-order mapping
        restore_approvals={'O2'},                     # approved restorations
    )
    entries = parser.parse_volumes([
        (period_one_xml, 'P1', None),
        (period_two_xml, 'P2', None),
    ])

The work-order policy (allowed groups, the reservations a return names, which
returns were approved to restore a reservation) is not carried in camt and is
injected through the parser callbacks.

Auditing
--------

Every state change is recorded on the voucher history, and every reservation
keeps the list of vouchers that touched it. Use
:meth:`ReconciliationLedger.trace_reservation` for the original reference plus
each reuse, :meth:`ReconciliationLedger.trace_voucher` for the full state chain
of one receipt, and :meth:`ReconciliationLedger.snapshot` for the balances with
all reservation traces.
