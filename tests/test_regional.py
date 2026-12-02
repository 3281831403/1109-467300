"""Tests for the explicit regional (West District) namelist dialect.

The West District tables use a comma decimal mark (``1,25`` -> ``1.25``)
and semicolons between entries (``3;4`` -> ``[3, 4]``).  The dialect is
selected explicitly from the table handoff marker; it is never guessed from
the values.  The parsed data must round-trip through the traditional
dot/comma version read by the native f90nml entry point.
"""
from __future__ import print_function

import os
import sys
import tempfile
import unittest

# Include the workspace root when run from the tests directory.
sys.path.insert(1, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import f90nml
import f90nml.cli
from f90nml.regional import RegionalNamelistError

HERE = os.path.dirname(os.path.abspath(__file__))
WEST_FIXTURE = os.path.join(HERE, 'west_region.nml')

# The exact handoff group described in the task.  The final line is a
# genuine two-integer entry with a trailing comment containing ``8,5``.
WEST_NML = (
    "&ctrl\n"
    "gain=1,25; response=(1,5;-2,5); hold=1,5;;3,75; "
    "tag='C,7; O''BRIEN'\n"
    "channels=3;4 ! 8,5\n"
    "/\n"
)

EXPECTED = {
    'gain': 1.25,
    'response': complex(1.5, -2.5),
    'hold': [1.5, None, 3.75],
    'tag': "C,7; O'BRIEN",
    'channels': [3, 4],
}

# The same data in the traditional dot/comma notation accepted by the
# native entry point (including the empty middle hold item).
DOT_NML = (
    "&ctrl\n"
    "gain=1.25\n"
    "response=(1.5, -2.5)\n"
    "hold=1.5, , 3.75\n"
    "tag=\"C,7; O'BRIEN\"\n"
    "channels=3, 4 ! 8.5\n"
    "/\n"
)


def assert_sample_values(testcase, group):
    """Assert every declared field, type and array position."""
    testcase.assertEqual(group['gain'], EXPECTED['gain'])
    testcase.assertIsInstance(group['gain'], float)

    testcase.assertEqual(group['response'], EXPECTED['response'])
    testcase.assertIsInstance(group['response'], complex)
    testcase.assertAlmostEqual(group['response'].real, 1.5)
    testcase.assertAlmostEqual(group['response'].imag, -2.5)

    testcase.assertEqual(group['hold'], EXPECTED['hold'])
    testcase.assertIsNone(group['hold'][1])
    testcase.assertAlmostEqual(group['hold'][0], 1.5)
    testcase.assertAlmostEqual(group['hold'][2], 3.75)

    testcase.assertEqual(group['tag'], EXPECTED['tag'])
    testcase.assertIsInstance(group['tag'], str)
    testcase.assertIn(',', group['tag'])
    testcase.assertIn(';', group['tag'])
    testcase.assertIn("'", group['tag'])

    testcase.assertEqual(group['channels'], [3, 4])
    testcase.assertEqual([type(v) for v in group['channels']], [int, int])


class TestWestDialectReading(unittest.TestCase):
    """The explicit regional read returns the declared values."""

    def test_parser_decimal_comma_constructor(self):
        nml = f90nml.Parser(decimal_comma=True).reads(WEST_NML)
        assert_sample_values(self, nml['ctrl'])

    def test_parser_dialect_constructor(self):
        nml = f90nml.Parser(dialect='west').reads(WEST_NML)
        assert_sample_values(self, nml['ctrl'])

    def test_parser_decimal_comma_attribute(self):
        parser = f90nml.Parser()
        parser.decimal_comma = True
        assert parser.decimal_comma is True
        nml = parser.reads(WEST_NML)
        assert_sample_values(self, nml['ctrl'])

    def test_parser_dialect_attribute(self):
        parser = f90nml.Parser()
        parser.dialect = 'west'
        nml = parser.reads(WEST_NML)
        assert_sample_values(self, nml['ctrl'])

    def test_parser_regional_and_locale_aliases(self):
        for config in (
            lambda p: setattr(p, 'regional', 'west'),
            lambda p: setattr(p, 'regional', True),
            lambda p: setattr(p, 'locale', 'de'),
        ):
            parser = f90nml.Parser()
            config(parser)
            nml = parser.reads(WEST_NML)
            assert_sample_values(self, nml['ctrl'])

    def test_per_call_dialect_arguments(self):
        parser = f90nml.Parser()
        assert_sample_values(
            self, parser.reads(WEST_NML, decimal_comma=True)['ctrl'])
        assert_sample_values(
            self, parser.reads(WEST_NML, dialect='west')['ctrl'])
        # The parser remains in its default standard mode afterwards.
        self.assertTrue(parser.dialect.is_standard)

    def test_module_level_entry_points(self):
        assert_sample_values(self, f90nml.reads(WEST_NML, decimal_comma=True)['ctrl'])
        assert_sample_values(self, f90nml.reads(WEST_NML, dialect='west')['ctrl'])
        assert_sample_values(self, f90nml.reads_west(WEST_NML)['ctrl'])
        assert_sample_values(self, f90nml.reads_regional(WEST_NML)['ctrl'])

    def test_custom_lexical_characters(self):
        parser = f90nml.Parser(decimal_point=',', separator=';')
        assert_sample_values(self, parser.reads(WEST_NML)['ctrl'])
        parser = f90nml.Parser(decimal_separator=',', value_separator=';')
        assert_sample_values(self, parser.reads(WEST_NML)['ctrl'])

        parser = f90nml.Parser()
        parser.decimal_point = ','
        parser.separator = ';'
        assert_sample_values(self, parser.reads(WEST_NML)['ctrl'])
        self.assertEqual(parser.decimal_point, ',')
        self.assertEqual(parser.separator, ';')

    def test_two_integers_are_not_merged(self):
        nml = f90nml.reads_west('&g\ncount=3;4\n/\n')
        self.assertEqual(nml['g']['count'], [3, 4])
        self.assertEqual([type(v) for v in nml['g']['count']], [int, int])

    def test_trailing_comment_is_not_a_value(self):
        nml = f90nml.reads_west('&g\ncount=3;4 ! 8,5\n/\n')
        self.assertEqual(list(nml['g'].keys()), ['count'])
        self.assertEqual(nml['g']['count'], [3, 4])

    def test_fixture_file(self):
        nml = f90nml.read_west(WEST_FIXTURE)
        group = nml['west_bench']
        self.assertEqual(group['gain'], 1.25)
        self.assertEqual(group['response'], complex(1.5, -2.5))
        self.assertEqual(group['hold'], [1.5, None, 3.75])
        self.assertEqual(group['tag'], "C,7; O'BRIEN")
        self.assertEqual(group['channels'], [3, 4])

        parser = f90nml.Parser(dialect='west')
        nml2 = parser.read(WEST_FIXTURE)
        self.assertEqual(dict(nml2['west_bench']), dict(nml['west_bench']))


class TestDotVersionRoundTrip(unittest.TestCase):
    """The emitted dot version reopens with the native reader identically."""

    def test_lexical_dot_version_shape(self):
        dot = f90nml.west_to_dot(WEST_NML)
        self.assertIn('gain=1.25', dot)
        self.assertIn('response=(1.5,-2.5)', dot)
        self.assertIn('hold=1.5,,3.75', dot)
        self.assertIn('channels=3,4', dot)
        # The character literal is untouched, including its comma,
        # semicolon and doubled apostrophe escape.
        self.assertIn("tag='C,7; O''BRIEN'", dot)
        # The comment text (including 8,5) is preserved as a comment.
        self.assertIn('! 8,5', dot)
        # No regional separators remain in code positions before the tag
        # field (the semicolon inside the tag literal is protected).
        code_lines = [
            line for line in dot.splitlines()
            if not line.lstrip().startswith('!')
        ]
        self.assertNotIn(';', ''.join(code_lines).split('tag=')[0])

    def test_lexical_dot_version_native_reread(self):
        dot = f90nml.west_to_dot(WEST_NML)
        reopened = f90nml.reads(dot)
        assert_sample_values(self, reopened['ctrl'])

    def test_canonical_written_dot_version_roundtrip(self):
        nml = f90nml.reads_west(WEST_NML)

        # In-memory canonical Fortran rendering uses dot decimals and
        # traditional comma item separation.
        rendered = str(nml)
        self.assertIn('gain = 1.25', rendered)
        self.assertIn('response = (1.5, -2.5)', rendered)
        self.assertIn('hold = 1.5, , 3.75', rendered)
        self.assertIn('tag = "C,7; O\'BRIEN"', rendered)

        reopened = f90nml.reads(rendered)
        assert_sample_values(self, reopened['ctrl'])

    def test_written_dot_file_reopened_natively(self):
        nml = f90nml.reads_west(WEST_NML)
        with tempfile.TemporaryDirectory() as tmpdir:
            dot_path = os.path.join(tmpdir, 'control_dot.nml')
            nml.write(dot_path)

            # The receiving cabinet opens the dot version with the stock,
            # default (native) entry point.
            reopened = f90nml.read(dot_path)
            assert_sample_values(self, reopened['ctrl'])

            # The lexical normalization path produces a file that also
            # reopens identically.
            lexical_path = os.path.join(tmpdir, 'control_lexical_dot.nml')
            with open(lexical_path, 'w') as handle:
                handle.write(f90nml.west_to_dot(WEST_NML))
            reopened_lexical = f90nml.read(lexical_path)
            assert_sample_values(self, reopened_lexical['ctrl'])


class TestLegacyDotCommaAcceptance(unittest.TestCase):
    """The regional entry must still receive the old dot/comma version."""

    def test_default_reader_accepts_legacy(self):
        nml = f90nml.reads(DOT_NML)
        assert_sample_values(self, nml['ctrl'])

    def test_standard_dialect_accepts_legacy(self):
        nml = f90nml.Parser(dialect='standard').reads(DOT_NML)
        assert_sample_values(self, nml['ctrl'])
        nml2 = f90nml.Parser(decimal_comma=False).reads(DOT_NML)
        assert_sample_values(self, nml2['ctrl'])

    def test_legacy_written_by_native_writer_matches(self):
        nml = f90nml.reads(DOT_NML)
        reopened = f90nml.reads(str(nml))
        self.assertEqual(dict(reopened['ctrl']), dict(nml['ctrl']))


class TestRegionalErrors(unittest.TestCase):
    """Malformed regional entries report field and original position."""

    def assertRegionalError(self, text, field):
        with self.assertRaises(RegionalNamelistError) as ctx:
            f90nml.reads(text, dialect='west')
        error = ctx.exception
        # It is also a plain ValueError for generic callers.
        self.assertIsInstance(error, ValueError)
        self.assertEqual(error.field, field)
        self.assertIsNotNone(error.line)
        self.assertIsNotNone(error.column)
        message = str(error)
        self.assertIn(field, message)
        self.assertIn('line', message)
        return error

    def test_comma_without_following_digits(self):
        error = self.assertRegionalError(
            '&ctrl\ngain=1,;/\n', 'gain')
        self.assertEqual((error.line, error.column), (2, 7))

    def test_comma_without_digits_on_shared_line(self):
        error = self.assertRegionalError(
            "&ctrl\ngood=1,25; broken=9,; tail=3;4\n/\n", 'broken')
        self.assertEqual(error.line, 2)
        self.assertGreater(error.column, 0)

    def test_leading_decimal_comma(self):
        self.assertRegionalError('&ctrl\nbad=,5\n/\n', 'bad')

    def test_complex_missing_half_separator(self):
        self.assertRegionalError('&ctrl\nresponse=(1,5)\n/\n', 'response')

    def test_complex_empty_imaginary_half(self):
        self.assertRegionalError('&ctrl\nresponse=(1,5;)\n/\n', 'response')

    def test_complex_empty_real_half(self):
        self.assertRegionalError('&ctrl\nresponse=(;-2,5)\n/\n', 'response')

    def test_bad_fragments_are_not_split_into_integers(self):
        # The malformed threshold must surface as an error, never as a
        # silently widened [1, 25] integer/channel array.
        for text in ('&ctrl\ngain=1,;/\n',
                     '&ctrl\nresponse=(1,5)\n/\n'):
            with self.assertRaises(ValueError):
                f90nml.reads(text, decimal_comma=True)

    def test_unknown_dialect_name(self):
        with self.assertRaises(ValueError):
            f90nml.Parser(dialect='atlantis')


class TestRegionalCli(unittest.TestCase):
    """The CLI exposes the regional switch and emits the dot version."""

    def test_cli_decimal_comma_flag(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, 'west.nml')
            out = os.path.join(tmpdir, 'dot.nml')
            with open(src, 'w') as handle:
                handle.write(WEST_NML)

            old_argv = sys.argv
            sys.argv = ['f90nml', '--decimal-comma', src, out]
            try:
                f90nml.cli.parse()
            finally:
                sys.argv = old_argv

            reopened = f90nml.read(out)
            assert_sample_values(self, reopened['ctrl'])

    def test_cli_dialect_flag(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, 'west.nml')
            out = os.path.join(tmpdir, 'dot.nml')
            with open(src, 'w') as handle:
                handle.write(WEST_NML)

            old_argv = sys.argv
            sys.argv = ['f90nml', '--dialect', 'west', src, out]
            try:
                f90nml.cli.parse()
            finally:
                sys.argv = old_argv

            reopened = f90nml.read(out)
            self.assertEqual(reopened['ctrl']['gain'], 1.25)
            self.assertEqual(reopened['ctrl']['response'], complex(1.5, -2.5))


if __name__ == '__main__':
    unittest.main()
