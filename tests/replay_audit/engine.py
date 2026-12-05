"""Replay archived alerts through the locally installed Logbook handler."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta

import logbook
from logbook.base import LogRecord
from tests.replay_audit.model import ArchiveEntry


@dataclass(frozen=True)
class ReplayConfig:
    """The single processor configuration shared by every source."""

    record_limit: int
    record_delta: timedelta


@dataclass(frozen=True)
class Delivery:
    entry_id: str
    group: str
    source: str
    message: str
    occurred_at: object
    processing_at: object
    template: str
    suppressed_with_it: int


@dataclass(frozen=True)
class Suppression:
    entry_id: str
    group: str
    source: str
    occurred_at: object
    processing_at: object
    suppressed_count: int


@dataclass
class ReplayResult:
    deliveries: list = field(default_factory=list)
    suppressions: list = field(default_factory=list)
    decisions: list = field(default_factory=list)

    @property
    def delivered_ids(self):
        return [delivery.entry_id for delivery in self.deliveries]

    def round_totals(self, entries):
        """Total submissions and actual deliveries for the processor round.

        The daily report only learns these two counts; suppressed originals do
        not expose their groups to report consumers.
        """

        delivered = set(self.delivered_ids)
        return {
            "total": len(entries),
            "delivered": len(delivered),
            "suppressed": len(entries) - len(delivered),
        }


def template_for(group):
    """Deterministic template selection fixed at delivery time."""
    if group.startswith("group-vendor"):
        return "vendor-template"
    return "import-rule-template"


class ArchiveMailHandler(logbook.MailHandler):
    """MailHandler running the real limiter on the scripted processing clock.

    ``emit`` mirrors :meth:`logbook.MailHandler.emit` but records the limiter
    decision once, so a replay never double-counts a record.
    """

    def __init__(self, config, group_for_entry):
        super().__init__(
            "alerts@example.test",
            ["oncall@example.test"],
            record_limit=config.record_limit,
            record_delta=config.record_delta,
        )
        self._group_for_entry = group_for_entry
        self.ledger = []
        self.events = []

    def hash_record(self, record):
        return self._group_for_entry[record.extra["entry_id"]]

    def generate_mail(self, record, suppressed=0):
        return {
            "entry_id": record.extra["entry_id"],
            "message": record.message,
            "template": template_for(self.hash_record(record)),
            "suppressed": suppressed,
        }

    def emit(self, record):
        suppressed, allow_delivery = self.check_delivery(record)
        entry_id = record.extra["entry_id"]
        self.events.append((entry_id, bool(allow_delivery), suppressed))
        if not allow_delivery:
            return
        self.deliver(
            self.generate_mail(record, suppressed), self.get_recipients(record)
        )

    def deliver(self, message, recipients):
        self.ledger.append(message)


@contextmanager
def scripted_clock(times):
    """Drive ``logbook.handlers.datetime_utcnow`` from archived processing times."""

    clock = iter(times)
    original = logbook.handlers.datetime_utcnow
    logbook.handlers.datetime_utcnow = lambda: next(clock)
    try:
        yield
    finally:
        logbook.handlers.datetime_utcnow = original


def _to_record(entry):
    return LogRecord.from_dict(
        {
            "channel": entry.channel,
            "level": entry.level,
            "msg": entry.message,
            "args": (),
            "kwargs": {},
            "extra": {"entry_id": entry.entry_id},
            "time": entry.occurred_at,
            "filename": entry.filename,
            "lineno": entry.lineno,
        }
    )


def _validate_archive(entries):
    previous_processing = None
    for entry in entries:
        if entry.processing_at < entry.occurred_at:
            raise ValueError(f"entry {entry.entry_id} is processed before it occurred")
        if (
            previous_processing is not None
            and entry.processing_at < previous_processing
        ):
            raise ValueError(
                "processing times must follow the deterministic submission order"
            )
        # Occurrence times from different sources may interleave; only the
        # handler-entry (submission) order and the processing clock matter.
        previous_processing = entry.processing_at


class ReplayEngine:
    """Replays one archive through one shared handler and processing clock."""

    def __init__(self, config):
        self.config = config

    def run(self, entries):
        entries = list(entries)
        if not entries:
            return ReplayResult()
        _validate_archive(entries)
        group_for_entry = {entry.entry_id: entry.group for entry in entries}
        handler = ArchiveMailHandler(self.config, group_for_entry)
        result = ReplayResult()
        # One clock reading per limiter check; a flush repeats the same time.
        times = [entry.processing_at for entry in entries]
        entries_by_id = {entry.entry_id: entry for entry in entries}
        with scripted_clock(times):
            for entry in entries:
                handler.emit(_to_record(entry))
        for entry_id, allow, suppressed in handler.events:
            entry = entries_by_id[entry_id]
            result.decisions.append((entry_id, allow, entry.processing_at))
            if allow:
                message = next(
                    item for item in handler.ledger if item["entry_id"] == entry_id
                )
                result.deliveries.append(
                    Delivery(
                        entry_id=entry_id,
                        group=entry.group,
                        source=entry.source,
                        message=message["message"],
                        occurred_at=entry.occurred_at,
                        processing_at=entry.processing_at,
                        template=message["template"],
                        suppressed_with_it=message["suppressed"],
                    )
                )
            else:
                result.suppressions.append(
                    Suppression(
                        entry_id=entry_id,
                        group=entry.group,
                        source=entry.source,
                        occurred_at=entry.occurred_at,
                        processing_at=entry.processing_at,
                        suppressed_count=suppressed + 1,
                    )
                )
        return result

    def occurrence_time_invariant_holds(self, entries):
        """Decisions must not change when occurrence times move within licence.

        Processing times and submission order are held fixed while every
        original occurrence time is moved to one second before its own
        processing time (a legal point inside the occurrence licence), proving
        the window never resets from a record's occurrence time.
        """

        baseline = [decision[1] for decision in self.run(entries).decisions]
        shifted_entries = [
            ArchiveEntry(
                entry_id=entry.entry_id,
                source=entry.source,
                channel=entry.channel,
                level=entry.level,
                filename=entry.filename,
                lineno=entry.lineno,
                message=entry.message,
                group=entry.group,
                occurred_at=entry.processing_at - timedelta(seconds=1),
                processing_at=entry.processing_at,
                flush_id=entry.flush_id,
            )
            for entry in entries
        ]
        shifted = [decision[1] for decision in self.run(shifted_entries).decisions]
        return baseline == shifted
