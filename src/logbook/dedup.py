"""
logbook.dedup
~~~~~~~~~~~~~

Failure-batch deduplication on top of the
:class:`~logbook.FingersCrossedHandler`.

A fingers crossed handler emits the whole buffered context as one batch
when a failure crosses the configured level.  Independent failures can
share upstream work -- for instance two preparations requesting the same
file.  Without deduplication the shared log record is sent to every
archive destination once per failure, even though the destination only
needs to store it once.

The :class:`DeduplicatingFingersCrossedHandler` in this module keeps the
"fingers crossed" entry point but gives each emitted failure batch a
stable identity and lets archive destinations acknowledge the records
they actually stored:

* a record that a destination has acknowledged is later delivered as a
  :class:`Reference` pointing at the acknowledged original instead of
  being sent again;
* an acknowledgement that has not arrived yet leaves the record
  unconfirmed, so a later failure batch resends the full body rather
  than gambling on a reference;
* confirmations always name the batch they belong to and never rewrite
  receipts that were already handed out for a later batch;
* references are scoped to one destination.  A destination that never
  acknowledged a record still receives its body;
* references whose retention window has ended fail to resolve with a
  :class:`MissingReferenceError` that names the broken association
  instead of returning an id that points at nothing.

Work-order records may carry a parent request and the file they claim
(``parent_id`` and ``file_id`` in :attr:`logbook.LogRecord.extra`, with
the record's own id in ``request_id``).  When that linkage is present a
failure only flushes the records reachable from the triggering record;
unrelated buffered records (such as another request's preparation) stay
buffered for their own failure.  Without linkage information the handler
flushes the whole buffer, exactly like the plain fingers crossed
handler.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Hashable, Iterable, Mapping
from datetime import timedelta

from logbook.base import ERROR
from logbook.concurrency import _new_fine_grained_lock
from logbook.handlers import FingersCrossedHandler
from logbook.helpers import datetime_utcnow

__all__ = (
    "ArchiveBackend",
    "ArchiveEntry",
    "BatchReceipt",
    "DeduplicatingFingersCrossedHandler",
    "InMemoryArchiveBackend",
    "MissingReferenceError",
    "Receipt",
    "Reference",
    "ReferencedRecord",
)


def _default_occurrence_id(record, batch_id, destination):
    return uuid.uuid4().hex


def _default_request_id(record):
    return record.extra.get("request_id")


def _default_dependency_ids(record):
    return tuple(
        link
        for link in (record.extra.get("parent_id"), record.extra.get("file_id"))
        if link
    )


class Receipt:
    """Acknowledgement material for one record delivered to one destination.

    The receipt pairs the destination's *occurrence id* for the record
    with the batch that delivered it.  A receipt exists as soon as the
    batch was handed to the destination; it only becomes trustworthy
    once the destination confirms the batch.
    """

    __slots__ = (
        "batch_id",
        "destination",
        "key",
        "occurrence_id",
        "record",
        "stored_at",
    )

    def __init__(self, destination, occurrence_id, record, batch_id, key, stored_at):
        #: the destination the record was delivered to
        self.destination = destination
        #: the id the destination assigned (or will assign) to the record
        self.occurrence_id = occurrence_id
        #: the record that was delivered
        self.record = record
        #: the id of the failure batch that delivered the record
        self.batch_id = batch_id
        #: the logical key (work order, file request, ...) of the record
        self.key = key
        #: when the delivery happened
        self.stored_at = stored_at

    def __repr__(self):
        return (
            f"<Receipt destination={self.destination!r} "
            f"occurrence_id={self.occurrence_id!r} batch_id={self.batch_id!r}>"
        )


class BatchReceipt:
    """The receipts for one emitted failure batch.

    Every body delivered in the batch gets a :class:`Receipt` carrying
    the same :attr:`batch_id`; records delivered as references produce
    no receipt.  Destinations may confirm asynchronously, so a batch
    starts unconfirmed and is flipped later through :meth:`confirm`
    (which must name this exact batch on the backend).
    """

    __slots__ = (
        "_backend",
        "_lock",
        "batch_id",
        "confirmed",
        "destination",
        "receipts",
        "references",
    )

    def __init__(self, batch_id, destination, receipts, references, backend=None):
        self.batch_id = batch_id
        self.destination = destination
        self.receipts = list(receipts)
        self.references = list(references)
        self.confirmed = False
        self._backend = backend
        self._lock = _new_fine_grained_lock()

    def confirm(self, actual_occurrence_ids=None):
        """Confirm this batch on the backend that issued the receipts.

        *actual_occurrence_ids* maps a record key to the occurrence id
        the destination assigned asynchronously.
        """
        with self._lock:
            if self._backend is not None:
                self._backend.confirm_batch(
                    self.batch_id,
                    self.destination,
                    actual_occurrence_ids,
                )
            self.confirmed = True

    def reject(self):
        """Mark this batch as not stored on the backend."""
        with self._lock:
            if self._backend is not None:
                self._backend.reject_batch(self.batch_id, self.destination)
            self.confirmed = False

    def __iter__(self):
        return iter(self.receipts)

    def __len__(self):
        return len(self.receipts)

    def __repr__(self):
        return (
            f"<BatchReceipt batch_id={self.batch_id!r} "
            f"destination={self.destination!r} confirmed={self.confirmed}>"
        )


class Reference:
    """Stands in for a record already acknowledged by a destination.

    A reference is only meaningful for :attr:`destination`.  The
    :attr:`occurrence_id` is the id of the acknowledged original and
    :attr:`key` identifies the logical record (file request, work
    order, ...) the reference resolves.
    """

    __slots__ = ("batch_id", "destination", "key", "occurrence_id", "summary")

    def __init__(self, destination, occurrence_id, batch_id, key, summary=None):
        self.destination = destination
        self.occurrence_id = occurrence_id
        self.batch_id = batch_id
        self.key = key
        self.summary = summary

    def as_dict(self):
        return {
            "destination": self.destination,
            "occurrence_id": self.occurrence_id,
            "batch_id": self.batch_id,
            "key": self.key,
            "summary": self.summary,
        }

    def __repr__(self):
        return (
            f"<Reference destination={self.destination!r} "
            f"occurrence_id={self.occurrence_id!r} key={self.key!r}>"
        )


class ReferencedRecord:
    """A record delivered to a destination as a :class:`Reference`.

    Attribute access delegates to the original record so existing
    formatters and handlers keep working, while :attr:`is_reference`
    and :attr:`reference` let an archive-aware destination persist the
    pointer instead of the body.
    """

    __slots__ = ("_record", "reference")

    is_reference = True

    def __init__(self, record, reference):
        object.__setattr__(self, "_record", record)
        object.__setattr__(self, "reference", reference)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_record"), name)

    def __setattr__(self, name, value):
        if name in self.__slots__:
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_record"), name, value)

    @property
    def record(self):
        return object.__getattribute__(self, "_record")

    def __repr__(self):
        return f"<ReferencedRecord {self.reference!r}>"


class MissingReferenceError(LookupError):
    """Raised when a reference cannot be resolved at its destination.

    The error carries the :class:`Reference` (or a reference-shaped
    description) so callers can see exactly which association --
    destination, occurrence id and logical key -- was lost instead of
    receiving an id that points at nothing.
    """

    def __init__(self, reference):
        self.reference = reference
        super().__init__(
            f"reference {reference.occurrence_id!r} at destination "
            f"{reference.destination!r} for key {reference.key!r} "
            "cannot be resolved"
        )


class ArchiveEntry:
    """What the backend knows about one record at one destination."""

    __slots__ = ("batch_ids", "confirmed", "expires_at", "receipt")

    def __init__(self, receipt, confirmed, expires_at):
        self.receipt = receipt
        self.batch_ids = {receipt.batch_id}
        self.confirmed = confirmed
        self.expires_at = expires_at

    @property
    def record(self):
        return self.receipt.record

    @property
    def is_expired(self):
        return self.expires_at is not None and self.expires_at <= datetime_utcnow()


class ArchiveBackend(ABC):
    """Storage layer tracking what each archive destination holds.

    Entries are keyed by ``(destination, record key)``.  An entry starts
    unconfirmed when a batch is registered and only becomes visible to
    :meth:`resolve` after the destination confirms the batch it arrived
    in.
    """

    @abstractmethod
    def register(
        self,
        receipts: Iterable[Receipt],
        retention: timedelta | None = None,
    ) -> None:
        """Record the receipts of one delivered batch as unconfirmed."""

    @abstractmethod
    def confirm_batch(
        self,
        batch_id: Hashable,
        destination: str | None = None,
        actual_occurrence_ids: Mapping[Hashable, Hashable] | None = None,
    ) -> None:
        """Confirm every receipt that arrived in *batch_id*.

        *actual_occurrence_ids* optionally maps a record key to the
        occurrence id the destination assigned asynchronously; the
        receipt's provisional occurrence id is then replaced with the
        real one.
        """

    @abstractmethod
    def reject_batch(self, batch_id: Hashable, destination: str | None = None) -> None:
        """Drop the receipts that arrived in *batch_id*."""

    @abstractmethod
    def peek(self, destination: str, key: Hashable) -> ArchiveEntry | None:
        """Return the entry for a key, confirmed or not, or `None`."""

    @abstractmethod
    def resolve(self, destination: str, key: Hashable) -> ArchiveEntry | None:
        """Return the confirmed, live entry for a key, or `None`."""

    @abstractmethod
    def purge_expired(self) -> list:
        """Remove entries whose retention window ended.

        Returns one ``(key, destination, occurrence_id)`` tuple per
        association that can no longer be referenced.
        """


class InMemoryArchiveBackend(ArchiveBackend):
    """An :class:`ArchiveBackend` that keeps its registry in process memory."""

    def __init__(self, default_retention: timedelta | None = None):
        self._lock = _new_fine_grained_lock()
        self._entries: dict[tuple, ArchiveEntry] = {}
        self._batches: dict[tuple, list] = {}
        self._occurrence_signatures: dict[tuple, tuple] = {}
        self.default_retention = default_retention

    @staticmethod
    def content_signature(record) -> tuple:
        """Content compared when the same occurrence id is redelivered."""
        return (
            record.channel,
            record.level,
            record.msg,
            tuple(record.args),
            sorted(record.kwargs.items()),
        )

    def register(self, receipts, retention=None):
        if retention is None:
            retention = self.default_retention
        expires_at = None if retention is None else datetime_utcnow() + retention
        with self._lock:
            for receipt in receipts:
                index = (receipt.destination, receipt.key)
                batch_index = (receipt.destination, receipt.batch_id)
                occurrence_index = (
                    receipt.destination,
                    receipt.occurrence_id,
                )
                signature = self.content_signature(receipt.record)
                previous_signature = self._occurrence_signatures.get(occurrence_index)
                if previous_signature is not None and previous_signature != signature:
                    raise ValueError(
                        f"occurrence id {receipt.occurrence_id!r} at destination "
                        f"{receipt.destination!r} was redelivered with different "
                        "content"
                    )
                self._occurrence_signatures[occurrence_index] = signature

                existing = self._entries.get(index)
                if existing is not None and not existing.is_expired:
                    if self.content_signature(existing.record) != signature:
                        raise ValueError(
                            f"record key {receipt.key!r} at destination "
                            f"{receipt.destination!r} was redelivered with "
                            "different content"
                        )
                    if existing.confirmed:
                        # An acknowledged original is never replaced by a
                        # redelivery; its retention and receipt stay in force.
                        continue
                    # Unconfirmed redelivery (e.g. a resend after a lost
                    # acknowledgement): the newest receipt is kept but the
                    # earlier batch still owns a pending confirmation.
                    existing.receipt = receipt
                    existing.expires_at = expires_at
                    existing.batch_ids.add(receipt.batch_id)
                else:
                    self._entries[index] = ArchiveEntry(receipt, False, expires_at)
                self._batches.setdefault(batch_index, []).append(receipt)

    def confirm_batch(self, batch_id, destination=None, actual_occurrence_ids=None):
        actual_occurrence_ids = actual_occurrence_ids or {}
        with self._lock:
            for (dest, candidate), receipts in self._batches.items():
                if candidate != batch_id or (
                    destination is not None and dest != destination
                ):
                    continue
                for receipt in receipts:
                    entry = self._entries.get((dest, receipt.key))
                    if entry is None or entry.is_expired:
                        continue
                    actual_id = actual_occurrence_ids.get(receipt.key)
                    if actual_id is not None and actual_id != receipt.occurrence_id:
                        # The destination returned its real occurrence id
                        # asynchronously: replace the provisional one.
                        self._replace_occurrence_id(receipt, actual_id)
                    entry.confirmed = True
                    # References must point at the copy the destination
                    # actually acknowledged, never at a later redelivery.
                    entry.receipt = receipt

    def _replace_occurrence_id(self, receipt, actual_id):
        signature = self._occurrence_signatures.pop(
            (receipt.destination, receipt.occurrence_id), None
        )
        receipt.occurrence_id = actual_id
        if signature is not None:
            self._occurrence_signatures[(receipt.destination, actual_id)] = signature

    def reject_batch(self, batch_id, destination=None):
        with self._lock:
            for batch_index, receipts in list(self._batches.items()):
                dest, candidate = batch_index
                if candidate != batch_id or (
                    destination is not None and dest != destination
                ):
                    continue
                for receipt in receipts:
                    index = (dest, receipt.key)
                    entry = self._entries.get(index)
                    if entry is None or entry.confirmed:
                        continue
                    entry.batch_ids.discard(batch_id)
                    if not entry.batch_ids:
                        self._forget_occurrence(entry.receipt)
                        del self._entries[index]
                    elif entry.receipt.batch_id == batch_id:
                        # The rejected batch owned the current receipt;
                        # fall back to a still-pending delivery of the key.
                        entry.receipt = self._find_receipt(dest, receipt.key, batch_id)
                del self._batches[batch_index]

    def _find_receipt(self, destination, key, excluded_batch_id):
        for (dest, batch_id), receipts in self._batches.items():
            if dest != destination or batch_id == excluded_batch_id:
                continue
            for receipt in receipts:
                if receipt.key == key:
                    return receipt
        return None

    def peek(self, destination, key):
        with self._lock:
            entry = self._entries.get((destination, key))
            if entry is not None and entry.is_expired:
                self._forget_occurrence(entry.receipt)
                del self._entries[(destination, key)]
                entry = None
            return entry

    def resolve(self, destination, key):
        with self._lock:
            entry = self._entries.get((destination, key))
            if entry is not None and entry.is_expired:
                self._forget_occurrence(entry.receipt)
                del self._entries[(destination, key)]
                entry = None
            if entry is not None and entry.confirmed:
                return entry
            return None

    def _forget_occurrence(self, receipt):
        self._occurrence_signatures.pop(
            (receipt.destination, receipt.occurrence_id), None
        )

    def purge_expired(self):
        lost = []
        with self._lock:
            for index, entry in list(self._entries.items()):
                if entry.is_expired:
                    destination, key = index
                    lost.append((key, destination, entry.receipt.occurrence_id))
                    self._forget_occurrence(entry.receipt)
                    del self._entries[index]
        return lost


class DeduplicatingFingersCrossedHandler(FingersCrossedHandler):
    """A fingers crossed handler with per-destination deduplication.

    Each failure still flushes one batch through the wrapped handler, but:

    * batches are numbered and their deliveries produce
      :class:`BatchReceipt` objects (see :attr:`last_batch`);
    * records already acknowledged at this handler's destination are
      delivered as :class:`ReferencedRecord` objects instead of bodies;
    * unconfirmed records are resent as bodies until the destination
      confirms the batch they were sent in;
    * records carrying work-order linkage (``request_id`` plus
      ``parent_id`` / ``file_id`` by default) only flush the dependency
      closure of the triggering record, leaving unrelated buffered
      records in place.

    Unlike the base handler this one defaults to ``reset=True`` because
    repeated independent failures are the expected use case.  Handlers
    that do not opt into this class keep the classic trigger-window
    behaviour unchanged.

    :param archive: the :class:`ArchiveBackend` shared with the other
                    destinations of the same records.
    :param record_key: callable returning the logical key of a record.
                       Defaults to the record itself; pass a key on
                       ``request_id`` or a similar identifier when fresh
                       instances describe the same work.
    :param occurrence_id_factory: callable
                                  ``(record, batch_id, destination)``
                                  returning the destination's occurrence
                                  id for a delivered body.  Defaults to
                                  a random id.  Returning deterministic
                                  ids makes redeliveries idempotent; the
                                  backend then rejects redeliveries whose
                                  content changed.
    :param retention: :class:`datetime.timedelta` after which confirmed
                      entries may be purged.
    :param request_id_getter: callable returning the work-order id of a
                              record.
    :param dependency_ids_getter: callable returning the parent request
                                  and claimed-file ids of a record.
    """

    def __init__(
        self,
        handler,
        archive: ArchiveBackend,
        action_level=ERROR,
        buffer_size=0,
        pull_information=True,
        reset=True,
        filter=None,
        bubble=False,
        record_key: Callable | None = None,
        occurrence_id_factory: Callable | None = None,
        retention: timedelta | None = None,
        request_id_getter: Callable | None = None,
        dependency_ids_getter: Callable | None = None,
    ):
        FingersCrossedHandler.__init__(
            self,
            handler,
            action_level,
            buffer_size,
            pull_information,
            reset,
            filter,
            bubble,
        )
        self.archive = archive
        self._record_key = record_key or (lambda record: record)
        self._occurrence_id_factory = occurrence_id_factory or _default_occurrence_id
        self._retention = retention
        self._request_id = request_id_getter or _default_request_id
        self._dependency_ids = dependency_ids_getter or _default_dependency_ids
        self._batch_counter = 0
        self._last_batch = None
        self.lost_references = deque(maxlen=128)

    @property
    def last_batch(self) -> BatchReceipt | None:
        """The :class:`BatchReceipt` of the most recently emitted batch."""
        return self._last_batch

    @property
    def destination(self) -> str:
        """Name of the archive destination represented by this handler."""
        handler = self._handler
        name = getattr(handler, "archive_name", None)
        if name is None:
            name = getattr(handler, "name", None)
        if name is None:
            name = type(handler).__name__
        return name

    def rollover(self, record):
        if self._handler is None and self._handler_factory is not None:
            self._handler = self._handler_factory(record, self)
        delivered, body_records, references, kept = self._plan_failure_batch()
        # Only mutate the buffer once the downstream accepted the batch,
        # so a failed delivery or an unresolvable reference can be retried.
        self._handler.emit_batch(iter(delivered), self.batch_emit_reason)
        self.buffered_records = deque(kept)
        if self.buffer_size:
            while len(self.buffered_records) > max(self.buffer_size, 1):
                self.buffered_records.popleft()
        self._register_receipts(body_records, references)
        self._action_triggered = not self._reset
        return self._last_batch

    def _plan_failure_batch(self):
        buffered = list(self.buffered_records)
        closure, external = self._dependency_closure(buffered)

        kept = []
        chosen = []
        for candidate in buffered:
            request_id = self._request_id(candidate)
            if closure is None or request_id is None or request_id in closure:
                chosen.append(candidate)
            else:
                kept.append(candidate)

        destination = self.destination
        delivered = []
        body_records = []
        references = []
        for candidate in chosen:
            item, body, reference = self._deliverable(
                destination, candidate, self._record_key(candidate)
            )
            delivered.append(item)
            if body is not None:
                body_records.append(body)
            if reference is not None:
                references.append(reference)

        for key in external:
            item, body, reference = self._deliver_external(destination, key)
            delivered.append(item)
            if body is not None:
                body_records.append(body)
            if reference is not None:
                references.append(reference)

        return delivered, body_records, references, kept

    def _dependency_closure(self, buffered):
        if not any(self._dependency_ids(record) for record in buffered):
            # No work-order linkage: keep the classic trigger-window
            # behaviour and flush the whole buffer.
            return None, []

        by_id = {}
        for record in buffered:
            request_id = self._request_id(record)
            if request_id is not None:
                by_id[request_id] = record

        trigger = buffered[-1]
        trigger_id = self._request_id(trigger)
        if trigger_id is None:
            # The triggering record cannot be placed in the work-order
            # graph: fall back to flushing the whole buffer.
            return None, []

        seen = set()
        external = []
        stack = [trigger_id]
        while stack:
            request_id = stack.pop()
            if request_id in seen:
                continue
            seen.add(request_id)
            record = by_id.get(request_id)
            if record is None:
                continue
            for dependency in self._dependency_ids(record):
                if dependency in seen:
                    continue
                if dependency in by_id:
                    stack.append(dependency)
                else:
                    seen.add(dependency)
                    external.append(dependency)
        return seen, external

    def _deliverable(self, destination, record, key):
        entry = self.archive.resolve(destination, key)
        if entry is None:
            # Never acknowledged here (or retention ended): send the body.
            return record, record, None
        reference = self._reference_for(entry, key)
        return ReferencedRecord(record, reference), None, reference

    def _deliver_external(self, destination, key):
        entry = self.archive.peek(destination, key)
        if entry is None:
            occurrence_id = self._remembered_occurrence(destination, key)
            association = Reference(destination, occurrence_id, None, key)
            self._record_lost(destination, key, occurrence_id)
            raise MissingReferenceError(association)
        if entry.confirmed:
            reference = self._reference_for(entry, key)
            return (
                ReferencedRecord(entry.record, reference),
                None,
                reference,
            )
        # The first delivery was never confirmed, so the full body has
        # to be sent again instead of trusting a dangling reference.
        return entry.record, entry.record, None

    def _remembered_occurrence(self, destination, key):
        for association in reversed(self.lost_references):
            if association["destination"] == destination and association["key"] == key:
                return association["occurrence_id"]
        return None

    def _reference_for(self, entry, key):
        receipt = entry.receipt
        return Reference(
            receipt.destination,
            receipt.occurrence_id,
            receipt.batch_id,
            key,
            summary=getattr(receipt.record, "message", None),
        )

    def _register_receipts(self, body_records, references):
        self._batch_counter += 1
        batch_id = self._batch_counter
        destination = self.destination
        now = datetime_utcnow()
        receipts = [
            Receipt(
                destination,
                self._occurrence_id_factory(record, batch_id, destination),
                record,
                batch_id,
                self._record_key(record),
                now,
            )
            for record in body_records
        ]
        if receipts:
            self.archive.register(receipts, retention=self._retention)
        self._last_batch = BatchReceipt(
            batch_id, destination, receipts, references, backend=self.archive
        )
        return batch_id

    def confirm_batch(
        self, batch_id=None, destination=None, actual_occurrence_ids=None
    ):
        """Confirm a batch by id, defaulting to the most recent one.

        *actual_occurrence_ids* maps a record key to the occurrence id
        the destination returned asynchronously for this batch.
        """
        batch_id, destination = self._batch_identity(batch_id, destination)
        self.archive.confirm_batch(batch_id, destination, actual_occurrence_ids)
        if (
            self._last_batch is not None
            and self._last_batch.batch_id == batch_id
            and self._last_batch.destination == destination
        ):
            self._last_batch.confirmed = True

    def reject_batch(self, batch_id=None, destination=None):
        """Reject a batch by id, defaulting to the most recent one."""
        batch_id, destination = self._batch_identity(batch_id, destination)
        self.archive.reject_batch(batch_id, destination)
        if (
            self._last_batch is not None
            and self._last_batch.batch_id == batch_id
            and self._last_batch.destination == destination
        ):
            self._last_batch.confirmed = False

    def _batch_identity(self, batch_id, destination):
        if batch_id is None:
            if self._last_batch is None:
                raise RuntimeError("no failure batch has been emitted yet")
            batch_id = self._last_batch.batch_id
        if destination is None:
            destination = self.destination
        return batch_id, destination

    def resolve_reference(self, reference: Reference):
        """Return the body of *reference* or raise :class:`MissingReferenceError`."""
        entry = self.archive.resolve(reference.destination, reference.key)
        if entry is None or entry.receipt.occurrence_id != reference.occurrence_id:
            self._record_lost(
                reference.destination, reference.key, reference.occurrence_id
            )
            raise MissingReferenceError(reference)
        return entry.record

    def sweep_expired(self) -> list:
        """Purge expired entries and remember every broken association."""
        lost = []
        for key, destination, occurrence_id in self.archive.purge_expired():
            association = {
                "key": key,
                "destination": destination,
                "occurrence_id": occurrence_id,
            }
            lost.append(association)
            self.lost_references.append(association)
        return lost

    def _record_lost(self, destination, key, occurrence_id):
        self.lost_references.append(
            {
                "key": key,
                "destination": destination,
                "occurrence_id": occurrence_id,
            }
        )
