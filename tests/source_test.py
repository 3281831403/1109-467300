# Copyright 2026 Google Inc. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import io
import unittest

import json5


NESTED = r'''{
    amount: {
        /* source=inner-lead */
        amount: 1, // source=inner-trail
    }, // source=outer-first
    /* source=second-lead */
    "amount": 2,
}
'''


class TestSourceImport(unittest.TestCase):
    maxDiff = None

    def test_normal_value_is_unchanged(self):
        text = NESTED
        report = json5.parse_sources(text)
        self.assertEqual(report.value, {'amount': 2})
        self.assertEqual(json5.loads(text), {'amount': 2})

    def test_duplicate_key_policy_still_belongs_to_the_caller(self):
        text = NESTED
        with self.assertRaises(ValueError):
            json5.parse_sources(text, allow_duplicate_keys=False)
        report = json5.parse_sources(text, allow_duplicate_keys=True)
        self.assertEqual(report.value, {'amount': 2})

    def test_nested_member_uses_only_its_own_trailing_comment(self):
        report = json5.parse_sources(NESTED)
        rows = report.to_rows()
        self.assertEqual(
            rows,
            [
                {
                    'path': '$.amount',
                    'occurrence': 1,
                    'source': 'outer-first',
                    'position': 'trailing',
                    'comment_position': '5:8',
                },
                {
                    'path': '$.amount.amount',
                    'occurrence': 1,
                    'source': 'inner-trail',
                    'position': 'trailing',
                    'comment_position': '4:20',
                },
                {
                    'path': '$.amount',
                    'occurrence': 2,
                    'source': 'second-lead',
                    'position': 'preceding',
                    'comment_position': '6:5',
                },
            ],
        )

    def test_outer_trailing_does_not_bleed_into_nested_last_member(self):
        text = '{\n a: {\n  b: 1,\n }, // source=outer\n c: 2,\n}'
        report = json5.parse_sources(text)
        rows = {
            (row['path'], row['occurrence']): row
            for row in report.to_rows()
        }
        self.assertEqual(rows[('$.a', 1)]['source'], 'outer')
        self.assertNotIn(('$.a.b', 1), rows)

    def test_leading_block_goes_to_next_member_only(self):
        text = '{\n /* source=a */\n a: 1,\n /* source=b */\n b: 2,\n}'
        rows = json5.parse_sources(text).to_rows()
        self.assertEqual(
            rows,
            [
                {
                    'path': '$.a',
                    'occurrence': 1,
                    'source': 'a',
                    'position': 'preceding',
                    'comment_position': '2:2',
                },
                {
                    'path': '$.b',
                    'occurrence': 1,
                    'source': 'b',
                    'position': 'preceding',
                    'comment_position': '4:2',
                },
            ],
        )

    def test_trailing_line_comment_requires_same_line_and_comma(self):
        text = (
            '{\n'
            ' a: 1, // source=attached\n'
            ' b: 2 // source=not-attached\n'
            '}\n'
        )
        report = json5.parse_sources(text)
        self.assertEqual(
            [row['source'] for row in report.to_rows()], ['attached']
        )
        self.assertEqual(
            [comment.source for comment in report.pending], ['not-attached']
        )

    def test_trailing_line_comment_on_later_line_is_not_attached(self):
        text = '{\n a: 1,\n // source=late\n b: 2,\n}'
        report = json5.parse_sources(text)
        self.assertEqual(report.to_rows(), [])
        self.assertEqual(
            [(c.line, c.column, c.source) for c in report.pending],
            [(3, 2, 'late')],
        )

    def test_preceding_line_comment_is_not_a_leading_annotation(self):
        text = '{\n // source=a\n a: 1,\n}'
        report = json5.parse_sources(text)
        self.assertEqual(report.entries, ())
        self.assertEqual(
            [comment.text for comment in report.pending],
            ['// source=a'],
        )

    def test_block_comment_after_value_is_not_trailing(self):
        text = '{\n a: 1, /* source=a */\n}'
        report = json5.parse_sources(text)
        self.assertEqual(report.entries, ())
        self.assertEqual(
            [comment.text for comment in report.pending],
            ['/* source=a */'],
        )

    def test_comment_lookalike_in_string_is_ignored(self):
        text = (
            "{\n"
            " a: 'keep \\\n"
            "// source=fake',\n"
            " b: 2,\n"
            "}\n"
        )
        report = json5.parse_sources(text)
        self.assertEqual(
            report.value, {'a': 'keep // source=fake', 'b': 2}
        )
        self.assertEqual(report.entries, ())
        self.assertEqual(report.pending, ())

    def test_string_with_source_text_does_not_create_an_entry(self):
        text = '{\n a: "/* source=fake */",\n b: 2,\n}'
        report = json5.parse_sources(text)
        self.assertEqual(report.entries, ())
        self.assertEqual(report.pending, ())

    def test_source_outside_an_object_is_pending(self):
        text = '/* source=root */\n{ a: 1 }\n'
        report = json5.parse_sources(text)
        self.assertEqual(report.entries, ())
        self.assertEqual(report.pending[0].source, 'root')
        self.assertEqual(report.pending[0].line, 1)

    def test_source_inside_a_nested_object_stays_there(self):
        text = '{\n a: {\n  /* source=inner */\n  b: 1,\n },\n c: 2,\n}'
        rows = json5.parse_sources(text).to_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['path'], '$.a.b')
        self.assertEqual(rows[0]['source'], 'inner')

    def test_source_in_array_does_not_attach(self):
        text = '{\n a: [\n  /* source=array */\n  1,\n ],\n}'
        report = json5.parse_sources(text)
        self.assertEqual(report.entries, ())
        self.assertEqual(report.pending[0].source, 'array')

    def test_source_comment_metadata(self):
        text = '{\n a: 1, // source=the-source\n}'
        entry = json5.parse_sources(text).entries[0]
        self.assertEqual(entry.source, 'the-source')
        self.assertEqual(entry.position, 'trailing')
        self.assertEqual(entry.comment_position, '2:8')
        self.assertEqual(entry.comment.kind, 'line')
        self.assertEqual(entry.comment.text, '// source=the-source')
        self.assertEqual(entry.path_parts, ('a',))

    def test_block_source_with_spaces(self):
        text = '{/*  source = A B  */ a: 1}'
        entry = json5.parse_sources(text).entries[0]
        self.assertEqual(entry.source, 'A B')

    def test_multiline_block_source(self):
        text = '{a: 1, /*\nsource=zz\n*/ b: 2}'
        entry = json5.parse_sources(text).entries[0]
        self.assertEqual(entry.source, 'zz')
        self.assertEqual(entry.position, 'preceding')

    def test_non_source_comments_are_not_pending(self):
        text = '{a: 1 // hello\n}'
        report = json5.parse_sources(text)
        self.assertEqual(report.pending, ())

    def test_trailing_comma_is_supported(self):
        text = '{\n a: 1, // source=a\n}'
        self.assertEqual(
            json5.parse_sources(text).to_rows()[0]['source'], 'a'
        )

    def test_empty_documents(self):
        self.assertEqual(json5.parse_sources('{}').entries, ())
        self.assertEqual(json5.parse_sources('[]').entries, ())

    def test_paths_and_occurrences(self):
        text = (
            '{\n'
            ' a: [\n'
            '  {x: 1, // source=x0\n'
            '  },\n'
            ' ],\n'
            ' "a b": 2, // source=spaced\n'
            '}\n'
        )
        report = json5.parse_sources(text)
        self.assertEqual(
            [row['path'] for row in report.to_rows()],
            ['$.a[0].x', "$['a b']"],
        )
        self.assertEqual(
            [entry.occurrence for entry in report.entries], [1, 1]
        )

    def test_occurrence_counts_bare_and_quoted_forms_together(self):
        text = '{\n amount: 1,\n "amount": 2, // source=second\n}'
        entries = json5.parse_sources(text).entries
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].occurrence, 2)
        self.assertEqual(entries[0].key_form, 'quoted')
        self.assertEqual(entries[0].source, 'second')

    def test_duplicate_occurrences_each_get_their_own_source(self):
        text = (
            '{\n'
            ' amount: 1, // source=first\n'
            ' /* source=second */\n'
            ' "amount": 2,\n'
            '}\n'
        )
        rows = json5.parse_sources(text).to_rows()
        self.assertEqual(
            [(r['occurrence'], r['source']) for r in rows],
            [(1, 'first'), (2, 'second')],
        )

    def test_table_helpers(self):
        text = '{\n a: 1, // source=a\n b: 2, /* source=b */\n}'
        self.assertEqual(
            json5.source_table(text),
            [
                {
                    'path': '$.a',
                    'occurrence': 1,
                    'source': 'a',
                    'position': 'trailing',
                    'comment_position': '2:8',
                }
            ],
        )
        self.assertEqual(
            json5.pending_sources(text),
            [
                {
                    'kind': 'block',
                    'text': '/* source=b */',
                    'source': 'b',
                    'line': 3,
                    'column': 8,
                    'end_line': 3,
                    'end_column': 22,
                    'location': '3:8',
                }
            ],
        )

    def test_report_protocol(self):
        text = '{\n a: 1, // source=a\n}'
        report = json5.import_sources(text)
        self.assertIsInstance(report, json5.SourceReport)
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0], list(report)[0])
        self.assertEqual(report.rows, report.to_rows())
        self.assertEqual(report.unattached, report.pending)

    def test_bytes_and_file_input(self):
        text = '{\n a: 1, // source=a\n}'
        self.assertEqual(
            json5.parse_sources(text.encode()).entries[0].source, 'a'
        )
        self.assertEqual(
            json5.load_with_sources(io.StringIO(text)).entries[0].source,
            'a',
        )
        self.assertEqual(
            json5.loads_with_sources(text).entries[0].source, 'a'
        )

    def test_source_comment_to_dict(self):
        text = '{\n a: 1, // source=a\n}'
        comment = json5.parse_sources(text).entries[0].comment
        self.assertEqual(
            comment.to_dict(),
            {
                'kind': 'line',
                'text': '// source=a',
                'source': 'a',
                'line': 2,
                'column': 8,
                'end_line': 2,
                'end_column': 19,
                'location': '2:8',
            },
        )

    def test_entry_to_dict(self):
        text = '{\n a: 1, // source=a\n}'
        self.assertEqual(
            json5.parse_sources(text).entries[0].to_dict(),
            {
                'path': '$.a',
                'path_parts': ('a',),
                'key': 'a',
                'key_form': 'bare',
                'occurrence': 1,
                'position': 'trailing',
                'source': 'a',
                'comment': '// source=a',
                'line': 2,
                'column': 8,
                'comment_position': '2:8',
            },
        )


if __name__ == '__main__':
    unittest.main()
