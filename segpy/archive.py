"""Compatibility entry point for the versioned marine trace-header archive.

The implementation lives in :mod:`segpy.marine_archive`; this module re-exports
its public API so callers can use ``from segpy.archive import MarineArchive``
as well as ``from segpy.marine_archive import MarineArchive``.
"""

from segpy.marine_archive import *  # noqa: F401,F403
from segpy.marine_archive import (  # noqa: F401
    MarineArchive,
    MetricWindow,
    CorrectionManifest,
    HeaderAmendment,
    TraceWithdrawal,
    EndorsedUnit,
    ReelClassification,
    CountingTraceSource,
    PhysicalTraceRef,
    QueryResult,
    TraceHit,
    ArchiveVersion,
    sign_manifest,
    verify_manifest_signature,
)
