"""Reconstruction of readable PGN games from scanned score fragments.

The package assembles PGN fragment texts which may start on the main line or
inside a nested recursive annotation variation (RAV).  Legality of every move
is decided by replaying the fragments with :mod:`pgn_read`, never by trusting
move text or words found inside comments.

"""

from .fragment import Fragment, FragmentError, MoveRecord, Token
from .engine import (
    Assembly,
    FragmentSimulation,
    OverlapClaim,
    ReconstructionEngine,
    ReconstructionReport,
    simulate_fragment,
)
from .render import provenance_report, render_pgn, validate_assembly
from .archive import load_archive, reconstruct

__all__ = [
    "Assembly",
    "Fragment",
    "FragmentError",
    "FragmentSimulation",
    "MoveRecord",
    "OverlapClaim",
    "ReconstructionEngine",
    "ReconstructionReport",
    "Token",
    "load_archive",
    "provenance_report",
    "reconstruct",
    "render_pgn",
    "simulate_fragment",
    "validate_assembly",
]
