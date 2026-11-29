import unittest

from lark import Lark, RecordRecovery, RecordFailure, RecordSuccess
from lark.exceptions import UnexpectedInput, UnexpectedToken
from lark.visitors import Transformer

GRAMMAR = r"""
start: record+
record: load | note

load: "load" NAME tag? "from" NAME ";"
tag: "tag" "(" item (";" item)* ")"
item: NAME | "(" item (";" item)* ")"

note: "note" BODY ";"

NAME: /[a-zA-Z_][a-zA-Z0-9_]*/
BODY: /\|[^|\n]+\|/

COMMENT: /\/\*.*?\*\//s
%ignore COMMENT
%ignore /[ \t\r\n]+/
"""

BATCH = (
    'load ok tag(a;(b;c);d) from X; '
    'load bad tag(a;(b;| /* ) ; */;d);e) from Z; '
    'load c from Y; '
    'note |ok;inside|; '
    'load missing from ; '
    'load last from T; '
    'load tail tag(t;u) from V'
)


class Recorder(Transformer):
    def __init__(self):
        super().__init__()
        self.registered = []
        self.bodies = []

    def load(self, children):
        self.registered.append(('load', str(children[0])))
        return children[0]

    def note(self, children):
        self.registered.append(('note', str(children[0])))
        return children[0]

    def BODY(self, token):
        self.bodies.append(str(token))
        return token


def make_parser(transformer=None, expect_errors=None, **kwargs):
    config = RecordRecovery(
        record_start='record',
        terminators=[';'],
        nested=[('(', ')')],
        atomic=['COMMENT'],
    )
    options = dict(
        parser='lalr', lexer='contextual', start=['start', 'record'],
        record_recovery=config,
    )
    if transformer is not None:
        options['transformer'] = transformer
    if expect_errors is not None:
        config.on_record_error = expect_errors.append
        options['record_recovery'] = config
    options.update(kwargs)
    return Lark(GRAMMAR, **options)


class TestRecordRecovery(unittest.TestCase):
    def test_batch_sample(self):
        recorder = Recorder()
        failures = []
        parser = make_parser(recorder, failures)
        result = parser.parse(BATCH)

        self.assertEqual(recorder.registered,
                         [('load', 'ok'), ('load', 'c'), ('note', '|ok;inside|'), ('load', 'last')])
        # Each result value is the record tree; the transformer ran exactly once per record.
        self.assertEqual([s.value.children[0] for s in result.successes],
                         ['ok', 'c', '|ok;inside|', 'last'])
        self.assertEqual(recorder.bodies, ['|ok;inside|'])

        self.assertEqual(len(failures), 3)
        bad, missing, tail = failures
        # The first bad record ends at the ';' after "from Z".
        self.assertEqual('load bad tag(a;(b;| /* ) ; */;d);e) from Z;', bad.text)
        self.assertEqual(bad.start, BATCH.index('load bad'))
        self.assertEqual(bad.text, BATCH[bad.start:bad.end])
        # The error points at the '|' after "b;".
        self.assertEqual(bad.error.pos_in_stream, BATCH.index('|', bad.start))
        self.assertEqual(bad.error.token.start_pos, BATCH.index('|', bad.start))
        self.assertIn('LPAR', bad.error.expected)
        self.assertIn('NAME', bad.error.expected)
        self.assertFalse(bad.incomplete)

        # The second bad record stops right after "from ;".
        self.assertEqual('load missing from ;', missing.text)
        self.assertEqual(';', missing.error.token.value)
        self.assertEqual(missing.text, BATCH[missing.start:missing.end])
        self.assertFalse(missing.incomplete)

        # The trailing record has no terminator.
        self.assertEqual('load tail tag(t;u) from V', tail.text)
        self.assertTrue(tail.incomplete)
        self.assertEqual(tail.text, BATCH[tail.start:tail.end])

    def test_slices_come_from_the_batch(self):
        failures = []
        parser = make_parser(Recorder(), failures)
        result = parser.parse(BATCH)
        for failure in failures:
            self.assertIsInstance(failure, RecordFailure)
            self.assertEqual(failure.text, BATCH[failure.start:failure.end])
            self.assertEqual(failure.get_slice(BATCH), failure.text)
        for success in result.successes:
            self.assertIsInstance(success, RecordSuccess)
            self.assertEqual(success.text, BATCH[success.start:success.end])

    def test_body_callback_only_for_valid_note(self):
        recorder = Recorder()
        parser = make_parser(recorder)
        parser.parse(BATCH)
        self.assertEqual(recorder.bodies, ['|ok;inside|'])

    def test_failed_record_never_runs_transformer(self):
        calls = []

        class Tracking(Transformer):
            def load(self, children):
                calls.append(str(children[0]))
                return children

        parser = make_parser(Tracking())
        result = parser.parse(BATCH)
        self.assertEqual(calls, ['ok', 'c', 'last'])
        self.assertEqual(len(result), 4)

    def test_lexer_callback_only_for_valid_note(self):
        bodies = []
        parser = make_parser(lexer_callbacks={'BODY': lambda t: bodies.append(str(t)) or t})
        parser.parse(BATCH)
        self.assertEqual(bodies, ['|ok;inside|'])

    def test_error_list_after_failed_record_continues(self):
        # The '|' in the bad load must not swallow the following note via BODY.
        text = 'load bad tag(a;|x); load c from Y; note |a;b|;'
        recorder = Recorder()
        failures = []
        parser = make_parser(recorder, failures)
        result = parser.parse(text)
        self.assertEqual(recorder.registered, [('load', 'c'), ('note', '|a;b|')])
        self.assertEqual(recorder.bodies, ['|a;b|'])
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].text, 'load bad tag(a;|x);')

    def test_comments_do_not_close_parens(self):
        text = 'load bad tag(a;/* ) ; */|x); load c from Y;'
        failures = []
        parser = make_parser(Recorder(), failures)
        parser.parse(text)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].text, 'load bad tag(a;/* ) ; */|x);')

    def test_nesting_pairs(self):
        text = 'load bad tag(a;(b;|x);c); load c from Y;'
        recorder = Recorder()
        failures = []
        parser = make_parser(recorder, failures)
        parser.parse(text)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].text, 'load bad tag(a;(b;|x);c);')
        self.assertEqual(recorder.registered, [('load', 'c')])

    def test_no_failures(self):
        parser = make_parser(Recorder())
        result = parser.parse('load a from X; note |hi|;')
        self.assertEqual(result.failures, [])
        self.assertEqual(len(result.successes), 2)

    def test_plain_parse_unaffected(self):
        parser = Lark(GRAMMAR, parser='lalr', lexer='contextual', start=['start', 'record'])
        tree = parser.parse('load a from X; note |hi|;', start='start')
        self.assertEqual(len(tree.children), 2)

        with self.assertRaises(UnexpectedInput):
            parser.parse('load a from ;', start='start')

    def test_on_error_still_works_without_recovery(self):
        parser = Lark('start: "a" ";"', parser='lalr')
        seen = []

        def on_error(error):
            seen.append(error)
            return False

        with self.assertRaises(UnexpectedInput):
            parser.parse('b', on_error=on_error)
        self.assertEqual(len(seen), 1)

    def test_record_recovery_uses_mapping_config(self):
        config = dict(record_start='record', terminators=[';'], nested=[('(', ')')],
                      atomic=['COMMENT'])
        parser = Lark(GRAMMAR, parser='lalr', lexer='contextual', start=['start', 'record'],
                      record_recovery=config)
        result = parser.parse('load a from X; load bad from ; load b from Y;')
        self.assertEqual(len(result), 2)
        self.assertEqual(len(result.failures), 1)

    def test_explicit_record_start_added_to_starts(self):
        parser = Lark(GRAMMAR, parser='lalr', lexer='contextual',
                      record_recovery=RecordRecovery(record_start='record', terminators=[';']))
        result = parser.parse('load a from X; load bad from ; load b from Y;')
        self.assertEqual(len(result), 2)
        self.assertEqual(len(result.failures), 1)

    def test_incomplete_record_at_eof(self):
        failures = []
        parser = make_parser(Recorder(), failures)
        result = parser.parse('load a from X; load tail tag(t;u) from V')
        self.assertEqual(len(result), 1)
        self.assertEqual(len(failures), 1)
        self.assertTrue(failures[0].incomplete)

    def test_empty_input(self):
        parser = make_parser(Recorder())
        result = parser.parse('   ')
        self.assertEqual(list(result), [])
        self.assertEqual(result.failures, [])


if __name__ == '__main__':
    unittest.main()
