# -*- coding: utf-8 -*-
"""Tests for the GSB1109-PERSONAL-62750 slot review engine.

Run:  .venv/bin/python -m unittest tests.test_slotreview -v
or:   .venv/bin/python tests/test_slotreview.py
"""

import io
import json
import subprocess
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from slotreview import intervals as iv
from slotreview.archive import (
    BASE,
    BOARD2_HI,
    LEFT_HI,
    MIDDLE,
    MR_HI,
    DEFAULT_DTB,
    build_device_fdt,
    canonical_scenario,
    read_device_archive,
    scenario_from_archive,
)
from slotreview.model import (
    Board,
    CertCopy,
    PermissionState,
    Release,
    Request,
    CertificateLedger,
    replay_release_sequence,
)
from slotreview.planner import solve_batch, review_case, review_scenario
from slotreview.report import full_report_dict, render_json


def req(name, allowed, size=0x1000, align=0x1000):
    return Request(name, size, align, allowed)


class TestIntervalAlgebra(unittest.TestCase):
    def test_normalize_merges_overlap_and_adjacency(self):
        merged = iv.normalize([(0x3000, 0x4000), (0x1000, 0x2000),
                               (0x2000, 0x3000), (0x5000, 0x6000)])
        self.assertEqual(merged, [(0x1000, 0x4000), (0x5000, 0x6000)])

    def test_subtract_middle(self):
        pieces = iv.subtract([(0x1000, 0x4000)], [MIDDLE])
        self.assertEqual(pieces, [(0x1000, LEFT_HI), (BOARD2_HI, MR_HI)])

    def test_intersect_sets(self):
        self.assertEqual(
            iv.intersect_sets([(0x1000, 0x4000)], [MIDDLE]),
            [MIDDLE],
        )
        self.assertEqual(
            iv.intersect_sets([(0x1000, LEFT_HI)], [(0x2000, BOARD2_HI)]),
            [],
        )

    def test_aligned_progressions_are_endpoint_arithmetic(self):
        progressions = iv.slot_progressions((BASE, BOARD2_HI), 0x1000, 0x1000)
        self.assertEqual(len(progressions), 1)
        prog = progressions[0]
        self.assertEqual((prog.first, prog.step, prog.count),
                         (0x1000, 0x1000, 2))
        self.assertEqual([prog.start_at(k) for k in range(prog.count)],
                         [0x1000, 0x2000])

    def test_unaligned_window_ceil_first(self):
        progressions = iv.slot_progressions((0x1001, 0x3000), 0x1000, 0x1000)
        self.assertEqual(progressions[0].first, 0x2000)
        self.assertEqual(progressions[0].count, 1)

    def test_64bit_range_counted_without_enumeration(self):
        full64 = (0, 1 << 64)
        progressions = iv.slot_progressions(full64, 0x1000, 0x1000)
        self.assertEqual(progressions[0].count, 1 << 52)
        self.assertEqual(progressions[0].first, 0)
        self.assertEqual(progressions[0].start_at(progressions[0].count - 1),
                         (1 << 64) - 0x1000)

    def test_candidate_starts_combine_allowed_and_free(self):
        cands = iv.candidate_starts([(BASE, LEFT_HI)], [(BASE, BOARD2_HI)],
                                    0x1000, 0x1000)
        self.assertEqual(list(iv.iter_candidates(cands)), [0x1000])


class TestCertificateIdentityAndRelease(unittest.TestCase):
    def test_mr_sequence_middle_release_blocked_by_independent_r(self):
        board = Board(
            board_id="MR",
            domain=(BASE, MR_HI),
            copies=[
                CertCopy("M", (BASE, MR_HI), origin="memreserve"),
                CertCopy("R", MIDDLE, origin="tree"),
            ],
            releases=[
                Release("M", MIDDLE, "withdraw M middle"),
                Release("R", MIDDLE, "withdraw R"),
            ],
        )
        stages = replay_release_sequence(board)
        self.assertEqual(len(stages), 3)

        initial = stages[0]
        self.assertEqual(initial.occupied, [(BASE, MR_HI)])
        self.assertEqual(initial.free, [])

        after_m = stages[1]
        self.assertEqual(
            CertificateLedger.after_releases(board, up_to=1).active_segments("M"),
            [(BASE, LEFT_HI), (BOARD2_HI, MR_HI)],
        )
        # R independently covers the released middle, so union stays full.
        self.assertEqual(after_m.occupied, [(BASE, MR_HI)])
        self.assertEqual(after_m.free, [])
        self.assertEqual(after_m.newly_freed, [])

        after_r = stages[2]
        self.assertEqual(after_r.occupied,
                         [(BASE, LEFT_HI), (BOARD2_HI, MR_HI)])
        self.assertEqual(after_r.free, [MIDDLE])
        self.assertEqual(after_r.newly_freed, [MIDDLE])
        self.assertEqual(iv.length(after_r.newly_freed[0]), 0x1000)

    def test_copies_of_same_cert_merge_and_release_once(self):
        ledger = CertificateLedger([
            CertCopy("P", (BASE, MR_HI), note="copy A"),
            CertCopy("P", (BASE, MR_HI), note="copy B verified same cert"),
            CertCopy("Q", MIDDLE, note="independent signature"),
        ])
        # Two copies of P are one certificate: union is still one interval.
        self.assertEqual(ledger.occupied(), [(BASE, MR_HI)])
        self.assertEqual(ledger.cert_ids(), ["P", "Q"])

        ledger.release("P", MIDDLE)
        self.assertEqual(ledger.active_segments("P"),
                         [(BASE, LEFT_HI), (BOARD2_HI, MR_HI)])
        # Q still holds the middle -> nothing new is free.
        self.assertEqual(ledger.occupied(), [(BASE, MR_HI)])
        self.assertEqual(iv.complement((BASE, MR_HI), ledger.occupied()), [])

        ledger.release("Q", MIDDLE)
        self.assertEqual(
            iv.complement((BASE, MR_HI), ledger.occupied()), [MIDDLE]
        )

    def test_distinct_overlapping_certs_are_separate_signatures(self):
        ledger = CertificateLedger([
            CertCopy("A", (0x0, 0x10000)),
            CertCopy("B", (0x4000, 0x8000)),
        ])
        ledger.release("A", (0x4000, 0x8000))
        # A's own middle is gone, but independent B still covers it; the
        # union stays whole and no byte becomes free.
        self.assertEqual(
            iv.intersect_sets(ledger.occupied(), [(0x4000, 0x8000)]),
            [(0x4000, 0x8000)],
        )
        self.assertEqual(iv.complement((0x0, 0x10000), ledger.occupied()), [])
        ledger.release("B", (0x4000, 0x8000))
        self.assertEqual(
            iv.complement((0x0, 0x10000), ledger.occupied()),
            [(0x4000, 0x8000)],
        )


class TestPromptBatchCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenario = canonical_scenario()
        cls.reviews = {r.case.case_id: r for r in review_scenario(cls.scenario)}

    def test_kl_clear_batch_places_k_left_l_right(self):
        review = self.reviews["kl-clear"]
        self.assertEqual(len(review.states), 1)
        state = review.states[0]
        self.assertTrue(state.feasible)
        plans = solve_batch(review.case.requests, state.free, max_solutions=0)
        self.assertEqual(len(plans), 1)  # unique joint adoptable plan
        rows = {row["request"]: row for row in plans[0].rows()}
        self.assertEqual((rows["K"]["start"], rows["K"]["length"]),
                         (0x1000, 0x1000))
        self.assertEqual(rows["K"]["interval"], "[0x1000, 0x2000)")
        self.assertEqual((rows["L"]["start"], rows["L"]["length"]),
                         (0x2000, 0x1000))
        self.assertEqual(rows["L"]["interval"], "[0x2000, 0x3000)")
        self.assertTrue(review.robust is not None)
        self.assertTrue(review.robust_verified())
        robust_rows = {a.request: a for a in review.robust.assignments}
        self.assertEqual(robust_rows["K"].start, 0x1000)
        self.assertEqual(robust_rows["L"].start, 0x2000)

    def test_two_left_only_requests_each_fit_but_batch_does_not(self):
        review = self.reviews["kk-left"]
        state = review.states[0]
        self.assertFalse(state.feasible)
        plans = solve_batch(review.case.requests, state.free, max_solutions=0)
        self.assertEqual(plans, [])
        for name in ("K", "K2"):
            single = state.single_solutions[name]
            self.assertEqual(len(single), 1)
            self.assertEqual(single[0].assignments[0].start, 0x1000)
        # Common free is the whole board, but the batch still cannot pack.
        self.assertEqual(review.common_free, [(BASE, BOARD2_HI)])
        self.assertIsNone(review.robust)

    def test_old_cert_two_states_give_conditional_solutions_no_fixed_start(self):
        review = self.reviews["old-single-L"]
        self.assertEqual([s.state.name for s in review.states],
                         ["only-left-free", "only-right-free"])
        left_state, right_state = review.states
        self.assertEqual(left_state.free, [(BASE, LEFT_HI)])
        self.assertEqual(right_state.free, [(0x2000, BOARD2_HI)])

        left_plan = left_state.plan
        right_plan = right_state.plan
        self.assertEqual(left_plan.assignments[0].start, 0x1000)
        self.assertEqual(right_plan.assignments[0].start, 0x2000)
        self.assertEqual(left_plan.assignments[0].length, 0x1000)
        self.assertEqual(right_plan.assignments[0].length, 0x1000)

        # No address is free in every recognition.
        self.assertEqual(review.common_free, [])
        self.assertIsNone(review.robust)

    def test_combined_kl_batch_fails_under_both_old_states(self):
        review = self.reviews["old-batch-KL"]
        left_state, right_state = review.states
        self.assertFalse(left_state.feasible)
        self.assertFalse(right_state.feasible)
        # K (left-only) has a conditional slot only in the left-free state.
        self.assertTrue(left_state.single_solutions["K"])
        self.assertEqual(right_state.single_solutions["K"], [])
        # L remains conditionally placeable in each state.
        self.assertEqual(left_state.single_solutions["L"][0].assignments[0].start,
                         0x1000)
        self.assertEqual(right_state.single_solutions["L"][0].assignments[0].start,
                         0x2000)
        self.assertIsNone(review.robust)
        self.assertEqual(review.common_free, [])

    def test_robust_plan_uses_intersection_of_state_free_sets(self):
        board = Board(
            board_id="R",
            domain=(BASE, BOARD2_HI),
            states=[
                PermissionState("all-free", free=[(BASE, BOARD2_HI)]),
                PermissionState("left-only", free=[(BASE, LEFT_HI)]),
            ],
        )
        case = types.SimpleNamespace(
            case_id="robust", title="t", board_id="R",
            requests=[req("L", [(BASE, BOARD2_HI)])],
        )
        review = review_case(case, board)
        self.assertEqual(review.common_free, [(BASE, LEFT_HI)])
        self.assertIsNotNone(review.robust)
        self.assertEqual(review.robust.assignments[0].start, 0x1000)
        self.assertTrue(review.robust_verified())

        # K(left) + L(flex) robust batch needs both halves in common free;
        # here the second state only leaves the left half -> no robust batch.
        case2 = types.SimpleNamespace(
            case_id="robust2", title="t", board_id="R",
            requests=[
                req("K", [(BASE, LEFT_HI)]),
                req("L", [(BASE, BOARD2_HI)]),
            ],
        )
        review2 = review_case(case2, board)
        self.assertIsNone(review2.robust)


class TestPyfdtArchiveBridge(unittest.TestCase):
    def test_build_dtb_roundtrip_through_pyfdt(self):
        fdt = build_device_fdt()
        blob = fdt.to_dtb()
        self.assertTrue(blob.startswith(b"\xd0\x0d\xfe\xed"))
        archive = read_device_archive(io.BytesIO(blob))
        self.assertEqual(archive.reserves, [(BASE, MR_HI)])
        by_role = {}
        for region in archive.regions:
            by_role.setdefault(region.role, []).append(region)
        self.assertEqual(
            [r.interval for r in by_role["header-reservation"]],
            [(BASE, MR_HI)],
        )
        self.assertEqual(by_role["header-reservation"][0].cert_id, "M")
        permit_r = by_role["permit"][0]
        self.assertEqual((permit_r.interval, permit_r.cert_id,
                          permit_r.signature),
                         (MIDDLE, "R", "independent"))
        self.assertEqual(
            sorted(r.interval for r in by_role["old-free-region"]),
            [(BASE, LEFT_HI), (0x2000, BOARD2_HI)],
        )

    def test_committed_artifact_matches_prompt_facts(self):
        self.assertTrue(DEFAULT_DTB.exists(),
                        "run scripts/build_device_archive.py to create the DTB")
        archive = read_device_archive(DEFAULT_DTB)
        scenario = scenario_from_archive(archive)
        self.assertIn("MR", scenario.boards)
        self.assertIn("CLEAR", scenario.boards)
        self.assertIn("UNCERTAIN", scenario.boards)
        mr = scenario.boards["MR"]
        self.assertEqual([c.cert_id for c in mr.copies], ["M", "R"])
        self.assertEqual(mr.releases[0].cert_id, "M")
        self.assertEqual(mr.releases[1].cert_id, "R")

    def test_pyfdt_json_view_is_importable(self):
        from pyfdt.pyfdt import FdtJsonParse
        text = build_device_fdt().to_json()
        fdt = FdtJsonParse(text)
        node = fdt.resolve_path("/verified-regions/permit-r@2000")
        self.assertIsNotNone(node)
        reg = node[node.index("reg")]
        self.assertEqual(list(reg.words),
                         [0x0, 0x2000, 0x0, 0x1000])

    def test_json_report_serializes_expected_rows(self):
        scenario = canonical_scenario()
        archive = read_device_archive(DEFAULT_DTB)
        payload = full_report_dict(archive, scenario)
        text = json.dumps(payload, ensure_ascii=False)
        self.assertIn("only-left-free", text)
        self.assertIn("only-right-free", text)
        # The canonical KL plan must appear as first batch plan.
        kl = next(r for r in payload["reviews"] if r["case_id"] == "kl-clear")
        kl_state = next(s for s in kl["states"]
                        if s["name"] == "verified-clear")
        starts = [(row["request"], row["start_hex"])
                  for row in kl_state["first_batch_plan"]]
        self.assertEqual(starts, [("K", "0x1000"), ("L", "0x2000")])
        # Release stage where the middle finally frees.
        freed = [s for s in payload["release_stages"] if s["newly_freed"]]
        self.assertTrue(any("[0x2000, 0x3000)" in s["newly_freed"][0]
                             for s in freed))
        rendered = render_json(archive, scenario)
        json.loads(rendered)  # must be valid JSON


class TestCliSmoke(unittest.TestCase):
    def test_run_review_text_exit_zero_with_key_answers(self):
        script = ROOT / "scripts" / "run_review.py"
        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        out = proc.stdout
        self.assertIn("K        0x1000", out)
        self.assertIn("L        0x2000", out)
        self.assertIn("[0x2000, 0x3000)", out)
        self.assertIn("不存在稳健固定组", out)

    def test_run_review_json_exit_zero(self):
        script = ROOT / "scripts" / "run_review.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--json"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("reviews", payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)
