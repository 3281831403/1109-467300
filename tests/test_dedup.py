from datetime import timedelta

import pytest

import logbook
from logbook.dedup import (
    BatchReceipt,
    DeduplicatingFingersCrossedHandler,
    InMemoryArchiveBackend,
    MissingReferenceError,
    Receipt,
    Reference,
    ReferencedRecord,
)
from logbook.helpers import datetime_utcnow


class NamedSink(logbook.TestHandler):
    def __init__(self, archive_name):
        super().__init__()
        self.archive_name = archive_name


@pytest.fixture
def key():
    return lambda record: record.extra["request_id"]


@pytest.fixture
def archive():
    return InMemoryArchiveBackend(default_retention=timedelta(hours=1))


def make_handler(sink_name, archive, key, **kwargs):
    return DeduplicatingFingersCrossedHandler(
        NamedSink(sink_name),
        archive,
        logbook.ERROR,
        bubble=True,
        record_key=key,
        **kwargs,
    )


def log(logger, request_id, message, *, parent=None, file=None, level=logbook.INFO):
    extra = {"request_id": request_id}
    if parent is not None:
        extra["parent_id"] = parent
    if file is not None:
        extra["file_id"] = file
    logger.log(level, message, extra=extra)


def delivered(sink):
    return [
        ("ref", record.reference.key, record.reference.occurrence_id)
        if isinstance(record, ReferencedRecord)
        else ("body", record.extra["request_id"], record.message)
        for record in sink.records
    ]


def test_failure_only_flushes_its_own_dependency_closure(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "A0", "independent preparation")
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "B1", "B fails first", file="L", level=logbook.ERROR)

    assert delivered(handler._handler) == [
        ("body", "L", "shared file request"),
        ("body", "B1", "B fails first"),
    ]
    # A's preparation stays buffered for A's own later failure.
    assert [record.extra["request_id"] for record in handler.buffered_records] == ["A0"]


def test_unconfirmed_shared_record_is_resent_as_body(activation_strategy, key, archive):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "A0", "independent preparation")
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "B1", "B fails first", file="L", level=logbook.ERROR)
        first_batch = handler.last_batch
        assert not first_batch.confirmed

        log(logger, "A1", "A fails too", parent="A0", file="L", level=logbook.ERROR)

    second_batch = handler.last_batch
    second = delivered(handler._handler)[-3:]
    assert [kind for kind, _, _ in second] == ["body", "body", "body"]
    assert {request_id for _, request_id, _ in second} == {"A0", "A1", "L"}
    # A's receipt for L is a real body receipt from A's own batch.
    receipt_l = next(receipt for receipt in second_batch.receipts if receipt.key == "L")
    assert receipt_l.batch_id == second_batch.batch_id
    assert receipt_l.record.msg == "shared file request"


def test_delayed_confirmation_confirms_named_batch_without_rewriting_receipts(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "A0", "independent preparation")
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "B1", "B fails first", file="L", level=logbook.ERROR)
        first_batch = handler.last_batch

        log(logger, "A1", "A fails too", parent="A0", file="L", level=logbook.ERROR)
        second_batch = handler.last_batch
        second_l_receipt = next(
            receipt for receipt in second_batch.receipts if receipt.key == "L"
        )

    # The first archive process reconnects and confirms its own batch.
    first_batch.confirm()

    entry = archive.resolve("dest", "L")
    assert entry.confirmed
    assert entry.receipt.batch_id == first_batch.batch_id
    # The receipt already handed out with A's batch is not rewritten.
    assert (
        next(receipt for receipt in second_batch.receipts if receipt.key == "L")
        is second_l_receipt
    )
    assert second_l_receipt.batch_id == second_batch.batch_id
    assert not second_batch.confirmed


def test_later_batch_uses_reference_but_other_destination_keeps_body(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    first = make_handler("dest1", archive, key)
    second = make_handler("dest2", archive, key)

    with (
        logbook.Flags(errors="raise"),
        activation_strategy(first),
        activation_strategy(second),
    ):
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "B1", "B fails", file="L", level=logbook.ERROR)

    first.confirm_batch(first.last_batch.batch_id)
    confirmed_occurrence = archive.resolve("dest1", "L").receipt.occurrence_id

    with (
        logbook.Flags(errors="raise"),
        activation_strategy(first),
        activation_strategy(second),
    ):
        log(logger, "C1", "C fails", file="L", level=logbook.ERROR)

    first_batch = delivered(first._handler)[-2:]
    second_batch = delivered(second._handler)[-2:]
    assert first_batch[0] == ("body", "C1", "C fails")
    assert first_batch[1][0] == "ref"
    assert first_batch[1][1] == "L"
    assert first_batch[1][2] == confirmed_occurrence
    # dest2 never confirmed L: it must receive the body again.
    assert [kind for kind, _, _ in second_batch] == ["body", "body"]
    assert second_batch[1][1] == "L"
    assert archive.resolve("dest2", "L") is None
    assert archive.peek("dest2", "L").confirmed is False


def test_each_destination_assigns_its_own_occurrence_id(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    first = make_handler("dest1", archive, key)
    second = make_handler("dest2", archive, key)

    with (
        logbook.Flags(errors="raise"),
        activation_strategy(first),
        activation_strategy(second),
    ):
        log(logger, "L", "shared file request", level=logbook.ERROR)

    first.confirm_batch()
    second.confirm_batch()

    entry1 = archive.resolve("dest1", "L")
    entry2 = archive.resolve("dest2", "L")
    # The same logical L gets a distinct occurrence id at each destination.
    assert entry1.receipt.occurrence_id != entry2.receipt.occurrence_id
    assert entry1.receipt.destination == "dest1"
    assert entry2.receipt.destination == "dest2"
    # A dest1 occurrence id must not resolve against dest2's originals.
    with pytest.raises(MissingReferenceError):
        second.resolve_reference(
            Reference("dest2", entry1.receipt.occurrence_id, 1, "L")
        )
    # But each destination resolves its own occurrence id.
    assert (
        first.resolve_reference(
            Reference("dest1", entry1.receipt.occurrence_id, 1, "L")
        ).msg
        == "shared file request"
    )


def test_reference_resolves_to_acknowledged_body(activation_strategy, key, archive):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "B1", "B fails", file="L", level=logbook.ERROR)
    handler.confirm_batch()

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "C1", "C fails", file="L", level=logbook.ERROR)

    reference = handler.last_batch.references[0]
    assert isinstance(reference, Reference)
    assert handler.resolve_reference(reference).msg == "shared file request"


def test_missing_original_raises_named_error_and_keeps_buffer(activation_strategy, key):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", InMemoryArchiveBackend(), key)

    with pytest.raises(MissingReferenceError) as exc_info:
        with logbook.Flags(errors="raise"), activation_strategy(handler):
            log(logger, "X1", "X fails", file="L", level=logbook.ERROR)

    reference = exc_info.value.reference
    assert reference.destination == "dest"
    assert reference.key == "L"
    assert reference.occurrence_id is None
    # The failed rollover must not swallow the buffered records.
    assert [record.extra["request_id"] for record in handler.buffered_records] == ["X1"]


def test_expired_retention_surfaces_the_lost_association(activation_strategy, key):
    logger = logbook.Logger("crawl")
    backend = InMemoryArchiveBackend(default_retention=timedelta(0))
    handler = make_handler("dest", backend, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "B1", "B fails", file="L", level=logbook.ERROR)
    handler.confirm_batch()

    lost = handler.sweep_expired()
    lost_l = next(item for item in lost if item["key"] == "L")
    assert lost_l["destination"] == "dest"
    assert lost_l["occurrence_id"]
    assert backend.resolve("dest", "L") is None

    with pytest.raises(MissingReferenceError) as exc_info:
        with logbook.Flags(errors="raise"), activation_strategy(handler):
            log(logger, "F1", "F fails", file="L", level=logbook.ERROR)

    assert exc_info.value.reference.key == "L"
    assert exc_info.value.reference.occurrence_id == lost_l["occurrence_id"]
    assert handler.lost_references[-1]["key"] == "L"


def test_rejecting_a_batch_allows_a_fresh_body_to_be_sent_again(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.ERROR)
    handler.last_batch.reject()
    assert archive.peek("dest", "L") is None

    # L flows through the crawler again: nothing is acknowledged, so it
    # leaves as a body rather than a dangling reference.
    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "C1", "C fails", file="L", level=logbook.ERROR)

    kinds = [kind for kind, _, _ in delivered(handler._handler)[-2:]]
    assert kinds == ["body", "body"]


def test_async_actual_occurrence_ids_replace_provisional_ones(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.ERROR)
    batch = handler.last_batch
    provisional = next(receipt.occurrence_id for receipt in batch.receipts)

    # The archive process answers later with the ids it really assigned.
    handler.confirm_batch(batch.batch_id, "dest", {"L": "real-occ-L"})

    receipt = next(receipt for receipt in batch.receipts if receipt.key == "L")
    assert receipt.occurrence_id == "real-occ-L"
    assert archive.resolve("dest", "L").receipt.occurrence_id == "real-occ-L"

    # The provisional id is gone and later references use the real one.
    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "C1", "C fails", file="L", level=logbook.ERROR)
    reference = handler.last_batch.references[0]
    assert reference.occurrence_id == "real-occ-L"
    assert handler.resolve_reference(reference).msg == "shared file request"
    with pytest.raises(MissingReferenceError):
        handler.resolve_reference(Reference("dest", provisional, batch.batch_id, "L"))


def test_rejecting_newest_batch_falls_back_to_older_pending_receipt(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.ERROR)
    first_batch = handler.last_batch

    # The same unconfirmed L is redelivered in a second failure batch.
    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.ERROR)
    second_batch = handler.last_batch
    second_occurrence = next(
        receipt.occurrence_id for receipt in second_batch.receipts if receipt.key == "L"
    )
    assert archive.peek("dest", "L").receipt.batch_id == second_batch.batch_id

    # Rejecting the newest batch must leave the older pending receipt in place.
    second_batch.reject()
    entry = archive.peek("dest", "L")
    assert entry is not None and entry.confirmed is False
    assert entry.receipt.batch_id == first_batch.batch_id
    assert entry.receipt.occurrence_id != second_occurrence

    # Confirming the older batch then makes L referenceable.
    first_batch.confirm()
    assert archive.resolve("dest", "L").receipt.batch_id == first_batch.batch_id


def test_rejected_external_dependency_without_body_raises_named_error(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "L", "shared file request", level=logbook.WARNING)
        log(logger, "B1", "B fails", file="L", level=logbook.ERROR)
    handler.last_batch.reject()

    with pytest.raises(MissingReferenceError) as exc_info:
        with logbook.Flags(errors="raise"), activation_strategy(handler):
            log(logger, "F1", "F fails", file="L", level=logbook.ERROR)

    assert exc_info.value.reference.key == "L"
    assert exc_info.value.reference.destination == "dest"


def test_same_occurrence_id_requires_identical_content(activation_strategy, key):
    logger = logbook.Logger("crawl")
    backend = InMemoryArchiveBackend()
    handler = DeduplicatingFingersCrossedHandler(
        NamedSink("dest"),
        backend,
        logbook.ERROR,
        record_key=key,
        occurrence_id_factory=lambda record, batch_id, destination: (
            "occ-" + record.extra["request_id"]
        ),
    )

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "G1", "same content", level=logbook.ERROR)
    handler.confirm_batch()

    def manual(message):
        return logbook.LogRecord(
            "crawl", logbook.ERROR, message, extra={"request_id": "G1"}
        )

    with pytest.raises(ValueError):
        backend.register(
            [
                Receipt(
                    "dest",
                    "occ-G1",
                    manual("different content"),
                    99,
                    "G1",
                    datetime_utcnow(),
                )
            ]
        )

    backend.register(
        [
            Receipt(
                "dest",
                "occ-G1",
                manual("same content"),
                100,
                "G1",
                datetime_utcnow(),
            )
        ]
    )
    assert backend.resolve("dest", "G1").record.msg == "same content"


def test_new_records_keep_buffering_while_receipts_return_async(
    activation_strategy, key, archive
):
    logger = logbook.Logger("crawl")
    handler = make_handler("dest", archive, key)

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        log(logger, "B1", "B fails", level=logbook.ERROR)
        batch = handler.last_batch
        log(logger, "M1", "meanwhile another crawl")

    assert handler.buffered_records[-1].extra["request_id"] == "M1"
    assert isinstance(batch, BatchReceipt)
    batch.confirm()
    assert batch.confirmed


def test_without_linkage_the_whole_buffer_is_flushed(activation_strategy, archive):
    logger = logbook.Logger("crawl")
    handler = DeduplicatingFingersCrossedHandler(
        NamedSink("dest"), archive, logbook.ERROR, bubble=True
    )

    with logbook.Flags(errors="raise"), activation_strategy(handler):
        logger.info("first")
        logger.info("second")
        logger.error("trigger")

    assert [record.message for record in handler._handler.records] == [
        "first",
        "second",
        "trigger",
    ]


def test_referenced_record_delegates_to_original(key):
    record = logbook.LogRecord("crawl", logbook.INFO, "body", extra={"request_id": "L"})
    reference = Reference("dest", "occ-1", 1, "L")
    wrapped = ReferencedRecord(record, reference)

    assert wrapped.is_reference is True
    assert wrapped.reference is reference
    assert wrapped.message == "body"
    assert wrapped.extra["request_id"] == "L"
    assert wrapped.record is record


def test_batch_receipt_rejects_confirmation_of_unknown_batch(key, archive):
    handler = make_handler("dest", archive, key)
    with pytest.raises(RuntimeError):
        handler.confirm_batch()
