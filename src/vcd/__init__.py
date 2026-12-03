"""Value Change Dump (VCD) file support.

.. autosummary::

    ~writer.VCDPhaseError
    ~writer.VCDWriter
    ~reader.tokenize
    ~window.query_window
    ~window.VcdArchive
    ~window.BitWindow

"""

from .reader import tokenize
from .window import (
    Archive,
    BitEvent,
    BitNotFound,
    BitRef,
    BitSample,
    BitWindow,
    Block,
    BlockIndex,
    Checkpoint,
    VCDArchive,
    VcdArchive,
    VCDFile,
    VcdFile,
    open_archive,
    query_window,
    query_windows,
    read_window,
)
from .writer import VCDPhaseError, VCDWriter

__all__ = (
    "VCDWriter",
    "VCDPhaseError",
    "tokenize",
    "query_window",
    "query_windows",
    "read_window",
    "open_archive",
    "VcdArchive",
    "VCDArchive",
    "VcdFile",
    "VCDFile",
    "Archive",
    "BitWindow",
    "BitEvent",
    "BitSample",
    "BitRef",
    "BitNotFound",
    "Block",
    "BlockIndex",
    "Checkpoint",
)
