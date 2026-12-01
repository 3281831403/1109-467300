# test_reconstruction.py
# End-to-end tests for legal fragment assembly and PGN reconstruction.

"""Tests for fragment assembly, overlap claims and whole-game legality."""

import io
import json
import unittest

from pgn_read.core.game import Game
from pgn_read.core.parser import PGN

from pgn_reconstructor import (
    Fragment,
    OverlapClaim,
    ReconstructionEngine,
    reconstruct,
    render_pgn,
    simulate_fragment,
)
from pgn_reconstructor.engine import normalize_fen


def parse(text):
    """Parse reconstructed text exactly as an ordinary complete PGN game."""
    return list(PGN(game_class=Game).read_games(io.StringIO(text)))


def fen_after(moves):
    fragment = Fragment(
        "anchor", moves if isinstance(moves, str) else " ".join(moves)
    )
    simulation = simulate_fragment(fragment)
    assert simulation.legal, simulation.reason
    return simulation.moves[-1].fen_after


class FragmentSimulationTests(unittest.TestCase):
    """Per-fragment replay rejects illegal SAN and bad anchors."""

    def test_legal_line_is_accepted(self):
        simulation = simulate_fragment(Fragment("f", "e4 e5 Nf3"))
        self.assertTrue(simulation.legal)
        self.assertIsNone(simulation.reason)

    def test_illegal_move_is_rejected(self):
        simulation = simulate_fragment(
            Fragment("f", "e4 Nf3", start_fen=fen_after("e4"))
        )
        self.assertFalse(simulation.legal)
        self.assertIn("illegal move", simulation.reason)

    def test_castling_rights_are_part_of_the_position(self):
        with_rights = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
        without_rights = "r3k2r/8/8/8/8/8/8/R3K2R w - - 0 1"
        self.assertTrue(
            simulate_fragment(
                Fragment("a", "O-O", start_fen=with_rights)
            ).legal
        )
        self.assertFalse(
            simulate_fragment(
                Fragment("b", "O-O", start_fen=without_rights)
            ).legal
        )

    def test_en_passant_target_is_honoured(self):
        fen = (
            "rnbqkbnr/ppp1pppp/8/3pP3/8/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 3"
        )
        self.assertTrue(
            simulate_fragment(
                Fragment("f", "exd6", start_fen=fen)
            ).legal
        )

    def test_end_anchor_mismatch_is_rejected(self):
        good = fen_after("e4 e5")
        wrong = good.replace("w ", "b ")
        simulation = simulate_fragment(
            Fragment(
                "f", "Nf3", start_fen=good, end_fen=wrong
            )
        )
        self.assertFalse(simulation.legal)
        self.assertIn("end anchor", simulation.reason)

    def test_nested_cut_keeps_absolute_layers(self):
        fragment = Fragment(
            "f", "e4 e5 Nf3 ( Nc3 ( Bc4", start_depth=0
        )
        simulation = simulate_fragment(fragment)
        self.assertTrue(simulation.legal, simulation.reason)
        self.assertEqual(
            {move.san: move.depth for move in simulation.moves},
            {"e4": 0, "e5": 0, "Nf3": 0, "Nc3": 1, "Bc4": 2},
        )


class ReconstructionTests(unittest.TestCase):
    """Assemblies must be legal, ordered and traceable."""

    def test_main_line_seam(self):
        first = Fragment("A", "e4 e5 Nf3 Nc6 Bc4", game_id="G")
        second = Fragment(
            "B",
            "Bc5 c3 Nf6",
            start_fen=simulate_fragment(first).moves[-1].fen_after,
            game_id="G",
        )
        report = ReconstructionEngine([first, second]).run()
        self.assertEqual(report.rejected, [])
        assembly = report.unambiguous["G"]
        text = render_pgn(assembly, include_provenance=False)
        self.assertIn("Bc4 Bc5", text)
        self.assertEqual(len(parse(text)), 1)
        self.assertTrue(parse(text)[0].game_ok)

    def test_rav_alternative_preserves_layer_and_source(self):
        main = Fragment("M", "e4 e5 Nf3 Nc6", game_id="G")
        variation = Fragment(
            "V",
            "e6 d4",
            start_depth=1,
            start_fen=fen_after("e4"),
            terminates_variation=True,
            game_id="G",
        )
        report = ReconstructionEngine([main, variation]).run()
        assembly = report.unambiguous["G"]
        text = render_pgn(assembly)
        self.assertIn("( {layer 1 source V} e6 d4 )", text)
        self.assertTrue(parse(render_pgn(assembly, False))[0].game_ok)

    def test_nested_variation_keeps_inner_layer_nested(self):
        main = Fragment(
            "M", "e4 e5 Nf3 ( Nc3 Bc5 ( Nf6", game_id="G"
        )
        main_sim = simulate_fragment(main)
        self.assertTrue(main_sim.legal, main_sim.reason)

        def record(san, depth):
            return next(
                move
                for move in main_sim.moves
                if move.san == san and move.depth == depth
            )

        nested = Fragment(
            "V2",
            "Bb5",
            start_depth=2,
            start_fen=record("Nf6", 2).fen_after,
            terminates_variation=True,
            game_id="G",
        )
        outer = Fragment(
            "V1",
            "d4",
            start_depth=1,
            start_fen=record("Bc5", 1).fen_after,
            terminates_variation=True,
            game_id="G",
        )
        tail = Fragment(
            "T",
            "Nc6 Bb5",
            start_fen=record("Nf3", 0).fen_after,
            game_id="G",
        )
        report = ReconstructionEngine(
            [main, nested, outer, tail]
        ).run()
        self.assertEqual(report.rejected, [])
        text = render_pgn(report.unambiguous["G"], False)
        self.assertIn("( Nc3 Bc5 ( Nf6 Bb5 ) d4 )", text)
        self.assertTrue(parse(text)[0].game_ok)

    def test_same_notation_in_main_and_variation_stays_separate(self):
        main = Fragment("M", "e4 e5 Nf3 Nc6", game_id="G")
        variation = Fragment(
            "V",
            "e5 d4",
            start_depth=1,
            start_fen=fen_after("e4"),
            terminates_variation=True,
            game_id="G",
        )
        main_e5 = next(
            token.index
            for token in main.tokens
            if token.kind == "move" and token.text == "e5"
        )
        variation_e5 = next(
            token.index
            for token in variation.tokens
            if token.kind == "move" and token.text == "e5"
        )
        claim = OverlapClaim(
            "M", main_e5, "V", variation_e5, same_move=False
        )
        report = ReconstructionEngine(
            [main, variation], overlap_claims=[claim]
        ).run()
        assembly = report.unambiguous["G"]
        from pgn_reconstructor.engine import _iter_steps

        main_e5_steps = [
            step
            for step in _iter_steps(assembly.root)
            if step.san == "e5" and step.layer == 0
        ]
        variation_e5_steps = [
            step
            for step in _iter_steps(assembly.root)
            if step.san == "e5" and step.layer == 1
        ]
        self.assertEqual(len(main_e5_steps), 1)
        self.assertEqual(len(variation_e5_steps), 1)
        self.assertIsNot(main_e5_steps[0], variation_e5_steps[0])

    def test_same_move_claim_merges_overlap(self):
        first = Fragment("C1", "e4 e5 Nf3 Nc6", game_id="G")
        second = Fragment(
            "C2",
            "Nc6 Bc4 Bc5",
            start_fen=fen_after("e4 e5 Nf3"),
            game_id="G",
        )
        first_index = next(
            token.index
            for token in first.tokens
            if token.text == "Nc6"
        )
        second_index = next(
            token.index
            for token in second.tokens
            if token.text == "Nc6"
        )
        claim = OverlapClaim(
            "C1", first_index, "C2", second_index, same_move=True
        )
        report = ReconstructionEngine(
            [first, second], overlap_claims=[claim]
        ).run()
        assembly = report.unambiguous["G"]
        merged = [
            step
            for step in assembly.root.steps
            if step.san == "Nc6"
        ]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].sources, {"C1", "C2"})
        text = render_pgn(assembly, False)
        self.assertEqual(text.count("Nc6"), 1)
        self.assertTrue(parse(text)[0].game_ok)

    def test_false_same_move_claim_is_rejected(self):
        first = Fragment("A", "e4 e5 Nf3", game_id="G")
        second = Fragment(
            "B",
            "Nc6 Bc4",
            start_fen=simulate_fragment(first).moves[-1].fen_after,
            game_id="G",
        )
        nf3 = next(
            token.index
            for token in first.tokens
            if token.text == "Nf3"
        )
        nc6 = next(
            token.index
            for token in second.tokens
            if token.text == "Nc6"
        )
        claim = OverlapClaim("A", nf3, "B", nc6, same_move=True)
        report = ReconstructionEngine(
            [first, second], overlap_claims=[claim]
        ).run()
        self.assertEqual(report.unambiguous, {})
        self.assertTrue(report.rejected)

    def test_two_legal_placements_are_both_reported(self):
        main = Fragment(
            "M", "Nf3 Nc6 Ng1 Nb8 Nf3", game_id="G"
        )
        variation = Fragment(
            "V",
            "e4",
            start_depth=1,
            start_fen=normalize_fen(
                "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
            ),
            terminates_variation=True,
            game_id="G",
        )
        report = ReconstructionEngine([main, variation]).run()
        self.assertEqual(len(report.ambiguous), 1)
        game_id, assemblies = report.ambiguous[0]
        self.assertEqual(len(assemblies), 2)
        for assembly in assemblies:
            self.assertTrue(
                parse(render_pgn(assembly, False))[0].game_ok
            )

    def test_decoy_with_different_castling_rights_is_rejected(self):
        main = Fragment("M", "e4 e5 Nf3 Nc6 Bc4 Bc5", game_id="G")
        seam = simulate_fragment(main).moves[-1].fen_after
        decoy = Fragment(
            "D",
            "c3",
            start_fen=seam.replace("KQkq", "KQ"),
            game_id="G",
        )
        real = Fragment(
            "R", "c3 Nf6", start_fen=seam, game_id="G"
        )
        report = ReconstructionEngine([main, decoy, real]).run()
        rejected_ids = {fragment_id for fragment_id, _ in report.rejected}
        self.assertIn("D", rejected_ids)
        self.assertIn("G", report.unambiguous)

    def test_distinct_games_are_kept_separate(self):
        first = Fragment("G1", "e4 e5", game_id="G1")
        second = Fragment("G2", "d4 d5", game_id="G2")
        report = ReconstructionEngine([first, second]).run()
        self.assertEqual(set(report.unambiguous), {"G1", "G2"})

    def test_comment_strings_do_not_terminate_the_game(self):
        fragment = Fragment(
            "F",
            'e4 {note [Event "x"] 1-0} e5 Nf3 *',
            game_id="G",
        )
        report = ReconstructionEngine([fragment]).run()
        text = render_pgn(report.unambiguous["G"], False)
        games = parse(text)
        self.assertEqual(len(games), 1)
        self.assertTrue(games[0].game_ok)
        self.assertIn('{note [Event "x"] 1-0}', text)

    def test_leading_and_trailing_comments_are_retained(self):
        fragment = Fragment(
            "F", "{opening note} e4 e5 {tail} *", game_id="G"
        )
        report = ReconstructionEngine([fragment]).run()
        text = render_pgn(report.unambiguous["G"], False)
        self.assertIn("{opening note}", text)
        self.assertIn("{tail}", text)
        self.assertTrue(parse(text)[0].game_ok)

    def test_end_of_line_comment_is_emitted_as_a_braced_comment(self):
        fragment = Fragment("F", "e4 ; scan line\n e5", game_id="G")
        report = ReconstructionEngine([fragment]).run()
        text = render_pgn(report.unambiguous["G"], False)
        self.assertIn("{scan line}", text)
        self.assertNotIn(";", text)
        self.assertTrue(parse(text)[0].game_ok)


class ArchiveTests(unittest.TestCase):
    """The JSON archive path emits re-readable PGN with provenance."""

    def test_archive_reconstruction_round_trip(self):
        document = {
            "games": [
                {
                    "game_id": "G",
                    "fragments": [
                        {"id": "A", "text": "e4 e5 Nf3"},
                        {
                            "id": "B",
                            "text": "Nc6 Bc4",
                            "start_fen": fen_after("e4 e5 Nf3"),
                        },
                    ],
                    "overlap_claims": [],
                }
            ]
        }
        text, report = reconstruct(json.dumps(document))
        self.assertEqual(report.rejected, [])
        # Strip provenance comments before asserting legacy parser behavior.
        clean, _ = reconstruct(json.dumps(document), include_provenance=False)
        games = parse(clean)
        self.assertEqual(len(games), 1)
        self.assertTrue(games[0].game_ok)
        self.assertIn("[GameId \"G\"]", text)
        self.assertIn("provenance", text)


if __name__ == "__main__":
    unittest.main()
