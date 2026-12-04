#!/usr/bin/env python
"""Trusted usage-mean reporting over Whisper tiers with provenance reconciliation.

Subcommands:
  demo     Materialize the GSB1109-PERSONAL-59498 narrative as real Whisper
           files plus signed evidence, run every story stage and check the
           required numbers and guardrails.
  report   Reconcile a JSON evidence manifest for an arbitrary time window.

Examples:
  bin/whisper-usage-report.py demo
  bin/whisper-usage-report.py demo --json
  bin/whisper-usage-report.py report --manifest evidence.json \\
      --start 1796054400 --end 1796058000 --tier 1800 --revision 2
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import usage_reconcile as ur  # noqa: E402

try:
    import whisper  # noqa: E402
except ImportError:
    whisper = None


def _check(checks, name, condition, detail=""):
    checks.append({"name": name, "passed": bool(condition), "detail": detail})
    return bool(condition)


def _bucket_segment(report, bucket_start):
    return next(
        segment
        for segment in report.precise_segments
        if segment.key and segment.key.bucket_start == bucket_start
    )


def run_demo(args) -> int:
    late_value = float(args.late_value)
    scenario = ur.build_canonical_scenario(late_value=late_value, workdir=args.workdir)
    stages = ur.run_canonical_stages(scenario)
    checks = []
    out = []

    out.append("=" * 78)
    out.append("GSB1109-PERSONAL-59498 用量可信均值与缺记录核对演示")
    out.append("工作目录(真实 Whisper 文件): %s" % scenario.workdir)
    out.append("细层: %s" % scenario.fine_path)
    out.append("粗层: %s" % scenario.coarse_path)
    out.append("=" * 78)

    rev1 = stages["hour_rev1"]
    out.append("\n[阶段1] 前半小时细记录佚失，前桶签证书证 60/6；后半小时三条细记录 12")
    out.append(rev1.format_text(scenario.tz))
    initial_ok = (
        rev1.total_sum == 72.0 and
        rev1.total_count == 9 and
        rev1.mean == 8.0 and
        rev1.fully_precise
    )
    _check(checks, "整点初报为 72/9（和72 数9 均值8）", initial_ok, rev1.totals_text())
    hourly_cross_ok = any(
        item["evidence_id"] == "EVID-HOUR-SIGNED-72-9" and
        item["matches_at_its_revision"]
        for item in rev1.cross_checks
    )
    _check(checks, "小时旁证 EH@rev1 与初报 72/9 交叉一致", hourly_cross_ok)

    sub = stages["subwindow_0017_rev1"]
    out.append("\n[阶段2] 结束挪到 00:17 的子窗（00:00~00:17，切穿前半小时桶）")
    out.append(sub.format_text(scenario.tz))
    uncovered = sub.uncovered_segments
    sub_seg = uncovered[0] if uncovered else None
    subwindow_ok = (
        sub.total_sum is None and
        not sub.fully_precise and
        len(uncovered) == 1 and
        sub_seg is not None and
        sub_seg.start == scenario.hour_start and
        sub_seg.end == scenario.subwindow_end and
        ("切穿" in sub_seg.reason or "比例" in sub_seg.reason)
    )
    _check(
        checks,
        "00:17 子窗不给精确均值（禁止按桶平均比例截取）",
        subwindow_ok,
        "totals=%s uncovered=%d" % (sub.totals_text(), len(uncovered)),
    )
    coarse_ref_ok = (
        sub_seg is not None and
        sub_seg.coarse_reference is not None and
        sub_seg.coarse_reference["total"] == 60.0 and
        sub_seg.coarse_reference["count"] == 6
    )
    _check(checks, "子窗仍保留整桶 60/6 旁证参考但不参与截取", coarse_ref_ok)

    if whisper is not None:
        now = scenario.hour_end
        auto_info = whisper.fetch(
            scenario.fine_path, scenario.hour_start, scenario.hour_end, now=now
        )
        forced = whisper.fetch(
            scenario.fine_path,
            scenario.hour_start,
            scenario.hour_end,
            now=now,
            archiveToSelect=1800,
        )
        selected = scenario.fine_source.selected_archive(
            scenario.hour_start, scenario.hour_end, archive_to_select="30m"
        )
        tier_ok = (
            auto_info[0][2] == 1 and
            forced[0][2] == 1800 and
            selected["secondsPerPoint"] == 1800
        )
        invalid_ok = False
        try:
            whisper.fetch(
                scenario.fine_path,
                scenario.hour_start,
                scenario.hour_end,
                now=now,
                archiveToSelect="2s",
            )
        except ValueError:
            invalid_ok = True
        tier_detail = (
            "auto_step=%s forced_step=%s selected=%s invalid_granularity_raised=%s"
            % (
                auto_info[0][2],
                forced[0][2],
                selected["secondsPerPoint"],
                invalid_ok,
            )
        )
        _check(
            checks,
            "普通 fetch 保留自动选档；强制档沿 archiveToSelect 的 "
            "secondsPerPoint=1800 口径，非法档报错",
            tier_ok and invalid_ok,
            tier_detail,
        )
        coarse_reader = ur.WhisperFineSource(
            scenario.coarse_path, source_file="usage_coarse.wsp", now=scenario.hour_end
        )
        coarse_half = coarse_reader.fetch_samples(
            scenario.hour_start, scenario.hour_end, archive_to_select=1800
        )
        coarse_hour = coarse_reader.fetch_samples(
            scenario.hour_start, scenario.hour_end, archive_to_select=3600
        )
        out.append("\n[Whisper 粗层现状] 旧粗层只留平均值、丢样本计数：")
        out.append(
            "  强制 1800s 档读到两个半小时桶均值 %s（对应 60/6 的均值10 与 12/3 的均值4，"
            "但计数 6/3 已不可得）" % [sample.value for sample in coarse_half]
        )
        out.append(
            "  强制 3600s 档读到平均再聚合值 %s（对两个桶均值做无权重平均=(10+4)/2=7，"
            "并非按样本数加权的可信均值 72/9=8）" % [sample.value for sample in coarse_hour]
        )
        out.append("  => 必须用签过的桶旁证登记的 count/sum 才能复原 72/9。")

    rev2 = stages["hour_rev2_corrected"]
    out.append("\n[阶段3] 更正说明：前桶原含 10 的一笔改为 8（采用底证 EVID-B1-SIGNED-60-6）")
    out.append(rev2.format_text(scenario.tz))
    correction = rev2.corrections_applied[0] if rev2.corrections_applied else {}
    corrected_totals_ok = (
        rev2.total_sum == 70.0 and rev2.total_count == 9 and rev2.fully_precise
    )
    _check(checks, "更正后整点报 70/9", corrected_totals_ok, rev2.totals_text())
    correction_chain_ok = (
        correction.get("correction_id") == "CORR-B1-10-TO-8" and
        correction.get("base_attestation_id") == "EVID-B1-SIGNED-60-6" and
        correction.get("old_value") == 10.0 and
        correction.get("new_value") == 8.0 and
        correction.get("delta") == -2.0 and
        correction.get("result_total") == 58.0 and
        correction.get("result_count") == 6
    )
    _check(checks, "更正审计记录采用原签证书证且 delta=-2、桶结果 58/6", correction_chain_ok)
    version_mix_ok = any(
        warning["type"] == "mixed_versions" and
        "EVID-HOUR-SIGNED-72-9" in warning["message"]
        for warning in rev2.version_warnings
    )
    hourly_stale_ok = any(
        item["evidence_id"] == "EVID-HOUR-SIGNED-72-9" and
        item["matches_at_its_revision"] and
        item["stale_against_current"]
        for item in rev2.cross_checks
    )
    overlap_ok = any(
        item["evidence_id"] == "EVID-HOUR-SIGNED-72-9" for item in rev2.overlaps
    )
    _check(
        checks,
        "修订前小时旁证与修订后半小时合成的重叠/版本混用被识别",
        version_mix_ok and hourly_stale_ok and overlap_ok,
    )
    missing_loss_ok = any(
        item["loss_id"] == "LOSS-B1-FINE-01" and
        item["expected_count"] == 6 and
        item["corroborated_by"] == "EVID-B1-SIGNED-60-6"
        for item in rev2.missing_records
    )
    _check(checks, "缺原记录清单包含佚失的前半小时细块（应有6条，旁证 E1）", missing_loss_ok)

    rev3 = stages["hour_rev3_label_hold"]
    out.append("\n[阶段4] 同标签原发生写入现细层，归属未证明 -> 报缺归属，不加不扣")
    out.append(rev3.format_text(scenario.tz))
    pending = rev3.pending_attributions
    hold_totals_ok = rev3.total_sum == 70.0 and rev3.total_count == 9
    _check(checks, "归属未决时整点仍为 70/9", hold_totals_ok, rev3.totals_text())
    pending_ok = (
        len(pending) == 1 and
        pending[0]["label"] == scenario.late_label and
        "不能既加新读数又确定扣旧" in pending[0]["reason"] and
        pending[0]["value"] == late_value
    )
    _check(
        checks,
        "同标签被列为缺归属且说明不能既加新读数又确定扣旧",
        pending_ok,
        json.dumps(pending, ensure_ascii=False),
    )
    b1_seg = _bucket_segment(rev3, scenario.first_bucket_start)
    hold_bucket_ok = b1_seg.total == 58.0 and b1_seg.count == 6
    _check(
        checks,
        "前桶仍为更正后的 58/6，未把新读数加进去也未确定扣旧",
        hold_bucket_ok,
    )

    tamper_ok = False
    try:
        bad = ur.make_attestation(
            "BAD-SIG",
            scenario.source_file,
            ur.HALF_HOUR,
            scenario.first_bucket_start,
            1,
            1.0,
            key="a-different-signing-key",
        )
        ur.EvidenceLedger(signing_key=scenario.signing_key).add_attestation(bad)
    except ur.InvalidSignature:
        tamper_ok = True
    _check(checks, "伪造/错签证据被签名校验拒绝", tamper_ok)

    rev4 = stages["hour_rev4_certified"]
    out.append("\n[阶段5] 独立签单证明底账原未计且时间在前桶 -> 允许算入并增计数")
    out.append(rev4.format_text(scenario.tz))
    expected_sum = 70.0 + late_value
    certified_totals_ok = (
        rev4.total_sum == expected_sum and
        rev4.total_count == 10 and
        rev4.fully_precise
    )
    _check(
        checks,
        "签单后整点为 (70+新读数)/10",
        certified_totals_ok,
        "%s expected %s/10" % (rev4.totals_text(), ur.fmt_count_sum(expected_sum, 10)),
    )
    cert_b1 = _bucket_segment(rev4, scenario.first_bucket_start)
    admission_ok = (
        rev4.pending_attributions == [] and
        any(item.get("id") == "CERT-LATE-NOT-IN-LEDGER" for item in rev4.evidence_used) and
        cert_b1.total == 58.0 + late_value and
        cert_b1.count == 7
    )
    _check(checks, "缺归属清空且前桶变为 58+读数 / 7", admission_ok)

    latest = stages["hour_latest"]
    latest_ok = latest.total_sum == rev4.total_sum and latest.total_count == rev4.total_count
    _check(checks, "未钉版本的最新报告与 revision=4 一致", latest_ok)

    source = scenario.fine_source
    cache_ok = source.fetch_calls >= 1 and source.cache_hits >= 1
    _check(
        checks,
        "更正/核对只走已登记证据与读缓存，不重复重读未受影响的归档窗口",
        cache_ok,
        "whisper_fetch_calls=%d cache_hits=%d" % (source.fetch_calls, source.cache_hits),
    )

    out.append("\n" + "=" * 78)
    out.append("核对结果：%d/%d 通过" % (sum(1 for item in checks if item["passed"]), len(checks)))
    for check in checks:
        detail = ("- " + check["detail"]) if check["detail"] and not check["passed"] else ""
        out.append("[%s] %s %s" % ("PASS" if check["passed"] else "FAIL", check["name"], detail))
    out.append("=" * 78)

    text = "\n".join(out)
    if args.json:
        payload = {
            "checks": checks,
            "stages": {name: report.to_dict() for name, report in stages.items()},
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(text)
    return 0 if all(item["passed"] for item in checks) else 1


def run_report(args) -> int:
    with open(args.manifest, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    ledger = ur.EvidenceLedger.from_manifest(manifest)
    query = manifest.get("query", {})
    start = args.start if args.start is not None else query.get("start")
    end = args.end if args.end is not None else query.get("end")
    tier = args.tier if args.tier is not None else query.get("tier")
    revision = args.revision if args.revision is not None else query.get("revision")
    source_file = args.source_file or query.get("source_file")
    if start is None or end is None:
        raise SystemExit(
            "[ERROR] report requires --start and --end "
            "(or query.start/query.end in the manifest)"
        )
    reconciler = ur.Reconciler(ledger=ledger, source_file=source_file)
    report = reconciler.report(int(start), int(end), tier=tier, revision=revision)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, default=str))
    else:
        print(report.format_text())
    return 0 if report.fully_precise else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whisper-usage-report.py",
        description="Provenance-aware trusted mean reporting over Whisper tiers.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="run the GSB1109-PERSONAL-59498 scenario")
    demo.add_argument(
        "--late-value",
        type=float,
        default=6.0,
        help="measured value of the late labeled occurrence (default: 6)",
    )
    demo.add_argument(
        "--workdir",
        default=None,
        help="directory for the materialized Whisper files (default: temp directory)",
    )
    demo.add_argument("--json", action="store_true", help="emit checks and stage reports as JSON")
    demo.set_defaults(func=run_demo)

    report = sub.add_parser("report", help="reconcile a JSON evidence manifest")
    report.add_argument("--manifest", required=True, help="evidence manifest JSON")
    report.add_argument("--start", type=int, default=None)
    report.add_argument("--end", type=int, default=None)
    report.add_argument("--tier", default=None,
                        help="forced tier seconds, e.g. 1800 or 30m")
    report.add_argument("--revision", type=int, default=None)
    report.add_argument("--source-file", default=None)
    report.add_argument("--json", action="store_true")
    report.set_defaults(func=run_report)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
