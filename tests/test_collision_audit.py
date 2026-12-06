#!/usr/bin/env python3
"""collision_audit 单元测试：把题面规则与四组判例固化为可重复断言。

运行（仓库根目录）：
    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FIX = ROOT / "fixtures"


def ensure_fixtures() -> None:
    if not (FIX / "waveforms" / "case_gap.vcd").exists():
        subprocess.run(
            [sys.executable, str(ROOT / "tools" / "build_fixtures.py")],
            cwd=str(ROOT), check=True,
        )


ensure_fixtures()

from vcdvcd import VCDVCD  # noqa: E402

from collision_audit.engine import analyze_segment  # noqa: E402
from collision_audit.intervals import Span, merge_spans  # noqa: E402
from collision_audit.ledger import ContinuityLedger  # noqa: E402
from collision_audit.manifest import RecordingManifest, SegmentSpec  # noqa: E402
from collision_audit.receipts import ReceiptBook, verify_receipts  # noqa: E402
from collision_audit.runner import run_full_audit  # noqa: E402
from collision_audit.wiring import PathMapping, WorkOrderBook  # noqa: E402


def load_domain():
    orders = WorkOrderBook.load(FIX / "work_orders.json")
    receipts = ReceiptBook.load(FIX / "receipts.json")
    manifest = RecordingManifest.load(FIX / "recording_manifest.json")
    return orders, receipts, manifest


class TestBitTapDirectionAndInversion(unittest.TestCase):
    """工单必须写清原位、位段方向与取反，且取位正确。"""

    def test_desc_segment_taps_lsb_in_visual_string(self):
        # bench.B[3:0] dump 串 '1010'：字符序 = bit3..bit0
        tap = PathMapping(
            path_id="t", role="r", view_ref="B",
            vcd_reference="bench.B[3:0]", in_place_bit=0,
            segment="[3:0]", direction="desc", invert=False,
        )
        self.assertEqual(tap.extract_raw_bit("1010"), "0")  # 最右字符 = bit0
        tap_bit3 = PathMapping(
            path_id="t", role="r", view_ref="B",
            vcd_reference="bench.B[3:0]", in_place_bit=3,
            segment="[3:0]", direction="desc", invert=False,
        )
        self.assertEqual(tap_bit3.extract_raw_bit("1010"), "1")

    def test_asc_segment_maps_char_order_to_low_to_high(self):
        tap = PathMapping(
            path_id="t", role="r", view_ref="Q",
            vcd_reference="bench.Q[0:3]", in_place_bit=2,
            segment="[0:3]", direction="asc", invert=False,
        )
        # [0:3] asc：字符 i 对应 bit i；'0101' 的 bit2 = '0'
        self.assertEqual(tap.extract_raw_bit("0101"), "0")

    def test_inversion_only_acts_on_valid_binary(self):
        direct = PathMapping("t", "r", "B", "b", 0, "[1:0]", "desc", False)
        inverted = PathMapping("t", "r", "B", "b", 0, "[1:0]", "desc", True)
        self.assertEqual(direct.map_value("00"), "0")
        self.assertEqual(inverted.map_value("00"), "1")   # 第二版 T：B=0 -> 取反 1
        self.assertEqual(inverted.map_value("01"), "0")  # B 原位=1 -> 取反 0
        self.assertEqual(inverted.map_value("0z"), "z")  # 高阻不取反、不算有效驱动

    def test_out_of_range_bit_rejected(self):
        tap = PathMapping("t", "r", "B", "b", 5, "[3:0]", "desc", False)
        with self.assertRaises(ValueError):
            tap.char_index(4)


class TestReceiptVersionReconciliation(unittest.TestCase):
    def setUp(self):
        self.orders, self.receipts, self.manifest = load_domain()
        self.audit = verify_receipts(self.manifest, self.orders, self.receipts, stable_tick=10)
        self.verdicts = {v.receipt.receipt_id: v for v in self.audit["verdicts"]}

    def test_first_receipt_requires_version_v1(self):
        a = self.verdicts["RCV-A-001"]
        self.assertEqual(a.required_version, "WO-V1")
        self.assertTrue(a.match_under_seal_version)
        v1 = a.actual_by_version["WO-V1"]
        v2 = a.actual_by_version["WO-V2"]
        self.assertEqual(v1["S"].actual, "no_collision")
        self.assertEqual(v1["T"].actual, "no_collision")
        self.assertEqual(v2["T"].actual, "collision")

    def test_second_receipt_requires_version_v2(self):
        b = self.verdicts["RCV-B-002"]
        self.assertEqual(b.required_version, "WO-V2")
        self.assertTrue(b.match_under_seal_version)
        v1 = b.actual_by_version["WO-V1"]
        v2 = b.actual_by_version["WO-V2"]
        self.assertEqual(v2["S"].actual, "no_collision")
        self.assertEqual(v2["T"].actual, "collision")
        self.assertEqual(v1["T"].actual, "no_collision")

    def test_combined_installation_is_rejected(self):
        rej = {r.seal_id: r for r in self.audit["rejections"]}
        self.assertIn("SEAL-BAD-COMBINED", rej)
        r = rej["SEAL-BAD-COMBINED"]
        self.assertEqual(r.reason_code, "ONE_WORK_ORDER_VERSION_PER_SEAL")
        sat = r.version_satisfaction
        self.assertTrue(sat["RCV-A-001"]["WO-V1"])
        self.assertFalse(sat["RCV-A-001"]["WO-V2"])
        self.assertFalse(sat["RCV-B-002"]["WO-V1"])
        self.assertTrue(sat["RCV-B-002"]["WO-V2"])


class TestSwitchDriverHandoffAlarmAt13(unittest.TestCase):
    def test_three_tick_threshold_reports_at_13_once(self):
        orders, _r, manifest = load_domain()
        result = analyze_segment(
            manifest.segment("CASE-SWITCH-12"), orders.version("WO-DIRECT"),
            manifest, apply_supplement=False,
        )
        self.assertEqual(len(result.alarms), 1, "同一连续段只报一次")
        alarm = result.alarms[0]
        self.assertEqual(alarm.alarm_time, 13)
        self.assertEqual(alarm.continuity_start, 10)
        self.assertEqual(alarm.continuity_interval, "[10, 14)")
        self.assertEqual(alarm.run_length, 4)
        self.assertEqual(alarm.threshold_beat_start, 12)
        self.assertEqual(len(alarm.driver_handoffs), 1)
        handoff = alarm.driver_handoffs[0]
        self.assertEqual(handoff.t, 12)
        self.assertEqual(handoff.from_sources, ["bench.DRV_A"])
        self.assertEqual(handoff.to_sources, ["bench.DRV_B"])
        self.assertFalse(handoff.resets_continuity)
        # 回溯证据落在原波形
        x_ev = next(p for p in alarm.threshold_evidence if p.path_id == "M1.x")
        self.assertEqual(x_ev.vcd_file, "case_switch.vcd")
        self.assertEqual(x_ev.vcd_reference, "bench.X[1:0]")
        self.assertEqual(x_ev.raw_value, "01")
        self.assertEqual(x_ev.mapped_value, "1")
        self.assertEqual(alarm.wiring_version, "WO-DIRECT")


class TestExplicitHighZResetsAndNoAlarm(unittest.TestCase):
    def test_two_short_runs_below_threshold(self):
        orders, _r, manifest = load_domain()
        result = analyze_segment(
            manifest.segment("CASE-HIGHZ-12"), orders.version("WO-DIRECT"),
            manifest,
        )
        self.assertEqual(result.alarms, [])
        runs = {(r.interval.start, r.interval.end): r.length for r in result.subthreshold_runs}
        self.assertEqual(runs[(10, 12)], 2)
        self.assertEqual(runs[(13, 14)], 1)
        gap_span = next(s for s in result.spans if (s.start, s.end) == (12, 13))
        self.assertEqual(gap_span.state, "released")
        self.assertEqual(gap_span.reason, "invalid_drive")
        x = next(p for p in gap_span.path_evals if p.path_id == "M1.x")
        self.assertEqual(x.raw_value, "0z")
        self.assertEqual(x.mapped_value, "z")


class TestMissingRecordingGapAndLedger(unittest.TestCase):
    def test_baseline_does_not_confirm_nor_deny(self):
        orders, _r, manifest = load_domain()
        result = analyze_segment(
            manifest.segment("CASE-GAP-12"), orders.version("WO-DIRECT"),
            manifest, apply_supplement=False,
        )
        self.assertEqual(result.alarms, [])
        runs = [(r.interval.start, r.interval.end, r.length) for r in result.subthreshold_runs]
        self.assertEqual(runs, [(10, 12, 2), (13, 15, 2)])
        unknown = [s for s in result.spans if s.state == "unknown_gap"]
        self.assertEqual(len(unknown), 1)
        self.assertEqual((unknown[0].start, unknown[0].end), (12, 13))
        self.assertEqual(len(result.gap_candidates), 1)
        cand = result.gap_candidates[0]
        self.assertEqual(cand.earliest_possible_alarm, 13)
        self.assertEqual(cand.possible_first_report_range, {"start": 13, "end": 13})
        self.assertTrue(cand.cannot_confirm_at_13)
        self.assertTrue(cand.cannot_declare_no_alarm)

    def test_ledger_opens_one_pending_then_clears_with_highz(self):
        orders, _r, manifest = load_domain()
        pending = analyze_segment(
            manifest.segment("CASE-GAP-12"), orders.version("WO-DIRECT"),
            manifest, apply_supplement=False,
        )
        supplemented = analyze_segment(
            manifest.segment("CASE-GAP-12"), orders.version("WO-DIRECT"),
            manifest, apply_supplement=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ContinuityLedger(Path(tmp) / "continuity_ledger.json")
            rec = ledger.open_pending(pending.gap_candidates[0], "CASE-GAP-12", "test-baseline")
            self.assertEqual(rec["evidence_id"], "PE-001")
            self.assertEqual(len(ledger.pending_records()), 1)
            self.assertEqual(len(ledger.possible_alarms()), 1)
            # 幂等：重复核查不产生第二条
            ledger.open_pending(pending.gap_candidates[0], "CASE-GAP-12", "test-baseline-again")
            self.assertEqual(len(ledger.records), 1)

            ledger.resolve_supplemented_highz(
                "PE-001", "test-supplement", "补片证明 [12,13) 高阻"
            )
            self.assertEqual(ledger.records[0]["status"], "cleared_supplemented_highz")
            self.assertEqual(ledger.pending_records(), [])
            self.assertEqual(ledger.possible_alarms(), [])
            self.assertEqual(len(ledger.records[0]["history"]), 2)

        # 补片后的分析本身也不再有缺口候选/告警
        self.assertEqual(supplemented.alarms, [])
        self.assertEqual(supplemented.gap_candidates, [])
        zspan = next(s for s in supplemented.spans if (s.start, s.end) == (12, 13))
        self.assertEqual(zspan.reason, "supplemented_highz")
        self.assertEqual(zspan.coverage, "supplemented_gap")

    def test_long_gap_is_one_compact_interval_not_tick_grid(self):
        vcd_text = """$timescale 1s $end
$scope module bench $end
$var wire 2 ! X [1:0] $end
$var wire 1 " ZERO $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
b00 !
0"
$end
#10
b01 !
#120
b01 !
#123
b00 !
"""
        with tempfile.TemporaryDirectory() as tmp:
            vcd_path = Path(tmp) / "long_gap.vcd"
            vcd_path.write_text(vcd_text, encoding="utf-8")
            manifest = RecordingManifest(Path(tmp), {"segments": []})
            segment = SegmentSpec(
                segment_id="LONG", kind="test", vcd=str(vcd_path),
                window=Span(0, 130),
                recorded=[Span(0, 12), Span(120, 130)],
                gaps=[Span(12, 120)],
                meter="M1", wiring_version="WO-DIRECT", threshold_ticks=3,
            )
            orders = WorkOrderBook.load(FIX / "work_orders.json")
            result = analyze_segment(segment, orders.version("WO-DIRECT"), manifest)
            unknown = [s for s in result.spans if s.state == "unknown_gap"]
            self.assertEqual(len(unknown), 1)
            self.assertEqual(unknown[0].length, 108)  # 长停录保持一个区间
            self.assertLessEqual(len(result.spans), 6)  # 没有铺成 108 个格子
            total = sum(s.length for s in result.spans)
            self.assertEqual(total, 130)


class TestVcdvcdHoldSemantics(unittest.TestCase):
    def test_gap_file_holds_last_value_but_manifest_masks_beat(self):
        # 关键：VCD 无 #12 时 Signal[12] 会沿用 #10 的 '01'；
        # 若不用台账缺口掩码，会错误地“证实”缺口拍连续。
        vcd = VCDVCD(str(FIX / "waveforms" / "case_gap.vcd"))
        x = vcd["bench.X[1:0]"]
        self.assertEqual(x[11], "01")
        self.assertEqual(x[12], "01")  # 保持语义
        self.assertEqual(x[13], "01")
        highz = VCDVCD(str(FIX / "waveforms" / "case_highz.vcd"))["bench.X[1:0]"]
        self.assertEqual(highz[12], "0z")  # 明确高阻拍
        switch = VCDVCD(str(FIX / "waveforms" / "case_switch.vcd"))["bench.X[1:0]"]
        self.assertEqual(switch[12], "01")  # 换线时刻 X 视图未变，总线未解开


class TestEndToEndRunner(unittest.TestCase):
    def test_run_full_audit_writes_all_artifacts_and_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_full_audit(FIX, Path(tmp))
            self.assertTrue(result["self_check"]["all_passed"],
                            msg=json.dumps(result["self_check"]["checks"], ensure_ascii=False))
            for name in ("audit_report.md", "audit_result.json",
                         "continuity_ledger.json", "report_gap_pending.md",
                         "continuity_evidence_PE-001_pending.json",
                         "run_summary.json"):
                self.assertTrue((Path(tmp) / name).exists(), name)
            pending_evidence = json.loads(
                (Path(tmp) / "continuity_evidence_PE-001_pending.json").read_text(encoding="utf-8")
            )
            self.assertEqual(pending_evidence["evidence_id"], "PE-001")
            self.assertEqual(pending_evidence["status"], "pending_review")
            self.assertEqual(pending_evidence["basis"]["possible_first_report_range"],
                             {"start": 13, "end": 13})
            report = (Path(tmp) / "audit_report.md").read_text(encoding="utf-8")
            self.assertIn("首次告警时刻 = tick 13", report)
            self.assertIn("可能首报范围（tick 时刻集）= **[13, 13]**", report)
            self.assertIn("PE-001", report)
            self.assertIn("cleared_supplemented_highz", report)
            ledger = json.loads((Path(tmp) / "continuity_ledger.json").read_text(encoding="utf-8"))
            self.assertEqual(ledger["pending_count"], 0)
            self.assertEqual(ledger["records"][0]["status"], "cleared_supplemented_highz")
            pending_snapshot = result["ledger_phase_snapshots"]["after_open_pending"]
            self.assertEqual(pending_snapshot["pending_count"], 1)
            self.assertEqual(pending_snapshot["records"][0]["status"], "pending_review")


if __name__ == "__main__":
    unittest.main(verbosity=2)
