"""扫描片段的词法分析。

片段只包含棋步文本与批注/RAV 标记，不携带 Tag Pairs。分词复用
pgn_read 的 ``IMPORT_FORMAT`` 正则与分组编号，因此“哪些字符串是棋步、
哪些是注释或结果标记”与实际读取 PGN 的库保持同一套规则。

令牌下标 ``Token.index`` 是过滤掉棋步编号与省略点之后、在片段令牌序列
中的位置；档案里的重叠认领（overlap_claims）使用同一套下标约定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pgn_read.core.constants import (
    IFG_CASTLES,
    IFG_COMMENT,
    IFG_COMMENT_TO_EOL,
    IFG_DOTS,
    IFG_END_RAV,
    IFG_ESCAPE,
    IFG_GAME_TERMINATION,
    IFG_MOVE_NUMBER,
    IFG_NUMERIC_ANNOTATION_GLYPH,
    IFG_PAWN_PROMOTE_PIECE,
    IFG_PAWN_PROMOTE_TO_RANK,
    IFG_PAWN_TO_RANK,
    IFG_PIECE_DESTINATION,
    IFG_RESERVED,
    IFG_START_RAV,
    IFG_TRADITIONAL_ANNOTATION,
    IFG_CHECK_INDICATOR,
    IMPORT_FORMAT,
)

MOVE = "move"
COMMENT = "comment"
START_RAV = "start_rav"
END_RAV = "end_rav"
TERMINATION = "termination"
ANNOTATION = "annotation"

_MOVE_GROUPS = frozenset(
    {
        IFG_PIECE_DESTINATION,
        IFG_PAWN_TO_RANK,
        IFG_PAWN_PROMOTE_TO_RANK,
        IFG_PAWN_PROMOTE_PIECE,
        IFG_CASTLES,
    }
)
_COMMENT_GROUPS = frozenset(
    {IFG_COMMENT, IFG_COMMENT_TO_EOL, IFG_ESCAPE, IFG_RESERVED}
)
_SUFFIX_GROUPS = frozenset(
    {IFG_CHECK_INDICATOR, IFG_TRADITIONAL_ANNOTATION}
)
_IGNORED_GROUPS = frozenset({IFG_MOVE_NUMBER, IFG_DOTS})

_TOKEN_RE = re.compile(IMPORT_FORMAT)


class FragmentError(ValueError):
    """片段文本或锚点无法解释。"""


@dataclass(frozen=True)
class Token:
    """片段中的一个结构令牌。"""

    kind: str
    text: str
    index: int
    depth: int


@dataclass(frozen=True)
class MoveRec:
    """一次已在棋盘上验证合法的落子出现。"""

    fragment_id: str
    token_index: int
    san: str
    depth: int
    fen_before: str
    fen_after: str


@dataclass(frozen=True)
class CommentRec:
    """一条批注的来源记录。"""

    fragment_id: str
    token_index: int
    kind: str
    text: str
    depth: int


@dataclass
class Fragment:
    """一片带可信锚点的扫描棋谱。

    ``start_depth`` 是第一个令牌所在的活动层（0 为主线）。
    ``start_fen`` 是第一着之前的完整局面锚点；``end_fen`` 是最后一着
    之后的局面锚点。``closes_layer`` 表示该片在起点活动层收尾
    （原片此处应有跨片闭合的 RAV 语义）。
    """

    fragment_id: str
    text: str
    start_depth: int = 0
    start_fen: str | None = None
    end_fen: str | None = None
    game_id: str | None = None
    closes_layer: bool = False
    tokens: list[Token] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        if self.start_depth < 0:
            raise FragmentError(
                f"fragment {self.fragment_id!r}: start_depth 不能为负"
            )
        self.tokens = self._tokenize()
        if not any(t.kind == MOVE for t in self.tokens):
            raise FragmentError(
                f"fragment {self.fragment_id!r}: 没有可识别棋步"
            )
        if self._depth_below_main():
            raise FragmentError(
                f"fragment {self.fragment_id!r}: RAV 闭合到主线以下"
            )

    def _tokenize(self) -> list[Token]:
        raw: list[list] = []
        depth = self.start_depth
        for match in _TOKEN_RE.finditer(self.text):
            group = match.lastindex
            text = match.group()
            if group is None:
                continue
            if group in _IGNORED_GROUPS:
                continue
            if group in _MOVE_GROUPS:
                raw.append([MOVE, text, depth])
            elif group in _SUFFIX_GROUPS:
                if not raw or raw[-1][0] != MOVE or raw[-1][2] != depth:
                    raise FragmentError(
                        f"fragment {self.fragment_id!r}: 后缀 {text!r} "
                        "前面没有同层棋步"
                    )
                raw[-1][1] += text
            elif group == IFG_START_RAV:
                raw.append([START_RAV, text, depth])
                depth += 1
            elif group == IFG_END_RAV:
                depth -= 1
                raw.append([END_RAV, text, depth])
            elif group == IFG_GAME_TERMINATION:
                raw.append([TERMINATION, text, depth])
            elif group in _COMMENT_GROUPS:
                raw.append([COMMENT, text, depth])
            elif group == IFG_NUMERIC_ANNOTATION_GLYPH:
                raw.append([ANNOTATION, text, depth])
            else:
                raise FragmentError(
                    f"fragment {self.fragment_id!r}: 片段正文出现未支持"
                    f"令牌 {text!r}（分组 {group}）"
                )
        return [
            Token(kind, text, index, token_depth)
            for index, (kind, text, token_depth) in enumerate(raw)
        ]

    def _depth_below_main(self) -> bool:
        depth = self.start_depth
        for token in self.tokens:
            if token.kind == START_RAV:
                depth += 1
            elif token.kind == END_RAV:
                depth -= 1
                if depth < 0:
                    return True
        return False

    @property
    def move_tokens(self) -> list[Token]:
        return [t for t in self.tokens if t.kind == MOVE]

    def token_by_index(self, index: int) -> Token:
        for token in self.tokens:
            if token.index == index:
                return token
        raise FragmentError(
            f"fragment {self.fragment_id!r}: 没有下标 {index} 的令牌"
        )
