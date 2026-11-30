Failure Batch Deduplication
===========================

The :class:`~logbook.FingersCrossedHandler` keeps the records leading up
to a failure in memory and flushes them all at once when the configured
level is crossed.  When several independent failures share upstream work
(for example two crawlers requesting the same file), the same log record
would otherwise be archived once per failure at every archive
destination.

The :mod:`logbook.dedup` module adds a
:class:`~logbook.DeduplicatingFingersCrossedHandler` on top of that entry
point.  Each failure still produces one batch, but records an archive
destination has already acknowledged are later delivered as
:class:`~logbook.Reference` objects instead of full record bodies.

The classes described here live in :mod:`logbook.dedup` and are also
exported from the top level :mod:`logbook` package.

Batches, receipts and references
--------------------------------

Every flush is numbered and returns a
:class:`~logbook.BatchReceipt` through the handler's
:attr:`~logbook.DeduplicatingFingersCrossedHandler.last_batch` attribute.
Each record delivered as a body produces a :class:`~logbook.Receipt`
holding the destination, its occurrence id, the logical record key and
the batch id.

A batch starts unconfirmed: the records left the process, but the
destination has not answered yet.  When the destination answers, call
:meth:`~logbook.DeduplicatingFingersCrossedHandler.confirm_batch` (or
:meth:`~logbook.BatchReceipt.confirm`).  Only confirmed records can be
replaced by references.  Confirming a batch never rewrites receipts that
were already handed out for a later batch.

Records are addressed through a logical key.  Pass ``record_key`` when
fresh :class:`~logbook.LogRecord` instances describe the same work;
``request_id`` in :attr:`~logbook.LogRecord.extra` is a natural choice.

Work-order linkage
------------------

Records may describe work orders by carrying:

* ``request_id``: the record's own work-order id;
* ``parent_id``: the parent request it depends on;
* ``file_id``: the file it claims.

When this linkage is present, a failure only flushes the records
reachable from the triggering record.  Unrelated buffered records stay in
the buffer for their own failure.  Without linkage the whole buffer is
flushed, exactly like the plain fingers crossed handler.

Example
-------

Two crawlers ``A`` and ``B`` both need file request ``L``.  ``B`` fails
first while ``A``'s independent preparation ``A0`` is still buffered::

    from datetime import timedelta

    from logbook import ERROR, Flags, Logger, TestHandler
    from logbook import (
        DeduplicatingFingersCrossedHandler,
        InMemoryArchiveBackend,
    )

    class ArchiveSink(TestHandler):
        def __init__(self, archive_name):
            super().__init__()
            self.archive_name = archive_name

    logger = Logger("crawl")
    archive = InMemoryArchiveBackend(default_retention=timedelta(days=7))

    def make_handler(destination):
        return DeduplicatingFingersCrossedHandler(
            ArchiveSink(destination),
            archive,
            ERROR,
            bubble=True,
            record_key=lambda record: record.extra["request_id"],
        )

    first = make_handler("archive-1")
    second = make_handler("archive-2")

    with Flags(errors="raise"), first, second:
        logger.info("A preparation", extra={"request_id": "A0"})
        logger.warning(
            "file request L",
            extra={"request_id": "L"},
        )
        logger.error(
            "B fails",
            extra={"request_id": "B1", "file_id": "L"},
        )
        first_batch = first.last_batch

The first failure only delivers ``L`` and ``B1``; ``A0`` stays buffered.
Neither destination has answered yet, so both records leave as bodies and
the batches stay unconfirmed.  When ``A`` fails afterwards, ``L`` is
still unconfirmed and therefore resent as a full body::

    with Flags(errors="raise"), first, second:
        logger.error(
            "A fails",
            extra={"request_id": "A1", "parent_id": "A0", "file_id": "L"},
        )

If the first archive process reconnects and confirms the exact batch it
received earlier, later batches at that destination reference ``L``
instead of resending it.  The other archive destination never confirmed
``L`` and keeps receiving its body::

    first.confirm_batch(first_batch.batch_id)

    with Flags(errors="raise"), first, second:
        logger.error(
            "C fails",
            extra={"request_id": "C1", "file_id": "L"},
        )

    # archive-1 references L; archive-2 never confirmed and gets a body.
    assert first.last_batch.references[0].key == "L"
    assert second.last_batch.references == []

Asynchronous receipts
---------------------

An archive destination may finish storing a batch after it was handed
over and only then return the occurrence ids it actually assigned.  Pass
that mapping when confirming the batch; the provisional ids created at
delivery time are replaced by the real ones, and later references use the
real ids::

    first.confirm_batch(
        first_batch.batch_id,
        "archive-1",
        actual_occurrence_ids={"L": "real-occ-L"},
    )

New crawls keep flowing into the buffer while these confirmations are
still outstanding.

Retries, retention and missing originals
----------------------------------------

Delivery is assumed to be unreliable.  Redelivering the same occurrence
id is allowed, but its content must stay identical; the backend raises
``ValueError`` otherwise so a mismatched redelivery cannot overwrite an
acknowledged original.

References have a retention window.  Once it ends,
:meth:`~logbook.DeduplicatingFingersCrossedHandler.sweep_expired` removes
the entries and reports every association that can no longer be
referenced.  A later batch that needs such a record raises
:class:`~logbook.MissingReferenceError` naming the destination,
occurrence id and logical key that were lost, instead of handing out an
id that points at nothing.

The full class reference is documented under
:doc:`api/dedup`.
