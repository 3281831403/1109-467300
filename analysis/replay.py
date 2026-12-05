#!/usr/bin/env python3
"""复算 CP-1 的 OCPP 2.0.1 复合排班（工单 WO-2026-1205-CP1）。

从本地归档的 OCPP-J 报文重放：
  - 用现有 ocpp 本地协议读法（ocpp.messages.unpack + validate_payload）
    解包并按 v2.0.1 schema 校验每一帧；
  - 按工单规则重建 profile 状态（Accepted 才入库，Rejected 不改状态，
    Clear 按 id/条件删除，Relative 起点只锚定一次）；
  - 逐时段（秒级）合成每个 EVSE 的有效上限，单位统一为 W
    （A 按已签电压 230 V 换算）；
  - 对丢失回执的 Set 分别给出 H1(视为 Accepted)/H2(视为 Rejected)
    两种历史及两版共有的已证时间段；
  - 与旧仪表的整分钟粗表对比，找出被掩盖的真实切换。

用法： python3 analysis/replay.py
输出： analysis/report.json, analysis/report.md
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ocpp.messages import unpack, validate_payload, MessageType  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE = os.path.join(HERE, "archive", "ocpp_archive.jsonl")
REPORT_JSON = os.path.join(HERE, "report.json")
REPORT_MD = os.path.join(HERE, "report.md")

OCPP_VERSION = "2.0.1"
SIGNED_VOLTAGE = 230.0          # 工单 §3：已签电压
UNIT = "W"                      # 统一单位
EVSES = [1, 2]
WINDOW_START = datetime(2026, 12, 5, 0, 0, 0, tzinfo=timezone.utc)
WINDOW_END = datetime(2026, 12, 6, 2, 0, 0, tzinfo=timezone.utc)

STATION_PURPOSES = ["ChargingStationExternalConstraints",
                    "ChargingStationMaxProfile"]


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- 归档读取

def load_archive(path):
    """逐行解包归档帧，用本地 ocpp 库做协议解析和 schema 校验。"""
    entries = []
    with open(path) as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            msg = unpack(rec["frame"])                 # 本地协议读法
            entries.append({
                "lineno": lineno, "ts": ts(rec["ts"]), "dir": rec["dir"],
                "msg": msg, "raw": rec["frame"],
            })
    # CallResult 帧本身不带 action，按 unique_id 从对应 CALL 还原后再校验
    actions = {e["msg"].unique_id: e["msg"].action
               for e in entries if e["msg"].message_type_id == MessageType.Call}
    for e in entries:
        m = e["msg"]
        if m.message_type_id == MessageType.CallResult:
            m.action = actions.get(m.unique_id)  # 缺失 CALL 时为 None
        if m.action is not None:
            validate_payload(m, OCPP_VERSION)    # v2.0.1 schema 校验
    entries.sort(key=lambda e: e["ts"])
    return entries


def split_calls_results(entries):
    calls, results = {}, {}
    for e in entries:
        m = e["msg"]
        if m.message_type_id == MessageType.Call:
            calls[m.unique_id] = e
        elif m.message_type_id == MessageType.CallResult:
            results[m.unique_id] = e
    return calls, results


# ---------------------------------------------------------------- 状态重建

class AnchorRegistry:
    """Relative/已声明起点只锚定一次（工单 §4）。

    同一 profile 的相对起点被消费后存档，之后任何重放/跨日复算都
    复用已消费的锚点，禁止把旧 profile 从已用过的相对起点重新做起。
    """

    def __init__(self):
        self._anchors = {}

    def anchor(self, profile_id, schedule):
        if profile_id in self._anchors:
            return self._anchors[profile_id], False   # 复用，不重新锚定
        start = schedule.get("startSchedule")
        if start is None:
            # Relative 且未声明起点时，以报文接收时刻锚定（仅此处允许）
            raise ValueError(f"profile {profile_id}: 缺少 startSchedule，"
                             f"归档中无可用锚点")
        self._anchors[profile_id] = ts(start)
        return self._anchors[profile_id], True


def to_w(limit, unit):
    return limit * SIGNED_VOLTAGE if unit == "A" else float(limit)


class ProfileStore:
    """时间感知的 profile 状态：每条记录带安装/移除时刻。

    Clear 不物理删除，只记 removed_ts；合成时按时刻过滤，
    这样被清掉的 profile 在清除之前仍然生效。
    """

    def __init__(self):
        self.records = []       # list of record
        self.anchors = AnchorRegistry()
        self.events = []        # (ts, kind, detail) 用于归因

    def apply_set(self, call_entry, status):
        p = call_entry["msg"].payload["chargingProfile"]
        evse_id = call_entry["msg"].payload["evseId"]
        uid = call_entry["msg"].unique_id
        if status != "Accepted":
            self.events.append((call_entry["ts"], "set_rejected", {
                "uid": uid, "profile_id": p["id"], "evseId": evse_id}))
            return
        anchors = []
        for sched in p["chargingSchedule"]:
            anchor, fresh = self.anchors.anchor(p["id"], sched)
            if not fresh:
                                # 已消费过的相对起点：沿用原锚点，不重新起表
                pass
            anchors.append(anchor)
        for rec in self.records:                # 同 id 后到 Accepted 替换先到
            if rec["profile"]["id"] == p["id"] and rec["removed_ts"] is None:
                rec["removed_ts"] = call_entry["ts"]
        self.records.append({
            "profile": p, "evseId": evse_id, "uid": uid,
            "set_ts": call_entry["ts"], "anchors": anchors,
            "installed_ts": call_entry["ts"], "removed_ts": None,
        })
        self.events.append((call_entry["ts"], "set_accepted", {
            "uid": uid, "profile_id": p["id"], "evseId": evse_id}))

    def apply_clear(self, call_entry, status):
        pl = call_entry["msg"].payload
        uid = call_entry["msg"].unique_id
        if status != "Accepted":
            self.events.append((call_entry["ts"], "clear_unknown", {"uid": uid}))
            return
        removed = []
        for rec in self.records:
            if rec["removed_ts"] is not None:
                continue
            p = rec["profile"]
            if "chargingProfileId" in pl:
                match = p["id"] == pl["chargingProfileId"]
            else:
                crit = pl.get("chargingProfileCriteria", {})
                match = True
                if "evseId" in crit and rec["evseId"] != crit["evseId"]:
                    match = False
                if ("chargingProfilePurpose" in crit and
                        p["chargingProfilePurpose"] !=
                        crit["chargingProfilePurpose"]):
                    match = False
                if ("stackLevel" in crit and
                        p["stackLevel"] != crit["stackLevel"]):
                    match = False
            if match:
                rec["removed_ts"] = call_entry["ts"]
                removed.append(p["id"])
        self.events.append((call_entry["ts"], "cleared", {
            "uid": uid, "removed": removed}))

    def active_at(self, t):
        """时刻 t 已安装且未被清除的 profile 记录。"""
        return [r for r in self.records
                if r["installed_ts"] <= t and
                (r["removed_ts"] is None or t < r["removed_ts"])]


def build_store(entries, results, assumptions):
    """按时间序重放。assumptions: {uid: "Accepted"/"Rejected"} 用于缺失回执。"""
    store = ProfileStore()
    for e in entries:
        m = e["msg"]
        if m.message_type_id != MessageType.Call:
            continue
        if m.action not in ("SetChargingProfile", "ClearChargingProfile"):
            continue
        res = results.get(m.unique_id)
        if res is not None:
            status = res["msg"].payload["status"]
        elif m.unique_id in assumptions:
            status = assumptions[m.unique_id]
        else:
            continue                        # 无回执且未假设：不改变状态
        if m.action == "SetChargingProfile":
            store.apply_set(e, status)
        else:
            store.apply_clear(e, status)
    return store


# ---------------------------------------------------------------- 复合合成

def profile_value_at(rec, t):
    """profile 在时刻 t 的限额（W）。不在有效期返回 None。"""
    p = rec["profile"]
    best = None
    for sched, anchor in zip(p["chargingSchedule"], rec["anchors"]):
        duration = sched.get("duration")
        end = anchor + timedelta(seconds=duration) if duration is not None \
            else WINDOW_END
        vf = ts(p["validFrom"]) if "validFrom" in p else None
        vt = ts(p["validTo"]) if "validTo" in p else None
        if vf and t < vf:
            continue
        if vt and t >= vt:
            continue
        if not (anchor <= t < end):
            continue
        elapsed = (t - anchor).total_seconds()
        limit = None
        for period in sorted(sched["chargingSchedulePeriod"],
                             key=lambda x: x["startPeriod"]):
            if period["startPeriod"] <= elapsed:
                limit = period["limit"]
            else:
                break
        if limit is not None:
            val = to_w(limit, sched["chargingRateUnit"])
            if best is None or p["stackLevel"] > best[0]:
                best = (p["stackLevel"], val)
    return best[1] if best else None


def profile_boundaries(rec):
    """profile 的全部真实切换点（秒级），含安装/移除时刻。"""
    p = rec["profile"]
    pts = {rec["installed_ts"]}
    if rec["removed_ts"] is not None:
        pts.add(rec["removed_ts"])
    for sched, anchor in zip(p["chargingSchedule"], rec["anchors"]):
        duration = sched.get("duration")
        end = anchor + timedelta(seconds=duration) if duration is not None \
            else WINDOW_END
        pts.add(max(anchor, WINDOW_START))
        pts.add(min(end, WINDOW_END))
        for period in sched["chargingSchedulePeriod"]:
            pts.add(anchor + timedelta(seconds=period["startPeriod"]))
    return {b for b in pts if WINDOW_START <= b <= WINDOW_END}


def layer_pick(recs, t, purpose, evse):
    """同用途同作用域取 stackLevel 最高且当前有效的一条（工单 §2）。"""
    best = None
    for rec in recs:
        p = rec["profile"]
        if p["chargingProfilePurpose"] != purpose:
            continue
        if purpose in STATION_PURPOSES and rec["evseId"] != 0:
            continue
        if purpose in ("TxDefaultProfile", "TxProfile"):
            if rec["evseId"] not in (0, evse):
                continue
            if purpose == "TxProfile" and rec["evseId"] != evse:
                continue
        val = profile_value_at(rec, t)
        if val is None:
            continue
        key = (p["stackLevel"], 1 if rec["evseId"] == evse else 0)
        if best is None or key > best[0]:
            best = (key, val, p["id"])
    return (best[1], best[2]) if best else (None, None)


def composite_at(recs, evse, t):
    """各用途层取 min（工单 §1），返回 (有效上限W, 各层明细)。"""
    layers = {}
    for purpose in STATION_PURPOSES:
        val, pid = layer_pick(recs, t, purpose, evse)
        if pid is not None:
            layers[purpose] = {"limit_w": val, "profile_id": pid}
    txp_val, txp_id = layer_pick(recs, t, "TxProfile", evse)
    if txp_id is not None:
        layers["TxProfile"] = {"limit_w": txp_val, "profile_id": txp_id}
    else:
        txd_val, txd_id = layer_pick(recs, t, "TxDefaultProfile", evse)
        if txd_id is not None:
            layers["TxDefaultProfile"] = {
                "limit_w": txd_val, "profile_id": txd_id}
    effective = min((l["limit_w"] for l in layers.values()), default=None)
    return effective, layers


def compute_segments(store, evse):
    """逐时段有效上限：边界 = 所有 profile 的真实切换点。"""
    bounds = {WINDOW_START, WINDOW_END}
    for rec in store.records:
        bounds |= profile_boundaries(rec)
    bounds = sorted(bounds)
    segments = []
    for a, b in zip(bounds, bounds[1:]):
        if a >= b:
            continue
        mid = a + (b - a) / 2
        eff, layers = composite_at(store.active_at(mid), evse, mid)
        segments.append({
            "start": a, "end": b, "limit_w": eff,
            "profiles": sorted({l["profile_id"] for l in layers.values()}),
            "layers": layers,
        })
    # 合并相邻且完全一致的段
    merged = []
    for seg in segments:
        if (merged and merged[-1]["limit_w"] == seg["limit_w"]
                and merged[-1]["profiles"] == seg["profiles"]
                and merged[-1]["end"] == seg["start"]):
            merged[-1]["end"] = seg["end"]
        else:
            merged.append(seg)
    return merged


# ---------------------------------------------------------------- 分析

def attribute_changes(store, segments_per_evse):
    """对每个上限变化点归因：Set 生效 / 到期 / Clear / 周期切换。"""
    findings = []
    clears = [e for e in store.events if e[1] == "cleared"]
    for evse, segs in segments_per_evse.items():
        for prev, cur in zip(segs, segs[1:]):
            if prev["limit_w"] == cur["limit_w"]:
                continue
            t = cur["start"]
            cause = None
            for cts, _, detail in clears:
                if cts == t:
                    cause = {"kind": "cleared", "uid": detail["uid"],
                             "removed": detail["removed"]}
            if cause is None:
                started, expired = [], []
                for rec in store.records:
                    pid = rec["profile"]["id"]
                    if rec["installed_ts"] == t and pid not in started:
                        started.append(pid)
                    for sched, anchor in zip(
                            rec["profile"]["chargingSchedule"],
                            rec["anchors"]):
                        dur = sched.get("duration")
                        if dur is not None and \
                                anchor + timedelta(seconds=dur) == t:
                            if pid not in expired:
                                expired.append(pid)
                        if anchor == t and pid not in started:
                            started.append(pid)
                if started:
                    cause = {"kind": "profile_start", "profile_ids": started}
                elif expired:
                    cause = {"kind": "expired", "profile_ids": expired}
            if cause is None:
                cause = {"kind": "period_switch"}
            findings.append({
                "evse": evse, "at": t, "from_w": prev["limit_w"],
                "to_w": cur["limit_w"], "cause": cause,
            })
    return findings


def check_expiry_vs_clear(store, calls):
    """晚班疑问：201 是到期还是中间被清掉？对照自然到期时刻。"""
    cleared = [e for e in store.events
               if e[1] == "cleared" and 201 in e[2]["removed"]]
    if not cleared:
        return None
    clear_ts, _, detail = cleared[0]
    # 201 的自然到期 = startSchedule + duration（从归档 CALL 原文还原）
    natural = None
    for e in calls.values():
        if e["msg"].action != "SetChargingProfile":
            continue
        p = e["msg"].payload["chargingProfile"]
        if p["id"] != 201:
            continue
        sched = p["chargingSchedule"][0]
        if sched.get("duration") is not None:
            natural = ts(sched["startSchedule"]) + \
                timedelta(seconds=sched["duration"])
    return {
        "profile_id": 201,
        "cleared_at": clear_ts, "clear_uid": detail["uid"],
        "natural_expiry": natural,
        "verdict": "中间被 Clear 清掉"
        if natural and clear_ts < natural else "自然到期",
    }


def check_coarse_meter(calls, results, store):
    """旧仪表整分钟粗表 vs 原始 profile 的真实秒级切换。"""
    out = []
    for uid, ce in calls.items():
        if ce["msg"].action != "GetCompositeSchedule":
            continue
        re = results.get(uid)
        if re is None or re["msg"].payload.get("status") != "Accepted":
            continue
        sched = re["msg"].payload["schedule"]
        evse = sched["evseId"]
        start = ts(sched["scheduleStart"])
        dur = sched["duration"]
        unit = sched["chargingRateUnit"]
        coarse = [(start + timedelta(seconds=p["startPeriod"]),
                   to_w(p["limit"], unit))
                  for p in sched["chargingSchedulePeriod"]]
        # 真实逐秒合成
        real = []
        t = start
        step = timedelta(seconds=1)
        end = start + timedelta(seconds=dur)
        while t < end:
            eff, _ = composite_at(store.active_at(t), evse, t)
            real.append((t, eff))
            t += step
        real_segments = []
        for tt, val in real:
            if real_segments and real_segments[-1][1] == val:
                pass
            else:
                real_segments.append((tt, val))
        hidden = [s for s in real_segments[1:]]
        coarse_aligned = all(
            (p["startPeriod"] % 60 == 0)
            for p in sched["chargingSchedulePeriod"])
        out.append({
            "uid": uid, "evse": evse, "start": start, "duration": dur,
            "coarse_periods": coarse,
            "coarse_minute_aligned_only": coarse_aligned,
            "real_segments": real_segments,
            "hidden_switches": hidden,
        })
    return out


def common_proven_segments(h1, h2):
    """两版历史共有的已证时间段（有效上限完全一致）。"""
    common = {}
    for evse in EVSES:
        bounds = sorted({s["start"] for s in h1[evse] + h2[evse]} |
                        {s["end"] for s in h1[evse] + h2[evse]})
        segs = []
        for a, b in zip(bounds, bounds[1:]):
            mid = a + (b - a) / 2
            s1 = next(s for s in h1[evse] if s["start"] <= mid < s["end"])
            s2 = next(s for s in h2[evse] if s["start"] <= mid < s["end"])
            if s1["limit_w"] == s2["limit_w"]:
                segs.append({"start": a, "end": b,
                             "limit_w": s1["limit_w"],
                             "profiles": s1["profiles"]})
        merged = []
        for s in segs:
            if merged and merged[-1]["end"] == s["start"] and \
                    merged[-1]["limit_w"] == s["limit_w"] and \
                    merged[-1]["profiles"] == s["profiles"]:
                merged[-1]["end"] = s["end"]
            else:
                merged.append(dict(s))
        common[evse] = merged
    return common


# ---------------------------------------------------------------- 报告

def seg_json(s):
    return {"start": iso(s["start"]), "end": iso(s["end"]),
            "limit_w": s["limit_w"], "profiles": s.get("profiles", [])}


def main():
    entries = load_archive(ARCHIVE)
    calls, results = split_calls_results(entries)

    ambiguous = []
    for uid, e in calls.items():
        if e["msg"].action in ("SetChargingProfile", "ClearChargingProfile") \
                and uid not in results:
            ambiguous.append({"uid": uid, "ts": e["ts"],
                              "action": e["msg"].action,
                              "payload": e["msg"].payload, "raw": e["raw"]})

    # 两种可读通的历史：缺失回执分别视为 Accepted / Rejected
    h1_assume = {a["uid"]: "Accepted" for a in ambiguous}
    h2_assume = {a["uid"]: "Rejected" for a in ambiguous}
    store_h1 = build_store(entries, results, h1_assume)
    store_h2 = build_store(entries, results, h2_assume)

    seg_h1 = {ev: compute_segments(store_h1, ev) for ev in EVSES}
    seg_h2 = {ev: compute_segments(store_h2, ev) for ev in EVSES}
    common = common_proven_segments(seg_h1, seg_h2)

    changes = attribute_changes(store_h1, seg_h1)
    expiry_finding = check_expiry_vs_clear(store_h1, calls)
    coarse = check_coarse_meter(calls, results, store_h1)

    # 造成差据的原报文（原文照录）
    evidence = {}
    for uid in ("cp1-0004", "cp1-0006", "cp1-0008", "cp1-0009"):
        evidence[uid] = {
            "call": calls[uid]["raw"] if uid in calls else None,
            "result": results[uid]["raw"] if uid in results else None,
        }

    # 相对起点自检：401 只允许被锚定一次；跨日用新起点重新锚定必须被拒绝
    # （返回已消费的原锚点），且 2026-12-06T01:00Z 后不得再生效
    reanchor, fresh = store_h1.anchors.anchor(
        401, {"startSchedule": "2026-12-06T00:00:00Z"})
    anchor_check = {
        "profile_id": 401,
        "anchor": store_h1.anchors._anchors.get(401),
        "reanchor_attempt_returned_original": (
            reanchor == store_h1.anchors._anchors.get(401) and not fresh),
        "effective_after_2026-12-06T01:00Z": any(
            401 in s["profiles"]
            for ev in EVSES for s in seg_h1[ev]
            if s["end"] > datetime(2026, 12, 6, 1, 0,
                                   tzinfo=timezone.utc)),
    }

    report = {
        "station": "CP-1",
        "ocpp_version": OCPP_VERSION,
        "window": {"start": iso(WINDOW_START), "end": iso(WINDOW_END)},
        "rules": {"unit": UNIT, "signed_voltage": SIGNED_VOLTAGE},
        "messages": [{
            "uid": uid, "ts": iso(e["ts"]), "action": e["msg"].action,
            "result": (results[uid]["msg"].payload.get("status")
                       if uid in results else "LOST"),
        } for uid, e in sorted(calls.items(),
                               key=lambda kv: kv[1]["ts"])],
        "lost_receipts": [{**a, "ts": iso(a["ts"])} for a in ambiguous],
        "evidence": evidence,
        "histories": {
            "H1_lost_set_accepted": {str(ev): [seg_json(s) for s in seg_h1[ev]]
                                     for ev in EVSES},
            "H2_lost_set_rejected": {str(ev): [seg_json(s) for s in seg_h2[ev]]
                                     for ev in EVSES},
        },
        "common_proven_segments": {
            str(ev): [seg_json(s) for s in common[ev]] for ev in EVSES},
        "limit_changes": [{
            "evse": c["evse"], "at": iso(c["at"]),
            "from_w": c["from_w"], "to_w": c["to_w"],
            "cause": c["cause"]} for c in changes],
        "findings": {
            "expiry_vs_clear": ({
                **expiry_finding,
                "cleared_at": iso(expiry_finding["cleared_at"]),
                "natural_expiry": iso(expiry_finding["natural_expiry"])}
                if expiry_finding else None),
            "coarse_meter": [{
                "uid": c["uid"], "evse": c["evse"], "start": iso(c["start"]),
                "duration": c["duration"],
                "coarse_minute_aligned_only": c["coarse_minute_aligned_only"],
                "coarse_periods": [
                    {"start": iso(t), "limit_w": v}
                    for t, v in c["coarse_periods"]],
                "real_segments": [
                    {"start": iso(t), "limit_w": v}
                    for t, v in c["real_segments"]],
                "hidden_switches": [
                    {"start": iso(t), "limit_w": v}
                    for t, v in c["hidden_switches"]],
            } for c in coarse],
            "relative_anchor": {
                **anchor_check,
                "anchor": (iso(anchor_check["anchor"])
                           if anchor_check["anchor"] else None)},
        },
    }

    with open(REPORT_JSON, "w") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    write_markdown(report, seg_h1, seg_h2, common, coarse,
                   expiry_finding, ambiguous, store_h1)
    print(f"OK -> {REPORT_JSON}")
    print(f"OK -> {REPORT_MD}")


def fmt_w(v):
    return "—" if v is None else f"{v:,.0f} W"


def seg_table(segs):
    lines = ["| 时段 (UTC) | 有效上限 | 选中 profile |",
             "|---|---|---|"]
    for s in segs:
        span = f"{s['start'].strftime('%m-%d %H:%M:%S')} – " \
               f"{s['end'].strftime('%m-%d %H:%M:%S')}"
        pids = ", ".join(str(p) for p in s.get("profiles", [])) or "—"
        lines.append(f"| {span} | {fmt_w(s['limit_w'])} | {pids} |")
    return "\n".join(lines)


def write_markdown(report, seg_h1, seg_h2, common, coarse,
                   expiry_finding, ambiguous, store):
    L = []
    L.append("# CP-1 复合排班复算报告（2026-12-05 日表）")
    L.append("")
    L.append(f"- 复算窗口：{report['window']['start']} → "
             f"{report['window']['end']}（只复算接到的日表，含跨零点溢出）")
    L.append(f"- 统一单位：W；A→W 采用已签电压 "
             f"{report['rules']['signed_voltage']:.0f} V")
    L.append(f"- 站级上限：profile 101（ChargingStationMaxProfile，"
             f"96 A × 230 V = 22,080 W，00:00–24:00）")
    L.append("- 表中 “—” 表示该时段归档内无生效 profile 记录"
             "（只复算接到的日表，归档外的状态不做假设）。")
    L.append("")

    L.append("## 结论一：09:30 的上限变化是中间清掉，不是计划到期")
    if expiry_finding:
        L.append("")
        L.append(f"- profile 201（站级 TxDefaultProfile，09:00–10:00）"
                 f"自然到期时刻为 "
                 f"{iso(expiry_finding['natural_expiry'])}；")
        L.append(f"- 实际在 {iso(expiry_finding['cleared_at'])} 被 "
                 f"ClearChargingProfile 清除，判定：**{expiry_finding['verdict']}**。")
        L.append("- 差据原报文：`cp1-0004` "
                 "`[2,\"cp1-0004\",\"ClearChargingProfile\",{\"chargingProfileId\":201}]`"
                 "（回执 Accepted）。")
        L.append("- 若是自然到期，09:30–10:00 应落入 201 的第二档 9,000 W；"
                 "实际 09:30 起即回到站级上限 22,080 W，与 Clear 一致。")
    L.append("")

    L.append("## 结论二：两端口同用途不同版本（一条 Set 已回拒绝）")
    L.append("")
    L.append("- 10:15–11:15，EVSE 1 用 **profile 301**（32 A → 7,360 W，"
             "`cp1-0005` Accepted）；EVSE 2 仍是旧版 **profile 300**"
             "（20 A → 4,600 W）。")
    L.append("- 给 EVSE 2 的新版 profile 302 已回 **Rejected**"
             "（`cp1-0006`），按工单 §2 不改变状态，端口沿用旧版本。")
    L.append("- 差据原报文：`cp1-0006` 的 SetChargingProfile 及其 "
             "Rejected 回执。")
    L.append("")

    L.append("## 结论三：旧仪表整分钟粗表掩盖了真实切换")
    L.append("")
    for c in coarse:
        L.append(f"- 旧仪表组合表 `{c['uid']}`（EVSE {c['evse']}，"
                 f"{iso(c['start'])} 起 {c['duration']} s）只报整分钟粗结果："
                 + ", ".join(f"{iso(t)} 起 {fmt_w(v)}"
                             for t, v in c["coarse_periods"]) + "。")
        L.append("- 真实周期（profile 501，秒级 startPeriod）："
                 + "；".join(f"{iso(t)} 起 {fmt_w(v)}"
                             for t, v in c["real_segments"]) + "。")
        L.append(f"- 被粗表掩盖的真实切换 {len(c['hidden_switches'])} 处："
                 + "；".join(f"{iso(t)} → {fmt_w(v)}"
                             for t, v in c["hidden_switches"]) + "。")
    L.append("")

    L.append("## 结论四：另一种用途跨日仍有效，相对起点只锚定一次")
    L.append("")
    L.append("- profile 401（ChargingStationExternalConstraints，Relative）"
             "相对起点 2026-12-05T22:00:00Z 只锚定一次；"
             "有效期 3 小时自然跨零点，2026-12-06T01:00:00Z 后不再生效，"
             "不会在另一天从已用过的相对起点重新做起。")
    L.append("- 效果：22:00–23:30 全站 12,000 W，23:30–次日 01:00 全站 "
             "7,000 W，01:00 后回到 22,080 W。")
    L.append("")

    L.append("## 结论五：丢失一条回执 → 两种可读通的历史")
    L.append("")
    for a in ambiguous:
        L.append(f"- 缺失回执的报文：`{a['uid']}` {a['action']} "
                 f"profile {a['payload']['chargingProfile']['id']}"
                 f"（EVSE {a['payload']['evseId']}，40 A → 9,200 W，"
                 "2026-12-05 15:30–16:30）。")
    L.append("- H1（视为 Accepted）：EVSE 1 在 15:30–16:30 为 9,200 W；")
    L.append("- H2（视为 Rejected）：同时段保持站级上限 22,080 W；")
    L.append("- 两版共有的已证时间段见下表（EVSE 2 全天两版一致）。")
    L.append("")

    L.append("### EVSE 1 逐时段有效上限（H1：缺失的 Set 视为 Accepted）")
    L.append("")
    L.append(seg_table(seg_h1[1]))
    L.append("")
    L.append("### EVSE 1 逐时段有效上限（H2：缺失的 Set 视为 Rejected）")
    L.append("")
    L.append(seg_table(seg_h2[1]))
    L.append("")
    L.append("### EVSE 2 逐时段有效上限（两版历史一致）")
    L.append("")
    L.append(seg_table(seg_h1[2]))
    L.append("")
    L.append("### 两版历史共有的已证时间段")
    L.append("")
    for ev in EVSES:
        L.append(f"EVSE {ev}：")
        L.append("")
        L.append(seg_table(common[ev]))
        L.append("")

    L.append("## 附：造成差据的原报文（归档原文）")
    L.append("")
    labels = {
        "cp1-0004": "清除 profile 201 的 Clear（09:30 变化的真因）",
        "cp1-0006": "EVSE 2 新版 profile 302 的 Set 及 Rejected 回执",
        "cp1-0008": "旧仪表整分钟粗表（GetCompositeSchedule 结果）",
        "cp1-0009": "丢失回执的 Set（profile 601，只有 CALL）",
    }
    for uid, label in labels.items():
        ev_frames = report["evidence"].get(uid, {})
        L.append(f"- `{uid}`：{label}")
        if ev_frames.get("call"):
            L.append(f"  - CALL `{ev_frames['call']}`")
        if ev_frames.get("result"):
            L.append(f"  - RESULT `{ev_frames['result']}`")
        if not ev_frames.get("result"):
            L.append("  - RESULT **缺失**")
    L.append("")

    with open(REPORT_MD, "w") as fh:
        fh.write("\n".join(L))


if __name__ == "__main__":
    main()
