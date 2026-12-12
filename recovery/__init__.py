"""PGN 扫描片段恢复工具包。

本包把扫描片段档案（JSON）恢复为可用实际 pgn-read 重读的完整 PGN。
所有棋步都通过 pgn_read 从可信锚定 FEN 逐着重放，证据（局号、缺片前
局面、同着重叠认领、活动层）由查询接口逐段给出。
"""

from .engine import (
    Assembly,
    Block,
    Fragment,
    MoveRec,
    Simulation,
    Step,
    assemble_archive,
    fen_identity,
    normalize_fen,
    play_san,
    render_pgn,
    simulate_fragment,
    validate_pgn_text,
)
from .query import EvidenceQuery, PrefixParseCache

__all__ = [
    "Assembly",
    "Block",
    "Fragment",
    "MoveRec",
    "Simulation",
    "Step",
    "EvidenceQuery",
    "PrefixParseCache",
    "assemble_archive",
    "fen_identity",
    "normalize_fen",
    "play_san",
    "render_pgn",
    "simulate_fragment",
    "validate_pgn_text",
]

__version__ = "1.0.0"
