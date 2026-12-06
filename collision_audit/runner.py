"""端到端核查运行器：装载单据 → 回执核对 → 四组波形判例 →
缺录证据台账生命周期 → 题面断言自检 → 写 JSON/Markdown 产物。

根目录 ``run_audit.py`` 与 ``python -m collision_audit.cli run``
都调用 :func:`run_full_audit`。
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __file__ as _pkg_file
from .engine import analyze_segment
from .ledger import ContinuityLedger
from .manifest import RecordingManifest
from .receipts import ReceiptBook, verify_receipts
from .report import render_full_report, render_gap_pending_report
from .wiring import WorkOrderBook

REPO_ROOT = Path(_pkg_file).resolve().parent.parent
DEFAULT_FIXTURES = REPO_ROOT / "fixtures"
DEFAULT_OUTPUT = REPO_ROOT / "output"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _receipt_audit_json(ra: dict) -> dict:
    return {
        "stable_tick": ra["stable_tick"],
        "verdicts": [v.to_dict() for v in ra["verdicts"]],
        "rejections": [r.to_dict() for r in ra["rejections"]],
    }


def _build_self_checks(
    receipt_audit: dict,
    switch: Any,
    highz: Any,
    gap_pending: Any,
    gap_supplemented: Any,
    pending_ledger: dict,
    final_ledger: ContinuityLedger,
    ref_problems: List[str],
) -> List[dict]:
    checks: List[dict] = []

    def check(cid: str, description: str, ok: bool, detail: str) -> None:
        checks.append({"id": cid, "description": description, "passed": bool(ok), "detail": detail})

    verdicts = {v.receipt.receipt_id: v for v in receipt_audit["verdicts"]}
    a = verdicts["RCV-A-001"]
    a_v1 = a.actual_by_version["WO-V1"]
    a_v2 = a.actual_by_version["WO-V2"]
    check(
        "C1",
        "回执 RCV-A-001（S、T 均无碰撞）唯一匹配第一版 WO-V1，且与封存 SEAL-RCV-A 一致",
        a.required_version == "WO-V1"
        and a.match_under_seal_version is True
        and a_v1["S"].actual == "no_collision"
        and a_v1["T"].actual == "no_collision"
        and a_v2["T"].actual == "collision",
        f"required={a.required_version}; seal_match={a.match_under_seal_version}; "
        f"V1 S={a_v1['S'].actual},T={a_v1['T'].actual}; V2 T={a_v2['T'].actual}",
    )

    b = verdicts["RCV-B-002"]
    b_v1 = b.actual_by_version["WO-V1"]
    b_v2 = b.actual_by_version["WO-V2"]
    check(
        "C2",
        "回执 RCV-B-002（S 无、T 有）唯一匹配第二版 WO-V2，且与封存 SEAL-RCV-B 一致",
        b.required_version == "WO-V2"
        and b.match_under_seal_version is True
        and b_v2["S"].actual == "no_collision"
        and b_v2["T"].actual == "collision"
        and b_v1["T"].actual == "no_collision",
        f"required={b.required_version}; seal_match={b.match_under_seal_version}; "
        f"V2 S={b_v2['S'].actual},T={b_v2['T'].actual}; V1 T={b_v1['T'].actual}",
    )

    rejection = next((r for r in receipt_audit["rejections"] if r.seal_id == "SEAL-BAD-COMBINED"), None)
    check(
        "C3",
        "两回执同装两版被拒绝：不存在同时满足两者的单一版本",
        rejection is not None
        and rejection.reason_code == "ONE_WORK_ORDER_VERSION_PER_SEAL"
        and rejection.version_satisfaction["RCV-A-001"]["WO-V1"] is True
        and rejection.version_satisfaction["RCV-A-001"]["WO-V2"] is False
        and rejection.version_satisfaction["RCV-B-002"]["WO-V1"] is False
        and rejection.version_satisfaction["RCV-B-002"]["WO-V2"] is True,
        f"rejection={rejection.reason_code if rejection else None}; "
        f"satisfaction={rejection.version_satisfaction if rejection else None}",
    )

    sw_alarms = switch.alarms
    sw_handoffs = [h for a in sw_alarms for h in a.driver_handoffs]
    sw_thr_paths = {p.path_id: p for p in sw_alarms[0].threshold_evidence} if sw_alarms else {}
    check(
        "C4",
        "换线判例：[10,14) 连续 4 拍、12 换线不重计，三拍门槛在 13 报一次，起点 10",
        len(sw_alarms) == 1
        and sw_alarms[0].alarm_time == 13
        and sw_alarms[0].continuity_start == 10
        and sw_alarms[0].continuity_interval == "[10, 14)"
        and sw_alarms[0].run_length == 4
        and sw_alarms[0].threshold_beat_start == 12
        and len(sw_handoffs) == 1
        and sw_handoffs[0].t == 12
        and sw_handoffs[0].from_sources == ["bench.DRV_A"]
        and sw_handoffs[0].to_sources == ["bench.DRV_B"]
        and sw_handoffs[0].resets_continuity is False
        and sw_thr_paths.get("M1.x") is not None
        and sw_thr_paths["M1.x"].raw_value == "01"
        and sw_thr_paths["M1.x"].mapped_value == "1",
        f"alarms={[(a.alarm_time, a.continuity_interval) for a in sw_alarms]}; "
        f"handoffs={[(h.t, h.from_sources, h.to_sources) for h in sw_handoffs]}",
    )

    hz_intervals = [(r.interval.start, r.interval.end, r.length) for r in highz.subthreshold_runs]
    hz_12 = next((s for s in highz.spans if s.start == 12 and s.end == 13), None)
    hz_x = next((p for p in hz_12.path_evals if p.path_id == "M1.x"), None) if hz_12 else None
    check(
        "C5",
        "高阻判例：[12,13) 明确高阻解除，[10,12)=2 拍与 [13,14)=1 拍均不报",
        len(highz.alarms) == 0
        and hz_intervals == [(10, 12, 2), (13, 14, 1)]
        and hz_12 is not None
        and hz_12.state == "released"
        and hz_12.reason == "invalid_drive"
        and hz_x is not None
        and hz_x.raw_value == "0z"
        and hz_x.mapped_value == "z",
        f"alarms={len(highz.alarms)}; subthreshold={hz_intervals}; "
        f"span12={hz_12.state if hz_12 else None}/{hz_12.reason if hz_12 else None}; "
        f"x={hz_x.raw_value if hz_x else None}->{hz_x.mapped_value if hz_x else None}",
    )

    gp_runs = [(r.interval.start, r.interval.end, r.length) for r in gap_pending.subthreshold_runs]
    gc = gap_pending.gap_candidates[0] if gap_pending.gap_candidates else None
    pe_pending = next((r for r in pending_ledger["records"] if r["evidence_id"] == "PE-001"), None)
    check(
        "C6",
        "缺录基线：无确认告警；前段 [10,12)、后段 [13,15) 各 2 拍；可能首报范围 [13,13] 待复核",
        len(gap_pending.alarms) == 0
        and gp_runs == [(10, 12, 2), (13, 15, 2)]
        and gc is not None
        and gc.gap.start == 12 and gc.gap.end == 13
        and gc.earliest_possible_alarm == 13
        and gc.possible_first_report_range == {"start": 13, "end": 13}
        and gc.cannot_confirm_at_13 is True
        and gc.cannot_declare_no_alarm is True
        and pending_ledger["pending_count"] == 1
        and pe_pending is not None
        and pe_pending["status"] == "pending_review",
        f"runs={gp_runs}; candidate={gc.to_dict() if gc else None}; "
        f"ledger_pending={pending_ledger['pending_count']}",
    )

    gs_12 = next((s for s in gap_supplemented.spans if s.start == 12 and s.end == 13), None)
    pe_final = next((r for r in final_ledger.records if r["evidence_id"] == "PE-001"), None)
    check(
        "C7",
        "补高阻后：[12,13) 落为补片高阻解除，无候选、无告警；PE-001 核销且不再列为可能告警",
        len(gap_supplemented.alarms) == 0
        and len(gap_supplemented.gap_candidates) == 0
        and gs_12 is not None
        and gs_12.state == "released"
        and gs_12.reason == "supplemented_highz"
        and gs_12.coverage == "supplemented_gap"
        and pe_final is not None
        and pe_final["status"] == "cleared_supplemented_highz"
        and final_ledger.pending_records() == []
        and final_ledger.possible_alarms() == [],
        f"supp_span12={gs_12.state if gs_12 else None}/{gs_12.reason if gs_12 else None} "
        f"coverage={gs_12.coverage if gs_12 else None}; "
        f"pe_status={pe_final['status'] if pe_final else None}; "
        f"possible={final_ledger.possible_alarms()}",
    )

    tr = switch.alarms[0] if switch.alarms else None
    check(
        "C8",
        "告警可回溯到原波形、真实连续开始点与实际接线",
        tr is not None
        and tr.primary_vcd == "waveforms/case_switch.vcd"
        and tr.wiring_version == "WO-DIRECT"
        and tr.start_evidence[0].vcd_file == "case_switch.vcd"
        and all(p.vcd_reference for p in tr.threshold_evidence)
        and tr.to_dict()["trace"]["can_trace_to_waveform"] is True,
        f"trace={tr.to_dict()['trace'] if tr else None}",
    )

    check(
        "C9",
        "全部工单 VCD 引用均能在波形中解析（vcdvcd）",
        not ref_problems,
        "；".join(ref_problems) if ref_problems else "所有 path.vcd_reference 均命中 references_to_ids",
    )
    return checks


def run_full_audit(
    fixtures_dir: Optional[str | Path] = None,
    output_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    fixtures = Path(fixtures_dir) if fixtures_dir else DEFAULT_FIXTURES
    output = Path(output_dir) if output_dir else DEFAULT_OUTPUT
    output.mkdir(parents=True, exist_ok=True)

    orders = WorkOrderBook.load(fixtures / "work_orders.json")
    receipts = ReceiptBook.load(fixtures / "receipts.json")
    manifest = RecordingManifest.load(fixtures / "recording_manifest.json")

    # 收集所有 VCD 的引用集合，校验工单引用
    known_refs: set[str] = set()
    for seg in manifest.segments.values():
        from .waveform import WaveformBundle

        bundle = WaveformBundle(manifest.resolve_vcd(seg.vcd))
        known_refs |= bundle.known_references
        if seg.supplement is not None:
            sup = WaveformBundle(manifest.resolve_vcd(seg.supplement.vcd))
            known_refs |= sup.known_references
    ref_problems = orders.validate_references(known_refs)

    receipt_audit = verify_receipts(manifest, orders, receipts, stable_tick=10)

    switch = analyze_segment(
        manifest.segment("CASE-SWITCH-12"), orders.version("WO-DIRECT"),
        manifest, apply_supplement=False, alarm_id_prefix="ALM-SW",
    )
    highz = analyze_segment(
        manifest.segment("CASE-HIGHZ-12"), orders.version("WO-DIRECT"),
        manifest, apply_supplement=False, alarm_id_prefix="ALM-HZ",
    )
    gap_pending = analyze_segment(
        manifest.segment("CASE-GAP-12"), orders.version("WO-DIRECT"),
        manifest, apply_supplement=False, alarm_id_prefix="ALM-GAP",
    )
    gap_supplemented = analyze_segment(
        manifest.segment("CASE-GAP-12"), orders.version("WO-DIRECT"),
        manifest, apply_supplement=True, alarm_id_prefix="ALM-GAPS",
    )

    ledger_path = output / "continuity_ledger.json"
    if ledger_path.exists():
        ledger_path.unlink()
    ledger = ContinuityLedger(ledger_path)
    pe_record = ledger.open_pending(
        gap_pending.gap_candidates[0],
        segment_id="CASE-GAP-12",
        run_label="phase1-gap-baseline（主记录缺录，未补片）",
        evidence_id="PE-001",
        basis_extra={"fixture_prompt_case": "把 [12,13) 这一拍换成缺录"},
    )
    pending_ledger_dict = copy.deepcopy(ledger.to_dict())

    supplement_detail = (
        "补片 fixtures/waveforms/case_gap_supplement_highz.vcd 显示缺口拍 "
        "[12,13) 的 bench.X[1:0]=b0z，工单原位 bit0 为高阻 z，"
        "碰撞条件不成立（真实恢复）；后段 [13,15) 仍为 2 拍，不足门槛。"
    )
    ledger.resolve_supplemented_highz(
        evidence_id="PE-001",
        run_label="phase2-supplement-highz（后续补上高阻）",
        detail=supplement_detail,
        resolved_timeline=[s.to_dict() for s in gap_supplemented.spans],
    )

    checks = _build_self_checks(
        receipt_audit, switch, highz, gap_pending, gap_supplemented,
        pending_ledger_dict, ledger, ref_problems,
    )
    all_passed = all(c["passed"] for c in checks)

    result: Dict[str, Any] = {
        "schema": "collision-audit-result/v1",
        "generated_at": _now(),
        "fixtures_dir": str(fixtures),
        "output_dir": str(output),
        "inputs": {
            "work_order_versions": list(orders.versions.keys()),
            "receipt_ids": list(receipts.receipts.keys()),
            "segments": list(manifest.segments.keys()),
            "seals": list(manifest.seals.keys()),
        },
        "receipt_audit": _receipt_audit_json(receipt_audit),
        "cases": {
            "CASE-SWITCH-12": switch.to_dict(),
            "CASE-HIGHZ-12": highz.to_dict(),
            "CASE-GAP-12-PENDING": gap_pending.to_dict(),
            "CASE-GAP-12-SUPPLEMENTED": gap_supplemented.to_dict(),
        },
        "ledger": ledger.to_dict(),
        "ledger_phase_snapshots": {
            "after_open_pending": pending_ledger_dict,
        },
        "self_check": {"checks": checks, "all_passed": all_passed},
        "pe_record_opened": pe_record["evidence_id"],
    }

    (output / "audit_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    # 单独固化“缺录待复核”证据原件（补片核销前的状态），满足保留一条
    # 待复核连续性证据的归档要求；台账则继续记录其后续核销轨迹。
    pending_record = copy.deepcopy(pending_ledger_dict["records"][0])
    (output / "continuity_evidence_PE-001_pending.json").write_text(
        json.dumps(pending_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output / "audit_report.md").write_text(
        render_full_report(result), encoding="utf-8"
    )
    pending_result = dict(result)
    pending_result["ledger"] = pending_ledger_dict
    (output / "report_gap_pending.md").write_text(
        render_gap_pending_report(pending_result), encoding="utf-8"
    )

    summary = {
        "all_self_checks_passed": all_passed,
        "checks_total": len(checks),
        "checks_failed": [c["id"] for c in checks if not c["passed"]],
        "confirmed_alarms": {
            cid: [a["alarm_time"] for a in result["cases"][cid]["confirmed_alarms"]]
            for cid in ["CASE-SWITCH-12", "CASE-HIGHZ-12",
                        "CASE-GAP-12-PENDING", "CASE-GAP-12-SUPPLEMENTED"]
        },
        "pending_evidence": ledger.possible_alarms(),
        "report": str(output / "audit_report.md"),
        "result_json": str(output / "audit_result.json"),
        "ledger_json": str(ledger_path),
    }
    (output / "run_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result
