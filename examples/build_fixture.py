"""Build the worked fragment archive used by the reconstructor tests.

Anchor FENs are computed by replaying legal moves with the reconstructor's
own simulator rather than being typed by hand, so every anchor in the
archive is a position the engine can independently verify.

Run: python examples/build_fixture.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pgn_reconstructor import Fragment, simulate_fragment
from pgn_reconstructor.engine import STANDARD_START_FEN


def fen_after(moves):
    """Return the FEN after playing a legal line from the standard start."""
    text = moves if isinstance(moves, str) else " ".join(moves)
    fragment = Fragment("anchor", text)
    simulation = simulate_fragment(fragment)
    if not simulation.legal:
        raise RuntimeError(simulation.reason)
    return simulation.moves[-1].fen_after


def move_index(fragment_text, san):
    """Return the move token index of san within a fragment text."""
    fragment = Fragment("index", fragment_text)
    for token in fragment.tokens:
        if token.kind == "move" and token.text == san:
            return token.index
    raise KeyError(san)


def build():
    """Return the archive mapping covering every reconstruction rule."""
    games = []

    # Game A: unambiguous once the main fragment is placed.  The main line
    # and a layer-1 variation both contain the SAN 'e5' (and later 'Nf3'),
    # but the librarian denies they are the same moves.  A fragment cut at
    # layer 2 continues a nested variation.  A decoy shares the piece layout
    # of a real seam but declares different castling rights, so it cannot
    # attach and is rejected.  Tag-like and result-like words stay inside a
    # comment and never terminate the game.
    a1_text = (
        'e4 e5 Nf3 Nc6 Bc4 {scan note [Event "x"] 1-0} Bc5'
    )
    a1 = {"id": "A1", "text": a1_text, "start_depth": 0, "game_id": "A"}

    after_e4 = fen_after("e4")
    # Layer 1: alternative black reply e5 (same SAN as the main line) then
    # white d4, with a nested layer-2 RAV cut while still open.  The nested
    # RAV varies from the white move d4, so it plays another white move.
    v1_text = "e5 d4 ( Nf3"
    v1 = {
        "id": "V1",
        "text": v1_text,
        "start_depth": 1,
        "start_fen": after_e4,
        "game_id": "A",
    }

    # Layer 2 continuation: the nested branch has played white Nf3, so black
    # replies Nc6 and the nested variation then terminates.  The nested
    # branch does not include d4, so its anchor is after e4 e5 Nf3.
    after_nested_nf3 = fen_after("e4 e5 Nf3")
    v2 = {
        "id": "V2",
        "text": "Nc6",
        "start_depth": 2,
        "start_fen": after_nested_nf3,
        "terminates_variation": True,
        "game_id": "A",
    }

    # Layer 1 resumes after the nested RAV closes (back at the position after
    # e5 d4, black to move) and then terminates the layer-1 variation.
    after_d4 = fen_after("e4 e5 d4")
    t1 = {
        "id": "T1",
        "text": "Nf6",
        "start_depth": 1,
        "start_fen": after_d4,
        "terminates_variation": True,
        "game_id": "A",
    }

    # Main line resumes on a full-position seam after Bc5.
    after_bc5 = fen_after("e4 e5 Nf3 Nc6 Bc4 Bc5")
    a2 = {
        "id": "A2",
        "text": "c3 Nf6 d4",
        "start_depth": 0,
        "start_fen": after_bc5,
        "game_id": "A",
    }

    # Decoy: identical piece layout to the A2 seam but fewer castling rights.
    decoy_fen = after_bc5.replace("KQkq", "KQ")
    decoy = {
        "id": "A_DECOY",
        "text": "c3",
        "start_depth": 0,
        "start_fen": decoy_fen,
        "game_id": "A",
    }

    deny_e5 = {
        "fragment_a": "A1",
        "index_a": move_index(a1_text, "e5"),
        "fragment_b": "V1",
        "index_b": move_index(v1_text, "e5"),
        "same_move": False,
    }
    deny_nf3 = {
        "fragment_a": "A1",
        "index_a": move_index(a1_text, "Nf3"),
        "fragment_b": "V1",
        "index_b": move_index(v1_text, "Nf3"),
        "same_move": False,
    }
    games.append(
        {
            "game_id": "A",
            "fragments": [a1, v1, v2, t1, a2, decoy],
            "overlap_claims": [deny_e5, deny_nf3],
        }
    )

    # Game B: genuinely ambiguous.  A knight tour returns to the standard
    # position twice, so the layer-1 fragment has two equally legal
    # attachment points and both recomputable answers must be reported.
    b1 = {
        "id": "B1",
        "text": "Nf3 Nc6 Ng1 Nb8 Nf3",
        "start_depth": 0,
        "game_id": "B",
    }
    b2 = {
        "id": "B2",
        "text": "e4",
        "start_depth": 1,
        "start_fen": STANDARD_START_FEN,
        "terminates_variation": True,
        "game_id": "B",
    }
    games.append(
        {"game_id": "B", "fragments": [b1, b2], "overlap_claims": []}
    )

    # Game C: positive overlap.  Two main-line fragments share one physical
    # move Nc6, asserted same_move, so it is merged rather than duplicated.
    c1_text = "e4 e5 Nf3 Nc6"
    c1 = {"id": "C1", "text": c1_text, "start_depth": 0, "game_id": "C"}
    c2_text = "Nc6 Bc4 Bc5"
    c2 = {
        "id": "C2",
        "text": c2_text,
        "start_depth": 0,
        "start_fen": fen_after("e4 e5 Nf3"),
        "game_id": "C",
    }
    same_claim = {
        "fragment_a": "C1",
        "index_a": move_index(c1_text, "Nc6"),
        "fragment_b": "C2",
        "index_b": move_index(c2_text, "Nc6"),
        "same_move": True,
    }
    games.append(
        {
            "game_id": "C",
            "fragments": [c1, c2],
            "overlap_claims": [same_claim],
        }
    )

    return {"games": games}


def main():
    archive = build()
    target = os.path.join(os.path.dirname(__file__), "archive.json")
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(archive, handle, indent=2)
        handle.write("\n")
    print(target)


if __name__ == "__main__":
    main()
