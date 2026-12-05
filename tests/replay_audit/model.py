"""Archive records and the short dossiers used by the audit.

An :class:`ArchiveEntry` is the local-archive statement for one alert
original.  It carries the hashing inputs, the share and window of the shared
limiting configuration, the occurrence-time licence interval and the separate
processing-time licence interval or fixed time, together with the deterministic
submission order.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from logbook.base import ERROR


@dataclass(frozen=True)
class ArchiveEntry:
    """One archived alert original with its two clocks.

    ``occurred_at`` is the original log time; ``processing_at`` is the actual
    UTC time the record reaches the limiter.  For a buffered flush several
    entries share one ``processing_at`` while keeping their own
    ``occurred_at`` and their original handler submission order.
    """

    entry_id: str
    source: str
    channel: str
    level: int
    filename: str
    lineno: int
    message: str
    group: str
    occurred_at: datetime
    processing_at: datetime
    flush_id: str | None = None


def _entry(
    entry_id,
    source,
    group,
    occurred_second,
    processing_second,
    *,
    flush_id=None,
    message="shared failure text",
    channel=None,
    filename="ingest/importer.py",
):
    day = datetime(2026, 12, 6)
    return ArchiveEntry(
        entry_id=entry_id,
        source=source,
        channel=channel if channel is not None else group,
        level=ERROR,
        filename=filename,
        lineno=12,
        message=message,
        group=group,
        occurred_at=day + timedelta(seconds=occurred_second),
        processing_at=day + timedelta(seconds=processing_second),
        flush_id=flush_id,
    )


def build_flush_pair_archive(second_processing_second):
    """The short dossier: one-per-round limit, 20 s window, same group.

    The first original occurs at 00:00:00 and reaches the limiter at
    00:00:05.  The second occurs at 00:00:04 and reaches the limiter at the
    time requested by the auditor (00:00:05 for the buffered-flush impossibility
    case, 00:00:26 for the alternative legal processing time).

    At 00:00:05 both records belong to one flush: they share the flush id and
    its processing time while keeping their own occurrence times and the order
    in which they entered the handler.
    """

    buffered = second_processing_second == 5
    return [
        _entry(
            "r1",
            source="repo-a",
            group="rule-import-7",
            occurred_second=0,
            processing_second=5,
            flush_id="flush-1" if buffered else None,
        ),
        _entry(
            "r2",
            source="repo-b",
            group="rule-import-7",
            occurred_second=4,
            processing_second=second_processing_second,
            flush_id="flush-1" if buffered else None,
        ),
    ]


def build_identical_text_archive():
    """Two sources with byte-identical text but different hashing groups.

    Both originals occur at 00:00:00 and both reach the limiter at 00:00:05,
    so identical text cannot be the grouping key; the configured hash rule
    separates them and each group gets its own one-per-round slot.
    """

    return [
        _entry(
            "t1",
            source="repo-a",
            group="group-template-a",
            occurred_second=0,
            processing_second=5,
            message="identical failure text",
            channel="group-template-a",
            filename="ingest/importer.py",
        ),
        _entry(
            "t2",
            source="repo-b",
            group="group-vendor-b",
            occurred_second=0,
            processing_second=5,
            message="identical failure text",
            channel="group-vendor-b",
            filename="ingest/vendor.py",
        ),
    ]


def build_window_renewed_archive():
    """Two rounds showing the window is renewed from processing time only.

    The first round emits one original at processing time 00:00:05.  In the
    second round another same-group original occurs at 00:00:09 (still inside
    the 20 s occurrence span) but is processed at 00:00:26, after the window
    opened at 00:00:25, so it is a genuine new delivery rather than a reset
    based on occurrence time.
    """

    return [
        _entry(
            "w1",
            source="repo-a",
            group="rule-import-7",
            occurred_second=0,
            processing_second=5,
        ),
        _entry(
            "w2",
            source="repo-a",
            group="rule-import-7",
            occurred_second=9,
            processing_second=26,
        ),
    ]
