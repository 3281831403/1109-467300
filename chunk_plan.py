#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CBOR 不定长文本分块交件规划器。

输入一批“原采集注记”：每条注记给出已核的原始 UTF-8 正文、接收柜对
每块完整 CBOR 编码字节数的限额 ``chunk_max_bytes``、整条块数限额
``max_chunks``，以及两代备份中经核的原块票（ticket）。

票按正文的半开 UTF-8 字节区间 ``[start, end)`` 签发。只有当原块的
内容（解码后等于正文该区间）、头（整块是单个定长 text 项且长度自洽）
和位置（区间正是该注记正文内的区间）三者都得到实证时，该块才允许
逐字节照搬；字样在另一处相同不能借用别处的票。

每条注记编成一个 CBOR 不定长 text 流：``0x7F`` + 若干定长 text 块 +
``0xFF``。新切出的块一律用随仓的普通 ``cbor.dumps`` 写最短文字头；
照搬块直接使用票上的原始完整编码字节。

最优规划的字典序目标：
  1. 保留的原块实际编码字节总数最大（照搬票块的整块长度之和）；
  2. 块数最少；
  3. 按正文顺序排列的切点字节序列字典序最小（越早的切点越优先）。

无合法分法时返回结构化诊断：碰到的限额、以及放不下的实际字符或
所需最小块数。
"""

import argparse
import json
from pathlib import Path

from cbor import dumps as cbor_dumps
from cbor import loads as cbor_loads

CBOR_TEXT_MAJOR = 0x60
CBOR_INFO_MASK = 0x1F
CBOR_VAR_FOLLOWS = 31
CBOR_TEXT_INDEFINITE_HEAD = 0x7F
CBOR_BREAK = 0xFF


def utf8_boundaries(body):
    """Return sorted byte offsets that are legal UTF-8 fragment boundaries."""
    total = len(body)
    boundaries = [0]
    for offset in range(1, total):
        if (body[offset] & 0xC0) != 0x80:
            boundaries.append(offset)
    boundaries.append(total)
    return boundaries


def parse_text_block_header(block):
    """Parse the CBOR text header of one complete definite text item.

    Returns ``(kind, header_length, payload_length)`` where kind is
    ``"definite"`` or ``"indefinite"``; returns ``None`` if the first byte
    is not a text major-type header.
    """
    if not block:
        return None
    first = block[0]
    if (first & 0xE0) != CBOR_TEXT_MAJOR:
        return None
    additional = first & CBOR_INFO_MASK
    if additional == CBOR_VAR_FOLLOWS:
        return ("indefinite", 1, None)
    if additional <= 23:
        return ("definite", 1, additional)
    if additional == 24:
        if len(block) < 2:
            return None
        return ("definite", 2, block[1])
    if additional == 25:
        if len(block) < 3:
            return None
        return ("definite", 3, int.from_bytes(block[1:3], "big"))
    if additional == 26:
        if len(block) < 5:
            return None
        return ("definite", 5, int.from_bytes(block[1:5], "big"))
    if additional == 27:
        if len(block) < 9:
            return None
        return ("definite", 9, int.from_bytes(block[1:9], "big"))
    return None


def header_hex_of(block):
    parsed = parse_text_block_header(block)
    if parsed is None:
        return None
    _, header_length, _ = parsed
    return block[:header_length].hex()


def audit_ticket(ticket, text, body, chunk_cap):
    """Evidence-check one original-block ticket.

    Returns ``(usable_block, audit)`` where ``usable_block`` is the raw
    complete block bytes when the ticket is evidenced and fits the cabinet
    cap, otherwise ``None``. ``audit`` is a JSON-serializable report dict.
    """
    ticket_id = ticket.get("id")
    archive = ticket.get("archive", "")
    interval = ticket.get("interval")
    audit = {
        "ticket_id": ticket_id,
        "archive": archive,
        "generation": ticket.get("generation", ""),
        "interval": list(interval) if interval else None,
        "status": "rejected_evidence",
        "reason": "",
        "encoded_hex": ticket.get("block_hex", ""),
        "encoded_bytes": None,
        "content_text": None,
        "content_utf8_hex": None,
        "header_hex": None,
        "cap_bytes": chunk_cap,
    }

    try:
        block = bytes.fromhex(ticket.get("block_hex", ""))
    except (ValueError, TypeError) as exc:
        audit["reason"] = "block_hex 不是合法十六进制：{0}".format(exc)
        return None, audit

    audit["encoded_bytes"] = len(block)
    if not block:
        audit["reason"] = "原块为空"
        return None, audit

    parsed_header = parse_text_block_header(block)
    if parsed_header is None:
        audit["reason"] = "原块首字节不是 CBOR text 主类型（0x60 段）"
        return None, audit
    kind, header_length, payload_length = parsed_header
    audit["header_hex"] = block[:header_length].hex()
    if kind != "definite":
        audit["reason"] = "原块自身是不定长 text，不能作为独立完整块照搬"
        return None, audit
    if header_length + payload_length != len(block):
        audit["reason"] = (
            "头声明长度 {0} 与整块 {1} 字节不自洽".format(
                header_length + payload_length, len(block)
            )
        )
        return None, audit

    if not isinstance(interval, (list, tuple)) or len(interval) != 2:
        audit["reason"] = "票缺少合法半开字节区间 [start, end)"
        return None, audit
    start, end = interval
    if not (isinstance(start, int) and isinstance(end, int)):
        audit["reason"] = "区间端点必须是整数字节偏移"
        return None, audit
    if not (0 <= start < end <= len(body)):
        audit["reason"] = "区间 [{0}, {1}) 越出正文 0..{2}".format(
            start, end, len(body)
        )
        return None, audit

    payload = body[start:end]
    audit["content_utf8_hex"] = payload.hex()
    if block[header_length:] != payload:
        audit["reason"] = (
            "原块内容与正文区间 [{0}, {1}) 的字节不一致（内容或位置未实证）".format(
                start, end
            )
        )
        return None, audit

    try:
        decoded = cbor_loads(block)
    except Exception as exc:  # pragma: no cover - defensive
        audit["reason"] = "普通 CBOR 读口无法解析原块：{0}".format(exc)
        return None, audit
    if not isinstance(decoded, str) or decoded.encode("utf-8") != payload:
        audit["reason"] = "CBOR 读口还原内容与正文区间不符"
        return None, audit
    audit["content_text"] = decoded

    if len(block) > chunk_cap:
        audit["status"] = "rejected_cap"
        audit["reason"] = (
            "经核原块整块 {0} 字节（含头）超过每块连头限额 {1} 字节，"
            "不可直接沿用".format(len(block), chunk_cap)
        )
        return None, audit

    audit["status"] = "usable"
    audit["reason"] = "内容、头、位置三项实证一致，且整块未超限额"
    return block, audit


def _char_block_size(char):
    return len(cbor_dumps(char))


def greedy_min_cover(body, chunk_cap, start=0, end=None, boundaries=None):
    """Greedy minimum-chunk cover of body[start:end] with fresh text blocks.

    Fresh ``cbor.dumps`` uses the shortest header, so it is the smallest
    possible encoding for any segment; encoded size is strictly monotone in
    payload byte length, making longest-prefix greedy optimal for chunk count.
    Returns ``(minimum_chunk_count, intervals)``.
    """
    if end is None:
        end = len(body)
    if boundaries is None:
        boundaries = utf8_boundaries(body)
    range_boundaries = [offset for offset in boundaries if start <= offset <= end]
    if not range_boundaries or range_boundaries[0] != start:
        range_boundaries = [start] + range_boundaries
    if range_boundaries[-1] != end:
        range_boundaries.append(end)

    intervals = []
    index = 0
    while index < len(range_boundaries) - 1:
        chosen = index + 1
        for candidate in range(index + 1, len(range_boundaries)):
            seg_start = range_boundaries[index]
            seg_end = range_boundaries[candidate]
            segment_blob = cbor_dumps(body[seg_start:seg_end].decode("utf-8"))
            if len(segment_blob) <= chunk_cap:
                chosen = candidate
            else:
                break
        seg_start = range_boundaries[index]
        seg_end = range_boundaries[chosen]
        intervals.append([seg_start, seg_end])
        index = chosen
    return len(intervals), intervals


def diagnose_infeasible(text, body, chunk_cap, max_chunks, boundaries):
    """Build a structured reason when no legal partition exists."""
    blockers = []
    seen = set()
    for char in text:
        if char in seen:
            continue
        seen.add(char)
        size = _char_block_size(char)
        if size > chunk_cap:
            blockers.append(
                {
                    "char": char,
                    "codepoint": "U+{0:04X}".format(ord(char)),
                    "utf8_hex": char.encode("utf-8").hex(),
                    "shortest_chunk_hex": cbor_dumps(char).hex(),
                    "shortest_chunk_bytes": size,
                    "cap_bytes": chunk_cap,
                }
            )
    if blockers:
        return {
            "reason": "character_exceeds_chunk_cap",
            "message": (
                "存在单个字符的最短文字整块就超过每块 {0} 字节限额，"
                "任何切法都无法容纳".format(chunk_cap)
            ),
            "chunk_max_bytes": chunk_cap,
            "max_chunks": max_chunks,
            "blocking_characters": blockers,
        }

    minimum_chunks, greedy_segments = greedy_min_cover(
        body, chunk_cap, 0, len(body), boundaries
    )
    return {
        "reason": "chunk_count_limit",
        "message": (
            "每块连头 {0} 字节的限额下，最少需要 {1} 块，超过整条块数"
            "限额 {2}".format(chunk_cap, minimum_chunks, max_chunks)
        ),
        "chunk_max_bytes": chunk_cap,
        "max_chunks": max_chunks,
        "minimum_chunks_required": minimum_chunks,
        "greedy_packing_intervals": greedy_segments,
    }


def plan_note(note):
    """Compute the optimal chunk delivery plan for one note.

    Returns a JSON-serializable result dict with ``status`` of
    ``"planned"`` or ``"infeasible"``.
    """
    note_id = note.get("id", "")
    text = note["text"]
    body = text.encode("utf-8")
    total_bytes = len(body)
    chunk_cap = int(note["chunk_max_bytes"])
    max_chunks = int(note["max_chunks"])
    boundaries = utf8_boundaries(body)

    ticket_audits = []
    tickets_at_interval = {}
    for ticket in note.get("tickets", []):
        block, audit = audit_ticket(ticket, text, body, chunk_cap)
        ticket_audits.append(audit)
        if block is not None:
            start, end = ticket["interval"]
            if start > 0:
                prefix_count, _ = greedy_min_cover(
                    body, chunk_cap, 0, start, boundaries
                )
            else:
                prefix_count = 0
            if end < total_bytes:
                suffix_count, _ = greedy_min_cover(
                    body, chunk_cap, end, total_bytes, boundaries
                )
            else:
                suffix_count = 0
            min_chunks_if_adopted = 1 + prefix_count + suffix_count
            audit["min_chunks_if_adopted"] = min_chunks_if_adopted
            audit["adoptable_within_count_limit"] = (
                min_chunks_if_adopted <= max_chunks
            )
            tickets_at_interval.setdefault((start, end), []).append(
                {
                    "block": block,
                    "ticket_id": ticket.get("id"),
                    "archive": ticket.get("archive", ""),
                    "generation": ticket.get("generation", ""),
                }
            )

    def build_edge(start, end):
        segment_bytes = body[start:end]
        segment_text = segment_bytes.decode("utf-8")
        fresh_blob = cbor_dumps(segment_text)
        fresh_fits = len(fresh_blob) <= chunk_cap

        candidates = tickets_at_interval.get((start, end), [])
        if candidates:
            chosen = max(
                candidates,
                key=lambda item: (len(item["block"]), str(item["ticket_id"])),
            )
            block = chosen["block"]
            record = {
                "interval": [start, end],
                "text": segment_text,
                "utf8_hex": segment_bytes.hex(),
                "encoding": "original_block",
                "ticket_id": chosen["ticket_id"],
                "source_archive": chosen["archive"],
                "generation": chosen["generation"],
                "encoded_hex": block.hex(),
                "encoded_bytes": len(block),
                "header_hex": header_hex_of(block),
                "cap_bytes": chunk_cap,
                "preserved_encoded_bytes": len(block),
            }
            return record, len(block)

        if fresh_fits:
            record = {
                "interval": [start, end],
                "text": segment_text,
                "utf8_hex": segment_bytes.hex(),
                "encoding": "reencoded",
                "ticket_id": None,
                "source_archive": None,
                "generation": None,
                "encoded_hex": fresh_blob.hex(),
                "encoded_bytes": len(fresh_blob),
                "header_hex": header_hex_of(fresh_blob),
                "cap_bytes": chunk_cap,
                "preserved_encoded_bytes": 0,
            }
            return record, 0
        return None, 0

    # dp[used_chunks][boundary_index] = best prefix state.
    dp = [dict() for _ in range(max_chunks + 1)]
    dp[0][0] = {"reward": 0, "ends": (0,), "chunks": []}

    for used in range(max_chunks):
        for boundary_index, state in list(dp[used].items()):
            start = boundaries[boundary_index]
            for next_index in range(boundary_index + 1, len(boundaries)):
                end = boundaries[next_index]
                edge, reward = build_edge(start, end)
                if edge is None:
                    continue
                candidate_state = {
                    "reward": state["reward"] + reward,
                    "ends": state["ends"] + (end,),
                    "chunks": state["chunks"] + [edge],
                }
                slot = dp[used + 1].get(next_index)
                if slot is None or _state_is_better(candidate_state, slot):
                    dp[used + 1][next_index] = candidate_state

    final_index = len(boundaries) - 1
    best_state = None
    best_key = None
    for used in range(1, max_chunks + 1):
        state = dp[used].get(final_index)
        if state is None:
            continue
        cuts = state["ends"][1:-1]
        key = (-state["reward"], used, cuts)
        if best_key is None or key < best_key:
            best_key = key
            best_state = state

    base_result = {
        "note_id": note_id,
        "title": note.get("title", ""),
        "text": text,
        "body_utf8_bytes": total_bytes,
        "utf8_boundaries": boundaries,
        "chunk_max_bytes": chunk_cap,
        "max_chunks": max_chunks,
        "ticket_audits": ticket_audits,
    }

    if best_state is None:
        diagnosis = diagnose_infeasible(
            text, body, chunk_cap, max_chunks, boundaries
        )
        base_result.update({"status": "infeasible", "diagnosis": diagnosis})
        return base_result

    chunks = best_state["chunks"]
    for position, chunk in enumerate(chunks, start=1):
        chunk["index"] = position
        chunk["fits_cap"] = chunk["encoded_bytes"] <= chunk_cap

    stream_hex = (
        "{0:02x}".format(CBOR_TEXT_INDEFINITE_HEAD)
        + "".join(chunk["encoded_hex"] for chunk in chunks)
        + "{0:02x}".format(CBOR_BREAK)
    )
    stream = bytes.fromhex(stream_hex)

    verification = verify_stream(stream, text, chunks)

    preserved = sum(chunk["preserved_encoded_bytes"] for chunk in chunks)
    used_tickets = [
        {
            "ticket_id": chunk["ticket_id"],
            "archive": chunk["source_archive"],
            "interval": chunk["interval"],
            "encoded_bytes": chunk["encoded_bytes"],
        }
        for chunk in chunks
        if chunk["encoding"] == "original_block"
    ]

    base_result.update(
        {
            "status": "planned",
            "chunk_count": len(chunks),
            "cuts_byte_offsets": list(best_state["ends"][1:-1]),
            "chunks": chunks,
            "preserved_original_encoded_bytes": preserved,
            "used_tickets": used_tickets,
            "stream_hex": stream_hex,
            "stream_bytes": len(stream),
            "wrapper_overhead_bytes": 2,
            "verification": verification,
        }
    )
    return base_result


def _state_is_better(candidate, incumbent):
    if candidate["reward"] != incumbent["reward"]:
        return candidate["reward"] > incumbent["reward"]
    return candidate["ends"] < incumbent["ends"]


def verify_stream(stream, original_text, chunks):
    """Reopen the indefinite stream with the ordinary cbor reader."""
    try:
        reopened = cbor_loads(stream)
    except Exception as exc:
        return {"roundtrip_ok": False, "error": str(exc)}
    chunk_checks = []
    for chunk in chunks:
        block = bytes.fromhex(chunk["encoded_hex"])
        try:
            decoded = cbor_loads(block)
            chunk_ok = decoded == chunk["text"]
        except Exception as exc:
            chunk_ok = False
            decoded = "ERROR: {0}".format(exc)
        chunk_checks.append(
            {
                "index": chunk["index"],
                "decoded_matches": chunk_ok,
                "decoded_text": decoded if isinstance(decoded, str) else None,
            }
        )
    return {
        "roundtrip_ok": reopened == original_text,
        "reopened_text": reopened if isinstance(reopened, str) else None,
        "chunk_checks": chunk_checks,
    }


def plan_batch(spec):
    notes = [plan_note(note) for note in spec.get("notes", [])]
    planned = [note for note in notes if note["status"] == "planned"]
    infeasible = [note for note in notes if note["status"] == "infeasible"]
    all_verified = all(
        note.get("verification", {}).get("roundtrip_ok", False)
        and all(check["decoded_matches"] for check in note["verification"]["chunk_checks"])
        for note in planned
    )
    return {
        "batch": spec.get("batch", ""),
        "note_count": len(notes),
        "planned_count": len(planned),
        "infeasible_count": len(infeasible),
        "all_streams_verified": all_verified,
        "notes": notes,
    }


def render_markdown(report):
    lines = []
    lines.append("# CBOR 不定长文本分块交件规划")
    lines.append("")
    lines.append("- 批次：{0}".format(report.get("batch", "")))
    lines.append(
        "- 注记 {0} 条；可规划 {1} 条；无合法分法 {2} 条；"
        "全部交件流经 `cbor.loads` 重开复验：{3}".format(
            report["note_count"],
            report["planned_count"],
            report["infeasible_count"],
            "通过" if report["all_streams_verified"] else "未通过",
        )
    )
    lines.append("- 目标序：保留原块完整编码字节最多 → 块数最少 → 切点字节序列字典序最小。")
    lines.append("")

    for note in report["notes"]:
        lines.append("## {0} `{1}`".format(note.get("title") or note["note_id"], note["note_id"]))
        lines.append("")
        lines.append("- 原正文：`{0}`".format(note["text"]))
        lines.append(
            "- 正文 UTF-8：`{0}`（{1} 字节；合法切点字节位 {2}）".format(
                note["text"].encode("utf-8").hex(),
                note["body_utf8_bytes"],
                note["utf8_boundaries"],
            )
        )
        lines.append(
            "- 接收柜限额：每块完整编码（含头）≤ {0} 字节；整条 ≤ {1} 块。".format(
                note["chunk_max_bytes"], note["max_chunks"]
            )
        )

        if note.get("ticket_audits"):
            lines.append("")
            lines.append("**原块票核验**")
            lines.append("")
            lines.append(
                "| 票 | 档 | 半开区间 | 内容 | 整块 hex | 整块字节 | 核验 | 若照搬至少需块 |"
            )
            lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
            for audit in note["ticket_audits"]:
                interval = audit["interval"]
                interval_text = "[{0}, {1})".format(*interval) if interval else "-"
                content = audit.get("content_text") or ""
                if audit.get("status") == "usable":
                    adoption = "{0}（限额 {1}，{2}）".format(
                        audit["min_chunks_if_adopted"],
                        note["max_chunks"],
                        "可纳入"
                        if audit["adoptable_within_count_limit"]
                        else "超块数限额",
                    )
                else:
                    adoption = "-"
                lines.append(
                    "| {0} | {1}{2} | {3} | `{4}` | `{5}` | {6} | {7} | {8} |".format(
                        audit["ticket_id"],
                        audit["archive"],
                        "/{0}".format(audit["generation"]) if audit.get("generation") else "",
                        interval_text,
                        content,
                        audit["encoded_hex"],
                        audit["encoded_bytes"],
                        audit["status"],
                        adoption,
                    )
                )
            for audit in note["ticket_audits"]:
                if audit.get("reason"):
                    lines.append(
                        "- 票 `{0}`（{1}）：{2}".format(
                            audit["ticket_id"], audit["archive"], audit["reason"]
                        )
                    )
            used_ticket_ids = {
                chunk["ticket_id"]
                for chunk in note.get("chunks", [])
                if chunk["encoding"] == "original_block"
            }
            for audit in note["ticket_audits"]:
                if (
                    audit.get("status") == "usable"
                    and audit["ticket_id"] not in used_ticket_ids
                ):
                    lines.append(
                        "- 票 `{0}`（{1}）内容与头均实证可用，但照搬它会把正文切成"
                        "至少 {2} 块（票块本身 1 + 前后各需覆盖），超过整条 {3} 块限额，"
                        "故本规划不采用；其区间位置不能由别处相同字样替代。".format(
                            audit["ticket_id"],
                            audit["archive"],
                            audit["min_chunks_if_adopted"],
                            note["max_chunks"],
                        )
                    )

        if note["status"] == "infeasible":
            diag = note["diagnosis"]
            lines.append("")
            lines.append("**无合法分法**：{0}".format(diag["message"]))
            if diag["reason"] == "character_exceeds_chunk_cap":
                lines.append("")
                lines.append("| 放不下的字符 | 码位 | UTF-8 | 最短文字整块 | 整块字节 | 限额 |")
                lines.append("| --- | --- | --- | --- | --- | --- |")
                for blocker in diag["blocking_characters"]:
                    lines.append(
                        "| `{0}` | {1} | `{2}` | `{3}` | {4} | {5} |".format(
                            blocker["char"],
                            blocker["codepoint"],
                            blocker["utf8_hex"],
                            blocker["shortest_chunk_hex"],
                            blocker["shortest_chunk_bytes"],
                            blocker["cap_bytes"],
                        )
                    )
            else:
                lines.append(
                    "- 最少需要块数：{0}；限额块数：{1}".format(
                        diag["minimum_chunks_required"], diag["max_chunks"]
                    )
                )
                lines.append(
                    "- 最紧打包区间：{0}".format(diag["greedy_packing_intervals"])
                )
            lines.append("")
            continue

        lines.append("")
        lines.append("**交件规划（{0} 块；切点 {1}）**".format(
            note["chunk_count"], note["cuts_byte_offsets"]
        ))
        lines.append("")
        lines.append(
            "| # | 字节区间 | 文本片 | 来源 | 块 hex（头+正文） | 块字节/限额 | 保留原字节 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for chunk in note["chunks"]:
            if chunk["encoding"] == "original_block":
                source = "照搬票 `{0}`（{1}）".format(
                    chunk["ticket_id"], chunk["source_archive"]
                )
            else:
                source = "普通 `cbor.dumps` 重编"
            lines.append(
                "| {index} | [{s}, {e}) | `{text}` | {source} | `{hex}` | {size}/{cap} | {saved} |".format(
                    index=chunk["index"],
                    s=chunk["interval"][0],
                    e=chunk["interval"][1],
                    text=chunk["text"],
                    source=source,
                    hex=chunk["encoded_hex"],
                    size=chunk["encoded_bytes"],
                    cap=chunk["cap_bytes"],
                    saved=chunk["preserved_encoded_bytes"],
                )
            )
        lines.append("")
        lines.append(
            "- 保留原块实际编码字节合计：**{0}**；块数：**{1}**。".format(
                note["preserved_original_encoded_bytes"], note["chunk_count"]
            )
        )
        lines.append(
            "- 不定长交件流（`0x7F` 开头、`0xFF` 收尾，包装开销 2 字节，"
            "流共 {0} 字节）：`{1}`".format(note["stream_bytes"], note["stream_hex"])
        )
        verification = note["verification"]
        lines.append(
            "- 普通 CBOR 读口重开结果与原正文完全相同：**{0}**"
            "（`cbor.loads(stream) == 原正文`）。".format(
                "是" if verification["roundtrip_ok"] else "否"
            )
        )
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("说明：票的照搬资格以 `(注记, 半开字节区间, 整块头+内容)` 三项实证为准；")
    lines.append("内容相同但位置不同的旧块不能跨区间借用签。新切分块一律走随仓 cbor 普通写入。")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="用 cbor 生成不定长 text 的分块交件规划"
    )
    script_dir = Path(__file__).resolve().parent
    parser.add_argument(
        "batch",
        nargs="?",
        default=str(script_dir / "batch_notes.json"),
        help="批次 JSON 路径（默认脚本旁 batch_notes.json）",
    )
    parser.add_argument(
        "--out",
        default="plan_output",
        help="产物目录（默认 ./plan_output）",
    )
    args = parser.parse_args(argv)

    spec = json.loads(Path(args.batch).read_text(encoding="utf-8"))
    report = plan_batch(spec)

    out_dir = Path(args.out)
    cbor_dir = out_dir / "cbor"
    cbor_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "plan_result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "PLAN_REPORT.md").write_text(
        render_markdown(report), encoding="utf-8"
    )
    for note in report["notes"]:
        if note["status"] == "planned":
            (cbor_dir / "{0}.cbor".format(note["note_id"])).write_bytes(
                bytes.fromhex(note["stream_hex"])
            )

    for note in report["notes"]:
        if note["status"] == "planned":
            print(
                "[planned] {0}: {1} chunks, preserved {2} original bytes, "
                "stream {3} bytes, roundtrip={4}".format(
                    note["note_id"],
                    note["chunk_count"],
                    note["preserved_original_encoded_bytes"],
                    note["stream_bytes"],
                    note["verification"]["roundtrip_ok"],
                )
            )
        else:
            diag = note["diagnosis"]
            print(
                "[infeasible] {0}: {1} — {2}".format(
                    note["note_id"], diag["reason"], diag["message"]
                )
            )
    print("wrote {0}".format(out_dir.resolve()))
    return 0 if report["all_streams_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
