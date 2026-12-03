# -*- coding: utf-8 -*-
"""Render the cabinet adjudication to JSON and a Chinese Markdown 出件."""

from __future__ import absolute_import

import json
from pathlib import Path
from typing import Any, Dict

from .analyzer import CabinetReport


def write_json_report(report: CabinetReport, out_path: Path) -> Path:
    out_path = Path(out_path)
    out_path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return out_path


def _window_short(window: Dict[str, Any]) -> str:
    if not window:
        return "-"
    rng = window.get("tlv_range") or {}
    tag_hex = window.get("tag_hex") or (window.get("tag") or {}).get("number")
    indefinite = "·不定长" if window.get("indefinite") else ""
    return "[%s,%s) tag=%s%s" % (rng.get("start"), rng.get("end"), tag_hex, indefinite)


def _registration_short(registration: Dict[str, Any]) -> str:
    if not registration:
        return "（无最长前缀命中，留待核登记项）"
    prefix = registration.get("matched_prefix")
    prefix_text = "/".join(str(p) for p in prefix) if prefix else "-"
    return "%s %s（%s, 前缀 %s）" % (
        registration.get("entry_id"), registration.get("name", ""),
        registration.get("match_type"), prefix_text,
    )


def _status_label(status: str) -> str:
    return {
        "registered": "已登记",
        "registered_prefix_missing": "对象号已确定·登记项待核",
        "pending_dual_interpretation": "待证·两解并存",
        "conflict_held": "冲突挂起",
        "version_disputed": "版控跨版冲突",
        "unreadable": "不可读",
    }.get(status, status)


def render_markdown(report: CabinetReport) -> str:
    data = report.to_dict()
    lines = []
    lines.append("# 旧传感器 BER 条目重新登记报告")
    lines.append("")
    lines.append("- 柜号：`%s`" % report.cabinet_id)
    lines.append("- 原卷：`%s`（%d 字节，sha256 `%s`）" % (
        report.roll_path, report.roll_bytes, report.roll_sha256))
    lines.append("- 读取方式：交接器自卷首顺取一次（read_passes=1），边界取自 "
                 "python-asn1 `Decoder._decode_tag/_decode_length` 原读取边界，未重写 BER。")
    lines.append("- 工具：%s" % report.tool)
    s = report.summary
    lines.append("- 汇总：箱 %d（确认 %d / 待证 %d / 跨版争议 %d）；记录 %d（已登记 %d / 待核 %d / 冲突挂起 %d）；冲突签证 %d 组。" % (
        s["boxes_total"], s["boxes_confirmed"], s["boxes_ambiguous"], s["boxes_disputed"],
        s["records_total"], s["records_registered"], s["records_pending"],
        s["records_conflict_held"], s["conflicts_total"]))
    lines.append("")

    if report.board_versions:
        lines.append("**板版规格（路径 / 私有标签用途 / 已签版控条件）：**")
        lines.append("")
        for version in report.board_versions:
            tag = version.get("shared_tag") or {}
            tag_text = "%s:%s%s" % (
                tag.get("class"), tag.get("number"),
                "/C" if tag.get("constructed") else "/P")
            lines.append(
                "- `%s` %s；共享标签 `%s`；负载解释=`%s`；登记模板=`%s`；"
                "版控签证值=`%s`；规格路径=`%s`。" % (
                    version["version_id"], version.get("label", ""), tag_text,
                    version["content_kind"], version["template"],
                    version["vc_value_kind"], version.get("spec_path") or "-"))
        lines.append("")

    for box in data["boxes"]:
        lines.append("## %s · %s" % (box["box_id"], box.get("title") or ""))
        if box.get("scenario"):
            lines.append("")
            lines.append("> 情形：%s" % box["scenario"])
        lines.append("")
        lines.append("- 交接单允许板版：%s" % "、".join("`%s`" % v for v in box["allowed_versions"]))
        lines.append("- 外层原标签窗口：`%s`" % _window_short(box.get("outer_window") or {}))
        lines.append("- 内层记录容器窗口：`%s`" % _window_short(box.get("records_inner_window") or {}))
        decision_label = {
            "version_confirmed": "**采用版：%s**（签名确认，整箱同版传播）" % box.get("adopted_version"),
            "version_ambiguous_pending": "**箱版待证**：无有效签证，两版仍都可读，保留两种真实解释",
            "version_disputed": "**箱版跨版争议**：签证同时支持多个版本",
            "version_unreadable": "**箱版不可读**：存在解释失败的窗口",
        }.get(box["decision"], box["decision"])
        lines.append("- 裁定：%s" % decision_label)
        for basis in box.get("decision_basis", []):
            lines.append(
                "  - 裁定依据：seq=%s 的已签对象号 `%s`（%s，来源 `%s`，签证值窗口 `%s`）"
                % (basis["seq"], basis["signed_object_number"], basis["signature_role"],
                   basis["signature_source"], _window_short(basis.get("signature_window") or {}))
            )
        lines.append("")
        lines.append("| seq | 记录状态 | 原标签窗口（[start,end) / tag） | 负载 hex | 采用版对象号 | 登记项 | 正文窗口 |")
        lines.append("|---|---|---|---|---|---|---|")
        for rec in box["records"]:
            win = rec.get("shared_tag_window") or {}
            rng = win.get("tlv_range") or {}
            window_text = "[%s,%s) %s" % (rng.get("start"), rng.get("end"), win.get("tag_hex"))
            obj = rec.get("object_number") or "—"
            reg = _registration_short(rec.get("registration")) if rec.get("registration") else (
                "（待证，见两解）" if rec["status"] == "pending_dual_interpretation" else "（无命中）")
            body = rec.get("body_window") or {}
            body_rng = body.get("tlv_range") or {}
            body_text = "[%s,%s] %s" % (body_rng.get("start"), body_rng.get("end"),
                                        rec.get("body_hex") or "")
            lines.append("| %s | %s | `%s` | `%s` | `%s` | %s | `%s` |" % (
                rec.get("seq"), _status_label(rec["status"]), window_text,
                rec.get("content_hex"), obj, reg, body_text))
        lines.append("")
        if box["decision"] == "version_ambiguous_pending" or any(
                rec["status"] == "pending_dual_interpretation" for rec in box["records"]):
            lines.append("**该标签的两种真实解释（不按登记命中数选版）：**")
            lines.append("")
            for rec in box["records"]:
                lines.append("- seq=%s，原窗口 `%s`，负载 `%s`：" % (
                    rec.get("seq"), _window_short(rec.get("shared_tag_window") or {}),
                    rec.get("content_hex")))
                for vid, reading in rec.get("readings", {}).items():
                    if reading.get("decode_error"):
                        lines.append("  - `%s`（%s）：解码失败 %s" % (
                            vid, reading["version_label"], reading["decode_error"]))
                    else:
                        lines.append("  - `%s`（%s）：对象号 `%s`；登记项：%s" % (
                            vid, reading["version_label"], reading["object_number"],
                            _registration_short(reading.get("registration"))))
            lines.append("")
        if box.get("conflicts"):
            lines.append("**本箱冲突签证：**")
            for conflict in box["conflicts"]:
                win = conflict.get("disputed_tag_window") or {}
                lines.append("")
                lines.append("- 冲突序号（原号）：seq=%s；争议原标签真实字节范围：`%s`；负载 `%s`。" % (
                    conflict["original_seq"], _window_short(win), conflict.get("content_hex")))
                for source in conflict["sources"]:
                    lines.append(
                        "  - 来源 `%s`（%s）：签 `%s`，签证 TLV `%s`，值窗口 `%s`，容器窗口 `%s`"
                        % (source["source_path"], source["role"], source["value_text"],
                           source.get("signed_hex"), _window_short(source.get("value_window") or {}),
                           _window_short(source.get("container_window") or {})))
            lines.append("")
        if box.get("version_control") and not box.get("conflicts"):
            lines.append("<details><summary>箱尾版控签证明细（%d 条）</summary>" % len(box["version_control"]))
            lines.append("")
            for att in box["version_control"]:
                lines.append("- seq=%s %s 签 `%s`；来源 `%s`；值窗口 `%s`" % (
                    att["seq"], att["kind"], att["value_text"], att["source_path"],
                    _window_short(att.get("value_window") or {})))
            lines.append("")
            lines.append("</details>")
            lines.append("")

    if data["conflicts"]:
        lines.append("## 冲突汇总（需人工裁定，邻箱不受影响）")
        lines.append("")
        for conflict in data["conflicts"]:
            win = conflict.get("disputed_tag_window") or {}
            lines.append("- 箱 `%s` 原号 seq=%s：争议窗口 `%s`（负载 `%s`）；候选：%s" % (
                conflict["box_id"], conflict["original_seq"], _window_short(win),
                conflict.get("content_hex"),
                "；".join("%s=%s(%s)" % (c["kind"], c["object_number"], c["role"])
                          for c in conflict["candidate_values"])))
        lines.append("")

    if report.anomalies:
        lines.append("## 异常与留痕")
        lines.append("")
        for anomaly in report.anomalies:
            lines.append("- %s" % anomaly)
        lines.append("")

    lines.append("## 待核字段说明")
    lines.append("")
    lines.append("- `pending_dual_interpretation`：箱级无有效签证，同一原标签窗口的 OID 与整数两种")
    lines.append("  解释都成立；报告并列保留，不替整箱选版。")
    lines.append("- `conflict_held`：箱版已由明确版控确定，但该序号存在互相冲突的追加签证，")
    lines.append("  对象号登记挂起，需按冲突来源人工核验原卷字节。")
    lines.append("- `registered_prefix_missing`：对象号已由签证确定，但当前模板前缀表无最长命中，")
    lines.append("  登记项字段缓留待核。")
    lines.append("")
    return "\n".join(lines)
