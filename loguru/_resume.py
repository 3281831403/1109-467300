"""Resume-oriented alias module for the archive reader.

The resumable reading path is implemented in :mod:`loguru._archive`; this
module exposes the same API under resume-focused names.
"""

from ._archive import (
    ArchiveBundle as ResumableArchiveBundle,
)
from ._archive import (
    ArchiveReader as ResumableReader,
)
from ._archive import (
    ArchiveRecord as ResumableRecord,
)
from ._archive import (
    Checkpoint as ResumableCheckpoint,
)
from ._archive import (
    Conflict as ResumableConflict,
)
from ._archive import (
    DeliveryLedger as ResumableLedger,
)
from ._archive import (
    MarkerSyntax as ResumableMarkerSyntax,
)
from ._archive import (
    Overlap as ResumableOverlap,
)
from ._archive import (
    ScanResult as ResumableScanResult,
)
from ._archive import (
    parse_archive as parse_resumable_archive,
)
from ._archive import (
    scan_archive as scan_resumable_archive,
)

__all__ = [
    "ResumableArchiveBundle",
    "ResumableCheckpoint",
    "ResumableConflict",
    "ResumableLedger",
    "ResumableMarkerSyntax",
    "ResumableOverlap",
    "ResumableReader",
    "ResumableRecord",
    "ResumableScanResult",
    "parse_resumable_archive",
    "scan_resumable_archive",
]
