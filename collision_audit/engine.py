"""碰撞判定与连续区间分析引擎。

时间模型
--------
* VCD ``#t`` 时刻的事件全部落定后，信号在 tick ``t`` 的值生效，
  并持有到下一个变化时刻；拍 ``[t, t+1)`` 的 settled 状态取
  ``Signal[t]``。
* 碰撞（``collision``）：同一表计所监总线上的各路径在事件落定后，
  有效驱动值（仅 ``0/1``；``z/x`` 不是有效驱动）中同时出现 ``0``
  和 ``1``，即两路有效电平顶住。
* 恢复（``released``）：已录数据证明碰撞条件不再成立（电平一致，
  或某路明确高阻/未知导致无有效对立驱动）。真实恢复才把连续计数清零。
* 缺录（``unknown_gap``）：台账声明的停录区间，不能证明连续，
  也不能证明恢复；缺口不参与已证连续时长的补算。

分析按变化边界切出紧凑时间段（状态跨度），不把长停录铺成逐 tick 格子；
门槛计数使用区间长度（拍数）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .intervals import Span, boundary_set
from .manifest import SegmentSpec
from .waveform import WaveformBundle
from .wiring import MeterWiring, PathMapping, WorkOrderVersion

STATE_COLLISION = "collision"
STATE_RELEASED = "released"
STATE_UNKNOWN = "unknown_gap"
STATE_OUT_OF_SCOPE = "out_of_scope"

STATUS_TEXT = {
    STATE_COLLISION: "碰撞",
    STATE_RELEASED: "已解除",
    STATE_UNKNOWN: "缺录未知",
    STATE_OUT_OF_SCOPE: "窗口外",
}

REASON_TEXT = {
    "opposing_valid": "两路有效 0/1 顶住",
    "same_level": "两路有效电平一致",
    "invalid_drive": "存在高阻/未知，非有效驱动",
    "single_valid": "仅一路有效驱动",
    "gap_unrecorded": "停录缺口，无记录可证",
    "supplemented_highz": "补片明确高阻，碰撞解除",
}


@dataclass
class PathEval:
    path_id: str
    role: str
    view_ref: str
    vcd_reference: str
    raw_value: Optional[str]
    mapped_value: Optional[str]
    source: str
    vcd_file: str
    invert: bool
    in_place_bit: Optional[int]
    direction: Optional[str]
    segment: Optional[str]

    def to_dict(self) -> dict:
        return {
            "path_id": self.path_id,
            "role": self.role,
            "view_ref": self.view_ref,
            "vcd_reference": self.vcd_reference,
            "raw_value": self.raw_value,
            "mapped_value": self.mapped_value,
            "source": self.source,
            "vcd_file": self.vcd_file,
            "invert": self.invert,
            "in_place_bit": self.in_place_bit,
            "direction": self.direction,
            "segment": self.segment,
        }


@dataclass
class StateSpan:
    """一段状态恒定的紧凑时间段。"""

    start: int
    end: int
    state: str
    reason: str
    sample_t: int
    path_evals: List[PathEval] = field(default_factory=list)
    coverage: str = "known"

    @property
    def span(self) -> Span:
        return Span(self.start, self.end)

    @property
    def length(self) -> int:
        return self.end - self.start

    def to_dict(self) -> dict:
        return {
            "interval": str(self.span),
            "start": self.start,
            "end": self.end,
            "length_ticks": self.length,
            "state": self.state,
            "state_text": STATUS_TEXT.get(self.state, self.state),
            "reason": self.reason,
            "reason_text": REASON_TEXT.get(self.reason, self.reason),
            "coverage": self.coverage,
            "sample_tick": self.sample_t,
            "paths": [p.to_dict() for p in self.path_evals],
        }


@dataclass
class DriverHandoff:
    t: int
    from_sources: List[str]
    to_sources: List[str]
    raw_values: Dict[str, str]
    resets_continuity: bool = False
    note: str = "实际驱动线在 t 时刻切换，碰撞谓词未解除，连续计数不重计"

    def to_dict(self) -> dict:
        return {
            "t": self.t,
            "interval": f"[{self.t}, {self.t + 1})",
            "from_driver_sources": self.from_sources,
            "to_driver_sources": self.to_sources,
            "raw_values": self.raw_values,
            "resets_continuity": self.resets_continuity,
            "note": self.note,
        }


@dataclass
class Alarm:
    alarm_id: str
    meter_id: str
    bus_id: str
    threshold_ticks: int
    alarm_time: int
    alarm_interval: str
    continuity_start: int
    continuity_interval: str
    run_end: int
    run_length: int
    threshold_beat_start: int
    wiring_version: str
    primary_vcd: str
    start_evidence: List[PathEval]
    threshold_evidence: List[PathEval]
    driver_handoffs: List[DriverHandoff]

    def to_dict(self) -> dict:
        return {
            "alarm_id": self.alarm_id,
            "meter_id": self.meter_id,
            "bus_id": self.bus_id,
            "threshold_ticks": self.threshold_ticks,
            "alarm_time": self.alarm_time,
            "alarm_interval_text": self.alarm_interval,
            "first_report_at": self.alarm_time,
            "true_continuity_start": self.continuity_start,
            "continuity_interval": self.continuity_interval,
            "run_end": self.run_end,
            "run_length_ticks": self.run_length,
            "threshold_completing_beat": f"[{self.threshold_beat_start}, {self.threshold_beat_start + 1})",
            "wiring_version": self.wiring_version,
            "primary_vcd": self.primary_vcd,
            "start_evidence": [p.to_dict() for p in self.start_evidence],
            "threshold_evidence": [p.to_dict() for p in self.threshold_evidence],
            "driver_handoffs": [h.to_dict() for h in self.driver_handoffs],
            "trace": {
                "alarm_time": self.alarm_time,
                "vcd": self.primary_vcd,
                "continuity_start_tick": self.continuity_start,
                "wiring_version": self.wiring_version,
                "can_trace_to_waveform": True,
            },
        }


@dataclass
class SubthresholdRun:
    meter_id: str
    bus_id: str
    interval: Span
    length: int
    threshold: int
    reason: str

    def to_dict(self) -> dict:
        return {
            "meter_id": self.meter_id,
            "bus_id": self.bus_id,
            "interval": str(self.interval),
            "start": self.interval.start,
            "end": self.interval.end,
            "length_ticks": self.length,
            "threshold_ticks": self.threshold,
            "would_need_ticks": max(0, self.threshold - self.length),
            "alarm": False,
            "reason": self.reason,
        }


@dataclass
class GapCandidate:
    """缺录缺口可能桥接出的首报候选（单列，不并入已证结论）。"""

    meter_id: str
    bus_id: str
    gap: Span
    prefix_run: Optional[Span]
    suffix_run: Optional[Span]
    prefix_length: int
    suffix_length: int
    threshold: int
    bridge_reachable: bool
    earliest_possible_alarm: Optional[int]
    possible_first_report_range: Optional[Dict[str, int]]
    possible_instances: List[int]
    condition: str
    cannot_confirm_at_13: bool
    cannot_declare_no_alarm: bool

    def to_dict(self) -> dict:
        return {
            "meter_id": self.meter_id,
            "bus_id": self.bus_id,
            "gap_interval": str(self.gap),
            "gap_start": self.gap.start,
            "gap_end": self.gap.end,
            "gap_length_ticks": self.gap.length,
            "proven_prefix": str(self.prefix_run) if self.prefix_run else None,
            "proven_suffix": str(self.suffix_run) if self.suffix_run else None,
            "prefix_length_ticks": self.prefix_length,
            "suffix_length_ticks": self.suffix_length,
            "threshold_ticks": self.threshold,
            "bridge_reachable": self.bridge_reachable,
            "earliest_possible_first_report": self.earliest_possible_alarm,
            "possible_first_report_range": self.possible_first_report_range,
            "possible_first_report_instances": self.possible_instances,
            "condition": self.condition,
            "cannot_confirm_first_report_at_13": self.cannot_confirm_at_13,
            "cannot_declare_definitely_no_report": self.cannot_declare_no_alarm,
            "rule": "缺口不能用于补已证连续时长；仅单列假设性可能首报",
        }


@dataclass
class CaseResult:
    segment_id: str
    meter_id: str
    bus_id: str
    wiring_version: str
    threshold_ticks: int
    window: Span
    applied_supplement: bool
    supplement_vcd: Optional[str]
    spans: List[StateSpan]
    alarms: List[Alarm]
    subthreshold_runs: List[SubthresholdRun]
    gap_candidates: List[GapCandidate]
    driver_handoffs: List[DriverHandoff]
    bundle_files: List[str]

    def to_dict(self) -> dict:
        return {
            "segment_id": self.segment_id,
            "meter_id": self.meter_id,
            "bus_id": self.bus_id,
            "wiring_version": self.wiring_version,
            "threshold_ticks": self.threshold_ticks,
            "window": self.window.to_dict(),
            "applied_supplement": self.applied_supplement,
            "supplement_vcd": self.supplement_vcd,
            "bundle_files": self.bundle_files,
            "timeline": [s.to_dict() for s in self.spans],
            "confirmed_alarms": [a.to_dict() for a in self.alarms],
            "subthreshold_runs": [r.to_dict() for r in self.subthreshold_runs],
            "gap_candidates": [g.to_dict() for g in self.gap_candidates],
            "driver_handoffs": [h.to_dict() for h in self.driver_handoffs],
            "summary": self.summary_text(),
        }

    def summary_text(self) -> str:
        parts = []
        if self.alarms:
            times = ", ".join(str(a.alarm_time) for a in self.alarms)
            parts.append(f"确认首报时刻 {times}")
        else:
            parts.append("无达到门槛的已证连续碰撞")
        if self.gap_candidates:
            c = self.gap_candidates[0]
            rng = c.possible_first_report_range
            rng_text = f"[{rng['start']}, {rng['end']}]" if rng else "无"
            parts.append(f"缺录候选可能首报范围 {rng_text}（待复核）")
        return "；".join(parts)


def evaluate_paths(
    meter: MeterWiring,
    bundle: WaveformBundle,
    t: int,
    source: str = "primary",
) -> Tuple[str, str, List[PathEval]]:
    """评估 tick ``t`` 落定后各路径的有效电平与碰撞状态。"""
    evals: List[PathEval] = []
    mapped_values: List[str] = []
    for mapping in meter.paths:
        sample = bundle.sample(mapping, t, source=source)
        mapped = mapping.map_value(sample.raw_value or "x")
        mapped_values.append(mapped)
        evals.append(
            PathEval(
                path_id=mapping.path_id,
                role=mapping.role,
                view_ref=mapping.view_ref,
                vcd_reference=mapping.vcd_reference,
                raw_value=sample.raw_value,
                mapped_value=mapped,
                source=sample.source,
                vcd_file=sample.vcd_file,
                invert=mapping.invert,
                in_place_bit=mapping.in_place_bit,
                direction=mapping.direction,
                segment=mapping.segment,
            )
        )
    valid = [v for v in mapped_values if v in ("0", "1")]
    has_invalid = any(v in ("z", "x") for v in mapped_values)
    if "0" in valid and "1" in valid:
        return STATE_COLLISION, "opposing_valid", evals
    if has_invalid:
        return STATE_RELEASED, "invalid_drive", evals
    if len(valid) == len(mapped_values):
        return STATE_RELEASED, "same_level", evals
    return STATE_RELEASED, "single_valid", evals


def _bundle_for(segment: SegmentSpec, manifest, apply_supplement: bool) -> WaveformBundle:
    primary = manifest.resolve_vcd(segment.vcd)
    supplements: List[str] = []
    if apply_supplement and segment.supplement is not None:
        supplements.append(str(manifest.resolve_vcd(segment.supplement.vcd)))
    return WaveformBundle(primary, supplements)


def build_timeline(
    segment: SegmentSpec,
    meter: MeterWiring,
    bundle: WaveformBundle,
    apply_supplement: bool,
) -> List[StateSpan]:
    """按变化边界构建紧凑状态跨度（不逐 tick 铺格）。"""
    window = segment.window
    time_groups: List[List[int]] = []
    for mapping in meter.paths:
        time_groups.append(bundle.signal_tv_times(mapping.vcd_reference, "primary"))
    # 补片信号变化时刻也要作为边界
    for sup_vcd in bundle.supplements.values():
        for mapping in meter.paths:
            time_groups.append([t for t, _v in sup_vcd[mapping.vcd_reference].tv])
    coverage_edges: List[int] = []
    for span in segment.recorded + segment.gaps:
        coverage_edges.extend([span.start, span.end])
    if apply_supplement and segment.supplement is not None:
        for span in segment.supplement.covers:
            coverage_edges.extend([span.start, span.end])
    boundaries = boundary_set(window, *time_groups, coverage_edges)

    supplement_key: Optional[str] = None
    if apply_supplement and segment.supplement is not None:
        supplement_key = str(Path(segment.supplement.vcd))
        # _bundle_for 用 resolve_vcd 的绝对路径建补片，键以实际 bundle 为准
        supplement_key = next(iter(bundle.supplements.keys()), supplement_key)

    atomic: List[StateSpan] = []
    for idx, a in enumerate(boundaries[:-1]):
        b = boundaries[idx + 1]
        coverage = segment.coverage_at(a)
        if coverage == "out":
            atomic.append(StateSpan(a, b, STATE_OUT_OF_SCOPE, "out_of_scope", a, [], "out"))
            continue
        use_supplement = (
            apply_supplement
            and segment.supplement is not None
            and segment.supplement_covers_beat(a)
        )
        if coverage == "gap" and not use_supplement:
            atomic.append(
                StateSpan(
                    a, b, STATE_UNKNOWN, "gap_unrecorded", a, [], "gap"
                )
            )
            continue
        source = supplement_key if use_supplement and supplement_key else "primary"
        state, reason, evals = evaluate_paths(meter, bundle, a, source=source)
        if use_supplement and state == STATE_RELEASED and reason == "invalid_drive":
            reason = "supplemented_highz"
        atomic.append(StateSpan(a, b, state, reason, a, evals,
                                "supplemented_gap" if use_supplement else coverage))

    return _merge_same_state(atomic)


def _merge_same_state(spans: List[StateSpan]) -> List[StateSpan]:
    """合并相邻同状态跨度（保留最早样本证据）。"""
    merged: List[StateSpan] = []
    for sp in spans:
        if merged and merged[-1].state == sp.state and merged[-1].reason == sp.reason:
            last = merged[-1]
            merged[-1] = StateSpan(
                start=last.start,
                end=sp.end,
                state=last.state,
                reason=last.reason,
                sample_t=last.sample_t,
                path_evals=last.path_evals,
                coverage=last.coverage,
            )
        else:
            merged.append(sp)
    return merged


def find_driver_handoffs(
    segment: SegmentSpec,
    bundle: WaveformBundle,
    run: StateSpan,
) -> List[DriverHandoff]:
    """在一条碰撞连续段内找实际驱动线切换（切换不解除碰撞、不重计）。"""
    refs = segment.driver_sources
    if not refs:
        return []
    times = {run.start}
    for ref in refs:
        try:
            tv = bundle.primary[ref].tv
        except KeyError:
            continue
        for t, _v in tv:
            if run.start <= t < run.end:
                times.add(t)
    ordered = sorted(times)
    handoffs: List[DriverHandoff] = []
    prev_active: Optional[List[str]] = None
    for t in ordered:
        raw = {ref: (bundle.primary[ref][t] if ref in bundle.primary.references_to_ids else None)
               for ref in refs}
        active = [ref for ref, v in raw.items() if v == "1"]
        if prev_active is not None and set(active) != set(prev_active):
            handoffs.append(
                DriverHandoff(
                    t=t,
                    from_sources=prev_active,
                    to_sources=active,
                    raw_values={k: (v or "?") for k, v in raw.items()},
                )
            )
        prev_active = active
    return handoffs


def analyze_segment(
    segment: SegmentSpec,
    order_version: WorkOrderVersion,
    manifest,
    apply_supplement: bool = False,
    alarm_id_prefix: str = "ALM",
) -> CaseResult:
    meter = order_version.meter(segment.meter or "")
    threshold = segment.threshold_ticks or meter.threshold_ticks or 3
    bundle = _bundle_for(segment, manifest, apply_supplement)
    spans = build_timeline(segment, meter, bundle, apply_supplement)

    alarms: List[Alarm] = []
    subthreshold: List[SubthresholdRun] = []
    handoffs_all: List[DriverHandoff] = []
    alarm_seq = 0
    for sp in spans:
        if sp.state != STATE_COLLISION:
            continue
        run = sp.span
        handoffs = find_driver_handoffs(segment, bundle, sp)
        handoffs_all.extend(handoffs)
        if run.length >= threshold:
            alarm_seq += 1
            alarm_time = run.start + threshold
            threshold_beat = alarm_time - 1
            _state, _reason, start_evals = evaluate_paths(meter, bundle, run.start)
            _st2, _r2, threshold_evals = evaluate_paths(meter, bundle, threshold_beat)
            alarms.append(
                Alarm(
                    alarm_id=f"{alarm_id_prefix}-{segment.segment_id}-{meter.meter_id}-{alarm_seq:03d}",
                    meter_id=meter.meter_id,
                    bus_id=meter.bus_id,
                    threshold_ticks=threshold,
                    alarm_time=alarm_time,
                    alarm_interval=f"tick {alarm_time}（连续碰撞满 {threshold} 拍）",
                    continuity_start=run.start,
                    continuity_interval=str(run),
                    run_end=run.end,
                    run_length=run.length,
                    threshold_beat_start=threshold_beat,
                    wiring_version=order_version.version_id,
                    primary_vcd=segment.vcd,
                    start_evidence=start_evals,
                    threshold_evidence=threshold_evals,
                    driver_handoffs=handoffs,
                )
            )
        else:
            subthreshold.append(
                SubthresholdRun(
                    meter_id=meter.meter_id,
                    bus_id=meter.bus_id,
                    interval=run,
                    length=run.length,
                    threshold=threshold,
                    reason=f"已证连续碰撞仅 {run.length} 拍，不足门槛 {threshold} 拍，不报警",
                )
            )

    candidates: List[GapCandidate] = []
    for i, sp in enumerate(spans):
        if sp.state != STATE_UNKNOWN:
            continue
        left = spans[i - 1] if i > 0 and spans[i - 1].state == STATE_COLLISION else None
        right = spans[i + 1] if i + 1 < len(spans) and spans[i + 1].state == STATE_COLLISION else None
        gap = sp.span
        prefix = left.span if left else None
        suffix = right.span if right else None
        prefix_len = left.length if left else 0
        suffix_len = right.length if right else 0
        bridge = prefix is not None and prefix_len + gap.length >= threshold
        earliest = prefix.start + threshold if bridge else None
        instances = [earliest] if earliest is not None else []
        range_dict = {"start": earliest, "end": earliest} if earliest is not None else None
        cond = (
            f"若缺口 {gap} 内碰撞持续（t={gap.start} 的换线不解除），"
            f"则前段 {prefix} 的 {prefix_len} 拍 + 缺口 {gap.length} 拍"
            f"达到 {threshold} 拍门槛，首报时刻为 {earliest}"
            if bridge
            else f"缺口 {gap} 与相邻已证段合计仍不足 {threshold} 拍门槛"
        )
        candidates.append(
            GapCandidate(
                meter_id=meter.meter_id,
                bus_id=meter.bus_id,
                gap=gap,
                prefix_run=prefix,
                suffix_run=suffix,
                prefix_length=prefix_len,
                suffix_length=suffix_len,
                threshold=threshold,
                bridge_reachable=bridge,
                earliest_possible_alarm=earliest,
                possible_first_report_range=range_dict,
                possible_instances=instances,
                condition=cond,
                cannot_confirm_at_13=bool(bridge and earliest == 13),
                cannot_declare_no_alarm=bool(bridge),
            )
        )

    files = [segment.vcd]
    if apply_supplement and segment.supplement is not None:
        files.append(segment.supplement.vcd)
    return CaseResult(
        segment_id=segment.segment_id,
        meter_id=meter.meter_id,
        bus_id=meter.bus_id,
        wiring_version=order_version.version_id,
        threshold_ticks=threshold,
        window=segment.window,
        applied_supplement=apply_supplement,
        supplement_vcd=segment.supplement.vcd if apply_supplement and segment.supplement else None,
        spans=spans,
        alarms=alarms,
        subthreshold_runs=subthreshold,
        gap_candidates=candidates,
        driver_handoffs=handoffs_all,
        bundle_files=files,
    )
