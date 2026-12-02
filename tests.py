# -*- coding: utf-8 -*-
# TODO: Tests pass on Python 3.6, Disabled to not break tests on 2.7 :-(
# from __future__ import absolute_import, division, print_function, unicode_literals

import datetime
import fractions
import random
import unittest
from collections import OrderedDict
from uuid import uuid4, UUID

import pytz

from edn_format import edn_lex, edn_parse, \
    loads, dumps, Keyword, Symbol, ImmutableDict, ImmutableList, Char, \
    MetadataValue, TaggedElement, add_tag, remove_tag, tag, \
    EDNDecodeError, NamespaceShorthand, NamespaceShorthandTable, \
    choose_shortest, dumps_with_shorthand
from edn_format.compat import _PY3, unicode


class ConsoleTest(unittest.TestCase):
    def test_dumping(self):
        is_exception = False
        try:
            loads("[1 true nil]")
        except AttributeError:
            is_exception = True
        self.assertFalse(is_exception)


class KeywordTest(unittest.TestCase):
    def test_name(self):
        for name in ("foo", "a/b", "a/b/c", "a:::::::b"):
            self.assertEqual(name, Keyword(name).name)

    def test_namespace(self):
        self.assertIsNone(Keyword("foo").namespace)
        self.assertEqual("a", Keyword("a/b").namespace)
        self.assertEqual("a", Keyword("a/b/d").namespace)

    def test_with_namespace(self):
        for (expected, keyword, namespace) in (
            ("k", "k", None),
            ("k", "n/k", None),
            ("n/k", "k", "n"),
            ("n/k", "x/k", "n"),
            ("n/a/b/c", "x/a/b/c", "n"),
        ):
            self.assertEqual(Keyword(expected),
                             Keyword(keyword).with_namespace(namespace))


class EdnTest(unittest.TestCase):
    def check_lex(self, expected_output, actual_input):
        self.assertEqual(expected_output, str(list(edn_lex.lex(actual_input))))

    def test_lexer(self):
        self.check_lex("[LexToken(SYMBOL,None,1,0)]",
                       "nil")
        self.check_lex("[LexToken(SYMBOL,True,1,0)]",
                       "true")
        self.check_lex("[LexToken(INTEGER,123,1,0)]",
                       "123")
        self.check_lex("[LexToken(HEX_INTEGER,1,1,0)]",
                       "0x1")
        self.check_lex(
            "[LexToken(INTEGER,456,1,0), " +
            "LexToken(SYMBOL,None,1,4), " +
            "LexToken(SYMBOL,False,1,8)]",
            "456 nil false")
        self.check_lex("[LexToken(CHAR,'c',1,0)]" if _PY3 else "[LexToken(CHAR,u'c',1,0)]",
                       r"\c")
        self.check_lex("[LexToken(KEYWORD,Keyword(abc),1,0)]",
                       r":abc")
        self.check_lex("[LexToken(KEYWORD,Keyword(+),1,0)]",
                       r":+")
        self.check_lex("[]",
                       "; a comment")
        self.check_lex("[LexToken(KEYWORD,Keyword(abc),1,0)]",
                       ":abc ; a comment")
        self.check_lex("[LexToken(TAG,'inst',1,0), " +
                       "LexToken(STRING,'1985-04-12T23:20:50.52Z',1,6)]",
                       '#inst "1985-04-12T23:20:50.52Z"')
        self.check_lex("[LexToken(SYMBOL,Symbol(abc),1,0)]",
                       "abc")
        self.check_lex("[LexToken(SYMBOL,Symbol(?abc),1,0)]",
                       "?abc")
        self.check_lex("[LexToken(SYMBOL,Symbol(/),1,0)]",
                       "/")
        self.check_lex("[LexToken(SYMBOL,Symbol(prefix/name),1,0)]",
                       "prefix/name")
        self.check_lex("[LexToken(SYMBOL,Symbol(true.),1,0)]",
                       "true.")
        self.check_lex("[LexToken(SYMBOL,Symbol(nil.),1,0)]",
                       "nil.")
        self.check_lex("[LexToken(SYMBOL,Symbol($:ABC?),1,0)]",
                       "$:ABC?")
        self.check_lex("[LexToken(MAP_START,'{',1,0), "
                       "LexToken(KEYWORD,Keyword(a),1,2), "
                       "LexToken(SYMBOL,False,1,5), "
                       "LexToken(KEYWORD,Keyword(b),1,12), "
                       "LexToken(SYMBOL,False,1,15), "
                       "LexToken(MAP_OR_SET_END,'}',1,21)]",
                       "{ :a false, :b false }")

        self.check_lex("[LexToken(RATIO,Fraction(2, 3),1,0)]",
                       "2/3")
        self.check_lex("[LexToken(MAP_NAMESPACE_TAG,'a',1,0), "
                       "LexToken(MAP_START,'{',1,3), "
                       "LexToken(MAP_OR_SET_END,'}',1,4)]",
                       "#:a{}")
        self.check_lex("[LexToken(CARET,'^',1,0), "
                       "LexToken(MAP_START,'{',1,1), "
                       "LexToken(MAP_OR_SET_END,'}',1,2), "
                       "LexToken(VECTOR_START,'[',1,4), "
                       "LexToken(INTEGER,1,1,5), "
                       "LexToken(VECTOR_END,']',1,6)]",
                       "^{} [1]")

    def check_parse(self, expected_output, actual_input):
        self.assertEqual(expected_output, edn_parse.parse(actual_input),
                         actual_input)

    def check_parse_all(self, expected_output, actual_input):
        self.assertEqual(expected_output, edn_parse.parse_all(actual_input),
                         actual_input)

    def check_dumps(self, expected_output, actual_input, **kw):
        self.assertEqual(expected_output, dumps(actual_input, **kw))

    def test_parser_single_expressions(self):
        for expected, edn_string in (
            (1, "1"),
            (16768115, "0xFFDC73"),
            (Symbol("xFF"), "xFF"),
            (Symbol("a*b"), 'a*b'),
            ("ab", '"ab"'),
            ('a"b', r'"a\"b"'),
            ("blah\n", '"blah\n"'),
            ([1, 2, 3], "[1 2 3]"),
            ({1, 2, 3}, "#{1 2 3}"),
            ([1, True, None], "[1 true nil]"),
            (Char("c"), r"\c"),
            (Char("\n"), r"\newline"),
            (Char(u"Σ"), u"\\Σ"),
            (Char(u"λ"), r"\u03bB"),
            (Keyword("abc"), ":abc"),
            ([Keyword("abc"), 1, True, None], "[:abc 1 true nil]"),
            ((Keyword("abc"), 1, True, None), "(:abc 1 true nil)"),
            (tuple(), "()"),
            (set(), "#{}"),
            ({}, "{}"),
            ([], "[]"),
            ({"a": [1, 2, 3]}, '{"a" [1 2 3]}'),
            (datetime.datetime(2012, 12, 22, 19, 40, 18, 0, tzinfo=pytz.utc),
                '#inst "2012-12-22T19:40:18Z"'),
            (datetime.date(2011, 10, 9),
                '#inst "2011-10-09"'),
            ("|", "\"|\""),
            ("%", "\"%\""),
            (['bl"ah'], r"""["bl\"ah"]"""),
            ("blah\n", '"blah\n"'),
            ('"', r'"\""'),
            ('\\', r'"\\"'),
            (["abc", "123"], '["abc", "123"]'),
            ({"key": "value"}, '{"key" "value"}'),
            (frozenset({ImmutableList([u"ab", u"cd"]), ImmutableList([u"ef"])}),
                '#{["ab", "cd"], ["ef"]}'),
            (fractions.Fraction(2, 3), "2/3"),
            ((2, Symbol('/'), 3), "(2 / 3)"),

            ({}, "#:foo{}"),
            ({"a": "b"}, "#:foo{\"a\" \"b\"}"),
            ({Keyword("k"): 42}, "#:foo{:_/k 42}"),
            ({Keyword("bar/k"): 42}, "#:foo{:bar/k 42}"),
            ({Keyword("foo/k"): 42}, "#:foo{:k 42}"),
            ({Keyword("foo/k"): {Keyword("k"): 1}}, "#:foo{:k {:k 1}}"),

            (MetadataValue(ImmutableDict({Keyword("tag"): Keyword("foo")}),
                           ImmutableList([1, 2, 3])),
                "^{:tag :foo} [1 2 3]"),
            (MetadataValue(ImmutableDict({}), ImmutableList([1, 2])),
                "^{} [1 2]"),
            (ImmutableList([
                MetadataValue(ImmutableDict({Keyword("a"): 1}),
                              ImmutableDict({})),
                MetadataValue(ImmutableDict({Keyword("b"): 2}),
                              ImmutableList([])),
             ]),
                "[^{:a 1} {} ^{:b 2} []]"),
            (MetadataValue(
                ImmutableDict({Keyword("meta"): MetadataValue(
                    ImmutableDict({Keyword("inner"): True}),
                    ImmutableDict({}))}),
                Keyword("foo")),
                "^{:meta ^{:inner true} {}} :foo"),
            # `^` inside a string literal is not metadata syntax.
            ("^not-meta", '"^not-meta"'),
        ):
            self.check_parse(expected, edn_string)
            self.check_parse_all([expected], edn_string)

    def test_parser_multiple_expressions(self):
        for expected, edn_string in (
            ([], ""),
            ([], "              ,,,,          ,, ,     "),
            ([1], ",,,,,,,1,,,,,,,,,"),
            ([1, 2], "1 2"),
            ([0, Symbol("x1"), 1], "0 x1 0x1"),
            ([1, 2], "1                    2"),
            ([True, 42, False, Symbol('end')], "true 42 false end"),
            ([Symbol("a*b"), 42], 'a*b 42'),
            ([Char("a"), Char("b"), Char("c")], r"\a \b \c"),
        ):
            self.check_parse_all(expected, edn_string)
            if expected:
                self.check_parse(expected[0], edn_string)

    def check_roundtrip(self, data_input, **kw):
        self.assertEqual(data_input, loads(dumps(data_input, **kw)))

    def check_eof(self, data_input, **kw):
        with self.assertRaises(EDNDecodeError) as ctx:
            loads(data_input, **kw)

        self.assertEqual('EOF Reached', str(ctx.exception))

    def check_mismatched_delimiters(self):
        for bad_string in ("[", "(", "{", "(((((())", '"', '"\\"'):
            self.check_eof(bad_string)

    def test_dump(self):
        self.check_roundtrip({1, 2, 3})
        self.check_roundtrip({1, 2, 3}, sort_sets=True)
        self.check_roundtrip(
            {Keyword("a"): 1,
             "foo": Keyword("gone"),
             Keyword("bar"): [1, 2, 3]})
        self.check_roundtrip(uuid4())
        self.check_roundtrip(datetime.date(1354, 6, 7))
        self.check_roundtrip(datetime.datetime(1900, 6, 7, 23, 59, 59,
                                               tzinfo=pytz.utc))

    def test_proper_unicode_escape(self):
        self.check_roundtrip(u"\"")
        self.check_roundtrip(u'"')
        self.check_roundtrip(u"\\\"")
        self.check_roundtrip(u'\\"')
        self.check_roundtrip(u'\b\f\n\r\t"\\')

    def test_round_trip_conversion(self):
        edn_literals = [
            ["[ :ghi ]", "[:ghi]"],
            ["[:a #_foo 42]", "[:a 42]"],
            ["123N", "123"],
            ["-123N", "-123"],
            ["+123", "123"],
            ["+123N", "123"],
            ["123.2", "123.2"],
            ["+32.23M", "32.23M"],
            ["3.23e10", "32300000000.0"],
            ["3e10", "30000000000.0"],
        ]

        for literal in edn_literals:
            step1 = literal[0]
            step2 = loads(step1)
            step3 = dumps(step2)
            self.assertEqual(literal[1], step3)

    def test_round_trip_sets(self):
        step1 = '#{:a (1 2 3) :b}'
        step2 = loads(step1)
        step3 = dumps(step2)
        step4 = loads(step3)
        self.assertIn(Keyword("a"), step4)
        self.assertIn(Keyword("b"), step4)
        self.assertIn((1, 2, 3), step4)

    def test_round_trip_inst_short(self):
        step1 = '#inst "2011"'
        step2 = loads(step1)
        step3 = dumps(step2)
        step4 = loads(step3)
        self.assertEqual('#inst "2011-01-01"', step3)
        self.assertEqual(datetime.date(2011, 1, 1), step4)

    def test_round_trip_same(self):
        EDN_LITERALS = (
            "nil",
            "true",
            "false",
            '"hello world"',
            ":keyword",
            ":+",
            ":!",
            ":-",
            ":_",
            ":$",
            ":&",
            ":=",
            ":.",
            ":abc/def",
            "symbol",
            "123",
            "-123",
            "32.23",
            "32.23M",
            "-32.23M",
            "32M",
            "-32M",
            "-3.903495E-73M",
            "3.23e-10",
            "3e+20",
            "3E+20M",
            '["abc"]',
            '[1]',
            '[1 "abc"]',
            '[1 "abc" true]',
            '[:ghi]',
            '(:ghi)',
            '[1 "abc" true :ghi]',
            '(1 "abc" true :ghi)',
            '{"a" 2}',
            '#inst "1985-04-12T23:20:50.000000Z"',
            '#inst "2011-10-09"',
            '#uuid "f81d4fae-7dec-11d0-a765-00a0c91e6bf6"',
            '#date "19/07/1984"',
            '#{{"a" 1}}',
            '#{{"a" #{{:b 2}}}}',
            '"|"',
            "/",
            "1/3",
            '"1/3"',
            '"c"',
            r'"\n"',
            r"\c",
            r"\n",
            r"\newline",
            r"\tab",
            r"\uAA0A",
            "^{:tag :foo} [1 2 3]",
            "^{} [1 2]",
        )

        class TagDate(TaggedElement):
            def __init__(self, value):
                super(TagDate, self).__init__()
                self.name = 'date'
                self.value = datetime.datetime.strptime(
                    value,
                    "%d/%m/%Y").date()

            def __str__(self):
                return '#{} "{}"'.format(
                    self.name,
                    self.value.strftime("%d/%m/%Y"))

        add_tag('date', TagDate)

        for literal in EDN_LITERALS:
            step1 = literal
            step2 = loads(step1)
            step3 = dumps(step2)
            self.assertEqual(step1, step3)

    def check_char(self, expected, name):
        edn_data = "\\{}".format(name)
        parsed = loads(edn_data)
        self.assertIsInstance(parsed, unicode)
        self.assertEqual(expected, parsed, edn_data)

        self.assertIsInstance(parsed, Char)
        self.assertEqual(Char(expected), parsed, edn_data)

    def test_chars(self):
        # 33-126 = printable ASCII range, except space (code 32)
        for i in range(33, 127):
            ch = chr(i)
            self.check_char(ch, ch)

        for expected, name in (
                (" ", "space"),
                ("\n", "newline"),
                ("\r", "return"),
                ("\t", "tab"),
                (u"\uAA0A", "uAA0A"),
        ):
            self.check_char(expected, name)

    def test_exceptions(self):
        with self.assertRaises(EDNDecodeError):
            loads("{")

    def test_fractions(self):
        for edn_data in (
            '0/1',
            '1/1',
            '1/2',
            '1/3',
            '-5/3',
            '99999999999999999999999999999999999/999999999999999999999999991',
        ):
            self.assertEqual(edn_data, dumps(loads(edn_data)), edn_data)

    def test_symbolic_values(self):
        import math

        # Parsing the EDN symbolic values yields the matching float.
        self.assertEqual(float("inf"), loads("##Inf"))
        self.assertEqual(float("-inf"), loads("##-Inf"))
        self.assertTrue(math.isnan(loads("##NaN")))

        # Dumping non-finite floats produces the symbolic values, so that
        # round-tripping does not silently turn them into Symbols.
        self.assertEqual("##Inf", dumps(float("inf")))
        self.assertEqual("##-Inf", dumps(float("-inf")))
        self.assertEqual("##NaN", dumps(float("nan")))

        self.check_roundtrip(float("inf"))
        self.check_roundtrip(float("-inf"))
        self.assertTrue(math.isnan(loads(dumps(float("nan")))))

    def test_keyword_keys(self):
        unchanged = (
            None,
            True,
            1,
            "foo",
            {},
            {True: 42},
            {25: 42},
            {3.14: "test"},
            {Keyword("foo"): "something"},
            {Symbol("foo"): "something"},
            ["foo", "bar"],
            ("foo", "bar"),
            {1: {2: 3}},
            ImmutableDict({1: 2}),
        )

        for case in unchanged:
            self.check_roundtrip(case, keyword_keys=True)

        keyworded_keys = (
            ("{:foo 42}", {"foo": 42}),
            ("{:a {:b {:c 42} :d 1}}", {"a": {"b": {"c": 42}, "d": 1}}),
            ("[{:a 42} {:b 25}]", [{"a": 42}, {"b": 25}]),
            ("({:a 42} {:b 25})", ({"a": 42}, {"b": 25})),
            ("{1 [{:a 42}]}", {1: [{"a": 42}]}),
            ("{:foo 1}", ImmutableDict({"foo": 1})),
        )

        for expected, data in keyworded_keys:
            self.assertEqual(expected, dumps(data, keyword_keys=True))

        self.assertEqual(
                {Keyword("a"): {Keyword("b"): 2}, 3: 4},
                loads(dumps({Keyword("a"): {"b": 2}, 3: 4}, keyword_keys=True)))

    def test_sort_keys(self):
        cases = (
            ('{"a" 4 "b" 5 "c" 3}', OrderedDict([("c", 3), ("b", 5), ("a", 4)])),
            ('{1 0 2 0 "a" 0}', {"a": 0, 1: 0, 2: 0}),
            ('[{"a" 1 "b" 1}]', [OrderedDict([("b", 1), ("a", 1)])]),
        )

        for expected, data in cases:
            self.check_dumps(expected, data, sort_keys=True)

        self.check_dumps('{:a 1 :b 1 :c 1 :d 1}',
                         {"a": 1, "d": 1, "b": 1, "c": 1},
                         sort_keys=True, keyword_keys=True)

    def test_sort_sets(self):
        def misordered_set_sequence():
            """"
            Return a tuple that, if put in a set then iterated over, doesn't
            yield elements in the original order
            """
            while True:
                seq = tuple(random.sample(range(10000), random.randint(2, 8)))
                s = set(seq)
                if tuple(s) != seq:
                    return seq

        for _ in range(10):
            seq = misordered_set_sequence()
            self.check_roundtrip(set(seq))
            self.check_dumps("#{{{}}}".format(" ".join(str(i) for i in sorted(seq))),
                             set(seq),
                             sort_sets=True)

    def test_indent(self):
        fixture = {"foo": "bar"}
        self.check_dumps('{"foo" "bar"}', fixture, indent=None)

        fixture = {Keyword("a"): {Keyword("b"): "foo"}}
        self.check_dumps('''\
{
:a {
:b "foo"
}
}''', fixture, indent=0)

        fixture = (1, Keyword("b"), "foo")
        self.check_dumps('''\
(
 1
 :b
 "foo"
)''', fixture, indent=1)

        fixture = [1, Keyword("b"), "foo", {Keyword("foo"): Keyword("bar")}]
        self.check_dumps('''\
[
  1
  :b
  "foo"
  {
    :foo :bar
  }
]''', fixture, indent=2)

        fixture = {1, 2, 3}
        self.check_dumps('''\
#{
    1
    2
    3
}''', fixture, indent=4, sort_sets=True)

        fixture = [{"a": 42}]
        self.check_dumps('''\
[
  {
    :a 42
  }
]''', fixture, keyword_keys=True, indent=2)

        fixture = [[1, 2, 3]]
        self.check_dumps('''\
[
  [
    1
    2
    3
  ]
]''', fixture, indent=2)

        fixture = {
            "a": "foo",
            "b": {"c": [Keyword("a"), Keyword("b"), Keyword("c")]},
            "d": {1, 2, 3},
            "e": (
                datetime.date(2011, 10, 9),
                UUID("urn:uuid:1e4856a2-085e-45df-93e1-41a0c7aeab2e"),
                datetime.datetime(2012, 12, 22, 19, 40, 18, 0, tzinfo=pytz.utc)
            )
        }
        self.check_dumps('''\
{
  :a "foo"
  :b {
    :c [
      :a
      :b
      :c
    ]
  }
  :d #{
    1
    2
    3
  }
  :e (
    #inst "2011-10-09"
    #uuid "1e4856a2-085e-45df-93e1-41a0c7aeab2e"
    #inst "2012-12-22T19:40:18.000000Z"
  )
}''', fixture, keyword_keys=True, sort_keys=True, sort_sets=True, indent=2)

    def test_discard(self):
        for expected, edn_data in (
            ('[x]', '[x #_ z]'),
            ('[z]', '[#_ x z]'),
            ('[x z]', '[x #_ y z]'),
            ('{1 4}', '{1 #_ 2 #_ 3 4}'),
            ('[1 2]', '[1 #_ [ #_ [ #_ [ #_ [ #_ 42 ] ] ] ] 2 ]'),
            ('[1 2 11]', '[1 2 #_ #_ #_ #_ 4 5 6 #_ 7 #_ #_ 8 9 10 11]'),
            ('()', '(#_(((((((1))))))))'),
            ('[6]', '[#_ #_ #_ #_ #_ 1 2 3 4 5 6]'),
            ('[4]', '[#_ #_ 1 #_ 2 3 4]'),
            ('{:a 1}', '{:a #_:b 1}'),
            ('[42]', '[42 #_ {:a [1 2 3 4] true false 1 #inst "2017"}]'),
            ('#{1}', '#{1 #_foo}'),
            ('"#_ foo"', '"#_ foo"'),
            (r'[\# _]', r'[\#_]'),
            ('[_]', r'[#_\#_]'),
            ('[1]', '[1 #_\n\n42]'),
            ('{}', '{#_ 1}'),
        ):
            self.assertEqual(expected, dumps(loads(edn_data)), edn_data)

    def test_discard_syntax_errors(self):
        for edn_data in ('#_', '#_ #_ 1', '#inst #_ 2017', '[#_]'):
            with self.assertRaises(EDNDecodeError):
                loads(edn_data)

    def test_discard_all(self):
        for edn_data in (
            '42', '-1', 'nil', 'true', 'false', '"foo"', '\\space', '\\a',
            ':foo', ':foo/bar', '[]', '{}', '#{}', '()', '(a)', '(a b)',
            '[a [[[b] c]] 2]', '#inst "2017"',
        ):
            self.assertEqual([1], loads('[1 #_ {}]'.format(edn_data)), edn_data)
            self.assertEqual([1], loads('[#_ {} 1]'.format(edn_data)), edn_data)

            self.assertEqual(None, loads('#_ {}'.format(edn_data)))

            for coll in ('[%s]', '(%s)', '{%s}', '#{%s}'):
                expected = coll % ""
                edn_data = coll % '#_ {}'.format(edn_data)
                self.assertEqual(expected, dumps(loads(edn_data)), edn_data)

    def test_chained_discards(self):
        for expected, edn_data in (
            ('[]', '[#_ 1 #_ 2 #_ 3]'),
            ('[]', '[#_ #_ 1 2 #_ 3]'),
            ('[]', '[#_ #_ #_ 1 2 3]'),
        ):
            self.assertEqual(expected, dumps(loads(edn_data)), edn_data)

    def test_custom_tags(self):
        @tag("dog")
        def parse_dog(name):
            return {
                "kind": "dog",
                "name": name,
                "message": "woof-woof",
            }

        @tag("cat")
        class Cat(TaggedElement):
            def __init__(self, name):
                self.name = name

        dog = loads("#dog \"Max\"")
        self.assertEqual(
                {"kind": "dog", "name": "Max", "message": "woof-woof"}, dog)

        cat = loads("#cat \"Alex\"")
        self.assertIsInstance(cat, Cat)
        self.assertEqual("Alex", cat.name)

        remove_tag("cat")
        self.assertRaises(NotImplementedError, lambda: loads("#cat \"Alex\""))

        add_tag("cat", Cat)
        cat = loads("#cat \"Alex\"")
        self.assertIsInstance(cat, Cat)
        self.assertEqual("Alex", cat.name)


class EdnInstanceTest(unittest.TestCase):
    def test_hashing(self):
        pop_count = len(set(map(hash,
                                ["db/id",
                                 Keyword("db/id"),
                                 Symbol("db/id")])))
        self.assertEqual(pop_count, 3)

    def test_equality(self):
        self.assertTrue("db/id" != Keyword("db/id"))
        self.assertTrue("db/id" != Symbol("db/id"))
        self.assertTrue(Symbol("db/id") != Keyword("db/id"))
        self.assertTrue("db/id" == "db/id")
        self.assertTrue(Keyword("db/id") == Keyword("db/id"))
        self.assertTrue(Symbol("db/id") == Symbol("db/id"))


class ImmutableDictTest(unittest.TestCase):
    def test_mutation(self):
        x = ImmutableDict({})

        def mutate():
            # noinspection PyUnresolvedReferences
            x["foo"] = "bar"

        self.assertRaises(TypeError, mutate)


class ImmutableListTest(unittest.TestCase):
    def test_list(self):
        x = ImmutableList([1, 2, 3])
        self.assertTrue(x == [1, 2, 3])

        self.assertTrue(x.index(1) == 0)
        self.assertTrue(x.count(3) == 1)
        self.assertTrue(x.insert(0, 0) == [0, 1, 2, 3])

        y = ImmutableList([3, 1, 4])
        self.assertTrue(y.sort() == [1, 3, 4])


class CharTest(unittest.TestCase):
    def test_new_ok(self):
        for c in " abc123\x12$*\n\r!\"{":
            self.assertEqual(c, Char(c), c)

    def test_new_fail(self):
        self.assertRaises(AssertionError, lambda: Char("some string"))


class MetadataTest(unittest.TestCase):
    def test_dumps_simple_keyword_metadata(self):
        obj = MetadataValue({Keyword("tag"): Keyword("foo")}, [1, 2, 3])
        self.assertEqual(dumps(obj), "^{:tag :foo} [1 2 3]")

    def test_dumps_empty_metadata_map(self):
        obj = MetadataValue({}, [1, 2])
        self.assertEqual(dumps(obj), "^{} [1 2]")

    def test_dumps_metadata_on_map_value(self):
        obj = MetadataValue({Keyword("source"): "test"},
                            {Keyword("type"): Keyword("node")})
        self.assertEqual(dumps(obj), '^{:source "test"} {:type :node}')

    def test_dumps_metadata_nested_in_list(self):
        inner = MetadataValue({Keyword("tag"): Keyword("x")},
                              {Keyword("a"): 1})
        obj = [inner, {Keyword("b"): 2}]
        self.assertEqual(dumps(obj), "[^{:tag :x} {:a 1} {:b 2}]")

    def test_dumps_metadata_on_keyword(self):
        obj = MetadataValue({Keyword("doc"): "a keyword"}, Keyword("my-kw"))
        self.assertEqual(dumps(obj), '^{:doc "a keyword"} :my-kw')

    def test_dumps_metadata_with_indent(self):
        # With indent set, the metadata map itself is multi-line formatted just
        # like any other map: indentation is applied at every level uniformly.
        obj = MetadataValue({Keyword("tag"): Keyword("foo")}, [1, 2])
        self.assertEqual(dumps(obj, indent=2),
                         "^{\n  :tag :foo\n} [\n  1\n  2\n]")

    def test_metadata_value_equality(self):
        a = MetadataValue({Keyword("x"): 1}, [1, 2])
        b = MetadataValue({Keyword("x"): 1}, [1, 2])
        self.assertEqual(a, b)
        # metadata is transparent: two MetadataValues with the same wrapped value
        # compare equal regardless of differing metadata annotations
        c = MetadataValue({Keyword("x"): 2}, [1, 2])
        self.assertEqual(a, c)
        # transparent comparison with the raw value
        self.assertEqual(a, [1, 2])
        self.assertNotEqual(a, [1, 2, 3])


class NamespaceShorthandTest(unittest.TestCase):
    """Opt-in ``#:ns{...}`` dumping with candidate/table byte selection."""

    FULL_LEDGER = (
        '{:stock/id 1001 :id 2002 :audit/id 3003 '
        '"stock/id" "S-STRING" supplier "ACME" '
        ':stock/sku "SKU-7" :stock/warehouse "WH-1" '
        ':detail {:id "nested"}}'
    )
    TAGGED_LEDGER = (
        '#:stock{:id 1001 :_/id 2002 :audit/id 3003 '
        '"stock/id" "S-STRING" supplier "ACME" '
        ':sku "SKU-7" :warehouse "WH-1" '
        ':_/detail {:id "nested"}}'
    )
    FULL_HEADLINE = (
        '{:stock/id "v1" :id "v2" :audit/id "v3" '
        '"stock/id" "v4" supplier "v5"}'
    )

    def setUp(self):
        self.ledger = ImmutableDict([
            (Keyword("stock/id"), 1001),
            (Keyword("id"), 2002),
            (Keyword("audit/id"), 3003),
            ("stock/id", "S-STRING"),
            (Symbol("supplier"), "ACME"),
            (Keyword("stock/sku"), "SKU-7"),
            (Keyword("stock/warehouse"), "WH-1"),
            (Keyword("detail"), ImmutableDict([
                (Keyword("id"), "nested")])),
        ])
        # The five key kinds called out in the reconciliation scenario.
        self.headline = ImmutableDict([
            (Keyword("stock/id"), "v1"),
            (Keyword("id"), "v2"),
            (Keyword("audit/id"), "v3"),
            ("stock/id", "v4"),
            (Symbol("supplier"), "v5"),
        ])
        self.stock_table = NamespaceShorthandTable([
            NamespaceShorthand(namespace="stock")])

    def test_default_dump_does_not_select_shorthand(self):
        self.assertEqual(self.FULL_LEDGER, dumps(self.ledger))
        self.assertEqual(self.FULL_HEADLINE, dumps(self.headline))
        self.assertNotIn("#:", dumps(self.ledger))
        self.assertNotIn("#:", dumps(self.headline))
        # A table authorizing a namespace absent from the data changes nothing.
        other_table = NamespaceShorthandTable([
            NamespaceShorthand(namespace="nonexistent")])
        self.assertEqual(self.FULL_LEDGER,
                         dumps(self.ledger, namespace_shorthand=other_table))

    def test_licensed_ledger_picks_shortest_safe_rendering(self):
        out = dumps(self.ledger, namespace_shorthand=self.stock_table)
        self.assertEqual(self.TAGGED_LEDGER, out)
        # The tagged product really is shorter in UTF-8 bytes.
        self.assertLess(len(out.encode("utf-8")),
                       len(self.FULL_LEDGER.encode("utf-8")))
        self.assertEqual(self.ledger, loads(out))

    def test_headline_keeps_full_when_abbreviation_is_longer(self):
        # The five-key entry is too small for #:stock to pay for its tag
        # and the :_/id escape, so byte selection preserves the full map.
        out = dumps(self.headline, namespace_shorthand=self.stock_table)
        self.assertEqual(self.FULL_HEADLINE, out)
        self.assertNotIn("#:", out)
        self.assertEqual(self.headline, loads(out))

    def test_mixed_keys_keep_original_types_and_names(self):
        out = dumps(self.ledger, namespace_shorthand=self.stock_table)
        reparsed = dict(loads(out))

        # :stock/id was abbreviated to :id under #:stock and reads back
        # with the stock namespace; the bare :id was escaped :_/id and
        # must NOT collapse into :stock/id.
        self.assertEqual(1001, reparsed[Keyword("stock/id")])
        self.assertEqual(2002, reparsed[Keyword("id")])
        self.assertNotEqual(Keyword("stock/id"), Keyword("id"))

        # Other namespaces, strings and plain Symbols pass through.
        self.assertEqual(3003, reparsed[Keyword("audit/id")])
        self.assertEqual("S-STRING", reparsed["stock/id"])
        self.assertIsInstance(
            next(k for k in reparsed if k == "stock/id"), str)
        self.assertEqual("ACME", reparsed[Symbol("supplier")])
        self.assertIsInstance(
            next(k for k in reparsed if isinstance(k, Symbol)), Symbol)

        # Canonical textual fragments preserve each actual name/type.
        self.assertIn(":_/id 2002", out)
        self.assertIn(":audit/id 3003", out)
        self.assertIn('"stock/id" "S-STRING"', out)
        self.assertIn('supplier "ACME"', out)

    def test_unlicensed_nested_map_does_not_borrow_namespace(self):
        out = dumps(self.ledger, namespace_shorthand=self.stock_table)
        # The value map under :detail has its own :id but no stock license;
        # it is written as a full {:id ...} and never wrapped in #:stock.
        self.assertEqual(1, out.count("#:stock{"))
        self.assertIn(':_/detail {:id "nested"}', out)
        nested = dict(loads(out)[Keyword("detail")])
        self.assertEqual("nested", nested[Keyword("id")])
        self.assertNotIn(Keyword("stock/id"), nested)

        # A nested map with only an unnamespaced :id inside a licensed
        # outer map is likewise left completely full.
        outer = ImmutableDict(
            [(Keyword("stock/k%02d" % i), i) for i in range(20)] +
            [(Keyword("inner"), ImmutableDict([(Keyword("id"), 2)]))])
        outer_out = dumps(outer, namespace_shorthand=self.stock_table)
        self.assertEqual(1, outer_out.count("#:stock{"))
        self.assertIn("{:id 2}", outer_out)
        self.assertEqual(outer, loads(outer_out))

    def test_shorthand_roundtrips_inside_arrays_lists_and_sets(self):
        containers = (
            [self.ledger],
            (self.ledger,),
            ImmutableList([self.ledger]),
            frozenset([self.ledger, Keyword("other")]),
        )
        for container in containers:
            out = dumps(container, namespace_shorthand=self.stock_table)
            self.assertIn("#:stock{", out)
            self.assertEqual(container, loads(out), out)

        # The licensed map can itself be a map key inside another map.
        keyed = ImmutableDict([(self.ledger, "row")])
        out = dumps(keyed, namespace_shorthand=self.stock_table)
        self.assertIn("#:stock{", out)
        self.assertEqual(keyed, loads(out))

    def test_selector_uses_utf8_bytes_and_approval_order_ties(self):
        self.assertEqual("aa", choose_shortest(["aa", "bb"]))
        # "é" is 2 UTF-8 bytes, same as "ab"; approval order keeps first.
        self.assertEqual("é", choose_shortest(["é", "ab"]))
        # "é" is 2 bytes while "a" is 1, so the ASCII candidate wins.
        self.assertEqual("a", choose_shortest(["é", "a"]))
        self.assertEqual("x", choose_shortest(["long-candidate", "x"],
                                              full="zz"))
        self.assertIsNone(choose_shortest([]))

    def test_approval_order_breaks_equal_length_namespace_candidates(self):
        data = ImmutableDict(
            [(Keyword("stock/a%02d" % i), i) for i in range(4)] +
            [(Keyword("audit/b%02d" % i), i) for i in range(4)])
        stock_only = NamespaceShorthandTable([
            NamespaceShorthand(namespace="stock")])
        audit_only = NamespaceShorthandTable([
            NamespaceShorthand(namespace="audit")])
        stock_out = dumps(data, namespace_shorthand=stock_only)
        audit_out = dumps(data, namespace_shorthand=audit_only)
        self.assertEqual(len(stock_out.encode("utf-8")),
                         len(audit_out.encode("utf-8")))
        self.assertLess(len(stock_out.encode("utf-8")),
                        len(dumps(data).encode("utf-8")))
        self.assertEqual(data, loads(stock_out))
        self.assertEqual(data, loads(audit_out))

        stock_first = NamespaceShorthandTable([
            NamespaceShorthand(namespace="stock"),
            NamespaceShorthand(namespace="audit")])
        audit_first = NamespaceShorthandTable([
            NamespaceShorthand(namespace="audit"),
            NamespaceShorthand(namespace="stock")])
        self.assertEqual(stock_out,
                         dumps(data, namespace_shorthand=stock_first))
        self.assertEqual(audit_out,
                         dumps(data, namespace_shorthand=audit_first))

    def test_unsafe_candidate_losing_a_key_preserves_full_spelling(self):
        entry = ImmutableDict([
            (Keyword("stock/id"), 1),
            (Keyword("id"), 2)])
        # Naive abbreviation writes two literal :id keys; under #:stock the
        # reader collapses them into one :stock/id, losing the bare :id.
        unsafe = '#:stock{:id 1 :id 2}'
        table = NamespaceShorthandTable([
            NamespaceShorthand(namespace="stock", map=entry,
                               candidates=[unsafe])])
        out = dumps(entry, namespace_shorthand=table)
        self.assertEqual(dumps(entry), out)
        self.assertEqual(entry, loads(out))

    def test_table_identity_and_equality_permission(self):
        table = NamespaceShorthandTable()
        table.permit(namespace="stock", map=self.ledger)
        # The exact object is licensed.
        self.assertEqual(self.TAGGED_LEDGER,
                         dumps(self.ledger, namespace_shorthand=table))
        # An equal-but-distinct map is licensed via equality matching.
        equal_copy = ImmutableDict(list(self.ledger.items()))
        self.assertEqual(self.TAGGED_LEDGER,
                         dumps(equal_copy, namespace_shorthand=table))
        # A different map is not.
        other = ImmutableDict([(Keyword("stock/id"), 9)])
        self.assertEqual(dumps(other),
                         dumps(other, namespace_shorthand=table))

    def test_string_and_alias_table_arguments(self):
        self.assertEqual(self.TAGGED_LEDGER,
                         dumps(self.ledger, namespace_shorthand="stock"))
        self.assertEqual(self.TAGGED_LEDGER,
                         dumps(self.ledger, shorthand_table=self.stock_table))
        self.assertEqual(self.TAGGED_LEDGER,
                         dumps(self.ledger,
                               namespace_shorthand={"stock": None}))
        self.assertEqual(self.TAGGED_LEDGER,
                         dumps_with_shorthand(self.ledger, self.stock_table))
        with self.assertRaises(TypeError):
            dumps(self.ledger, an_unrecognized_option=1)

    def test_auto_boolean_mode_derives_candidates_from_keys(self):
        # Passing True / "auto" opts into per-map namespace detection; the
        # byte-shortest safe candidate is still chosen and everything
        # round-trips. Default dumps (no argument) remain unchanged.
        for spec in (True, "auto", NamespaceShorthandTable(auto=True)):
            out = dumps(self.ledger, namespace_shorthand=spec)
            self.assertEqual(self.TAGGED_LEDGER, out, spec)
            self.assertEqual(self.ledger, loads(out))

        # A map without namespaced keys is left fully written in auto mode.
        plain = ImmutableDict([(Keyword("a"), 1), ("b", 2)])
        self.assertEqual(dumps(plain),
                         dumps(plain, namespace_shorthand=True))

    def test_namespace_shorthand_module_reexports_api(self):
        from edn_format import namespace_shorthand as ns_mod
        self.assertIs(ns_mod.NamespaceShorthandTable, NamespaceShorthandTable)
        self.assertIs(ns_mod.choose_shortest, choose_shortest)
        self.assertEqual(
            self.TAGGED_LEDGER,
            ns_mod.dumps_with_shorthand(self.ledger, self.stock_table))

    def test_indent_and_sort_with_shorthand(self):
        indented = dumps(self.ledger, namespace_shorthand=self.stock_table,
                         indent=2)
        self.assertTrue(indented.startswith("#:stock{\n"))
        self.assertEqual(self.ledger, loads(indented))
        self.assertIn("\n  :id 1001\n", indented)
        self.assertIn("\n  :_/id 2002\n", indented)

        sorted_out = dumps(self.ledger, namespace_shorthand=self.stock_table,
                           sort_keys=True)
        self.assertEqual(self.ledger, loads(sorted_out))
        # Sorting orders by the rendered key text; the tag still applies.
        self.assertTrue(sorted_out.startswith("#:stock{:"))


if __name__ == "__main__":
    unittest.main()
