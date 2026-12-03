# -*- coding: utf-8 -*-
"""Tests for the shift-handover check-and-rewrite pass (GSB1109-PERSONAL-59412).

The oracle is the repository's own parsedatetime Collector
(``Calendar.nlp``), so these tests pin both the optimization behavior and the
real date/grouping semantics described in the task.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from shift_handover import Collector, load_table, solve_table
from shift_handover.model import HandoverTableError, build_table
from shift_handover.rewrite import assemble
from shift_handover.solver import evaluate_assignment

REPO_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_TABLE = REPO_ROOT / "handover_tables" / "GSB1109-PERSONAL-59412.json"
MERGE_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "handover_phrase_merge.json"
BLOCKED_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "handover_blocked.json"

OLD_ANCHOR = "2026-05-04T12:00:00"
NEW_SHIFT_1 = "2026-05-05T12:00:00"


def _assignment(report, assignment_id):
    for item in report["cost_comparison"]:
        if item["assignment_id"] == assignment_id:
            return item
    raise KeyError(assignment_id)


class TestCanonicalTwoShiftPassphrase(unittest.TestCase):
    """The exact worked case from the task statement."""

    @classmethod
    def setUpClass(cls):
        cls.report = solve_table(str(CANONICAL_TABLE))

    def test_table_loads_and_has_two_copies_of_one_passphrase(self):
        table = load_table(str(CANONICAL_TABLE))
        self.assertEqual(len(table.notes), 2)
        members = table.passphrase_members("P-tomorrow-shift")
        self.assertEqual([member.id for member in members],
                         ["shift-1#tomorrow", "shift-2#tomorrow"])
        self.assertEqual({member.text for member in members}, {"tomorrow"})

    def test_unique_legal_plan_rewrites_both_to_explicit_date(self):
        report = self.report
        self.assertEqual(report["status"], "solved")
        self.assertEqual(report["summary"]["assignment_count"], 9)
        self.assertEqual(report["summary"]["legal_assignment_count"], 1)

        best = report["best_assignment"]
        self.assertEqual(best["assignment_id"], "A0008")
        self.assertEqual(
            best["choices"],
            {
                "shift-1#tomorrow": "May 5, 2026",
                "shift-2#tomorrow": "May 5, 2026",
            },
        )
        self.assertEqual(best["total_cost"], 10)

        rewritten = {note["note_id"]: note["rewritten"] for note in report["notes"]}
        self.assertEqual(rewritten["shift-1"], "May 5, 2026 at 8am")
        self.assertEqual(rewritten["shift-2"], "May 5, 2026 at 9am")

    def test_reread_reproduces_may_fifth_eight_and_nine(self):
        notes = {note["note_id"]: note for note in self.report["notes"]}
        first = notes["shift-1"]
        second = notes["shift-2"]

        self.assertEqual([g["resolved"] for g in first["original_groups"]],
                         ["2026-05-05 08:00"])
        self.assertEqual([g["resolved"] for g in first["rewritten_groups"]],
                         ["2026-05-05 08:00"])
        self.assertTrue(first["correspondence"][0]["date_ok"])
        self.assertTrue(first["correspondence"][0]["grouping_ok"])

        self.assertEqual([g["resolved"] for g in second["original_groups"]],
                         ["2026-05-05 09:00"])
        self.assertEqual([g["resolved"] for g in second["rewritten_groups"]],
                         ["2026-05-05 09:00"])
        self.assertTrue(second["correspondence"][0]["date_ok"])
        self.assertTrue(second["correspondence"][0]["grouping_ok"])

    def test_position_mapping_moves_tomorrow_span_to_explicit_span(self):
        notes = {note["note_id"]: note for note in self.report["notes"]}
        edit = notes["shift-1"]["position_map"]["edits"][0]
        self.assertEqual(edit["old_span"], [0, 8])
        self.assertEqual(edit["old_text"], "tomorrow")
        self.assertEqual(edit["new_span"], [0, 11])
        self.assertEqual(edit["new_text"], "May 5, 2026")
        self.assertEqual(edit["cost"], 5)

        note = load_table(str(CANONICAL_TABLE)).note("shift-1")
        rewrite = assemble(note, {"shift-1#tomorrow": "May 5, 2026"})
        self.assertEqual(rewrite.text, "May 5, 2026 at 8am")
        self.assertEqual(rewrite.map_old_span((0, 8)), (0, 11))
        self.assertEqual(rewrite.map_old_position(15), 18)
        self.assertEqual(rewrite.map_new_span((0, 18)), (0, 15))

    def test_cheap_split_passphrase_plan_is_rejected(self):
        split = _assignment(self.report, "A0003")
        self.assertEqual(
            split["choices"],
            {"shift-1#tomorrow": "today", "shift-2#tomorrow": "tomorrow"},
        )
        self.assertEqual(split["total_cost"], 1)
        self.assertFalse(split["legal"])
        codes = {reason["code"] for reason in split["reasons"]}
        self.assertIn("passphrase_writing_mismatch", codes)
        # The note-local dates would actually be fine; the signed copy rule is
        # the only blocker -- that is the "looks cheaper but breaks the same
        # passphrase" trap from the task statement.
        self.assertEqual(
            {code for code in codes if code != "passphrase_writing_mismatch"},
            set(),
        )

        naive = self.report["naive_independent_plan"]
        self.assertEqual(
            naive["choices"],
            {"shift-1#tomorrow": "today", "shift-2#tomorrow": "tomorrow"},
        )
        self.assertEqual(naive["total_cost"], 1)
        self.assertFalse(naive["legal"])
        self.assertIn(
            "passphrase_writing_mismatch",
            {reason["code"] for reason in naive["evaluation"]["reasons"]},
        )

    def test_both_today_fails_second_shift_date(self):
        both_today = _assignment(self.report, "A0004")
        self.assertFalse(both_today["legal"])
        codes = [reason["code"] for reason in both_today["reasons"]]
        self.assertIn("date_mismatch", codes)
        date_reasons = [r for r in both_today["reasons"] if r["code"] == "date_mismatch"]
        self.assertTrue(any(r["note_id"] == "shift-2" for r in date_reasons))

    def test_both_keep_tomorrow_fails_first_shift_drift(self):
        keep = _assignment(self.report, "A0000")
        self.assertFalse(keep["legal"])
        date_reasons = [r for r in keep["reasons"] if r["code"] == "date_mismatch"]
        self.assertTrue(any(r["note_id"] == "shift-1" for r in date_reasons))

    def test_report_is_json_serializable(self):
        json.dumps(self.report, ensure_ascii=False)


class TestPhraseAdjacentMergeTrap(unittest.TestCase):
    """Approved phrase next to another time point; nlp fuses fragments."""

    @classmethod
    def setUpClass(cls):
        cls.report = solve_table(str(MERGE_FIXTURE))

    def test_solver_picks_explicit_date_and_keeps_fused_group(self):
        report = self.report
        self.assertEqual(report["status"], "solved")
        best = report["best_assignment"]
        self.assertEqual(best["choices"], {"phrase-merge-1#day-phrase": "May 5, 2026"})
        self.assertEqual(best["total_cost"], 5)

        note = report["notes"][0]
        self.assertEqual(note["rewritten"], "handover May 5, 2026 at 8am 9am")
        self.assertEqual(len(note["original_groups"]), 1)
        self.assertEqual(note["original_groups"][0]["resolved"], "2026-05-05 09:00")
        self.assertEqual(len(note["rewritten_groups"]), 1)
        self.assertEqual(note["rewritten_groups"][0]["resolved"], "2026-05-05 09:00")
        pair = note["correspondence"][0]
        self.assertTrue(pair["date_ok"])
        self.assertTrue(pair["grouping_ok"])

    def test_cheap_phrase_keep_and_word_swap_fail_real_parse(self):
        for assignment_id in ("A0000", "A0001"):
            assignment = _assignment(self.report, assignment_id)
            self.assertFalse(assignment["legal"], assignment_id)
            self.assertIn(
                "date_mismatch",
                {reason["code"] for reason in assignment["reasons"]},
            )


class TestBlockedReportsStuckPassphraseAndOriginal(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.report = solve_table(str(BLOCKED_FIXTURE))

    def test_status_blocked_without_any_legal_assignment(self):
        report = self.report
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["summary"]["legal_assignment_count"], 0)
        self.assertIsNone(report["best_assignment"])

    def test_blocker_names_actual_passphrase_and_both_originals(self):
        passphrase_blockers = [
            blocker for blocker in self.report["blockers"]
            if blocker.get("kind") == "passphrase"
        ]
        self.assertEqual(len(passphrase_blockers), 1)
        blocker = passphrase_blockers[0]
        self.assertEqual(blocker["passphrase_id"], "P-stuck")
        self.assertEqual(blocker["actual_passphrase"], "tomorrow")
        originals = {copy["note_original"] for copy in blocker["copies"]}
        self.assertIn("tomorrow 8am and 9am", originals)
        self.assertIn("tomorrow at 10am", originals)
        note_ids = {copy["note_id"] for copy in blocker["copies"]}
        self.assertEqual(note_ids, {"block-1", "block-2"})

    def test_root_cause_is_the_untouchable_bare_time_group(self):
        explicit_both = _assignment(self.report, "A0008")
        self.assertFalse(explicit_both["legal"])
        reasons = [r for r in explicit_both["reasons"] if r["code"] == "date_mismatch"]
        matching = [reason for reason in reasons if reason["note_id"] == "block-1" and reason["index"] == 1 and reason["expected"] == "2026-05-04 09:00" and reason["actual"] == "2026-05-05 09:00"]
        self.assertTrue(matching, reasons)

    def test_cli_returns_exit_code_three_for_blocked(self):
        result = subprocess.run(
            [sys.executable, "-m", "shift_handover", str(BLOCKED_FIXTURE),
             "--no-markdown", "--quiet", "--out",
             str(Path(tempfile.mkdtemp()) / "blocked.json")],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 3, result.stderr)


class TestRealGroupingDetection(unittest.TestCase):
    """Directly exercise the Calendar.nlp grouping merge/split guards."""

    def test_collector_fuses_adjacent_time_points_without_separator(self):
        collector = Collector()
        anchor = __import__("datetime").datetime(2026, 5, 4, 12, 0, 0)
        fused = collector.groups("tomorrow 8am 9am", anchor)
        self.assertEqual(len(fused), 1)
        self.assertEqual(fused[0].value.hour, 9)
        split = collector.groups("tomorrow 8am and 9am", anchor)
        self.assertEqual(len(split), 2)

    def test_rewrite_that_merges_two_groups_is_rejected(self):
        table = build_table(
            {
                "schema": "shift-handover/v1",
                "notes": [
                    {
                        "id": "merge-whole-note",
                        "original": "tomorrow 8am and 9am",
                        "old_anchor": OLD_ANCHOR,
                        "new_anchor": OLD_ANCHOR,
                        "occurrences": [
                            {
                                "id": "merge-whole-note#whole",
                                "span": [0, len("tomorrow 8am and 9am")],
                                "text": "tomorrow 8am and 9am",
                                "candidates": [
                                    {"text": "tomorrow 8am and 9am", "cost": 0},
                                    {"text": "tomorrow 8am 9am", "cost": 1},
                                ],
                            }
                        ],
                    }
                ],
            }
        )
        collector = Collector()
        merged_choice = evaluate_assignment(
            table,
            {"merge-whole-note#whole": "tomorrow 8am 9am"},
            collector,
        )
        self.assertFalse(merged_choice["legal"])
        codes = {reason["code"] for reason in merged_choice["reasons"]}
        self.assertIn("grouping_merged", codes)

        kept = evaluate_assignment(
            table,
            {"merge-whole-note#whole": "tomorrow 8am and 9am"},
            collector,
        )
        self.assertTrue(kept["legal"])

    def test_rewrite_that_splits_into_extra_groups_is_rejected(self):
        table = build_table(
            {
                "schema": "shift-handover/v1",
                "notes": [
                    {
                        "id": "split-trap",
                        "original": "tomorrow at 8am 9am",
                        "old_anchor": OLD_ANCHOR,
                        "new_anchor": NEW_SHIFT_1,
                        "occurrences": [
                            {
                                "id": "split-trap#tomorrow",
                                "span": [0, 8],
                                "text": "tomorrow",
                                "candidates": [
                                    {"text": "tomorrow", "cost": 0},
                                    {"text": "today", "cost": 1},
                                    {"text": "May 5 at", "cost": 2},
                                ],
                            }
                        ],
                    }
                ],
            }
        )
        collector = Collector()
        trap = evaluate_assignment(
            table, {"split-trap#tomorrow": "May 5 at"}, collector
        )
        self.assertFalse(trap["legal"])
        codes = {reason["code"] for reason in trap["reasons"]}
        self.assertTrue(
            codes & {"grouping_extra", "grouping_merged", "grouping_span_mismatch"},
            codes,
        )

        cheap_keep_grouping = evaluate_assignment(
            table, {"split-trap#tomorrow": "today"}, collector
        )
        self.assertTrue(cheap_keep_grouping["legal"], cheap_keep_grouping["reasons"])


class TestTableValidation(unittest.TestCase):

    def test_span_must_match_declared_text(self):
        with self.assertRaises(HandoverTableError):
            build_table(
                {
                    "schema": "shift-handover/v1",
                    "notes": [
                        {
                            "id": "bad",
                            "original": "tomorrow at 8am",
                            "old_anchor": OLD_ANCHOR,
                            "new_anchor": NEW_SHIFT_1,
                            "occurrences": [
                                {
                                    "id": "bad#x",
                                    "span": [0, 5],
                                    "text": "today",
                                    "candidates": [{"text": "today", "cost": 1}],
                                }
                            ],
                        }
                    ],
                }
            )

    def test_overlapping_spans_rejected(self):
        with self.assertRaises(HandoverTableError):
            build_table(
                {
                    "schema": "shift-handover/v1",
                    "notes": [
                        {
                            "id": "overlap",
                            "original": "tomorrow at 8am",
                            "old_anchor": OLD_ANCHOR,
                            "new_anchor": NEW_SHIFT_1,
                            "occurrences": [
                                {
                                    "id": "overlap#a",
                                    "span": [0, 8],
                                    "text": "tomorrow",
                                    "candidates": [{"text": "today", "cost": 1}],
                                },
                                {
                                    "id": "overlap#b",
                                    "span": [6, 10],
                                    "text": "rrow",
                                    "candidates": [{"text": "x", "cost": 1}],
                                },
                            ],
                        }
                    ],
                }
            )


if __name__ == "__main__":
    unittest.main()
