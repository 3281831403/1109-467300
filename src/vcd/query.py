"""Query entry point for logical-bit VCD acquisition windows.

This module is a thin alias surface over :mod:`vcd.window`, provided for
callers that prefer ``from vcd.query import query_window``.
"""

from __future__ import annotations

from vcd.window import (
    BitEvent,
    BitNotFound,
    BitRef,
    BitSample,
    BitWindow,
    Block,
    BlockIndex,
    Checkpoint,
    VcdArchive,
    open_archive,
    query_window,
    query_windows,
)

__all__ = [
    "BitEvent",
    "BitRef",
    "BitSample",
    "BitWindow",
    "BitNotFound",
    "Block",
    "BlockIndex",
    "Checkpoint",
    "VcdArchive",
    "open_archive",
    "query_window",
    "query_windows",
]
