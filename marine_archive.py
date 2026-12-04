"""Top-level convenience module for the marine SEG-Y trace-header archive.

Re-exports the implementation from :mod:`segpy.marine_archive` so the archive
can be imported as ``import marine_archive`` when the workspace root is on
``sys.path`` (for example when running pytest from the repository root).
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
    ReelInput,
    sign_manifest,
    verify_manifest_signature,
    dump_manifest_json,
    load_manifest_json,
)
