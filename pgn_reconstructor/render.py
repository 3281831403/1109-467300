"""PGN rendering and whole-game validation of assemblies.

An assembly block tree is turned back into PGN text without altering any
original move notation.  Provenance comments name the source fragment and
the real variation layer of each variation block and of every merged move,
so the origin of the moves and their exact nesting survive reconstruction.

The rendered text is re-parsed with :class:`pgn_read.core.parser.PGN`
exactly as an ordinary complete game would be, which is the final legality
check.  Tag-like or result-like words stay inside comments and can never
terminate the game early.

"""

from pgn_read.core.game import Game
from pgn_read.core.parser import PGN

from .engine import STANDARD_START_FEN, fen_identity, normalize_fen
from .fragment import ANNOTATION, COMMENT


class FragmentRenderError(ValueError):
    """Raised when an assembly cannot be rendered as balanced PGN."""


def _is_standard_root(fen):
    return fen_identity(normalize_fen(fen)) == fen_identity(
        STANDARD_START_FEN
    )


def render_pgn(assembly, include_provenance=True):
    """Render an assembly as a complete, readable PGN game."""
    lines = []
    root = normalize_fen(assembly.root_fen)
    if not _is_standard_root(root):
        lines.append('[SetUp "1"]')
        lines.append(f'[FEN "{root}"]')
    pieces = []
    _render_block(assembly.root, pieces, include_provenance)
    pieces.append(assembly.termination)
    lines.append(" ".join(piece for piece in pieces if piece))
    lines.append("")
    return "\n".join(lines)


def _emit_comment(kind, text):
    """Return a PGN-safe comment token.

    End-of-line comments ('; ...') are rewritten as braced comments because
    the reconstructed game is emitted without relying on line boundaries.
    Move notation itself is never changed.

    """
    if text.startswith(";"):
        return "{" + text[1:].strip() + "}"
    return text


def _render_block(block, pieces, include_provenance):
    for kind, text in block.leading_comments:
        if kind in (COMMENT, ANNOTATION):
            pieces.append(_emit_comment(kind, text))
    for step in block.steps:
        pieces.append(step.san)
        for kind, text in step.comments:
            if kind in (COMMENT, ANNOTATION):
                pieces.append(_emit_comment(kind, text))
        if include_provenance and len(step.sources) > 1:
            pieces.append(
                "{shared move sources "
                + ",".join(sorted(step.sources))
                + f" layer {step.layer}"
                + "}"
            )
        for variation in step.variations:
            pieces.append("(")
            if include_provenance:
                sources = _block_sources(variation)
                pieces.append(
                    f"{{layer {variation.layer} source {sources}}}"
                )
            _render_block(variation, pieces, include_provenance)
            pieces.append(")")


def _block_sources(block):
    sources = set()
    for step in block.steps:
        sources.update(step.sources)
    return ",".join(sorted(sources))


def provenance_report(assembly):
    """Return a readable map of every step to its source fragments."""
    rows = []

    def walk(block):
        for step in block.steps:
            rows.append(
                f"layer {step.layer}: {step.san} "
                f"{fen_identity(step.record.fen_before)} -> "
                f"{fen_identity(step.record.fen_after)} sources="
                + ",".join(sorted(step.sources))
            )
            for variation in step.variations:
                walk(variation)

    walk(assembly.root)
    return "\n".join(rows)


def _initial_fen(game):
    fen = game.pgn_tags.get("FEN")
    return normalize_fen(
        fen if fen is not None else STANDARD_START_FEN
    )


def _occurrence_steps(assembly):
    """Map each (fragment id, move token index) to its rendered step."""
    from .engine import _iter_steps

    mapping = {}
    for step in _iter_steps(assembly.root):
        for occurrence in step.occurrences:
            mapping[occurrence] = step
    return mapping


def validate_assembly(assembly, overlap_claims, state=None):
    """Return True if the rendered assembly is one legal pgn_read game.

    Covers balanced RAV markers, legal moves at every layer, the expected
    start position, and every librarian overlap claim whose occurrences are
    part of this assembly.

    """
    del state
    try:
        text = render_pgn(assembly, include_provenance=False)
    except FragmentRenderError:
        return False
    games = list(PGN(game_class=Game).read_games(text))
    if len(games) != 1:
        return False
    game = games[0]
    if game.state is not None or game._error_list or not game.game_ok:
        return False
    if fen_identity(_initial_fen(game)) != fen_identity(
        normalize_fen(assembly.root_fen)
    ):
        return False
    return _claims_satisfied(assembly, overlap_claims)


def _claims_satisfied(assembly, overlap_claims):
    mapping = _occurrence_steps(assembly)
    for claim in overlap_claims:
        step_a = mapping.get((claim.fragment_a, claim.index_a))
        step_b = mapping.get((claim.fragment_b, claim.index_b))
        if step_a is None or step_b is None:
            continue
        merged = step_a is step_b
        if claim.same_move != merged:
            return False
    return True
