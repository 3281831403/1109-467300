import unittest
from pyxlsb2.richtext import RichTextRun, evaluate_runs, run_splits_surrogate

TEXT = 'A\U0002000BB'


class EvaluateRunsTestCase(unittest.TestCase):
    def test_strike_from_utf16_offset(self):
        # U+2000B is a surrogate pair, so the B sits at UTF-16 unit 3.
        lookup, ranges, verifiable = evaluate_runs(
            TEXT, [RichTextRun(3, 7)], {7})
        self.assertTrue(verifiable)
        self.assertEqual(lookup, 'A\U0002000B')
        self.assertEqual(ranges, ((3, 4),))

    def test_same_text_other_font_is_display_only(self):
        lookup, ranges, verifiable = evaluate_runs(
            TEXT, [RichTextRun(3, 0)], {7})
        self.assertTrue(verifiable)
        self.assertEqual(lookup, TEXT)
        self.assertEqual(ranges, ())

    def test_display_text_never_used_as_evidence(self):
        # Two records display the same text but carry different runs.
        struck = evaluate_runs(TEXT, [(3, 7)], {7})
        plain = evaluate_runs(TEXT, [(3, 0)], {7})
        self.assertNotEqual(struck[0], plain[0])
        self.assertEqual(struck[0], 'A\U0002000B')
        self.assertEqual(plain[0], TEXT)

    def test_run_starting_inside_surrogate_pair(self):
        units = (0x41, 0xD840, 0xDC0B, 0x42)
        self.assertTrue(run_splits_surrogate(2, units))
        self.assertFalse(run_splits_surrogate(3, units))

        lookup, ranges, verifiable = evaluate_runs(
            'X\U0002000BBY', [(2, 7)], {7})
        self.assertFalse(verifiable)
        self.assertIsNone(lookup)
        self.assertIsNone(ranges)

        # Neighbouring shared strings are still read normally.
        neighbour = evaluate_runs('OK', [], {7})
        self.assertEqual(neighbour, ('OK', (), True))

    def test_adjacent_struck_segments_merge_into_ranges(self):
        # Font 7 on [0,1) and [3,4); the surrogate pair in between is display only.
        runs = [(0, 7), (1, 0), (3, 7)]
        lookup, ranges, verifiable = evaluate_runs(TEXT, runs, {7})
        self.assertTrue(verifiable)
        self.assertEqual(ranges, ((0, 1), (3, 4)))
        self.assertEqual(lookup, '\U0002000B')

    def test_contiguous_struck_segments_merge(self):
        runs = [(0, 7), (1, 7), (3, 7)]
        lookup, ranges, verifiable = evaluate_runs(TEXT, runs, {7})
        self.assertTrue(verifiable)
        self.assertEqual(ranges, ((0, 4),))
        self.assertEqual(lookup, '')

    def test_empty_and_plain_text(self):
        self.assertEqual(evaluate_runs('', [], {7}), ('', (), True))
        self.assertEqual(evaluate_runs('PLAIN', None, {7}),
                         ('PLAIN', (), True))

    def test_boundary_at_end_is_valid(self):
        units = (0x41, 0xD840, 0xDC0B, 0x42)
        self.assertFalse(run_splits_surrogate(4, units))
        lookup, ranges, verifiable = evaluate_runs(TEXT, [(4, 7)], {7})
        self.assertTrue(verifiable)
        self.assertEqual(lookup, TEXT)


if __name__ == '__main__':
    unittest.main()
