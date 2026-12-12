#!/usr/bin/env python3
"""验证“扩大已确认无关棋谱时，续查不反复解析整个已交前缀”。

流程把交付前缀组织为有序的棋局单元：先交付已确认案件三局（A/C/D），
随后续查同一前缀（内容哈希命中缓存，不调用 pgn-read 解析），再扩大
8 局来自 pgn-read 测试语料的无关已确认棋谱。报告每一轮的 pgn-read
解析次数与缓存命中数，并与“每次续查都重新解析整个前缀”的朴素做法
对比。

运行：python3 scripts/incremental_demo.py
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from recovery.query import PrefixParseCache  # noqa: E402

CONFIRMED = [
    ("case-A", ROOT / "deliverables" / "confirmed" / "game_A_main_with_variations.pgn"),
    ("case-C", ROOT / "deliverables" / "confirmed" / "game_C_overlap_merged.pgn"),
    ("case-D", ROOT / "deliverables" / "confirmed" / "game_D_deep_terminal_annotation.pgn"),
]
UNRELATED = [
    "calgames_01.pgn",
    "4ncl_96-97_01.pgn",
    "4ncl_96-97_02.pgn",
    "4ncl_96-97_03.pgn",
    "4ncl_96-97_04.pgn",
    "4ncl_96-97_05.pgn",
    "4ncl_96-97_06.pgn",
    "4ncl_97-98_07.pgn",
]
CORPUS_DIR = ROOT / "pgn_read" / "core" / "tests" / "pgn_files"
OUT_DIR = ROOT / "deliverables" / "incremental"


def round_snapshot(cache: PrefixParseCache, label: str, units: list[dict]) -> dict:
    return {
        "round": label,
        "prefix_units": len(units),
        "pgn_read_parse_invocations_total": cache.parse_invocations,
        "cache_hits_total": cache.cache_hits,
        "cursor": cache.resume_cursor(),
        "units": units,
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cache = PrefixParseCache()
    rounds: list[dict] = []

    # 第一轮：交付并解析已确认案件前缀 A/C/D。
    case_units = []
    for label, path in CONFIRMED:
        text = path.read_text("utf-8")
        cached = cache.append_game_text(text, source=str(path.relative_to(ROOT)))
        case_units.append(
            {"label": label, "source": str(path.relative_to(ROOT)), "sha256_16": cached.text_sha256, "game_ok": cached.game_ok}
        )
    rounds.append(round_snapshot(cache, "1-deliver-confirmed-case-prefix", case_units))
    parse_after_round1 = cache.parse_invocations

    # 第二轮：对已交前缀做续查；按内容哈希重放前缀清单，全部命中缓存。
    replay_units = []
    for label, path in CONFIRMED:
        text = path.read_text("utf-8")
        cached = cache.append_game_text(text, source=str(path.relative_to(ROOT)))
        replay_units.append(
            {"label": label, "sha256_16": cached.text_sha256, "cache_hit": True}
        )
    rounds.append(
        round_snapshot(cache, "2-continuation-query-on-stable-prefix", replay_units)
    )
    parse_after_round2 = cache.parse_invocations

    # 第三轮：扩大 8 局无关已确认棋谱；旧三单元不得重新解析。
    unrelated_units = []
    old_prefix_parse_before = cache.parse_invocations
    for name in UNRELATED:
        path = CORPUS_DIR / name
        text = path.read_text("utf-8")
        cached = cache.append_game_text(text, source=str(path.relative_to(ROOT)))
        unrelated_units.append(
            {"label": f"unrelated-{name}", "source": f"pgn_read/core/tests/pgn_files/{name}", "sha256_16": cached.text_sha256, "game_ok": cached.game_ok}
        )
    rounds.append(
        round_snapshot(
            cache,
            "3-expand-with-confirmed-unrelated-scores",
            case_units + unrelated_units,
        )
    )
    parse_after_round3 = cache.parse_invocations

    all_ok = all(g["game_ok"] for g in cache.query()["games"])
    old_prefix_reparsed = parse_after_round3 - old_prefix_parse_before - len(UNRELATED)
    # 第三轮新增解析应恰好等于无关局数；旧前缀零重解析。
    naive_continuation_parses = len(CONFIRMED) + len(UNRELATED)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "design": (
            "有序交付前缀 + 棋局文本 sha256 内容寻址缓存 + 续查游标；"
            "稳定前缀续查只命中缓存，新增无关棋谱只解析新单元。"
        ),
        "rounds": rounds,
        "metrics": {
            "round1_new_parses": parse_after_round1,
            "round2_parse_delta": parse_after_round2 - parse_after_round1,
            "round3_new_parses": parse_after_round3 - parse_after_round2,
            "old_case_prefix_reparsed_during_expansion": max(0, old_prefix_reparsed),
            "cache_hits_total": cache.cache_hits,
            "final_cursor": cache.resume_cursor(),
            "naive_reread_all_prefix_parses_at_expansion": naive_continuation_parses,
            "cached_approach_parses_at_expansion_only_new": len(UNRELATED),
            "all_cached_units_pgn_read_ok": all_ok,
        },
        "cache_query": cache.query(),
        "pass": (
            parse_after_round1 == 3
            and parse_after_round2 == 3
            and cache.cache_hits >= 3
            and parse_after_round3 - parse_after_round2 == 8
            and max(0, old_prefix_reparsed) == 0
            and all_ok
            and cache.resume_cursor() == 11
        ),
    }
    (OUT_DIR / "incremental_query_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), "utf-8"
    )
    cursor = {
        "cursor": cache.resume_cursor(),
        "updated_at": report["generated_at"],
        "prefix_index": [
            {"index": g.game_index, "source": g.source, "sha256_16": g.text_sha256, "game_ok": g.game_ok}
            for g in cache._games
        ],
    }
    (OUT_DIR / "prefix_cursor.json").write_text(
        json.dumps(cursor, ensure_ascii=False, indent=2), "utf-8"
    )
    print(json.dumps(report["metrics"], ensure_ascii=False, indent=2))
    print("PASS" if report["pass"] else "FAIL")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
