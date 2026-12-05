"""Local-archive replay support for limiter and billing audits.

The package models the split the archive guarantees between two clocks:

* ``occurred_at`` is the log record's original occurrence time.  It stays on
  the :class:`logbook.LogRecord` and never drives the limiter.
* ``processing_at`` is the actual UTC time at which the record reaches
  :meth:`logbook.LimitingHandlerMixin.check_delivery`, including a flush time
  for buffered batches.  Only this time is handed to Logbook's processing
  clock.

Everything here uses the locally installed Logbook handler and the local
archive only; nothing is fetched from a running service.
"""

from tests.replay_audit.bounds import (
    archive_proportion,
    report_proportion_interval,
)
from tests.replay_audit.bounds import (
    find_earliest_incompatibility as earliest_incompatibility,
)
from tests.replay_audit.engine import ReplayConfig, ReplayEngine, ReplayResult
from tests.replay_audit.model import (
    ArchiveEntry,
    build_flush_pair_archive,
    build_identical_text_archive,
    build_window_renewed_archive,
)

__all__ = [
    "ArchiveEntry",
    "ReplayConfig",
    "ReplayEngine",
    "ReplayResult",
    "archive_proportion",
    "build_flush_pair_archive",
    "build_identical_text_archive",
    "build_window_renewed_archive",
    "earliest_incompatibility",
    "report_proportion_interval",
]
