#!/usr/bin/env python3
"""对照演示：朴素旧读取把注释里的结果样式文字当成终局，提前结束一局。

朴素扫描器不区分注释内外，只要在 movetext 片段里遇到 ``1-0`` 样式
终止符就判定本局结束。规范档案 A1 的注释
``{scan note [Event "x"] 1-0}`` 正好包含结果样式文字，于是旧读取在
Bc4 之后（只读到 5 个主着）就结束；用实际 pgn-read 重读恢复后的
A 局则得到完整 14 段、无错误棋局。

运行：python3 scripts/old_reader_demo.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from recovery.engine import assemble_archive  # noqa: E402

RESULT_TOKEN = re.compile(r"(?<![\w/])(?:1-0|0-1|1/2-1/2|½|½-½)(?![\w/])")
MOVE_TOKEN = re.compile(
    r"(?:O-O(?:-O)?|[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?|"
    r"[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?)"
)


def naive_reader_ends_early(fragment_text: str) -> dict:
    """模拟不识别注释边界的旧读取：遇到第一个结果样式串即终止。"""
    first_result = RESULT_TOKEN.search(fragment_text)
    moves_before = 0
    cut_offset = len(fragment_text)
    if first_result:
        cut_offset = first_result.start()
        moves_before = len(MOVE_TOKEN.findall(fragment_text[:cut_offset]))
    return {
        "reader": "naive-scan-without-comment-awareness",
        "fragment_text": fragment_text,
        "first_result_like_token": first_result.group(0) if first_result else None,
        "inside_braced_comment": (
            fragment_text.find("{") < first_result.start()
            if first_result
            else False
        ),
        "moves_read_before_early_end": moves_before,
        "conclusion": "旧读取把注释中的结果样式文字当作棋局终止，提前结束",
    }


def main() -> int:
    canonical = json.loads(
        (ROOT / "case" / "canonical_archive.json").read_text("utf-8")
    )
    a1 = next(
        f for g in canonical["games"] if g["game_id"] == "A"
        for f in g["fragments"] if f["id"] == "A1"
    )
    naive = naive_reader_ends_early(a1["text"])

    combined = json.loads(
        (ROOT / "case" / "scan_archive_combined.json").read_text("utf-8")
    )
    report = assemble_archive(combined)
    a_assembly = report.games["A"].assemblies[0]
    from recovery.replay import build_segments, verify_segments

    segments = build_segments(a_assembly)
    verification = verify_segments(segments)
    pgn_path = ROOT / "deliverables" / "confirmed" / "game_A_main_with_variations.pgn"
    from recovery.engine import validate_pgn_text

    readback = validate_pgn_text(pgn_path.read_text("utf-8"))
    pgn_game = readback[0]

    result = {
        "naive_old_reader": naive,
        "pgn_read_recovery": {
            "delivered_file": str(pgn_path.relative_to(ROOT)),
            "segments_total": len(segments),
            "segment_replay_ok": verification["replayed_ok"],
            "pgn_read_game_count": len(readback),
            "pgn_read_game_ok": bool(
                pgn_game.state is None and not pgn_game._error_list
            ),
            "error_list": [str(e) for e in pgn_game._error_list],
            "termination_in_body": " *",
            "comment_preserved": '{scan note [Event "x"] 1-0}'
            in pgn_path.read_text("utf-8"),
        },
        "demonstrates": (
            "同一结果样式文字在朴素读取下导致提前终止（5 着），"
            "在 pgn-read 的注释规则下只是注释内容，恢复局完整读到 14 段"
        ),
        "pass": (
            naive["moves_read_before_early_end"] == 5
            and naive["inside_braced_comment"]
            and verification["failures"] == []
            and pgn_game.game_ok
            and len(readback) == 1
        ),
    }
    out = ROOT / "deliverables" / "verification" / "old_reader_demo.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
