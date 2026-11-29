from unittest import TestCase

import dirtyjson
from dirtyjson.compat import unichr

ESCAPED_LIMIT = "\\u984D"  # escaped form of the U+984D bare key
LIMIT = unichr(0x984D)


class TestVersionedKeys(TestCase):
    def loads(self, s, **kwargs):
        return dirtyjson.loads(s, versioned_keys=True, **kwargs)

    # --------------------------------------------------------------
    # The worked example from the specification
    # --------------------------------------------------------------
    def test_spec_example(self):
        doc = (
            "{feeds:[{" + ESCAPED_LIMIT + ":10},"
            "{format:'v2'," + LIMIT + ":20,format:'v1'}],"
            "format:'v1',format:'v2'}"
        )
        data = self.loads(doc)
        first, second = data["feeds"]

        self.assertEqual(first["limit"], 10)
        self.assertEqual(first.original_key("limit"), ESCAPED_LIMIT)
        self.assertNotIn(LIMIT, first)

        self.assertEqual(second[LIMIT], 20)
        self.assertEqual(second.original_key(LIMIT), LIMIT)
        self.assertNotIn("limit", second)

        # format never becomes an ordinary member
        self.assertNotIn("format", data)
        self.assertNotIn("format", second)

    def test_spec_collision_points_at_both_entries(self):
        doc = "{feeds:[{" + ESCAPED_LIMIT + ":10,'limit':11}],format:'v2'}"
        with self.assertRaises(dirtyjson.Error) as cm:
            self.loads(doc)
        message = str(cm.exception)
        self.assertIn(ESCAPED_LIMIT, message)
        self.assertIn("'limit'", message)
        # Both entries report their starting line/column.
        self.assertIn("(line 1 column 10)", message)
        self.assertIn("(line 1 column 20)", message)

    # --------------------------------------------------------------
    # Version selection and inheritance
    # --------------------------------------------------------------
    def test_default_version_is_v1(self):
        data = self.loads("{" + LIMIT + ":1}")
        self.assertEqual(data[LIMIT], 1)
        self.assertNotIn("limit", data)

    def test_last_format_wins(self):
        # v2 then v1 -> final v1, so an escaped key is rejected.
        with self.assertRaises(dirtyjson.Error):
            self.loads("{format:'v2',format:'v1'," + ESCAPED_LIMIT + ":1}")
        # v2 then v1 with a literal U+984D key is accepted and stays as-is.
        data = self.loads("{format:'v2',format:'v1'," + LIMIT + ":1}")
        self.assertEqual(data[LIMIT], 1)

    def test_inheritance_through_arrays_and_objects(self):
        doc = (
            "{format:'v2', group:[{"
            "a\\u0062:1, nested:{format:'v1', ab:2}}]}"
        )
        data = self.loads(doc)
        outer = data["group"][0]
        self.assertEqual(outer["ab"], 1)
        self.assertEqual(outer.original_key("ab"), "a\\u0062")
        self.assertEqual(outer["nested"]["ab"], 2)

    def test_nested_format_does_not_leak_to_siblings(self):
        doc = "{a:{format:'v2',\\u0061:1}, b:{\\u0062:2}}"
        with self.assertRaises(dirtyjson.Error):
            self.loads(doc)

    def test_array_root_defaults_to_v1(self):
        data = self.loads("[{x:1}, {y:{z:2}}]")
        self.assertEqual(data[0]["x"], 1)
        self.assertEqual(data[1]["y"]["z"], 2)

    # --------------------------------------------------------------
    # Key grammar
    # --------------------------------------------------------------
    def test_v2_escapes_decode_to_key(self):
        data = self.loads("{format:'v2',\\u0061\\u0062:7}")
        self.assertEqual(data["ab"], 7)
        self.assertEqual(data.original_key("ab"), "\\u0061\\u0062")

    def test_v2_decoded_grammar_is_enforced(self):
        # $ is not an allowed character, even when produced by an escape.
        with self.assertRaises(dirtyjson.Error):
            self.loads("{format:'v2',a\\u0024:1}")
        # A digit cannot be the first decoded character.
        with self.assertRaises(dirtyjson.Error):
            self.loads("{format:'v2',\\u0030a:1}")

    def test_v1_rejects_escaped_bare_keys(self):
        with self.assertRaises(dirtyjson.Error):
            self.loads("{format:'v1'," + ESCAPED_LIMIT + ":1}")

    def test_allowed_first_and_following_characters(self):
        data = self.loads("{_a:1, A1:2, _:3}")
        self.assertEqual(dict(data), {"_a": 1, "A1": 2, "_": 3})

    def test_loose_legacy_characters_are_rejected(self):
        for doc in ("{a$:1}", "{$a:1}", "{a-b:1}"):
            with self.assertRaises(dirtyjson.Error):
                self.loads(doc)

    def test_quoted_keys_ignore_bare_key_grammar(self):
        data = self.loads("{'1x':3, format:'v1'}")
        self.assertEqual(data["1x"], 3)

    def test_v2_quoted_limit_is_unified(self):
        data = self.loads("{format:'v2','" + LIMIT + "':4}")
        self.assertEqual(data["limit"], 4)

    # --------------------------------------------------------------
    # Collisions
    # --------------------------------------------------------------
    def test_duplicate_final_key_is_rejected(self):
        with self.assertRaises(dirtyjson.Error):
            self.loads("{a:1,a:2}")

    def test_limit_forms_collide_under_v2(self):
        with self.assertRaises(dirtyjson.Error) as cm:
            self.loads("{format:'v2'," + LIMIT + ":1," + ESCAPED_LIMIT + ":2}")
        message = str(cm.exception)
        self.assertIn("'limit'", message)
        self.assertIn(LIMIT, message)
        self.assertIn(ESCAPED_LIMIT, message)

    def test_multiformat_is_not_a_collision(self):
        data = self.loads("{format:'v1',format:'v2'," + ESCAPED_LIMIT + ":1}")
        self.assertEqual(data["limit"], 1)

    # --------------------------------------------------------------
    # format value validation
    # --------------------------------------------------------------
    def test_format_must_be_v1_or_v2_string(self):
        for doc in ("{format:1,a:1}", "{format:true,a:1}",
                    "{format:null,a:1}", "{format:'v1x',a:1}"):
            with self.assertRaises(dirtyjson.Error):
                self.loads(doc)

    # --------------------------------------------------------------
    # Attributes and original spelling
    # --------------------------------------------------------------
    def test_attributes_and_original_key(self):
        data = self.loads("{\n  foo:42\n}")
        position = data.attributes("foo")
        self.assertEqual((position.key.line, position.key.column), (2, 3))
        self.assertEqual((position.value.line, position.value.column), (2, 7))
        self.assertEqual(data.original_key("foo"), "foo")

    def test_original_key_keeps_quotes(self):
        data = self.loads("{'abc':1, def:2}")
        self.assertEqual(data.original_key("abc"), "'abc'")
        self.assertEqual(data.original_key("def"), "def")

    # --------------------------------------------------------------
    # Callback contract
    # --------------------------------------------------------------
    def test_callbacks_fire_once_in_order(self):
        calls = []
        self.loads(
            "{x:1, y:2.5, z:true, w:[3, null]}",
            parse_int=lambda value: calls.append(("i", value)) or int(value),
            parse_float=lambda value: calls.append(("f", value)) or float(value),
            parse_constant=lambda value: calls.append(("c", value)),
        )
        self.assertEqual(
            calls,
            [("i", 1), ("f", "2.5"), ("c", "true"),
             ("i", 3), ("c", "null")],
        )

    def test_no_callbacks_on_rejection(self):
        bad_docs = (
            "{a:1,a:2}",
            "{format:'v3',a:1}",
            "{format:'v2',1abc:1}",
            "{format:'v1'," + ESCAPED_LIMIT + ":1}",
            "{a:1,",
        )
        for doc in bad_docs:
            fired = []
            with self.assertRaises(dirtyjson.Error):
                self.loads(
                    doc,
                    parse_int=lambda value: fired.append(value) or int(value),
                    parse_float=lambda value: fired.append(value) or float(value),
                    parse_constant=lambda value: fired.append(value),
                )
            self.assertEqual(fired, [], doc)

    # --------------------------------------------------------------
    # Backwards compatibility and the load() entry point
    # --------------------------------------------------------------
    def test_legacy_behavior_unchanged_when_disabled(self):
        data = dirtyjson.loads("{a$:1, 1abc:2}")
        self.assertEqual(dict(data), {"a$": 1, "1abc": 2})

    def test_load_matches_loads(self):
        from dirtyjson.compat import StringIO
        fp = StringIO("{format:'v2'," + ESCAPED_LIMIT + ":9}")
        data = dirtyjson.load(fp, versioned_keys=True)
        self.assertEqual(data["limit"], 9)
        self.assertEqual(data.original_key("limit"), ESCAPED_LIMIT)
