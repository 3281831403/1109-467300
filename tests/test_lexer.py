from unittest import TestCase, main

from lark import Lark, Token, Tree, TextSlice


class TestLexer(TestCase):
    def setUp(self):
        pass

    def test_basic(self):
        p = Lark("""
            start: "a" "b" "c" "d"
            %ignore " "
        """)

        res = list(p.lex("abc cba dd"))
        assert res == list('abccbadd')

        res = list(p.lex("abc cba dd", dont_ignore=True))
        assert res == list('abc cba dd')

    def test_flag_order_is_deterministic(self):
        # Two or more flags on one terminal is the only case where order exists; the
        # other flag tests all use a single flag. Without sorting, the frozenset is
        # iterated in hash order and the regexp differs between processes.
        p = Lark('start: A+\nA: /x/imsu\n', parser='lalr')
        self.assertEqual([t.pattern.to_regexp() for t in p.terminals],
                         ['(?u:(?s:(?m:(?i:x))))'])

    def test_subset_lex(self):
        p = Lark("""
            start: "a" "b" "c" "d"
            %ignore " "
        """)

        res = list(p.lex(TextSlice("xxxabc cba ddxx", 3, -2)))
        assert res == list('abccbadd')

        res = list(p.lex(TextSlice("aaaabc cba dddd", 3, -2)))
        assert res == list('abccbadd')

    _normalization_grammar = r'''
        start: "read" selection "to" ID ("note" STRING)?
        selection: ALL | ID
        ALL: "ALL"
        ID: /[^\W\d]\w*/
        STRING: /"[^"]*"/
        %import common.WS
        %ignore WS
    '''

    def _tokens(self, tree):
        return [(t.type, str(t), t.raw_value, t.start_pos, t.end_pos)
                for t in tree.scan_values(lambda c: isinstance(c, Token))]

    def test_normalization_keyword_and_id(self):
        p = Lark(self._normalization_grammar, parser='lalr', lexer='contextual',
                 normalize={'ALL': 'NFKC', 'ID': 'NFKC'})
        text = 'read ＡＬＬ to ＡＬＬ note "ＡＬＬ|é"'
        tree = p.parse(text)
        self.assertEqual(self._tokens(tree), [
            ('ALL', 'ALL', 'ＡＬＬ', 5, 8),
            ('ID', 'ALL', 'ＡＬＬ', 12, 15),
            ('STRING', '"ＡＬＬ|é"', '"ＡＬＬ|é"', 21, 29),
        ])

    def test_normalization_decomposed_id(self):
        p = Lark(self._normalization_grammar, parser='lalr', lexer='contextual',
                 normalize={'ALL': 'NFKC', 'ID': 'NFKC'})
        tree = p.parse('read ＡＬＬ to réseau note "ＡＬＬ|é"')
        tokens = self._tokens(tree)
        self.assertEqual(tokens[1], ('ID', 'réseau', 'réseau', 12, 19))
        self.assertEqual(tokens[2], ('STRING', '"ＡＬＬ|é"', '"ＡＬＬ|é"', 25, 33))

    def test_normalization_error_uses_raw_coordinates(self):
        p = Lark(self._normalization_grammar, parser='lalr', lexer='contextual',
                 normalize={'ALL': 'NFKC', 'ID': 'NFKC'})
        text = 'read ＡＬＬ to réseau note "ＡＬＬ|é" !'
        with self.assertRaises(Exception) as cm:
            p.parse(text)
        error = cm.exception
        self.assertEqual(error.pos_in_stream, text.index('!'))
        self.assertEqual(error.char, '!')
        self.assertEqual(error.get_context(text).splitlines()[-1].index('^'), error.column - 1)

    def test_normalization_disabled_for_id(self):
        p = Lark(self._normalization_grammar, parser='lalr', lexer='contextual',
                 normalize={'ALL': 'NFKC', 'ID': None})
        tree = p.parse('read ＡＬＬ to ＡＬＬ note "x"')
        self.assertEqual(self._tokens(tree), [
            ('ALL', 'ALL', 'ＡＬＬ', 5, 8),
            ('ID', 'ＡＬＬ', 'ＡＬＬ', 12, 15),
            ('STRING', '"x"', '"x"', 21, 24),
        ])
        with self.assertRaises(Exception) as cm:
            p.parse('read ＡＬＬ to réseau note "x"')
        self.assertEqual(cm.exception.pos_in_stream, 14)
        self.assertEqual(cm.exception.char, '́')

    def test_normalization_does_not_affect_plain_parser(self):
        plain = Lark(self._normalization_grammar, parser='lalr', lexer='contextual')
        tree = plain.parse('read ＡＬＬ to ＡＬＬ note "x"')
        self.assertEqual([t.type for t in tree.scan_values(lambda c: isinstance(c, Token))],
                         ['ID', 'ID', 'STRING'])

    def test_normalization_expands_with_raw_span(self):
        p = Lark('start: WORD+\nWORD: /[^\\W\\d]+/\n%ignore / +/',
                 parser='lalr', lexer='contextual', normalize='NFKC')
        tree = p.parse('㍿ ＡＢＣ')
        self.assertEqual(tree.children, ['株式会社', 'ABC'])
        self.assertEqual([(c.raw_value, c.start_pos, c.end_pos) for c in tree.children],
                         [('㍿', 0, 1), ('ＡＢＣ', 2, 5)])


if __name__ == '__main__':
    main()
