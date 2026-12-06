from .__version__ import __version__ as __version__
from .pyxdf import load_xdf, match_streaminfos, resolve_streams
from .xdf_writer import (
    SliceConflictError,
    SliceVerificationError,
    TimestampBudgetError,
    save_xdf,
    slice_xdf,
    verify_slice,
)

__all__ = [
    "SliceConflictError",
    "SliceVerificationError",
    "TimestampBudgetError",
    "load_xdf",
    "match_streaminfos",
    "resolve_streams",
    "save_xdf",
    "slice_xdf",
    "verify_slice",
]
