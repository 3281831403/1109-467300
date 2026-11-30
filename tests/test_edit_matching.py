# -*- coding: utf-8 -*-
from __future__ import absolute_import, unicode_literals

import pytest

import dawg_python
from dawg_python import EditCostTable, EditOp, Match, best_matches
from dawg_python.editmatching import MATCH, INSERT, DELETE, REPLACE

from .dawg_builder import make_completion_dawg, make_bytes_dawg
from .utils import data_path


PREFIX = "二号仓"
WAREHOUSE_WORDS = [
    "二号仓A区",
    "二号仓B区",
    "三号仓A区",  # shares the "区" tail but has a different prefix
]


def _warehouse_dawg():
    return make_completion_dawg(WAREHOUSE_WORDS)


class TestCostTable(object):

    def test_single_char_keys_required(self):
        costs = EditCostTable()
        with pytest.raises(ValueError):
            costs.set_insert_cost("AB", 1)
        with pytest.raises(ValueError):
            costs.set_delete_cost("", 1)
        with pytest.raises(ValueError):
            costs.set_substitute_cost("A", "BC", 1)

    def test_negative_cost_rejected(self):
        with pytest.raises(ValueError):
            EditCostTable(insert=-1)
        with pytest.raises(ValueError):
            EditCostTable().set_delete_cost("A", -0.1)

    def test_default_substitute_is_delete_plus_insert(self):
        costs = EditCostTable(insert=2, delete=3)
        assert costs.substitute_cost("A", "B") == 5

    def test_explicit_substitute_wins(self):
        costs = EditCostTable(insert=2, delete=3, substitute=1)
        assert costs.substitute_cost("A", "B") == 1
        costs.set_substitute_cost("A", "B", 4)
        assert costs.substitute_cost("A", "B") == 4
        assert costs.substitute_cost("A", "A") == 0


class TestWarehouseMatching(object):

    def test_tied_inserts_return_both_words(self):
        dawg = _warehouse_dawg()
        matches = dawg.best_matches(
            "二号仓区", EditCostTable(), prefix=PREFIX)

        assert [match.word for match in matches] == [
            "二号仓A区", "二号仓B区"]
        assert {match.cost for match in matches} == {1}

        for match in matches:
            assert len(match.ops) == 2
            insert, match_op = match.ops
            assert insert.kind == INSERT
            assert insert.old is None
            assert insert.new in ("A", "B")
            assert insert.cost == 1
            assert match_op == EditOp.match("区")

    def test_higher_cost_variant_is_dropped(self):
        dawg = _warehouse_dawg()
        costs = EditCostTable()
        costs.set_insert_cost("B", 5)
        matches = best_matches(
            dawg, "二号仓区", costs, prefix=PREFIX)
        assert [match.word for match in matches] == ["二号仓A区"]
        assert matches[0].cost == 1

    def test_approved_prefix_is_frozen(self):
        dawg = _warehouse_dawg()
        matches = best_matches(
            dawg, "二号仓区", EditCostTable(),
            prefix=PREFIX, max_edits=5)

        words = [match.word for match in matches]
        assert words == ["二号仓A区", "二号仓B区"]
        assert all(word.startswith(PREFIX) for word in words)
        assert all(
            all((op.old is None or op.old not in "二号仓")
                and (op.new is None or op.new not in "二号仓")
                for op in match.ops if op.kind != MATCH)
            for match in matches)

    def test_query_without_approved_prefix_matches_nothing(self):
        dawg = _warehouse_dawg()
        assert best_matches(
            dawg, "三号仓区", EditCostTable(), prefix=PREFIX) == []

    def test_cyrillic_letter_is_one_code_point_substitution(self):
        dawg = _warehouse_dawg()
        query = "二号仓А区"  # U+0410 CYRILLIC CAPITAL LETTER A
        assert "А" != "A"
        assert len("А") == 1
        assert len("А".encode("utf8")) == 2

        costs = EditCostTable(insert=10, delete=10)
        costs.set_substitute_cost("А", "A", 2)
        costs.set_substitute_cost("А", "B", 7)

        matches = best_matches(dawg, query, costs, prefix=PREFIX)
        assert len(matches) == 1
        match = matches[0]
        assert match.word == "二号仓A区"
        assert match.cost == 2

        edits = [op for op in match.ops if op.kind == REPLACE]
        assert len(edits) == 1
        assert edits[0].old == "А"
        assert edits[0].new == "A"
        assert edits[0].cost == 2

    def test_four_byte_character_is_one_edit_not_byte_edits(self):
        dawg = make_completion_dawg(["仓😀区"])
        assert len("😀".encode("utf8")) == 4

        costs = EditCostTable(insert=10, delete=10)
        costs.set_substitute_cost("X", "😀", 1)
        matches = best_matches(dawg, "仓X区", costs)

        assert len(matches) == 1
        assert matches[0].word == "仓😀区"
        assert matches[0].cost == 1
        assert [op.kind for op in matches[0].ops] == [
            MATCH, REPLACE, MATCH]


class TestBoundaries(object):

    def test_terminal_mid_query_does_not_swallow_remaining_chars(self):
        dawg = make_completion_dawg(["二号仓A", "二号仓A区"])
        matches = best_matches(
            dawg, "二号仓A区", EditCostTable(), prefix=PREFIX)
        assert [(m.word, m.cost) for m in matches] == [
            ("二号仓A区", 0)]

    def test_multiple_edits_allowed_around_terminal(self):
        dawg = make_completion_dawg(["a", "ab"])
        costs = EditCostTable(substitute=1)
        matches = best_matches(dawg, "ac", costs)

        # "a": delete the trailing c; "ab": replace c with b.
        assert {(m.word, m.cost) for m in matches} == {
            ("a", 1), ("ab", 1)}

    def test_exact_match_costs_zero(self):
        dawg = make_completion_dawg(["ab", "abc"])
        matches = best_matches(dawg, "abc", EditCostTable())
        assert [(m.word, m.cost) for m in matches] == [("abc", 0)]

    def test_max_edits_cutoff(self):
        dawg = make_completion_dawg(["abcdef"])
        assert best_matches(
            dawg, "zzzz", EditCostTable(), max_edits=1) == []

    def test_no_match(self):
        dawg = make_completion_dawg(["abc"])
        # With an edit budget every word is reachable eventually;
        # a tight budget correctly yields nothing.
        assert best_matches(
            dawg, "zzzz", EditCostTable(), max_edits=2) == []

    def test_unbounded_budget_always_reaches_a_word(self):
        dawg = make_completion_dawg(["abc"])
        matches = best_matches(dawg, "zzzz", EditCostTable())
        assert [m.word for m in matches] == ["abc"]
        assert matches[0].cost == 7


class TestSharedTails(object):

    def test_minimized_shared_terminal_keeps_both_words(self):
        dawg = dawg_python.DAWG().load(
            data_path("small", "prediction.dawg"))

        # These two words end at the same minimized terminal node.
        shared_node = dawg.dct.follow_bytes("ДЕРЕВНЯ".encode("utf8"), 0)
        assert shared_node == dawg.dct.follow_bytes(
            "ДЕРЁВНЯ".encode("utf8"), 0)

        costs = EditCostTable(insert=3, delete=3)
        costs.set_substitute_cost("X", "Е", 1)
        costs.set_substitute_cost("X", "Ё", 1)
        matches = best_matches(dawg, "ДЕРXВНЯ", costs)

        assert {m.word for m in matches} == {"ДЕРЕВНЯ", "ДЕРЁВНЯ"}
        assert {m.cost for m in matches} == {1}

    def test_evidence_is_stable_across_runs(self):
        dawg = dawg_python.DAWG().load(
            data_path("small", "prediction.dawg"))
        costs = EditCostTable(insert=3, delete=3)
        costs.set_substitute_cost("X", "Е", 1)
        costs.set_substitute_cost("X", "Ё", 1)
        query = "ДЕРXВНЯ"

        first = best_matches(dawg, query, costs)
        second = best_matches(dawg, query, costs)
        assert first == second

    def test_one_evidence_when_several_sequences_tie(self):
        # "b" can be reached by replace-then-delete or delete-then-replace;
        # the word must appear once with a deterministic evidence sequence.
        dawg = make_completion_dawg(["b"])
        matches = best_matches(
            dawg, "ac", EditCostTable(substitute=1, delete=1, insert=1))
        assert len(matches) == 1
        match = matches[0]
        assert match.word == "b"
        assert match.cost == 2
        assert sorted(op.kind for op in match.ops) == [DELETE, REPLACE]


class TestPayloads(object):

    def _dawg(self):
        return make_bytes_dawg([
            ("二号仓A区", b"001"),
            ("二号仓A区", b"002"),
            ("二号仓B区", b"003"),
        ])

    def test_all_archive_numbers_returned_for_each_match(self):
        dawg = self._dawg()
        results = dawg.best_match_items(
            "二号仓区", EditCostTable(), prefix=PREFIX)

        assert len(results) == 2
        by_word = dict((match.word, payloads)
                       for match, payloads in results)
        assert by_word["二号仓A区"] == [b"001", b"002"]
        assert by_word["二号仓B区"] == [b"003"]
        assert all(match.cost == 1 for match, _ in results)
        assert all(isinstance(match, Match) for match, _ in results)

    def test_payload_separator_is_not_editable(self):
        dawg = self._dawg()
        results = dawg.best_match_items(
            "二号仓区", EditCostTable(), prefix=PREFIX)
        assert {match.word for match, _ in results} == {
            "二号仓A区", "二号仓B区"}


class TestSimilarKeysPreserved(object):

    def test_existing_replacement_behavior_unchanged(self):
        dawg = make_completion_dawg(
            ["ЕМ", "ЁЖ", "ЕЖ", "ЁЖИК"])
        replaces = dawg_python.DAWG.compile_replaces({"Е": "Ё"})
        assert dawg.similar_keys("ЕЖ", replaces) == ["ЕЖ", "ЁЖ"]
        assert dawg.similar_keys("ЕМ", replaces) == ["ЕМ"]
        assert dawg.similar_keys("ЁМ", replaces) == []
