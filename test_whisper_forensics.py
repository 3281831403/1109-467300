"""Tests for the Whisper provenance forensics on the preserved fixture.

Run with ``python -m unittest test_whisper_forensics -v`` from this directory
after ``python build_fixture.py`` has written ``fixtures/``.

Each test pins one statement of the ticket:

* the four snapshots and every source type are explained;
* the first look cannot propagate the coarse bucket, the backfill can;
* a `now` candidate exists that routes the same timestamp straight to the
  coarse layer;
* the final coarse value is identical under both histories, so it cannot
  confirm a raw capture;
* confirmed samples de-duplicate and the integer-range sample narrows;
* a long sealed repeat is counted from its seal, not by stepping;
* two observation windows collide on one physical slot;
* both histories replay through the original whisper code.
"""

import os
import shutil
import tempfile
import unittest

import whisper

import whisper_forensics as forensics

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_PATH = os.path.join(HERE, "fixtures", "case.json")
FIXTURE_DIR = os.path.join(HERE, "fixtures")

BASE = 1795996800
SPIKE = BASE + 180
BUCKET = BASE


def load_case():
    return forensics.load_case(CASE_PATH)


class FixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists(CASE_PATH):
            import build_fixture

            build_fixture.main()
        cls.case = load_case()
        cls.scratch = tempfile.mkdtemp(prefix="whisper-forensics-test-")
        cls.report = forensics.analyze_case(cls.case, workdir=cls.scratch)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.scratch, ignore_errors=True)

    def test_four_snapshots_present(self):
        ids = [snapshot["id"] for snapshot in self.report["snapshots"]]
        self.assertEqual(
            ids,
            ["fine-first-look", "fine-backfill", "coarse-before", "coarse-after"],
        )
        layers = [snapshot["layer"] for snapshot in self.report["snapshots"]]
        self.assertEqual(layers, ["fine", "fine", "coarse", "coarse"])

    def test_source_types_cover_every_snapshot_point(self):
        kinds = set(self.report["source_type_counts"])
        allowed = set(self.case["source_types"])
        self.assertTrue(kinds <= allowed, kinds - allowed)
        for row in self.report["point_provenance"]:
            self.assertTrue(row["explanations"], row)
            for explanation in row["explanations"]:
                self.assertIn(explanation["kind"], allowed)

    def test_empty_layer_is_explained(self):
        series = forensics.SeriesSpec.from_dict(self.case["series"])
        empty = forensics.classify_point(
            series, 1, 0, 0.0, "max", 0.5, [], {}, [],
        )
        self.assertEqual([e.kind for e in empty], [forensics.KIND_EMPTY])

    def test_first_look_never_propagates(self):
        series = forensics.SeriesSpec.from_dict(self.case["series"])
        fine_archive = series.archive(0)
        coarse = series.archive(1)
        required = forensics.minimum_known_for_xff(0.5, coarse.step // fine_archive.step)
        self.assertEqual(required, 3)
        first_look = forensics.load_snapshots(self.case)[0]["file"]
        gate = forensics.propagation_gate(
            series, "max", 0.5, 1, BUCKET,
            {BASE: forensics.ValueRange.exact(10.0),
             BASE + 60: forensics.ValueRange.exact(11.0)},
            recorded_known=2,
        )
        self.assertFalse(gate["passes"])
        self.assertTrue(gate["contradiction"])
        # The stored coarse point of the first look is untouched.
        self.assertIsNone(first_look.value_at_step(300, BUCKET))

    def test_backfill_reaches_threshold(self):
        series = forensics.SeriesSpec.from_dict(self.case["series"])
        fine_values = {
            BASE: forensics.ValueRange.exact(10.0),
            BASE + 60: forensics.ValueRange.exact(11.0),
            SPIKE: forensics.ValueRange.exact(90.0),
        }
        gate = forensics.propagation_gate(
            series, "max", 0.5, 1, BUCKET, fine_values, recorded_known=3,
        )
        self.assertTrue(gate["passes"])
        self.assertEqual(gate["predicted_range"].as_list(), [90.0, 90.0])

    def test_same_timestamp_has_a_coarse_direct_now_candidate(self):
        series = forensics.SeriesSpec.from_dict(self.case["series"])
        receipt = next(
            r for r in self.case["receipts"] if r["id"] == "R2-backfill"
        )
        options = forensics.routing_options(
            series, SPIKE, *forensics.receipt_now_range(receipt)
        )
        self.assertEqual(
            {(option.archive_index, option.valid) for option in options},
            {(0, True), (1, True)},
        )
        fine_edge = series.archive(0).retention
        self.assertLessEqual(
            [o for o in options if o.archive_index == 0][0].now_high,
            SPIKE + fine_edge,
        )

    def test_two_histories_replay_and_agree_on_final_coarse(self):
        survivors = [h for h in self.report["histories"] if h["consistent"]]
        self.assertGreaterEqual(len(survivors), 2)
        series = forensics.SeriesSpec.from_dict(self.case["series"])
        replays = []
        for history in survivors[:2]:
            steps = forensics.variant_steps(
                [
                    {
                        "receipt_id": choice["receipt_id"],
                        "stage": 0,
                        "timestamp": choice["timestamp"],
                        "value": forensics.ValueRange(
                            choice["value_range"][0], choice["value_range"][1]
                        ),
                        "replay_value": choice["value_range"][0],
                        "archive_index": choice["archive_index"],
                        "now": choice["now"],
                    }
                    for choice in history["choices"]
                ]
            )
            final, _ = forensics.replay(series, steps, workdir=self.scratch)
            replays.append(final)
        self.assertEqual(
            replays[0].value_at_step(300, BUCKET),
            replays[1].value_at_step(300, BUCKET),
        )

    def test_final_value_claim_refuted(self):
        statuses = {claim["claim"]["id"]: claim["status"]
                    for claim in self.report["claims"]}
        self.assertEqual(statuses["propagated-from-two-known"], "refuted")
        self.assertEqual(
            statuses["final-value-alone-confirms-raw"], "refuted"
        )

    def test_confirmed_peak_is_exact_and_deduplicated(self):
        peak = self.report["confirmed_peak"]
        self.assertEqual(peak["timestamp"], SPIKE)
        self.assertEqual(peak["value_range"], [90.0, 90.0])
        self.assertTrue(peak["exact"])
        self.assertGreater(peak["duplicates_collapsed"], 0)
        self.assertEqual(peak["conflicts"], [])

    def test_range_sample_narrows_without_becoming_certain_elsewhere(self):
        confirmed, conflicts = forensics.deduplicate_samples(
            forensics.confirmed_evidence(self.case)
        )
        by_interval = {sample.timestamp: sample for sample in confirmed}
        self.assertEqual(
            by_interval[SPIKE].value.as_list(), [90.0, 90.0]
        )
        self.assertEqual(by_interval[BASE].value.as_list(), [10.0, 10.0])
        slow = next(s for s in forensics.confirmed_evidence(self.case)
                    if s.timestamp == BASE + 16 * 60)
        self.assertEqual(slow.value.as_list(), [6.0, 8.0])
        self.assertEqual(conflicts, [])

    def test_small_range_verdict_inside_and_outside(self):
        note = forensics._small_range_note(
            BASE + 16 * 60, 7.0,
            self.case["receipts"],
            forensics.confirmed_evidence(self.case),
        )
        self.assertEqual(note["verdict"], "inside_recorded_range")
        self.assertFalse(note["still_a_range"])
        outside = forensics._small_range_note(
            BASE + 16 * 60, 12.0,
            self.case["receipts"],
            forensics.confirmed_evidence(self.case),
        )
        self.assertEqual(outside["verdict"], "outside_recorded_range")

    def test_sealed_repeat_is_counted_not_stepped(self):
        summary = self.report["sealed_repeat_summary"]
        self.assertEqual(summary["distinct_intervals"], 1000)
        self.assertEqual(summary["sum_bounds"], [1000.0, 1000.0])
        longest = max(summary["segments"], key=lambda segment: segment["count"])
        self.assertEqual(longest["count"], 980)

    def test_repeat_sum_scales_linearly_without_expanding(self):
        repeats = [
            forensics.RepeatEvidence(0, 60, 100000, forensics.ValueRange(2, 3), "a"),
            forensics.RepeatEvidence(600, 60, 100000,
                                     forensics.ValueRange(1, 1), "b"),
        ]
        bounds = forensics.repeat_sum_bounds(repeats)
        # 10 intervals only from "a", 99990 from both, 10 only from "b".
        self.assertEqual(bounds.as_list(), [100020.0, 300010.0])
        self.assertEqual(forensics.repeat_known_count(repeats), 100010)

    def test_observation_windows_collide_on_one_slot(self):
        reports = self.report["wrap_alias"]
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["step"], 300)
        self.assertTrue(report["collisions"])
        collision = report["collisions"][0]
        self.assertEqual(collision["slots"], 10)
        self.assertEqual(collision["windows"], [0, 1])
        first, second = collision["example_intervals"]
        period = report["step"] * report["points"]
        self.assertEqual((second - first) % period, 0)

    def test_written_cells_distinguish_the_histories(self):
        cells = self.report["written_cells"]
        fine_cell = next(
            cell for cell in cells if cell["step"] == 60 and cell["slot"] == 3
        )
        self.assertEqual(fine_cell["written_by_histories"], [0])
        coarse_cell = next(
            cell for cell in cells if cell["step"] == 300 and cell["slot"] == 0
        )
        self.assertEqual(coarse_cell["written_by_histories"], [0, 1])
        self.assertEqual(
            [entry["after"]["value"] for entry in coarse_cell["entries"]],
            [90.0, 90.0],
        )

    def test_distinguishing_query_targets_the_fine_cell(self):
        query = self.report["distinguishing_query"]
        self.assertEqual(query["step"], 60)
        self.assertEqual(query["interval"], SPIKE)
        predictions = [p["value"] for p in query["history_predictions"]]
        self.assertEqual(predictions, [90.0, None])

    def test_routing_options_are_closed_form_over_a_wide_range(self):
        series = forensics.SeriesSpec.from_dict(self.case["series"])
        options = forensics.routing_options(
            series, BASE, BASE - 10 ** 6, BASE + 10 ** 8
        )
        # Nothing older than max retention is legal, so the split stops at
        # the coarse retention edge; each archive gets one interval.
        self.assertEqual(len(options), len(series.archives))
        self.assertEqual(options[0].now_low, BASE)
        self.assertEqual(options[-1].now_high, BASE + series.max_retention)
        covered = sum(option.now_high - option.now_low + 1 for option in options)
        self.assertEqual(covered, series.max_retention + 1)

    def test_never_reruns_the_original_whisper_update(self):
        header = whisper.info(os.path.join(FIXTURE_DIR, "coarse-b.wsp"))
        self.assertEqual(header["aggregationMethod"], "max")
        self.assertEqual(len(header["archives"]), 2)


if __name__ == "__main__":
    unittest.main()
