"""PGN fragment model and movetext tokenization.

A fragment is a scanned piece of a game score.  It may start on the main line
or in the middle of a nested recursive annotation variation (RAV), so it does
not carry tag pairs of its own: the position before its first move and the
variation depth active there are supplied separately as trusted anchors.

Only the movetext is tokenized.  Tag-like and result-like words inside
comments stay inside the comment tokens and are never interpreted as real tag
pairs or game termination markers.

"""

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

# Token kinds used by the reconstructor.  The names describe score structure
# rather than the pgn_read group indices.
MOVE = "move"
COMMENT = "comment"
START_RAV = "start_rav"
END_RAV = "end_rav"
TERMINATION = "termination"
ANNOTATION = "annotation"

_MOVE_GROUPS = frozenset(
    (
        IFG_PIECE_DESTINATION,
        IFG_PAWN_TO_RANK,
        IFG_PAWN_PROMOTE_TO_RANK,
        IFG_PAWN_PROMOTE_PIECE,
        IFG_CASTLES,
    )
)
_COMMENT_GROUPS = frozenset(
    (IFG_COMMENT, IFG_COMMENT_TO_EOL, IFG_ESCAPE, IFG_RESERVED)
)
_SUFFIX_GROUPS = frozenset(
    (IFG_CHECK_INDICATOR, IFG_TRADITIONAL_ANNOTATION)
)
_IGNORED_GROUPS = frozenset((IFG_MOVE_NUMBER, IFG_DOTS))

_token_format = re.compile(IMPORT_FORMAT)


class FragmentError(ValueError):
    """Raised when fragment text or anchors cannot be interpreted."""


@dataclass(frozen=True)
class Token:
    """One structural token in a fragment.

    depth is the absolute RAV depth at which the token sits, with zero
    meaning the main line.  index is the token's position within the
    fragment's token list.

    """

    kind: str
    text: str
    index: int
    depth: int


@dataclass(frozen=True)
class MoveRecord:
    """A legal move located in a fragment and on the board.

    fen_before and fen_after are full six-field FEN strings, so castling
    availability and the en-passant target participate in identity checks.

    """

    fragment_id: str
    token_index: int
    san: str
    depth: int
    fen_before: str
    fen_after: str


@dataclass(frozen=True)
class Boundary:
    """A position between moves at an absolute variation depth."""

    fen: str
    depth: int


@dataclass
class Fragment:
    """A scanned score fragment with its trusted anchors.

    start_depth is the RAV depth active at the first token: zero for a main
    line fragment, one for a fragment beginning inside a first-level
    variation, and so on.

    start_fen is an optional trusted position immediately before the first
    move.  end_fen is an optional trusted position immediately after the last
    move token (before any terminating end RAV marker).

    terminates_variation declares that the fragment ends by closing the RAV
    opened at start_depth, so its last structural token is an end RAV marker
    which has no matching start marker within this fragment.

    """

    fragment_id: str
    text: str
    start_depth: int = 0
    start_fen: str = None
    end_fen: str = None
    game_id: str = None
    terminates_variation: bool = False
    tokens: list = field(init=False, default=None)
    max_depth: int = field(init=False, default=0)

    def __post_init__(self):
        if self.start_depth < 0:
            raise FragmentError(
                f"fragment {self.fragment_id!r}: start depth must be >= 0"
            )
        self.tokens = self._tokenize()
        if not any(token.kind == MOVE for token in self.tokens):
            raise FragmentError(
                f"fragment {self.fragment_id!r}: no movetext found"
            )
        self._check_parenthesis_balance()

    def _tokenize(self):
        raw = []
        depth = self.start_depth
        for match in _token_format.finditer(self.text):
            group = match.lastindex
            text = match.group()
            if group in _IGNORED_GROUPS:
                continue
            if group in _MOVE_GROUPS:
                raw.append([MOVE, text, depth])
            elif group in _SUFFIX_GROUPS:
                # Check and annotation suffixes belong to the preceding SAN
                # move and are kept attached so original notation is unchanged.
                if not raw or raw[-1][0] != MOVE or raw[-1][2] != depth:
                    raise FragmentError(
                        f"fragment {self.fragment_id!r}: suffix {text!r} "
                        "without a move"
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
                # Tag pairs have no business in a fragment body.  Tag-like
                # words inside comments were consumed as part of the comment.
                raise FragmentError(
                    f"fragment {self.fragment_id!r}: unexpected token "
                    f"{text!r} in movetext"
                )
        self.max_depth = depth
        return [
            Token(kind, text, index, token_depth)
            for index, (kind, text, token_depth) in enumerate(raw)
        ]

    def _check_parenthesis_balance(self):
        depth = self.start_depth
        for token in self.tokens:
            if token.kind == START_RAV:
                depth += 1
            elif token.kind == END_RAV:
                depth -= 1
        # A fragment may finish inside an open RAV or close RAVs opened by
        # earlier fragments, but it can never close below the main line.
        # Whole-game validation rejects any remaining structural mismatch.
        if depth < 0:
            raise FragmentError(
                f"fragment {self.fragment_id!r}: end RAV closes below the "
                "main line"
            )

    @property
    def move_tokens(self):
        """Return the move tokens in fragment order."""
        return [token for token in self.tokens if token.kind == MOVE]

    @property
    def end_depth(self):
        """Return the depth active immediately after the last token."""
        depth = self.start_depth
        for token in self.tokens:
            if token.kind == START_RAV:
                depth += 1
            elif token.kind == END_RAV:
                depth -= 1
        return depth
