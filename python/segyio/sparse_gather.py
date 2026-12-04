"""Compatibility entry point for ``segyio.sparse_gather`` imports.

The implementation lives in :mod:`segyio.sparse`; this module re-exports
its public API so the sparse gather can also be imported as
``from segyio.sparse_gather import SparseGather``.
"""

from .sparse import *  # noqa: F401,F403
from .sparse import (  # noqa: F401
    SparseGather,
    SparseRequest,
    SparseResult,
    RevisionManifest,
    RevisionVolume,
    PhysicalTrace,
    WindowCache,
    SegySparseSource,
    sparse_gather,
)
