# test_fragment.py
# Tests for fragment tokenization and trusted-anchor handling.

"""Tests for the fragment model.

The scanner only provides movetext, so tag-like and result-like strings must
survive inside comments rather than being mistaken for real PGN structure.

"""

import unittest

from pgn_reconstructor.fragment import (
    ANNOTATION,
    COMMENT,
    END_RAV,
    MOVE,
    START_RAV,
    TERMINATION,
    Fragment,
    FragmentError,
)


class Tokenization(unittest.TestCase):
    """Movetext is split into structural tokens with absolute RAV depth."""

    def test_moves_and_depths(self):
        fragment = Fragment("f", "e4 e5 ( Nc3 ( Bc4 ) ) Nf3")
        kinds = [(token.kind, token.depth) for token in fragment.tokens]
        self.assertEqual(
            kinds,
            [
                (MOVE, 0),
                (MOVE, 0),
                (START_RAV, 0),
                (MOVE, 1),
                (START_RAV, 1),
                (MOVE, 2),
                (END_RAV, 1),
                (END_RAV, 0),
                (MOVE, 0),
            ],
        )

    def test_start_depth_is_absolute(self):
        fragment = Fragment("f", "Nc3 Bc4", start_depth=2)
        self.assertEqual(
            [(token.kind, token.depth) for token in fragment.tokens],
            [(MOVE, 2), (MOVE, 2)],
        )

    def test_check_and_annotation_attach_to_san(self):
        fragment = Fragment("f", "Nf3+ Nc6!? Bb5#")
        self.assertEqual(
            [token.text for token in fragment.tokens if token.kind == MOVE],
            ["Nf3+", "Nc6!?", "Bb5#"],
        )

    def test_numeric_glyph_is_separate_annotation(self):
        fragment = Fragment("f", "e4 $1 e5")
        self.assertIn(
            (ANNOTATION, "$1"),
            [(token.kind, token.text) for token in fragment.tokens],
        )

    def test_tag_and_result_strings_stay_in_comment(self):
        text = 'e4 {see [Event "x"] 1-0 [Site "y"]} e5 1-0'
        fragment = Fragment("f", text)
        comments = [
            token.text for token in fragment.tokens if token.kind == COMMENT
        ]
        self.assertEqual(comments, ['{see [Event "x"] 1-0 [Site "y"]}'])
        terminations = [
            token.text
            for token in fragment.tokens
            if token.kind == TERMINATION
        ]
        # Only the real, uncommented result token terminates the game.
        self.assertEqual(terminations, ["1-0"])

    def test_eol_comment_is_preserved(self):
        fragment = Fragment("f", "e4 ; scan line\n e5")
        self.assertTrue(
            any(token.kind == COMMENT for token in fragment.tokens)
        )

    def test_move_numbers_and_dots_are_ignored(self):
        fragment = Fragment("f", "1. e4 1... e5 2. Nf3")
        self.assertEqual(
            [token.text for token in fragment.move_tokens],
            ["e4", "e5", "Nf3"],
        )

    def test_cut_inside_open_rav_is_allowed(self):
        fragment = Fragment("f", "e4 ( e5 ( Nf3", start_depth=0)
        self.assertEqual(fragment.max_depth, 2)
        self.assertTrue(any(t.kind == MOVE for t in fragment.tokens))

    def test_closing_below_main_line_is_rejected(self):
        with self.assertRaises(FragmentError):
            Fragment("f", "e4 ) )", start_depth=0)

    def test_fragment_without_moves_is_rejected(self):
        with self.assertRaises(FragmentError):
            Fragment("f", "{only a comment}")

    def test_suffix_without_move_is_rejected(self):
        with self.assertRaises(FragmentError):
            Fragment("f", "!")


if __name__ == "__main__":
    unittest.main()
