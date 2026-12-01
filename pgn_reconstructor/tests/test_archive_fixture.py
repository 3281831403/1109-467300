# test_archive_fixture.py
# Integration tests for the worked scanned-fragment archive.

"""Reconstruction of the checked-in example fragment archive."""

import io
import os
import unittest

from pgn_read.core.game import Game
from pgn_read.core.parser import PGN

from pgn_reconstructor.archive import reconstruct

FIXTURE = os.path.join(
    os.path.dirname(__file__), "..", "..", "examples", "archive.json"
)


@unittest.skipUnless(
    os.path.exists(FIXTURE), "example archive has not been generated"
)
class ArchiveFixtureTests(unittest.TestCase):
    """The worked archive covers every rule in the librarian's brief."""

    def setUp(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            self.document = handle.read()

    def test_unambiguous_and_ambiguous_games(self):
        text, report = reconstruct(
            self.document, include_provenance=False
        )
        self.assertIn("[GameId \"A\"]", text)
        self.assertIn("[GameId \"C\"]", text)
        # Game B has two equally legal attachment points.
        self.assertEqual(len(report.ambiguous), 1)
        self.assertEqual(report.ambiguous[0][0], "B")
        self.assertEqual(len(report.ambiguous[0][1]), 2)

    def test_decoy_is_rejected_for_castling_rights(self):
        _, report = reconstruct(self.document)
        rejected = {fragment_id for fragment_id, _ in report.rejected}
        self.assertIn("A_DECOY", rejected)

    def test_every_emitted_game_is_legacy_parseable(self):
        text, _ = reconstruct(self.document, include_provenance=False)
        games = list(
            PGN(game_class=Game).read_games(io.StringIO(text))
        )
        # Games A and C once each, game B twice (both reconstructions).
        self.assertEqual(len(games), 4)
        for game in games:
            self.assertIsNone(game.state)
            self.assertEqual(game._error_list, [])
            self.assertTrue(game.game_ok)

    def test_provenance_output_is_also_legacy_parseable(self):
        text, _ = reconstruct(self.document, include_provenance=True)
        games = list(
            PGN(game_class=Game).read_games(io.StringIO(text))
        )
        self.assertEqual(len(games), 4)
        for game in games:
            self.assertTrue(game.game_ok)
        self.assertEqual(text.count("provenance"), 4)

    def test_nested_layers_are_preserved(self):
        text, _ = reconstruct(self.document, include_provenance=False)
        self.assertIn("( e5 d4 ( Nf3 Nc6 ) Nf6 )", text)

    def test_embedded_tag_and_result_strings_are_comments(self):
        text, _ = reconstruct(self.document, include_provenance=False)
        self.assertIn('{scan note [Event "x"] 1-0}', text)
        # The embedded strings produce no extra tag pairs or games.
        games = list(
            PGN(game_class=Game).read_games(io.StringIO(text))
        )
        self.assertTrue(all("Event" not in g.pgn_tags for g in games))


class LegacyParserTests(unittest.TestCase):
    """Ordinary complete PGN files keep parsing with PGN.read_games."""

    def test_plain_complete_game(self):
        text = (
            '[Event "Normal"]\n'
            '[Result "1-0"]\n\n'
            "e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6 1-0\n"
        )
        games = list(
            PGN(game_class=Game).read_games(io.StringIO(text))
        )
        self.assertEqual(len(games), 1)
        self.assertTrue(games[0].game_ok)
        self.assertEqual(games[0].pgn_tags["Result"], "1-0")


if __name__ == "__main__":
    unittest.main()
