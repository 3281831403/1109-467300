#!/usr/bin/env python
"""Tests for the provenance-aware usage reconciliation layer.

Every checkpoint in GSB1109-PERSONAL-59498 is encoded here:
72/9 initial hour, the 00:17 sub-window anti-proration rule, the 10->8
correction yielding 70/9, the same-label attribution hold, the independent
signed admission proof raising the count, pre-revision hourly corroboration
overlap/version mixing, coverage reporting and Whisper tier semantics.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import usage_reconcile as ur

try:
    import whisper
except ImportError:
    whisper = None

H = 1738454400  # 2026-11-30 00:00:00 UTC, aligned to 1800/3600
B1 = H
B2 = H + ur.HALF_HOUR
HOUR_END = H + ur.HOUR
SUB_END = H + 17 * ur.MINUTE
FILE = "station/usage-test.wsp"
KEY = "unit-test-signing-key"
LATE_LABEL = "LABEL-DUP-59498"
LATE_TS = H + 10 * ur.MINUTE + 30
LATE_VALUE = 7.0


def build_in_memory_ledger(with_revised_hourly=False):
    ledger = ur.EvidenceLedger(signing_key=KEY)
    ledger.add_loss(
        ur.LostFineBlock(
            loss_id="LOSS-B1",
            source_file=FILE,
            bucket_step=ur.HALF_HOUR,
            bucket_start=B1,
            expected_count=6,
            corroborated_by="E1-B1-60-6",
            reason="前半小时细记录佚失",
        ),
        revision=1,
    )
    ledger.add_attestation(
        ur.make_attestation(
            "E1-B1-60-6",
            FILE,
            ur.HALF_HOUR,
            B1,
            6,
            60.0,
            signed_by="bucket-clerk",
            key=KEY,
            version="rev-1",
        ),
        revision=1,
    )
    ledger.add_attestation(
        ur.make_attestation(
            "EH-HOUR-72-9",
            FILE,
            ur.HOUR,
            H,
            9,
            72.0,
            signed_by="hour-clerk",
            key=KEY,
            version="rev-1",
            note="修订前的更粗小时旁证",
        ),
        revision=1,
    )
    for label, ts, value in (
        ("B2-1", B2 + 60, 5.0),
        ("B2-2", B2 + 600, 3.0),
        ("B2-3", B2 + 1200, 4.0),
    ):
        ledger.add_sample(ur.Sample(label, FILE, ts, value), revision=1)
    ledger.add_correction(
        ur.make_correction(
            "C1-10-to-8",
            FILE,
            ur.HALF_HOUR,
            B1,
            base_attestation_id="E1-B1-60-6",
            old_value=10.0,
            new_value=8.0,
            target_label="B1-ENTRY-10",
            signed_by="correction-desk",
            key=KEY,
            version="rev-2",
            reason="更正说明",
        ),
        revision=2,
    )
    if with_revised_hourly:
        ledger.add_attestation(
            ur.make_attestation(
                "EH2-HOUR-70-9",
                FILE,
                ur.HOUR,
                H,
                9,
                70.0,
                signed_by="hour-clerk",
                key=KEY,
                version="rev-2",
            ),
            revision=2,
        )
    ledger.add_sample(
        ur.Sample(LATE_LABEL, FILE, LATE_TS, LATE_VALUE, sample_id="FINE-LATE"), revision=3
    )
    ledger.add_certificate(
        ur.make_certificate(
            "K1-NOT-COUNTED",
            LATE_LABEL,
            FILE,
            ur.HALF_HOUR,
            B1,
            LATE_TS,
            base_ledger_counted=False,
            signed_by="independent-notary",
            key=KEY,
            version="rev-4",
        ),
        revision=4,
    )
    return ledger


def reconciler(ledger=None, **kwargs):
    return ur.Reconciler(ledger=ledger or build_in_memory_ledger(), source_file=FILE, **kwargs)


class GranularityAndAlignmentTests(unittest.TestCase):
    def test_align_bucket_uses_actual_storage_start(self):
        self.assertEqual(ur.align_bucket(H + 1020, ur.HALF_HOUR), B1)
        self.assertEqual(ur.align_bucket(B2 + 1, ur.HALF_HOUR), B2)
        self.assertEqual(ur.align_bucket(H + 59, 60), H)

    def test_parse_granularity_follows_whisper_convention(self):
        self.assertEqual(ur.parse_granularity(1800), 1800)
        self.assertEqual(ur.parse_granularity("1800"), 1800)
        self.assertEqual(ur.parse_granularity("30m"), 1800)
        self.assertEqual(ur.parse_granularity("1h"), 3600)
        self.assertIsNone(ur.parse_granularity(None))
        if whisper is not None:
            self.assertEqual(ur.parse_granularity("30m"), whisper.parseRetentionDef("30m:1")[0])
            self.assertEqual(ur.parse_granularity("2s"), whisper.parseRetentionDef("2s:1")[0])

    def test_bucket_key_interval(self):
        key = ur.BucketKey(FILE, ur.HALF_HOUR, B1)
        self.assertEqual(key.interval(), (B1, B2))
        self.assertTrue(key.contains(LATE_TS))
        self.assertFalse(key.contains(HOUR_END))


class SignatureTests(unittest.TestCase):
    def test_signed_documents_verify_with_matching_key(self):
        ledger = build_in_memory_ledger()
        for entry in ledger.journal:
            obj = entry.obj
            if hasattr(obj, "verify") and obj.signature:
                self.assertTrue(obj.verify(KEY), entry.kind)

    def test_tampered_evidence_is_rejected_on_ingest(self):
        ledger = ur.EvidenceLedger(signing_key=KEY)
        att = ur.make_attestation("E-BAD", FILE, ur.HALF_HOUR, B1, 6, 60.0, key=KEY)
        att.total = 999.0
        with self.assertRaises(ur.InvalidSignature):
            ledger.add_attestation(att)

    def test_wrong_signing_key_is_rejected(self):
        ledger = ur.EvidenceLedger(signing_key=KEY)
        att = ur.make_attestation("E-OTHER", FILE, ur.HALF_HOUR, B1, 6, 60.0, key="another-key")
        with self.assertRaises(ur.InvalidSignature):
            ledger.add_attestation(att)

    def test_correction_must_reference_existing_attestation(self):
        ledger = ur.EvidenceLedger(signing_key=KEY)
        correction = ur.make_correction(
            "C-GHOST",
            FILE,
            ur.HALF_HOUR,
            B1,
            base_attestation_id="E-MISSING",
            old_value=10,
            new_value=8,
            key=KEY,
        )
        with self.assertRaises(ur.EvidenceNotFound):
            ledger.add_correction(correction)


class NarrativeStageTests(unittest.TestCase):
    def setUp(self):
        self.rec = reconciler()

    def test_stage1_initial_hour_reports_72_9(self):
        report = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=1)
        self.assertEqual(report.totals_text(), "72/9")
        self.assertEqual(report.total_sum, 72.0)
        self.assertEqual(report.total_count, 9)
        self.assertAlmostEqual(report.mean, 8.0)
        self.assertTrue(report.fully_precise)
        self.assertEqual(report.coverage_fraction, 1.0)
        keys = {
            (s.key.seconds_per_point, s.key.bucket_start): (s.total, s.count)
            for s in report.precise_segments
        }
        self.assertEqual(keys[(1800, B1)], (60.0, 6))
        self.assertEqual(keys[(1800, B2)], (12.0, 3))

    def test_subwindow_0017_is_not_prorated(self):
        report = self.rec.report(H, SUB_END, tier=ur.HALF_HOUR, revision=1)
        self.assertIsNone(report.total_sum)
        self.assertEqual(report.total_count, 0)
        self.assertIsNone(report.mean)
        self.assertFalse(report.fully_precise)
        self.assertEqual(report.coverage_fraction, 0.0)
        self.assertEqual(len(report.uncovered_segments), 1)
        seg = report.uncovered_segments[0]
        self.assertEqual((seg.start, seg.end), (H, SUB_END))
        self.assertIn("切穿", seg.reason)
        self.assertIn("比例", seg.reason)
        self.assertIsNotNone(seg.coarse_reference)
        self.assertEqual(seg.coarse_reference["total"], 60.0)
        self.assertEqual(seg.coarse_reference["count"], 6)
        self.assertAlmostEqual(seg.coarse_reference["mean"], 10.0)
        serialized = json.dumps(report.to_dict(), ensure_ascii=False)
        self.assertNotIn("34.0", serialized)  # 60 * 17/30 proration must not appear

    def test_exact_half_bucket_windows_are_precise(self):
        first = self.rec.report(H, B2, tier=ur.HALF_HOUR, revision=1)
        self.assertEqual(first.totals_text(), "60/6")
        second = self.rec.report(B2, HOUR_END, tier=ur.HALF_HOUR, revision=1)
        self.assertEqual(second.totals_text(), "12/3")

    def test_correction_yields_70_9_and_records_evidence_chain(self):
        report = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=2)
        self.assertEqual(report.totals_text(), "70/9")
        self.assertAlmostEqual(report.mean, 70.0 / 9.0)
        self.assertEqual(len(report.corrections_applied), 1)
        applied = report.corrections_applied[0]
        self.assertEqual(applied["correction_id"], "C1-10-to-8")
        self.assertEqual(applied["base_attestation_id"], "E1-B1-60-6")
        self.assertEqual(applied["signed_by"], "correction-desk")
        self.assertEqual((applied["old_value"], applied["new_value"]), (10.0, 8.0))
        self.assertEqual(applied["delta"], -2.0)
        self.assertEqual((applied["result_total"], applied["result_count"]), (58.0, 6))
        b1 = next(s for s in report.precise_segments if s.key.bucket_start == B1)
        self.assertEqual(b1.total, 58.0)
        self.assertEqual(b1.count, 6)
        self.assertEqual(b1.evidence_ids, ["E1-B1-60-6", "C1-10-to-8"])

    def test_same_label_hold_keeps_70_9_and_reports_missing_attribution(self):
        report = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=3)
        self.assertEqual(report.totals_text(), "70/9")
        self.assertEqual(len(report.pending_attributions), 1)
        pending = report.pending_attributions[0]
        self.assertEqual(pending["label"], LATE_LABEL)
        self.assertEqual(pending["timestamp"], LATE_TS)
        self.assertEqual(pending["value"], LATE_VALUE)
        self.assertIn("不能既加新读数又确定扣旧", pending["reason"])
        b1 = next(s for s in report.precise_segments if s.key.bucket_start == B1)
        self.assertEqual((b1.total, b1.count), (58.0, 6))

    def test_independent_certificate_admits_record_and_increases_count(self):
        report = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=4)
        self.assertEqual(report.totals_text(), ur.fmt_count_sum(70.0 + LATE_VALUE, 10))
        self.assertEqual(report.total_count, 10)
        self.assertEqual(report.pending_attributions, [])
        b1 = next(s for s in report.precise_segments if s.key.bucket_start == B1)
        self.assertEqual((b1.total, b1.count), (58.0 + LATE_VALUE, 7))
        self.assertIn("K1-NOT-COUNTED", b1.evidence_ids)
        cert_evidence = [e for e in report.evidence_used if e["id"] == "K1-NOT-COUNTED"]
        self.assertEqual(len(cert_evidence), 1)
        self.assertEqual(cert_evidence[0]["role"], "admission_proof")

    def test_version_pinning_keeps_old_view(self):
        latest = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR)
        self.assertEqual(latest.totals_text(), ur.fmt_count_sum(70.0 + LATE_VALUE, 10))
        rev1 = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=1)
        self.assertEqual(rev1.totals_text(), "72/9")
        rev2 = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=2)
        self.assertEqual(rev2.totals_text(), "70/9")
        rev3 = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=3)
        self.assertEqual(rev3.totals_text(), "70/9")
        self.assertEqual(len(rev3.pending_attributions), 1)

    def test_hourly_corroboration_overlap_and_mixed_versions(self):
        rev1 = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=1)
        self.assertEqual(len(rev1.overlaps), 1)
        overlap = rev1.overlaps[0]
        self.assertEqual(overlap["evidence_id"], "EH-HOUR-72-9")
        self.assertEqual(overlap["seconds_per_point"], 3600)
        self.assertEqual(rev1.version_warnings, [])
        check = next(c for c in rev1.cross_checks if c["evidence_id"] == "EH-HOUR-72-9")
        self.assertTrue(check["matches_at_its_revision"])
        self.assertEqual(check["synthesis_at_evidence_revision"], "72/9")

        rev2 = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=2)
        self.assertEqual(len(rev2.version_warnings), 1)
        warning = rev2.version_warnings[0]
        self.assertEqual(warning["type"], "mixed_versions")
        self.assertIn("EH-HOUR-72-9", warning["message"])
        self.assertIn("修订前", warning["message"])
        check2 = next(c for c in rev2.cross_checks if c["evidence_id"] == "EH-HOUR-72-9")
        self.assertTrue(check2["matches_at_its_revision"])
        self.assertTrue(check2["stale_against_current"])
        self.assertEqual(check2["current_synthesis"], "70/9")
        totals = rev2.total_sum
        self.assertNotEqual(totals, 72.0 + 70.0)  # no summing overlapping tiers

    def test_revised_hourly_corroboration_matches_new_version(self):
        rec = reconciler(build_in_memory_ledger(with_revised_hourly=True))
        report = rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=2)
        ids = {c["evidence_id"]: c for c in report.cross_checks}
        self.assertIn("EH2-HOUR-70-9", ids)
        self.assertTrue(ids["EH2-HOUR-70-9"]["matches_at_its_revision"])
        self.assertFalse(ids["EH2-HOUR-70-9"]["stale_against_current"])
        stale = [w for w in report.version_warnings if w["coarse_evidence_id"] == "EH-HOUR-72-9"]
        self.assertEqual(len(stale), 1)

    def test_missing_records_listed_with_corroboration(self):
        report = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=2)
        losses = report.missing_records
        self.assertEqual(len(losses), 1)
        loss = losses[0]
        self.assertEqual(loss["loss_id"], "LOSS-B1")
        self.assertEqual(loss["bucket_start"], B1)
        self.assertEqual(loss["expected_count"], 6)
        self.assertEqual(loss["corroborated_by"], "E1-B1-60-6")

    def test_partial_cross_bucket_window_reports_verifiable_part(self):
        report = self.rec.report(H + 900, H + 2700, tier=ur.HALF_HOUR, revision=1)
        self.assertFalse(report.fully_precise)
        uncovered = report.uncovered_segments
        self.assertEqual(len(uncovered), 1)
        self.assertEqual((uncovered[0].start, uncovered[0].end), (H + 900, B2))
        fine_seg = next(s for s in report.precise_segments if s.kind == "fine_records_subwindow")
        self.assertEqual((fine_seg.start, fine_seg.end), (B2, H + 2700))
        self.assertEqual((fine_seg.total, fine_seg.count), (8.0, 2))
        self.assertEqual(report.total_sum, 8.0)
        self.assertEqual(report.total_count, 2)

    def test_invalid_window_rejected(self):
        with self.assertRaises(ur.InvalidWindow):
            self.rec.report(HOUR_END, H, tier=ur.HALF_HOUR)

    def test_text_report_contains_required_tokens(self):
        text = self.rec.report(H, HOUR_END, tier=ur.HALF_HOUR, revision=2).format_text()
        for token in ("70/9", "E1-B1-60-6", "C1-10-to-8", "缺原记录", "版本混用", "更正采用证据"):
            self.assertIn(token, text)
        sub_text = self.rec.report(H, SUB_END, tier=ur.HALF_HOUR, revision=1).format_text()
        for token in ("未能精确覆盖", "不能按桶均值/比例截取", "60/6", "缺原记录"):
            self.assertIn(token, sub_text)


class WhisperIntegrationTests(unittest.TestCase):
    @unittest.skipIf(whisper is None, "whisper module unavailable")
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gsb-test-")
        self.fine_path = os.path.join(self.tmp, "fine.wsp")
        self.coarse_path = os.path.join(self.tmp, "coarse.wsp")
        self.now = HOUR_END
        whisper.create(
            self.fine_path, [(1, 86400), (1800, 168), (3600, 720)], aggregationMethod="average"
        )
        whisper.create(self.coarse_path, [(1800, 168), (3600, 720)], aggregationMethod="average")
        whisper.update_many(
            self.fine_path,
            [
                (B2 + 60, 5.0),
                (B2 + 600, 3.0),
                (B2 + 1200, 4.0),
                (H, 11.0),  # exact left-boundary event for expansion check
            ],
            now=self.now,
        )
        whisper.update_many(self.coarse_path, [(B1, 10.0), (B2, 4.0)], now=self.now)

    def test_whisper_source_reads_fine_records_and_tier_steps(self):
        source = ur.WhisperFineSource(self.fine_path, source_file=FILE, now=self.now)
        samples = source.fetch_samples(H, HOUR_END)
        by_ts = {s.timestamp: s.value for s in samples}
        self.assertEqual(by_ts[B2 + 60], 5.0)
        self.assertEqual(by_ts[B2 + 600], 3.0)
        self.assertEqual(by_ts[B2 + 1200], 4.0)
        self.assertEqual(by_ts[H], 11.0)  # boundary start preserved
        b2_sum = sum(v for t, v in by_ts.items() if B2 <= t < HOUR_END)
        self.assertEqual(b2_sum, 12.0)
        auto_archive = source.selected_archive(H, HOUR_END)
        self.assertEqual(auto_archive["secondsPerPoint"], 1)
        forced = source.selected_archive(H, HOUR_END, archive_to_select=1800)
        self.assertEqual(forced["secondsPerPoint"], 1800)
        with self.assertRaises(ValueError):
            source.selected_archive(H, HOUR_END, archive_to_select="2s")

    def test_whisper_source_cache_avoids_reread(self):
        source = ur.WhisperFineSource(self.fine_path, source_file=FILE, now=self.now)
        source.fetch_samples(H, HOUR_END)
        source.fetch_samples(H, HOUR_END)
        self.assertEqual(source.fetch_calls, 1)
        self.assertEqual(source.cache_hits, 1)
        source.fetch_samples(H, B2)
        self.assertEqual(source.fetch_calls, 2)

    def test_reconciler_over_real_whisper_files_matches_narrative(self):
        scenario = ur.build_canonical_scenario(workdir=self.tmp, late_value=6.0)
        stages = ur.run_canonical_stages(scenario)
        self.assertEqual(stages["hour_rev1"].totals_text(), "72/9")
        self.assertEqual(stages["hour_rev2_corrected"].totals_text(), "70/9")
        self.assertEqual(stages["hour_rev3_label_hold"].totals_text(), "70/9")
        self.assertEqual(len(stages["hour_rev3_label_hold"].pending_attributions), 1)
        self.assertEqual(stages["hour_rev4_certified"].totals_text(), "76/10")
        sub = stages["subwindow_0017_rev1"]
        self.assertIsNone(sub.total_sum)
        self.assertEqual(len(sub.uncovered_segments), 1)

    def test_coarse_whisper_only_has_averages_not_counts(self):
        reader = ur.WhisperFineSource(self.coarse_path, source_file="coarse.wsp", now=self.now)
        half = reader.fetch_samples(H, HOUR_END, archive_to_select=1800)
        self.assertEqual(sorted(s.value for s in half), [4.0, 10.0])
        hour = reader.fetch_samples(H, HOUR_END, archive_to_select=3600)
        self.assertTrue(any(abs(s.value - 7.0) < 1e-9 for s in hour))


class ManifestAndCliTests(unittest.TestCase):
    def test_manifest_roundtrip(self):
        ledger = build_in_memory_ledger()
        manifest = ledger.manifest()
        path = os.path.join(tempfile.mkdtemp(prefix="gsb-manifest-"), "evidence.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False)
        with open(path, "r", encoding="utf-8") as handle:
            restored = ur.EvidenceLedger.from_manifest(json.load(handle))
        report = ur.Reconciler(ledger=restored, source_file=FILE).report(
            H, HOUR_END, tier=1800, revision=2
        )
        self.assertEqual(report.totals_text(), "70/9")

    def test_cli_demo_exits_zero_and_reports_all_checks(self):
        repo_root = os.path.dirname(os.path.abspath(__file__))
        script = os.path.join(repo_root, "bin", "whisper-usage-report.py")
        proc = subprocess.run(
            [sys.executable, script, "demo", "--late-value", "6"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertIn("72/9", proc.stdout)
        self.assertIn("70/9", proc.stdout)
        self.assertIn("76/10", proc.stdout)
        self.assertIn("缺归属", proc.stdout)
        self.assertIn("版本混用", proc.stdout)
        self.assertNotIn("[FAIL]", proc.stdout)

    def test_cli_report_manifest_json(self):
        ledger = build_in_memory_ledger()
        manifest = ledger.manifest()
        manifest["query"] = {
            "start": H,
            "end": HOUR_END,
            "tier": 1800,
            "revision": 4,
            "source_file": FILE,
        }
        workdir = tempfile.mkdtemp(prefix="gsb-cli-")
        path = os.path.join(workdir, "evidence.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False)
        repo_root = os.path.dirname(os.path.abspath(__file__))
        script = os.path.join(repo_root, "bin", "whisper-usage-report.py")
        proc = subprocess.run(
            [sys.executable, script, "report", "--manifest", path, "--json"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["totals"], ur.fmt_count_sum(70.0 + LATE_VALUE, 10))
        self.assertTrue(payload["fully_precise"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
