import unittest

from conllu import parse, parse_tree, projectivize, restore
from conllu.models import Token, TokenList
from conllu.projective import Edge, HeadChange, is_projective, non_projective_edges

SIX_WORDS = """\
# sent_id = six
# text = a b c d e f
1\ta\ta\tX\t_\t_\t6\tdep\t_\t_
2\tb\tb\tX\t_\t_\t1\tdep\t_\t_
3\tc\tc\tX\t_\t_\t1\tdep\t_\t_
4\td\td\tX\t_\t_\t2\tdep\t_\t_
5\te\te\tX\t_\t_\t1\tdep\t_\t_
6\tf\tf\tX\t_\t_\t0\troot\t_\t_
"""


def heads(sentence):
    return [token["head"] for token in sentence if isinstance(token.get("id"), int)]


def with_heads(values):
    return TokenList([
        Token({"id": index, "form": str(index), "lemma": str(index), "upos": "X",
               "xpos": "_", "feats": None, "head": head, "deprel": "dep",
               "deps": None, "misc": None})
        for index, head in enumerate(values, start=1)
    ])


class TestProjectivize(unittest.TestCase):
    def setUp(self):
        self.sentence = parse(SIX_WORDS)[0]

    def test_original_sentence_is_not_changed(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        self.assertTrue(result.ok)
        self.assertEqual(heads(self.sentence), [6, 1, 1, 2, 1, 0])
        self.assertEqual(heads(result.training), [6, 1, 1, 1, 1, 0])

    def test_only_approved_ancestors_are_used(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        self.assertEqual(result.changes, (HeadChange(4, 2, 1),))
        self.assertNotIn(3, [change.dependent for change in result.changes])

    def test_approvals_do_not_require_every_edge_to_be_used(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        self.assertEqual(len(result.changes), 1)

    def test_unapproved_heads_stay_in_place(self):
        result = projectivize(self.sentence, {4: [1]})
        self.assertTrue(result.ok)
        self.assertEqual(heads(result.training)[2], 1)

    def test_without_approval_for_word_4_is_blocked(self):
        result = projectivize(self.sentence, {3: [6]})
        self.assertFalse(result.ok)
        self.assertIsNone(result.training)
        self.assertEqual(heads(result.sentence), [6, 1, 1, 2, 1, 0])
        self.assertEqual(result.blocking_edges, (Edge(3, 1), Edge(4, 2)))

    def test_blocked_result_still_serializes_original(self):
        result = projectivize(self.sentence, {3: [6]})
        reparsed = parse(result.serialize())[0]
        self.assertEqual(heads(reparsed), [6, 1, 1, 2, 1, 0])

    def test_lexicographic_tie_break(self):
        tie = TokenList([
            Token({"id": 1, "form": "1", "lemma": "1", "upos": "X", "xpos": "_",
                   "feats": None, "head": 0, "deprel": "root", "deps": None, "misc": None}),
            Token({"id": 2, "form": "2", "lemma": "2", "upos": "X", "xpos": "_",
                   "feats": None, "head": 1, "deprel": "dep", "deps": None, "misc": None}),
            Token({"id": 3, "form": "3", "lemma": "3", "upos": "X", "xpos": "_",
                   "feats": None, "head": 2, "deprel": "dep", "deps": None, "misc": None}),
            Token({"id": 4, "form": "4", "lemma": "4", "upos": "X", "xpos": "_",
                   "feats": None, "head": 2, "deprel": "dep", "deps": None, "misc": None}),
            Token({"id": 5, "form": "5", "lemma": "5", "upos": "X", "xpos": "_",
                   "feats": None, "head": 3, "deprel": "dep", "deps": None, "misc": None}),
        ])
        result = projectivize(tie, {5: [1, 2]})
        self.assertTrue(result.ok)
        self.assertEqual(heads(result.training), [0, 1, 2, 2, 2])

    def test_lift_tie_break_prefers_smaller_total_lift(self):
        tree = with_heads([0, 1, 2, 2, 3])
        result = projectivize(tree, {5: [1, 2]})
        self.assertTrue(result.ok)
        self.assertEqual(result.changes, (HeadChange(5, 3, 2),))

    def test_already_projective_sentence_is_copied(self):
        original = parse("1\ta\ta\tX\t_\t_\t0\troot\t_\t_\n2\tb\tb\tX\t_\t_\t1\tdep\t_\t_\n")[0]
        result = projectivize(original, {2: [0]})
        self.assertTrue(result.ok)
        self.assertEqual(result.changes, ())
        self.assertEqual(heads(result.training), [0, 1])

    def test_range_and_empty_nodes_are_preserved(self):
        data = """\
1-2\tab\t_\t_\t_\t_\t_\t_\t_\t_
1\ta\ta\tX\t_\t_\t3\tdep\t_\t_
2\tb\tb\tX\t_\t_\t3\tdep\t_\t_
3\tc\tc\tX\t_\t_\t0\troot\t_\t_
3.1\t_\t_\t_\t_\t_\t_\t_\t3:dep\t_
"""
        original = parse(data)[0]
        result = projectivize(original, None)
        self.assertTrue(result.ok)
        self.assertEqual(result.training.serialize(), original.serialize())

    def test_restore_round_trip_from_serialized_copy(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        reopened = parse(result.training.serialize())[0]
        restored = restore(reopened, result.record)
        self.assertEqual(heads(restored), [6, 1, 1, 2, 1, 0])
        self.assertEqual(restored.serialize(), self.sentence.serialize())

    def test_result_restore_uses_original_heads(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        restored = result.restore(parse(result.training.serialize())[0])
        self.assertEqual(heads(restored), [6, 1, 1, 2, 1, 0])

    def test_record_contains_all_original_heads(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        self.assertEqual(dict(result.record), {1: 6, 2: 1, 3: 1, 4: 2, 5: 1, 6: 0})

    def test_training_copy_reopens_with_regular_parser(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        reopened = parse(result.training.serialize())[0]
        self.assertEqual(heads(reopened), [6, 1, 1, 1, 1, 0])
        self.assertEqual(reopened.metadata["sent_id"], "six")
        self.assertTrue(is_projective(reopened))

    def test_training_copy_can_be_built_into_tree(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        trees = parse_tree(result.training.serialize())
        self.assertEqual(len(trees), 1)
        self.assertEqual(trees[0].token["id"], 6)

    def test_non_projective_edges(self):
        self.assertEqual(non_projective_edges(self.sentence), (Edge(3, 1), Edge(4, 2)))

    def test_old_parser_still_reads_original(self):
        self.assertEqual(heads(parse(SIX_WORDS)[0]), [6, 1, 1, 2, 1, 0])

    def test_plain_mapping_record(self):
        result = projectivize(self.sentence, {3: [6], 4: [1]})
        restored = restore(result.training, {4: 2})
        self.assertEqual(heads(restored), [6, 1, 1, 2, 1, 0])

    def test_rejects_non_ancestor_approvals(self):
        result = projectivize(self.sentence, {4: [5]})
        self.assertFalse(result.ok)

    def test_root_is_never_reattached(self):
        result = projectivize(self.sentence, {6: [1]})
        self.assertFalse(result.ok)
        self.assertEqual(result.training, None)

    def test_sentence_methods(self):
        result = self.sentence.projectivize({3: [6], 4: [1]})
        self.assertTrue(result.ok)
        self.assertEqual(self.sentence.is_projective(), False)
        self.assertEqual(result.training.is_projective(), True)


if __name__ == "__main__":
    unittest.main()
