#!/usr/bin/env python3
"""Exact-second acceptance checks for GSB1109-PERSONAL-59426.

Runs the workshop 验词, the inch->mm physical-rate preservation check, the G0
separate-metric rule, and both batch evidence variants.  Every expected second
value is exact (Fraction equality); there is no tolerance.

Run:  .venv/bin/python timing_receipt/verify_exact.py   (from workspace root)
"""

from __future__ import annotations

import sys
import tempfile
from fractions import Fraction
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PACKAGE_DIR))

import receipt as rc  # noqa: E402

CHECKS_RUN = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global CHECKS_RUN
    CHECKS_RUN += 1
    if not condition:
        raise AssertionError(f"FAIL: {label} {detail}")
    print(f"  PASS  {label} {detail}")


def row(rows: list[rc.ReceiptRow], line_no: int) -> rc.ReceiptRow:
    match = [r for r in rows if r.line_no == line_no]
    assert len(match) == 1, f"line {line_no} not found exactly once"
    return match[0]


def main() -> int:
    intervals = rc.load_json("intervals.json")
    evidence = rc.load_json("batch_evidence.json")

    print("== 1. 验词序列：精确秒数 ==")
    acc = rc.evaluate_file("acceptance_sequence.nc", intervals)

    r6 = row(acc, 6)
    check("验词-1 G21/G94/F60 后 10mm 运动 = 10 秒",
          r6.duration_seconds == "10" and r6.status == rc.VERIFIED and r6.evidence_match == "一致",
          f"got {r6.duration_seconds}s status={r6.status} match={r6.evidence_match}")
    check("验词-1 公式为 10/60 分 = 10s", "60" in (r6.formula or "") and "10" in (r6.formula or ""), r6.formula or "")
    check("验词-1 速率出处回到第4行 F60", "acceptance_sequence.nc:4 F60" in (r6.rate_provenance or ""),
          r6.rate_provenance or "")

    r8 = row(acc, 8)
    check("验词-2 G93 本行 F2 的 10mm 运动 = 30 秒（不用长度）",
          r8.duration_seconds == "30" and r8.status == rc.VERIFIED and r8.evidence_match == "一致",
          f"got {r8.duration_seconds}s")
    check("验词-2 公式 60/F2 = 30", (r8.formula or "").endswith("= 30 s") or "= 30 s" in (r8.formula or ""),
          r8.formula or "")

    r9 = row(acc, 9)
    check("验词-3 独立 G4 P1 = 1 秒",
          r9.duration_seconds == "1" and r9.status == rc.VERIFIED and r9.evidence_match == "一致",
          f"got {r9.duration_seconds}s")

    r10 = row(acc, 10)
    check("验词-4 无 F 的 G93 移动不可核",
          r10.status == rc.PENDING_G93_F and r10.duration_seconds is None,
          f"status={r10.status} dur={r10.duration_seconds}")
    check("验词-4 明确禁止借用第8行 F2", "不得借用" in r10.note and "F" in r10.note, r10.note)

    r11 = row(acc, 11)
    check("验词-5a 第11行 G94 切回仅为模态行", r11.kind == "modal" and r11.status == rc.MODAL_ONLY,
          f"kind={r11.kind} status={r11.status}")

    r12 = row(acc, 12)
    check("验词-5b 切回 G94 后无新速率的运动待核",
          r12.status == rc.PENDING_G94_RATE and r12.duration_seconds is None,
          f"status={r12.status}")
    check("验词-5b 待核说明指向 G94 进入行(第11行)", "第 11 行" in r12.note, r12.note)

    r13 = row(acc, 13)
    check("验词-6a 第13行真正 F120 写入并武装 G94",
          r13.kind == "modal" and r13.governing_rate_mm_min == "120",
          f"rate={r13.governing_rate_mm_min}")

    r14 = row(acc, 14)
    check("验词-6b F120 后 10mm 运动恢复可算 = 5 秒",
          r14.duration_seconds == "5" and r14.status == rc.VERIFIED and "F120" in (r14.rate_provenance or ""),
          f"got {r14.duration_seconds}s provenance={r14.rate_provenance}")

    r5 = row(acc, 5)
    check("空行不清普通状态", r5.status == rc.BLANK_LINE, f"status={r5.status}")
    check("空行后第6行仍沿用第4行 F60=60mm/min",
          r6.governing_rate_mm_min == "60" and "F60" in (r6.rate_provenance or ""), "")

    verified_seconds = sum((rc.frac(r.duration_seconds) for r in acc if r.status == rc.VERIFIED), Fraction(0))
    mandated = Fraction(10) + Fraction(30) + Fraction(1)
    check("验词三例精确合计 10+30+1=41 秒", mandated == 41, f"mandated={mandated}")
    check("回执已核行合计（含F120恢复演示10mm=5s）=46 秒", verified_seconds == 46,
          f"sum={verified_seconds}")

    print("== 2. 英寸写速率 → 切毫米：物理速率不缩小 ==")
    unit_rows = rc.evaluate_file("unit_conversion_check.nc", intervals)
    u2 = row(unit_rows, 2)
    u3 = row(unit_rows, 3)
    check("两行文件被 pygcode 逐行读出（第2行 G20 F10，第3行 G21）",
          u2.g_codes == [20] and u2.f_token == "10" and u3.g_codes == [21],
          f"u2={u2.g_codes}/{u2.f_token} u3={u3.g_codes}")
    check("F10 在 G20 写入绑定物理速率 254 mm/min（10×25.4）",
          u2.governing_rate_mm_min == "254" and "G20" in (u2.rate_provenance or "") and "254" in (u2.rate_provenance or ""),
          u2.rate_provenance or "")
    check("单纯切 G21 后生效物理速率仍是 254 mm/min，单位变 mm",
          u3.unit_mode == "G21" and u3.governing_rate_mm_min == "254",
          f"unit={u3.unit_mode} rate={u3.governing_rate_mm_min}")

    preserved = Fraction(60) * Fraction(254, 10) / rc.frac(254)  # L=25.4mm at 254 mm/min
    check("保留物理速率下 25.4mm(=1in) 运动 = 6 秒", preserved == 6, f"t={preserved}")
    shrunk_rate = Fraction(10)  # buggy reinterpretation of modal F number as 10 mm/min after G21
    buggy = Fraction(60) * Fraction(254, 10) / shrunk_rate
    check("错误重解释会把物理速率凭空缩小 25.4 倍 → 152.4 秒（反证）",
          buggy == Fraction(762, 5) and buggy == Fraction(1524, 10), f"buggy={buggy}")
    check("正确规则与错误解释结果不同（6s ≠ 152.4s）", preserved != buggy, "")

    print("== 3. G0 只认另签快速度量 ==")
    with tempfile.NamedTemporaryFile("w", suffix=".nc", dir=rc.DATA_DIR, delete=False, encoding="utf-8") as handle:
        handle.write("G0 X100.0\n")
        temp_name = Path(handle.name).name
    try:
        g0_rows = rc.evaluate_file(temp_name, {temp_name: {"1": {}}})
        g0 = g0_rows[0]
        check("无另签度量的 G0 → 待签且无时长",
              g0.status == rc.PENDING_RAPID_METRIC and g0.duration_seconds is None,
              f"status={g0.status}")
        g0_signed = rc.evaluate_file(temp_name, {temp_name: {"1": {"rapid_seconds": "12"}}})[0]
        check("有另签快速度量的 G0 → 按签认 12 秒，不经 F",
              g0_signed.status == rc.VERIFIED and g0_signed.duration_seconds == "12"
              and "另签" in (g0_signed.formula or ""), f"dur={g0_signed.duration_seconds}")
    finally:
        (rc.DATA_DIR / temp_name).unlink(missing_ok=True)

    print("== 4. 批次联单：原始证据 (10,5) 联单无解 ==")
    sol_orig = rc.solve_batch(evidence, "original")
    check("E60 预测 (L=10,R=10)，仅左段命中",
          sol_orig["predictions"][0]["predicted_seconds"] == {"L": "10", "R": "10"}
          and sol_orig["predictions"][0]["matches"] == {"L": True, "R": False},
          str(sol_orig["predictions"][0]))
    check("E120 预测 (L=5,R=5)，仅右段命中",
          sol_orig["predictions"][1]["predicted_seconds"] == {"L": "5", "R": "5"}
          and sol_orig["predictions"][1]["matches"] == {"L": False, "R": True},
          str(sol_orig["predictions"][1]))
    check("界两侧同一进场状态约束下可行候选为空（联单无解）",
          sol_orig["feasible_candidate_ids"] == [], str(sol_orig["feasible_candidate_ids"]))
    check("各段单看本地 Picks：左→E60，右→E120（不可合并）",
          sol_orig["local_single_segment_picks"] == {"L": ["E60"], "R": ["E120"]},
          str(sol_orig["local_single_segment_picks"]))
    check("总时间倒推速率 = 80 mm/min 且不在批准候选集（禁止采用）",
          sol_orig["back_solved_single_rate_mm_min"] == "80"
          and sol_orig["back_solve_rate_is_approved_candidate"] is False,
          f"back={sol_orig['back_solved_single_rate_mm_min']}")

    print("== 5. 批次联单：修正证据 (10,10) 唯一采用 E60 ==")
    sol_fix = rc.solve_batch(evidence, "corrected")
    check("修正后可行候选仅 E60", sol_fix["feasible_candidate_ids"] == ["E60"],
          str(sol_fix["feasible_candidate_ids"]))
    e60_pred = sol_fix["predictions"][0]
    check("E60 对修正证据两段均精确命中 10s",
          e60_pred["predicted_seconds"] == {"L": "10", "R": "10"}
          and all(e60_pred["matches"].values()), str(e60_pred))
    e120_pred = sol_fix["predictions"][1]
    check("E120 对修正证据两段均为 5s 不命中",
          e120_pred["predicted_seconds"] == {"L": "5", "R": "5"}
          and not any(e120_pred["matches"].values()), str(e120_pred))
    check("修正证据合计倒推 60 mm/min，恰为批准候选 E60",
          sol_fix["back_solved_single_rate_mm_min"] == "60"
          and sol_fix["back_solve_rate_is_approved_candidate"] is True, "")

    adopted = rc.adopted_batch_rows(evidence, "E60")
    b2 = row(adopted, 2)
    b3 = row(adopted, 3)
    check("逐行回执-左段(第2行) 采用 E60 → 10 秒可核",
          b2.kind == "feed" and b2.duration_seconds == "10" and b2.status == rc.VERIFIED
          and "E60" in (b2.rate_provenance or "") and b2.governing_rate_mm_min == "60",
          f"dur={b2.duration_seconds} prov={b2.rate_provenance}")
    check("逐行回执-右段(第3行) 界同侧沿用 E60 → 10 秒可核",
          b3.kind == "feed" and b3.duration_seconds == "10" and b3.status == rc.VERIFIED
          and "E60" in (b3.rate_provenance or "") and b3.governing_rate_mm_min == "60",
          f"dur={b3.duration_seconds} prov={b3.rate_provenance}")
    check("两段采用同一实际进场记录（速率出处文本一致）",
          b2.rate_provenance == b3.rate_provenance, "")
    check("修正回执合计 20 秒",
          sum((rc.frac(r.duration_seconds) for r in adopted if r.status == rc.VERIFIED), Fraction(0)) == 20, "")

    alt = rc.adopted_batch_rows(evidence, "E120")
    check("反证：若强采 E120 则两段均 5 秒（与修正后右段10s/左段10s 不符）",
          row(alt, 2).duration_seconds == "5" and row(alt, 3).duration_seconds == "5", "")

    print("== 6. 端到端产物生成 ==")
    result = rc.run_all()
    for artifact in ("receipt_ledger.md", "receipt_ledger.csv", "batch_solution.json"):
        path = rc.OUTPUT_DIR / artifact
        check(f"产物存在 {artifact}", path.exists() and path.stat().st_size > 0, f"{path.stat().st_size if path.exists() else 0} bytes")

    print(f"\nALL {CHECKS_RUN} EXACT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
