"""把核查结果渲染成中文 Markdown 报告（结论按实际时间段组织）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List


def _table(headers: List[str], rows: List[List[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        out.append("| " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(out)


def _fmt_paths(paths: List[dict]) -> str:
    parts = []
    for p in paths:
        bit = f" 原位bit{p['in_place_bit']}" if p.get("in_place_bit") is not None else ""
        seg = f" {p['segment']}/{p['direction']}" if p.get("segment") else ""
        inv = "，取反" if p.get("invert") else ""
        parts.append(
            f"`{p['path_id']}`←`{p['vcd_reference']}`{seg}{bit}{inv}："
            f"原始 `{p['raw_value']}`→映射 `{p['mapped_value']}`（{p['source']}）"
        )
    return "<br>".join(parts)


def render_receipt_section(receipt_audit: dict) -> str:
    lines: List[str] = ["## 一、接线版本与两张回执核对", ""]
    lines.append(
        "规则：每个封存段只装一版接线工单；工单逐路径记录视图引用的"
        "VCD 原位、位段方向与取反。稳定段 `STABLE-B0` 中 "
        "`bench.B[3:0]=b1010` 全程稳定，工单按 `[3:0] desc` 取原位 "
        "bit0（dump 串最右字符）得稳定有效驱动 **0**（其余位为活动位，"
        "不被该视图引用；高阻/未知不算有效驱动）。"
    )
    lines.append("")
    rows = []
    for v in receipt_audit["verdicts"]:
        matrix_cells = []
        for ver, meters in v["actual_by_version"].items():
            s = meters.get("S", {}).get("actual", "?")
            t = meters.get("T", {}).get("actual", "?")
            mark = "✓匹配" if all(
                m["actual"] == claim
                for mid, claim in v["claims"].items()
                for m in [meters.get(mid)]
                if m
            ) else "✗"
            matrix_cells.append(f"{ver}: S={s}/T={t} {mark}")
        rows.append([
            v["receipt_id"],
            v["claims"].get("S"), v["claims"].get("T"),
            v["seal_id"], v["seal_wiring_version"],
            v["required_wiring_version"] or "—",
            "<br>".join(matrix_cells),
            "一致，可签" if v["matches_under_seal_version"] else "不一致",
        ])
    lines.append(_table(
        ["回执", "签 S", "签 T", "所属封存", "封存实装版本", "唯一需要版本", "同一波形套各版本重算（tick=10 落定）", "封存内核对"],
        rows,
    ))
    lines.append("")
    for v in receipt_audit["verdicts"]:
        for f in v["findings"]:
            lines.append(f"- {f}")
    lines.append("")
    lines.append("**同装冲突反例（`SEAL-BAD-COMBINED`）**")
    lines.append("")
    for r in receipt_audit["rejections"]:
        lines.append(f"- 封存 `{r['seal_id']}`：{r['reason']}")
        for rid, sat in r["version_satisfaction"].items():
            lines.append(
                f"  - 回执 `{rid}` 在尝试版本下的满足情况："
                + ", ".join(f"{ver}={'满足' if ok else '不满足'}" for ver, ok in sat.items())
            )
    lines.append("")
    lines.append(
        "**判定**：回执 `RCV-A-001`（S、T 均无碰撞）只可能由第一版 "
        "`WO-V1`（S、T 均直连 B；B 原位稳定 0，两路均为 0，不顶）满足；"
        "回执 `RCV-B-002`（S 无、T 有）只可能由第二版 `WO-V2`（S 直连 "
        "B=0 不撞；T 对 B 取反得 1，顶住固定 0 路）满足。两张回执要求"
        "不同版本，而整个封存段只会装一版，因此**两份同装不能签**；"
        "正确归档是两个封存段各装一版、各自核对签认。"
    )
    return "\n".join(lines)


def render_timeline(case: dict) -> str:
    rows = []
    for sp in case["timeline"]:
        paths = ""
        if sp.get("paths"):
            paths = _fmt_paths(sp["paths"])
        rows.append([
            sp["interval"], sp["length_ticks"], sp["state_text"],
            sp["reason_text"], sp["coverage"], sp.get("sample_tick", ""),
            paths or "—",
        ])
    return _table(
        ["实际时间段", "拍数", "状态", "依据", "覆盖", "采样 tick", "路径取值（落定后）"],
        rows,
    )


def render_alarms(case: dict) -> List[str]:
    lines: List[str] = []
    if not case["confirmed_alarms"]:
        lines.append("- 已证连续区间内**没有**达到门槛的告警。")
    for a in case["confirmed_alarms"]:
        lines.append(
            f"- 🚨 告警 `{a['alarm_id']}`：表 `{a['meter_id']}` / 总线 `{a['bus_id']}`，"
            f"门槛 {a['threshold_ticks']} 拍；**首次告警时刻 = tick {a['alarm_time']}**"
            f"（连续开始点 {a['true_continuity_start']}，连续区间 {a['continuity_interval']}，"
            f"段长 {a['run_length_ticks']} 拍）。"
        )
        lines.append(
            f"  - 落回波形：`{a['primary_vcd']}`；连续起点证据 tick {a['true_continuity_start']}："
            f"{_fmt_paths(a['start_evidence'])}"
        )
        lines.append(
            f"  - 第 {a['threshold_ticks']} 拍（`{a['threshold_completing_beat']}`，"
            f"边界 {a['alarm_time']} 达成）证据：{_fmt_paths(a['threshold_evidence'])}"
        )
        lines.append(
            f"  - 实际接线：工单版本 `{a['wiring_version']}`（路径原位/方向/取反见上）；"
            f"可从告警时间经 `alarm_time → VCD tick → 信号引用 → 工单映射` 全程回溯。"
        )
        for h in a["driver_handoffs"]:
            lines.append(
                f"  - 换线证据 t={h['t']}（{h['interval']}）："
                f"活动驱动 {h['from_driver_sources']} → {h['to_driver_sources']}，"
                f"原始值 {h['raw_values']}；`resets_continuity={h['resets_continuity']}`，"
                "按规则换成另一根线继续顶住不重计。"
            )
    for r in case["subthreshold_runs"]:
        lines.append(
            f"- 未达门槛连续段 {r['interval']}（{r['length_ticks']} 拍 < "
            f"{r['threshold_ticks']}）：{r['reason']}"
        )
    return lines


def render_gap_candidates(case: dict) -> List[str]:
    lines: List[str] = []
    for g in case["gap_candidates"]:
        rng = g.get("possible_first_report_range")
        rng_text = f"[{rng['start']}, {rng['end']}]" if rng else "无"
        lines.append(
            f"- ⚠️ 缺录候选（单列，不计入已证结论）：缺口 {g['gap_interval']} "
            f"（{g['gap_length_ticks']} 拍）；已证前段 {g['proven_prefix']} "
            f"（{g['prefix_length_ticks']} 拍）、后段 {g['proven_suffix']} "
            f"（{g['suffix_length_ticks']} 拍）各自按原区间核算均不足门槛。"
        )
        lines.append(
            f"  - 若缺口内碰撞持续，桥接后最早/唯一可能首报时刻 = "
            f"**{g['earliest_possible_first_report']}**，可能首报范围（tick 时刻集）"
            f"= **{rng_text}**；条件：{g['condition']}"
        )
        lines.append(
            "  - 结论边界：**不能确认首报在 13**（缺口未证连续），"
            "也**不能宣布肯定未报**（缺口内可能已凑满三拍）；缺口时长不得用来补前段/后段。"
        )
    if not case["gap_candidates"]:
        lines.append("- 本段无缺录未知段，全部时间段均有记录支撑（或缺口已被补片落为明确记录）。")
    return lines


def render_case_section(case: dict, title: str, with_timeline: bool = True) -> str:
    lines = [f"### {title}", ""]
    if with_timeline:
        lines.append(render_timeline(case))
        lines.append("")
    lines.extend(render_alarms(case))
    lines.extend(render_gap_candidates(case))
    return "\n".join(lines)


def _span_text(span: dict) -> str:
    if "interval" in span:
        return span["interval"]
    return f"[{span['start']}, {span['end']})"


def render_ledger_section(ledger: dict) -> str:
    lines = ["## 五、缺录连续性证据台账（待复核 → 补高阻核销）", ""]
    lines.append(
        f"台账文件 `output/continuity_ledger.json`；当前记录 {ledger['record_count']} 条，"
        f"待复核 {ledger['pending_count']} 条，当前可能告警 "
        f"{len(ledger['possible_alarms'])} 条。"
    )
    lines.append("")
    rows = []
    for r in ledger["records"]:
        b = r["basis"]
        res = r.get("resolution")
        rows.append([
            r["evidence_id"],
            r["segment_id"],
            _span_text(r["gap"]),
            r["status"],
            b.get("earliest_possible_first_report", "—"),
            res["kind"] if res else "—",
        ])
    lines.append(_table(
        ["证据号", "段", "缺口", "状态", "可能首报", "核销方式"],
        rows,
    ))
    lines.append("")
    for r in ledger["records"]:
        lines.append(f"**{r['evidence_id']}**（`{r['segment_id']}`，缺口 {_span_text(r['gap'])}）")
        for ev in r["history"]:
            lines.append(f"- {ev['at']} `{ev['event']}`（run={ev['run']}）：{ev['detail']}")
        if r.get("resolution"):
            lines.append(f"- 核销结论：{r['resolution']['effect']}")
    lines.append("")
    lines.append(
        "按题面要求，台账始终保留这一条证据的完整轨迹；补上高阻后它状态为 "
        "`cleared_supplemented_highz`，并从 `possible_alarms` 中移除，"
        "不再作为可能告警。"
    )
    return "\n".join(lines)


def render_self_check(checks: List[dict]) -> str:
    rows = [[c["id"], "通过" if c["passed"] else "失败", c["description"], c.get("detail", "")]
            for c in checks]
    return "\n".join([
        "## 六、机器自检（题面断言）",
        "",
        _table(["编号", "结果", "断言", "实测"], rows),
        "",
        f"全部通过：**{all(c['passed'] for c in checks)}**",
    ])


def render_full_report(result: dict) -> str:
    generated = result["generated_at"]
    lines: List[str] = [
        "# 碰撞波形核查报告（GSB1109-PERSONAL-62807）",
        "",
        f"生成时间：{generated}",
        "核查工具：`collision_audit`（解析层使用 **vcdvcd** `VCDVCD`/`Signal[time]`）",
        f"单据根目录：`{result['fixtures_dir']}`；产物目录：`{result['output_dir']}`",
        "",
        "## 结论速览",
        "",
        _table(
            ["题面情形", "核查结论"],
            [
                ["回执 RCV-A-001（S、T 均无碰撞）", "唯一匹配第一版 `WO-V1`：B 原位稳定 0，S/T 直连均不撞；封存 `SEAL-RCV-A` 可签"],
                ["回执 RCV-B-002（S 无、T 有）", "唯一匹配第二版 `WO-V2`：T 取反 B 得 1 顶住固定 0；封存 `SEAL-RCV-B` 可签"],
                ["两张回执同装一版", "拒绝：两回执要求 V1/V2 不同版本，一段一版，**两份同装不能签**（`SEAL-BAD-COMBINED` 已记冲突）"],
                ["实测碰撞 [10,12)+[12,14)，12 换线不解绑，门槛 3", "连续区间合并为 [10,14) 共 4 拍，换线不重计；**首次告警在 tick 13**，仅报一次，连续起点 10"],
                ["[12,13) 明确高阻解除", "已证段 [10,12)=2 拍、[13,14)=1 拍，均不足 3；**两个短段都不报**"],
                ["[12,13) 换缺录，后段 [13,15) 仍撞", "已证前段 2 拍、后段 2 拍均不达标，无确认告警；桥接假设的**可能首报范围 [13,13]（时刻 13）单列待复核**，不确认 13、不宣称未报"],
                ["后续补上 [12,13) 高阻", "补片证明该拍高阻解除，PE-001 核销为 `cleared_supplemented_highz`，不再作为可能告警"],
            ],
        ),
        "",
        render_receipt_section(result["receipt_audit"]),
        "",
        "## 二、三拍门槛判例：换线不重计（CASE-SWITCH-12）",
        "",
        render_case_section(result["cases"]["CASE-SWITCH-12"], "波形时间段与告警回溯"),
        "",
        "## 三、明确高阻即真实恢复（CASE-HIGHZ-12）",
        "",
        render_case_section(result["cases"]["CASE-HIGHZ-12"], "高阻拍 [12,13) 切断连续"),
        "",
        "## 四、缺录缺口与待复核证据（CASE-GAP-12）",
        "",
        "### 4.1 仅主记录（缺录未补）：不能确认、不能否认",
        "",
        render_case_section(result["cases"]["CASE-GAP-12-PENDING"], "缺录基线分析"),
        "",
        "### 4.2 后续补入高阻补片：证据核销",
        "",
        render_case_section(result["cases"]["CASE-GAP-12-SUPPLEMENTED"], "补片叠加后的同段分析"),
        "",
        render_ledger_section(result["ledger"]),
        "",
        render_self_check(result["self_check"]["checks"]),
        "",
        "## 七、复现与追溯入口",
        "",
        "- 一键复现：`scripts/run_verification.sh`（生成夹具 → 核查 → 单元测试）；"
        "或 `.venv/bin/python run_audit.py`。",
        "- 机器可读结果：`output/audit_result.json`；证据台账：`output/continuity_ledger.json`；"
        "缺录待复核证据原件：`output/continuity_evidence_PE-001_pending.json`；"
        "缺录待复核快照：`output/report_gap_pending.md`。",
        "- 回溯链：报告中每条告警的 `trace`/证据路径给出 `告警时刻 → VCD 文件与 tick → "
        "vcdvcd 信号引用（含位段）→ 工单版本与原位/方向/取反映射 → 连续开始点`。",
        "- 时间段交付：时间线以 `[start,end)` 紧凑跨度呈现；长停录只保留一个缺口区间，"
        "不展开为逐 tick 网格。",
        "",
        "> 说明：工作区随题提供的是 vcdvcd 库快照，未附带本题原始波形/工单文件；"
        "`fixtures/` 下的 VCD 与单据由 `tools/build_fixtures.py` 按题面逐段数值重建，"
        "用于以 vcdvcd 端到端验证本核查方法；工具本身读取同结构的真实工单/台账/VCD 即可直接用于旧波形核档。",
    ]
    return "\n".join(lines) + "\n"


def render_gap_pending_report(result: dict) -> str:
    case = result["cases"]["CASE-GAP-12-PENDING"]
    ledger = result["ledger"]
    pe = next((r for r in ledger["records"] if r["evidence_id"] == "PE-001"), None)
    lines = [
        "# 缺录待复核快照：CASE-GAP-12（补片前）",
        "",
        f"生成时间：{result['generated_at']}",
        "",
        render_case_section(case, "缺口基线核查", with_timeline=True),
        "",
        "## 待复核证据",
        "",
    ]
    if pe:
        lines += [
            f"- 证据号：`{pe['evidence_id']}`；状态：`{pe['status']}`",
            f"- 缺口：{_span_text(pe['gap'])}；可能首报范围："
            f"[{pe['basis']['possible_first_report_range']['start']}, "
            f"{pe['basis']['possible_first_report_range']['end']}]",
            f"- 登记说明：{pe['history'][0]['detail']}",
        ]
    lines += [
        "",
        "本快照冻结“缺录未补”时的结论：无确认告警；可能首报 13 单列待复核；"
        "待后续高阻补录后由主报告台账核销。",
    ]
    return "\n".join(lines) + "\n"
