Resumable archive parsing
=========================

The archive collector receives plain Loguru files wrapped in a legacy
ticket-envelope format: each record is delimited by a top-level start/header
line and a matching close line carrying the same ticket number.  Marker-shaped
lines embedded in a message body (for example another ticket header printed in
a stack trace) carry a single escape prefix and are never treated as
boundaries; indented look-alike lines are body text as well.

The reader in :mod:`loguru._archive` is byte-accurate and resumable: checkpoints
store raw file offsets and generation identities, delivery is idempotent by
physical occurrence, and rotation generations with exact overlapping byte
ranges are reconciled with explicit conflict reporting.  The original
:meth:`~loguru._logger.Logger.parse` regex and ``cast`` conversion are applied to
each complete envelope through :meth:`loguru._archive.ArchiveRecord.parse_fields`
or :func:`loguru._archive.parse_archive`.

.. automodule:: loguru._archive
   :members:
   :show-inheritance:
