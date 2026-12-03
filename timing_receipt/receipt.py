#!/usr/bin/env python3
"""Batch cycle-time receipt engine for GSB1109-PERSONAL-59426.

Only the pygcode-readable lines survive.  The true feed length of every
original segment is supplied externally (``data/intervals.json``); this module
never rebuilds geometry and never sends commands to field equipment.

Workshop-confirmed machine rules implemented here
-------------------------------------------------
* G94 feed: ``F`` is in the physical units/minute of the G20/G21 mode active
  when the F word is written.  The physical rate bound at that write survives a
  pure unit switch (G20 <-> G21); the F number is not reinterpreted under the
  new unit mode.
* Entering G94 (including re-entry from G93) requires an explicit F write
  before a G94 move is computable.
* Under G93 every line that performs an actual feed move must carry its own F;
  the move duration is ``1/F`` minutes (``60/F`` seconds).  A G93 move without
  a line-local F is unverifiable and never borrows an earlier line's F.
* A standalone G4 dwell has ``P`` in seconds.
* G0 rapid moves only accept a separately signed rapid-movement metric; their
  duration is never derived from F.
* Blank / comment-only lines do not clear modal state.

All timing arithmetic is exact (``fractions.Fraction``); acceptance seconds are
compared with zero tolerance.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import re
import sys
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[1]
SRC_DIR = WORKSPACE / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pygcode import Line  # noqa: E402

PACKAGE_DIR = Path(__file__).resolve().parent
DATA_DIR = PACKAGE_DIR / "data"
OUTPUT_DIR = PACKAGE_DIR / "output"

MM_PER_INCH = Fraction(127, 5)  # 25.4 mm per inch, exact

# Receipt statuses
VERIFIED = "可核"
PENDING_G93_F = "待核·G93本行缺F"
PENDING_G94_RATE = "待核·进G94后无新速率"
PENDING_RAPID_METRIC = "待签·G0需另签快速度量"
MODAL_ONLY = "模态写入·无时长"
BLANK_LINE = "空行/注释·状态保持"
PENDING_LENGTH = "待核·缺外部真实长度"

_TOKEN_RE = {
    letter: re.compile(r"(?<![A-Za-z])" + letter + r"\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
    for letter in "GFXP"
}


def frac(value: Any) -> Fraction:
    """Exact Fraction from a JSON string / int / float / pygcode numeric value."""
    if value is None:
        raise ValueError("cannot convert None to Fraction")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(str(value))
    return Fraction(str(value).strip())


def fmt_seconds(value: Fraction) -> str:
    """Render an exact second value as integer when it is one, else fraction."""
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def token_text(raw_line: str, letter: str) -> str | None:
    match = _TOKEN_RE[letter].search(raw_line)
    return match.group(1) if match else None


def load_json(name: str) -> dict[str, Any]:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


@dataclass
class ReceiptRow:
    file: str
    line_no: int
    raw: str
    kind: str
    g_codes: list[int] = field(default_factory=list)
    f_token: str | None = None
    p_token: str | None = None
    unit_mode: str | None = None
    feed_mode: str | None = None
    governing_rate_mm_min: str | None = None
    rate_provenance: str | None = None
    length_mm: str | None = None
    formula: str | None = None
    duration_seconds: str | None = None
    status: str = MODAL_ONLY
    note: str = ""
    record_seconds: str | None = None
    evidence_match: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


@dataclass
class EngineState:
    unit_mode: str | None = None
    unit_scale_mm: Fraction = Fraction(1)
    feed_mode: str | None = None
    g94_rate_mm_min: Fraction | None = None
    g94_armed: bool = False
    rate_provenance: str | None = None
    last_g94_entry_line: int | None = None


def evaluate_file(
    file_name: str,
    intervals: dict[str, Any],
    entry: dict[str, Any] | None = None,
) -> list[ReceiptRow]:
    """Parse one pygcode-readable file and produce one receipt row per physical line."""
    path = DATA_DIR / file_name
    length_table = intervals.get(file_name, {})
    entry = entry or {}

    state = EngineState()
    if entry.get("unit_mode"):
        state.unit_mode = entry["unit_mode"]
        state.unit_scale_mm = MM_PER_INCH if entry["unit_mode"] == "G20" else Fraction(1)
    if entry.get("feed_mode"):
        state.feed_mode = entry["feed_mode"]
    if entry.get("physical_rate_mm_per_min") is not None:
        state.g94_rate_mm_min = frac(entry["physical_rate_mm_per_min"])
        state.g94_armed = bool(entry.get("armed", True))
        state.rate_provenance = entry.get("rate_provenance", "联单批准进场记录")
    if entry.get("last_g94_entry_line") is not None:
        state.last_g94_entry_line = entry["last_g94_entry_line"]

    rows: list[ReceiptRow] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = Line(raw)
        words = list(line.block.words) if line.block is not None else []
        g_values = [int(frac(word.value)) for word in words if word.letter == "G"]
        f_token = token_text(raw, "F")
        p_token = token_text(raw, "P")
        f_value = frac(f_token) if f_token is not None else None
        p_value = frac(p_token) if p_token is not None else None
        interval = length_table.get(str(line_no), {})
        length_value = frac(interval["length_mm"]) if interval.get("length_mm") is not None else None
        record_value = frac(interval["record_seconds"]) if interval.get("record_seconds") is not None else None

        row = ReceiptRow(
            file=file_name,
            line_no=line_no,
            raw=raw.strip(),
            kind="blank",
            g_codes=g_values,
            f_token=f_token,
            p_token=p_token,
            unit_mode=state.unit_mode,
            feed_mode=state.feed_mode,
            governing_rate_mm_min=fmt_seconds(state.g94_rate_mm_min) if state.g94_rate_mm_min is not None else None,
            rate_provenance=state.rate_provenance,
            length_mm=fmt_seconds(length_value) if length_value is not None else None,
            record_seconds=fmt_seconds(record_value) if record_value is not None else None,
        )

        if not words:
            row.kind = "blank_or_comment"
            row.status = BLANK_LINE
            row.note = "空行/纯注释行：普通模态状态保持，不清除速率与模式"
            rows.append(row)
            continue

        # --- Modal G words, in source order (pygcode preserves word order). ---
        for g in g_values:
            if g == 20:
                state.unit_mode = "G20"
                state.unit_scale_mm = MM_PER_INCH
            elif g == 21:
                state.unit_mode = "G21"
                state.unit_scale_mm = Fraction(1)
            elif g == 94:
                state.feed_mode = "G94"
                state.g94_armed = False  # entering G94: a fresh explicit F is required
                state.last_g94_entry_line = line_no
            elif g == 93:
                state.feed_mode = "G93"

        # --- F write: bind physical rate at write time under the active units. ---
        line_local_g93_f = False
        if f_value is not None:
            if state.feed_mode == "G93":
                line_local_g93_f = True  # G93 F is line-local inverse-time data
            else:
                physical_rate = f_value * state.unit_scale_mm
                state.g94_rate_mm_min = physical_rate
                state.g94_armed = True
                state.rate_provenance = (
                    f"{file_name}:{line_no} F{f_token} 写入时单位 {state.unit_mode or '未声明(按mm)'}"
                    f" → 物理速率 {fmt_seconds(physical_rate)} mm/min"
                )

        # Refresh modal snapshot for the row (words on this line already applied).
        row.unit_mode = state.unit_mode
        row.feed_mode = state.feed_mode
        row.governing_rate_mm_min = (
            fmt_seconds(state.g94_rate_mm_min) if state.g94_rate_mm_min is not None else None
        )
        row.rate_provenance = state.rate_provenance

        has_dwell = 4 in g_values
        has_rapid = 0 in g_values
        feed_g = next((g for g in g_values if g in (1, 2, 3)), None)

        if has_dwell:
            row.kind = "dwell"
            if p_value is None:
                row.status = PENDING_LENGTH
                row.note = "G4 停留缺少 P 秒值"
            else:
                row.duration_seconds = fmt_seconds(p_value)
                row.formula = f"独立 G4：P{p_token} 按秒 → t = {fmt_seconds(p_value)} s"
                row.status = VERIFIED
                row.note = "停留时长按机台原规则直接取 P 秒"
                if record_value is not None:
                    row.evidence_match = "一致" if record_value == p_value else "不符"
            rows.append(row)
            continue

        if has_rapid:
            row.kind = "rapid"
            signed_metric = interval.get("rapid_seconds")
            if signed_metric is not None:
                rapid_seconds = frac(signed_metric)
                row.duration_seconds = fmt_seconds(rapid_seconds)
                row.formula = f"G0 采用另签快速移动度量 → t = {fmt_seconds(rapid_seconds)} s"
                row.status = VERIFIED
                row.note = "G0 只认另签的快速移动度量，未由 F 推算"
            else:
                row.status = PENDING_RAPID_METRIC
                row.note = "G0 快速移动：无另签快速度量，不能从 F 推导时长，不向设备发指令"
            rows.append(row)
            continue

        if feed_g is not None:
            row.kind = "feed"
            if state.feed_mode == "G93":
                if line_local_g93_f and f_value is not None:
                    duration = Fraction(60) / f_value
                    row.duration_seconds = fmt_seconds(duration)
                    row.formula = (
                        f"G93 本行 F{f_token}：t = 1/F 分 = 60/{f_token} 秒 = {fmt_seconds(duration)} s"
                    )
                    row.status = VERIFIED
                    row.note = "反时间模式时长只由本行 F 决定，外部长度不参与（长度仍登记用于区间对回）"
                    if record_value is not None:
                        row.evidence_match = "一致" if record_value == duration else "不符"
                else:
                    row.status = PENDING_G93_F
                    row.formula = None
                    row.note = (
                        "G93 进给行未在本行写 F：时长不可核；不得借用任何上一行的 F"
                        "（包括前一条 G93 的 F）"
                    )
                rows.append(row)
                continue

            # G94 per-minute feed (or mode not explicitly G93).
            if not state.g94_armed or state.g94_rate_mm_min is None:
                row.status = PENDING_G94_RATE
                entry_hint = (
                    f"最近一次进入 G94 为第 {state.last_g94_entry_line} 行"
                    if state.last_g94_entry_line is not None
                    else "片段内未见 G94 进入行"
                )
                row.note = (
                    f"进入 G94 后尚未明写速率即遇进给运动（{entry_hint}）；"
                    "旧 F 不跨 G93 往返复用，须等本行之前的新 F 写入"
                )
                rows.append(row)
                continue

            if length_value is None:
                row.status = PENDING_LENGTH
                row.note = "G94 速率已生效，但外部未给该原段真实长度"
                rows.append(row)
                continue

            duration = Fraction(60) * length_value / state.g94_rate_mm_min
            rate_display = fmt_seconds(state.g94_rate_mm_min)
            row.duration_seconds = fmt_seconds(duration)
            row.formula = (
                f"G94：t = L / v = {fmt_seconds(length_value)} mm / {rate_display} mm/min"
                f" × 60 = {fmt_seconds(duration)} s"
            )
            row.status = VERIFIED
            row.note = f"生效速率出处：{state.rate_provenance}"
            if record_value is not None:
                row.evidence_match = "一致" if record_value == duration else "不符"
            rows.append(row)
            continue

        row.kind = "modal"
        row.status = MODAL_ONLY
        notes = []
        if "G20" in g_values:
            notes.append("单位切英寸：后续 F 写入按 in/min 绑定物理速率")
        if "G21" in g_values:
            notes.append("单位切毫米：已写入物理速率不变")
        if 94 in g_values:
            notes.append("进入 G94：须在下次进给前明写一次 F")
        if 93 in g_values:
            notes.append("进入 G93：每条实际进给行须本行写 F")
        if f_value is not None and state.feed_mode != "G93":
            notes.append(f"F{f_token} 已写入并绑定物理速率 {row.governing_rate_mm_min} mm/min")
        row.note = "；".join(notes) if notes else "模态/辅助行，不直接产生时长"
        rows.append(row)

    return rows


# ---------------------------------------------------------------------------
# Batch joint-evidence solver with the shared-boundary state constraint.
# ---------------------------------------------------------------------------

@dataclass
class CandidatePrediction:
    candidate_id: str
    rate_mm_min: Fraction
    predicted_seconds: dict[str, Fraction]
    matches: dict[str, bool]


def solve_batch(evidence: dict[str, Any], record_key: str) -> dict[str, Any]:
    """Enumerate approved entry candidates against one stopwatch evidence vector.

    The same candidate (same machine state) must govern every segment because the
    segments share one fragment boundary with no mode/rate change at the joint.
    """
    segments = evidence["segments"]
    candidates = evidence["entry_candidates"]
    predictions: list[CandidatePrediction] = []
    feasible: list[str] = []

    for candidate in candidates:
        rate = frac(candidate["physical_rate_mm_per_min"])
        predicted: dict[str, Fraction] = {}
        matches: dict[str, bool] = {}
        for segment in segments:
            length = frac(segment["length_mm"])
            duration = Fraction(60) * length / rate
            predicted[segment["id"]] = duration
            observed = frac(segment["stopwatch_seconds"][record_key])
            matches[segment["id"]] = observed == duration
        predictions.append(
            CandidatePrediction(
                candidate_id=candidate["id"],
                rate_mm_min=rate,
                predicted_seconds=predicted,
                matches=matches,
            )
        )
        if all(matches.values()):
            feasible.append(candidate["id"])

    # Local (single-segment) explanations are computed only to expose the trap:
    # each segment alone picks a different entry tier, which the boundary rule
    # forbids combining.
    local_picks: dict[str, list[str]] = {}
    for segment in segments:
        observed = frac(segment["stopwatch_seconds"][record_key])
        picks = []
        for candidate in candidates:
            rate = frac(candidate["physical_rate_mm_per_min"])
            duration = Fraction(60) * frac(segment["length_mm"]) / rate
            if duration == observed:
                picks.append(candidate["id"])
        local_picks[segment["id"]] = picks

    total_length = sum((frac(s["length_mm"]) for s in segments), Fraction(0))
    total_observed = sum((frac(s["stopwatch_seconds"][record_key]) for s in segments), Fraction(0))
    back_solved_rate = Fraction(60) * total_length / total_observed if total_observed else None
    candidate_rates = {frac(c["physical_rate_mm_per_min"]) for c in candidates}
    back_solve_is_candidate = back_solved_rate in candidate_rates

    return {
        "record_key": record_key,
        "predictions": [
            {
                "candidate_id": p.candidate_id,
                "physical_rate_mm_min": fmt_seconds(p.rate_mm_min),
                "predicted_seconds": {sid: fmt_seconds(sec) for sid, sec in p.predicted_seconds.items()},
                "matches": p.matches,
            }
            for p in predictions
        ],
        "feasible_candidate_ids": feasible,
        "local_single_segment_picks": local_picks,
        "total_length_mm": fmt_seconds(total_length),
        "total_observed_seconds": fmt_seconds(total_observed),
        "back_solved_single_rate_mm_min": fmt_seconds(back_solved_rate) if back_solved_rate is not None else None,
        "back_solve_rate_is_approved_candidate": back_solve_is_candidate,
    }


def adopted_batch_rows(evidence: dict[str, Any], candidate_id: str) -> list[ReceiptRow]:
    """Build the line-by-line receipt under one adopted entry record."""
    candidate = next(c for c in evidence["entry_candidates"] if c["id"] == candidate_id)
    intervals = load_json("intervals.json")
    entry = {
        "feed_mode": candidate["feed_mode"],
        "unit_mode": candidate["unit_mode"],
        "physical_rate_mm_per_min": candidate["physical_rate_mm_per_min"],
        "armed": True,
        "rate_provenance": candidate["entry_record"],
    }
    return evaluate_file(evidence["fragment_file"], intervals, entry=entry)


# ---------------------------------------------------------------------------
# Output rendering
# ---------------------------------------------------------------------------

def render_ledger_markdown(all_rows: dict[str, list[ReceiptRow]], evidence: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# 批次用时回执（pygcode 读行 + 车间原规则）\n")
    lines.append("所有时长均为精确分数运算；`秒` 列整数即精确秒数，无容差。\n")

    title_map = {
        "acceptance_sequence.nc": "一、验词序列（G21/G94/F60 → 10mm；G93 F2；G4 P1；两个待核反例；F120 恢复）",
        "unit_conversion_check.nc": "二、英寸写速率 → 切毫米（物理速率不凭空缩小）",
        "batch_fragment.nc": "三、批次残片：修正证据（右段 10s）下唯一采用 E60 的逐行回执",
    }
    for file_name, rows in all_rows.items():
        lines.append(f"\n## {title_map.get(file_name, file_name)}\n")
        lines.append(
            "| 原行 | 原行文本 | 类型 | 生效单位 | 生效模式 | 本行F | 生效物理速率 mm/min | 外部长度 mm | 公式 | 时长(秒) | 状态 | 停表对照 | 说明 |"
        )
        lines.append("|--:|---|---|---|---|---|---|---:|---|---:|---|---|---|")
        for row in rows:
            match = row.evidence_match or "—"
            lines.append(
                "| {ln} | `{raw}` | {kind} | {unit} | {mode} | {f} | {rate} | {length} | {formula} | **{dur}** | {status} | {match} | {note} |".format(
                    ln=row.line_no,
                    raw=row.raw.replace("|", "\\|"),
                    kind=row.kind,
                    unit=row.unit_mode or "—",
                    mode=row.feed_mode or "—",
                    f=f"F{row.f_token}" if row.f_token is not None else "—",
                    rate=row.governing_rate_mm_min or "—",
                    length=row.length_mm or "—",
                    formula=(row.formula or "—").replace("|", "\\|"),
                    dur=row.duration_seconds or "不可核",
                    status=row.status,
                    match=match,
                    note=row.note.replace("|", "\\|"),
                )
            )

    batch_solution_original = solve_batch(evidence, "original")
    batch_solution_corrected = solve_batch(evidence, "corrected")
    lines.append("\n## 四、联单候选求解（界两侧同一进场状态）\n")
    for label, solution in (("原始证据 左10s/右5s", batch_solution_original),
                            ("修正证据 左10s/右10s", batch_solution_corrected)):
        lines.append(f"### {label}\n")
        lines.append("| 进场候选 | 物理速率 mm/min | 左段预测 s | 左段命中 | 右段预测 s | 右段命中 | 联单可行 |")
        lines.append("|---|---:|---:|:--:|---:|:--:|:--:|")
        for pred in solution["predictions"]:
            p = pred["predicted_seconds"]
            m = pred["matches"]
            lines.append(
                f"| {pred['candidate_id']} | {pred['physical_rate_mm_min']} | "
                f"{p['L']} | {'✓' if m['L'] else '✗'} | {p['R']} | {'✓' if m['R'] else '✗'} | "
                f"{'是' if pred['candidate_id'] in solution['feasible_candidate_ids'] else '否'} |"
            )
        lines.append(
            f"\n- 联单可行候选：{solution['feasible_candidate_ids'] or '**无（联单无解）**'}"
        )
        lines.append(f"- 各段单看本地 Picks：{solution['local_single_segment_picks']}")
        lines.append(
            f"- 证据合计 {solution['total_observed_seconds']}s / 长度合计 {solution['total_length_mm']}mm；"
            f"若倒推单一速率得 {solution['back_solved_single_rate_mm_min']} mm/min，"
            f"该值是否在批准候选集内：{'是' if solution['back_solve_rate_is_approved_candidate'] else '**否（禁止采用）**'}\n"
        )
    return "\n".join(lines) + "\n"


def write_csv(rows_by_file: dict[str, list[ReceiptRow]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [f.name for f in dataclasses.fields(ReceiptRow)]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for rows in rows_by_file.values():
            for row in rows:
                writer.writerow(row.as_dict())


def run_all() -> dict[str, Any]:
    intervals = load_json("intervals.json")
    evidence = load_json("batch_evidence.json")

    acceptance_rows = evaluate_file("acceptance_sequence.nc", intervals)
    unit_rows = evaluate_file(
        "unit_conversion_check.nc", intervals, entry={"feed_mode": "G94"}
    )
    batch_adopted_rows = adopted_batch_rows(evidence, "E60")

    rows_by_file = {
        "acceptance_sequence.nc": acceptance_rows,
        "unit_conversion_check.nc": unit_rows,
        "batch_fragment.nc": batch_adopted_rows,
    }

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "receipt_ledger.md").write_text(
        render_ledger_markdown(rows_by_file, evidence), encoding="utf-8"
    )
    write_csv(rows_by_file, OUTPUT_DIR / "receipt_ledger.csv")

    solution_payload = {
        "original_10_5": solve_batch(evidence, "original"),
        "corrected_10_10": solve_batch(evidence, "corrected"),
        "adopted_corrected": {
            "candidate_id": "E60",
            "line_rows": [row.as_dict() for row in batch_adopted_rows],
        },
    }
    (OUTPUT_DIR / "batch_solution.json").write_text(
        json.dumps(solution_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "acceptance": acceptance_rows,
        "unit": unit_rows,
        "batch_adopted": batch_adopted_rows,
        "solutions": solution_payload,
    }


def main() -> int:
    result = run_all()
    print(render_ledger_markdown(
        {
            "acceptance_sequence.nc": result["acceptance"],
            "unit_conversion_check.nc": result["unit"],
            "batch_fragment.nc": result["batch_adopted"],
        },
        load_json("batch_evidence.json"),
    ))
    print(f"[written] {OUTPUT_DIR / 'receipt_ledger.md'}")
    print(f"[written] {OUTPUT_DIR / 'receipt_ledger.csv'}")
    print(f"[written] {OUTPUT_DIR / 'batch_solution.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
