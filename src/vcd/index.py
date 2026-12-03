"""Index-of-byte-blocks view over a VCD archive.

Thin alias surface over :mod:`vcd.window` for callers that reach for the
archive index by name, e.g. ``from vcd.index import BlockIndex``.
"""

from __future__ import annotations

from vcd.window import (
    Block,
    BlockIndex,
    Checkpoint,
    Interpretation,
    VcdArchive,
    open_archive,
    query_window,
)

__all__ = [
    "Block",
    "BlockIndex",
    "Checkpoint",
    "Interpretation",
    "VcdArchive",
    "open_archive",
    "query_window",
]
