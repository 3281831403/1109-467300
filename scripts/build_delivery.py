#!/usr/bin/env python3
"""构建交付物：已确认棋局 PGN、待核双方案、逐段重放清单、无关棋谱包、台账。

运行：python3 scripts/build_delivery.py
所有写出的 PGN 都在本脚本内用仓库实际 pgn-read 重读一遍。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pgn_read.core.game import Game  # noqa: E402
from pgn_read.core.parser import PGN  # noqa: E402

from recovery.engine import (  # noqa: E402
    Assembly,
    assemble_archive,
    provenance_lines,
    render_pgn,
    validate_pgn_text,
)
from recovery.replay import manifest_for_game  # noqa: E402

CASE_DIR = ROOT / "case"
OUT_CONFIRMED = ROOT / "deliverables" / "confirmed"
OUT_PENDING = ROOT / "deliverables" / "pending"
OUT_REPLAY = ROOT / "deliverables" / "replay"
OUT_UNRELATED = ROOT / "deliverables" / "unrelated"
TEST_PGN_DIR = ROOT / "pgn_read" / "core" / "tests" / "pgn_files"

UNRELATED_SOURCES = [
    "calgames_01.pgn",
    "4ncl_96-97_01.pgn",
    "4ncl_96-97_02.pgn",
    "4ncl_96-97_03.pgn",
    "4ncl_96-97_04.pgn",
    "4ncl_96-97_05.pgn",
    "4ncl_96-97_06.pgn",
    "4ncl_97-98_07.pgn",
]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def readback_check(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    games = validate_pgn_text(text)
    info = []
    for game in games:
        info.append(
            {
                "game_id_tag": game.pgn_tags.get("GameId"),
                "ok": bool(game.state is None and not game._error_list),
                "errors": [str(e) for e in game._error_list],
                "tags": dict(game.pgn_tags),
            }
        )
    return {"path": str(path.relative_to(ROOT)), "game_count": len(games), "games": info}


def add_provenance_summary(pgn_text: str, assembly: Assembly) -> str:
    lines = provenance_lines(assembly)
    summary = "PROVENANCE segment replay | " + " || ".join(lines)
    summary = summary.replace("}", ")").replace("\n", " ")
    # 把摘要注释放到终局标记之前，保持整个 movetext 为同一局。
    marker = " *\n"
    if pgn_text.endswith(marker):
        return pgn_text[: -len(marker)] + f" {{{summary}}} *\n"
    return pgn_text + f"\n{{{summary}}}\n"


def base_tags(game_id: str, title: str, status: str) -> list[tuple[str, str]]:
    return [
        ("Event", f"Scanned fragment recovery - {title}"),
        ("Site", "pgn-read task archive"),
        ("Date", "2026.12.12"),
        ("Round", game_id),
        ("White", "Scan reconstruction"),
        ("Black", "Scan reconstruction"),
        ("Result", "*"),
        ("GameId", game_id),
        ("DeliveryStatus", status),
    ]


def find_b2_attachment(assembly: Assembly) -> dict:
    """定位 B 局备选里 B2(e4) 挂在哪个 B1 着法上。"""
    from recovery.engine import iter_steps

    host_info = None

    def walk(block, host_step=None):
        nonlocal host_info
        for step in block.steps:
            for variation in step.variations:
                has_b2 = any(
                    occ == ("B2", 0)
                    for s in iter_steps(variation)
                    for occ in s.occurrences
                )
                if has_b2 and host_info is None:
                    host_occ = sorted(step.occurrences)
                    host_info = {
                        "host_occurrences": [f"{f}#{i}" for f, i in host_occ],
                        "host_san": step.san,
                        "host_layer": step.depth,
                        "note": "B2 的 layer-1 e4 作为该宿主着法的变着挂接；"
                        "宿主着法之前的完整 FEN 与 B2 锚点（标准开局）同一",
                    }
                walk(variation, step)

    walk(assembly.root)
    return host_info or {}


def write_pgn(path: Path, text: str, checks: list[dict]) -> None:
    path.write_text(text, encoding="utf-8")
    checks.append(readback_check(path))


def build_unrelated_bundle(checks: list[dict], ledger: list[dict]) -> dict:
    """把仓库自带的真实小棋谱合并为“已确认无关棋谱”扩充包。"""
    parts = []
    manifest_entries = []
    for name in UNRELATED_SOURCES:
        src = TEST_PGN_DIR / name
        raw = src.read_text(encoding="utf-8").strip()
        source_sha = sha256_file(src)
        # 只做 pgn-read 级别的确认：源文件自身必须能被默认 Game 重读。
        source_games = list(PGN(game_class=Game).read_games(raw))
        clean = all(
            g.state is None and not g._error_list for g in source_games
        )
        if not clean:
            raise RuntimeError(f"无关棋谱源文件未通过 pgn-read：{name}")
        parts.append(raw)
        manifest_entries.append(
            {
                "source": f"pgn_read/core/tests/pgn_files/{name}",
                "sha256": source_sha,
                "source_game_count": len(source_games),
                "source_game_ids": [
                    g.pgn_tags.get("Event") or g.pgn_tags.get("White")
                    for g in source_games
                ],
            }
        )
    bundle_text = "\n\n".join(parts) + "\n"
    bundle_path = OUT_UNRELATED / "unrelated_confirmed.pgn"
    bundle_path.write_text(bundle_text, encoding="utf-8")
    bundle_readback = readback_check(bundle_path)
    checks.append(bundle_readback)
    manifest = {
        "description": "与扫描恢复案件无关、来自 pgn-read 自带测试语料的已确认棋谱；"
        "用于验证扩大已确认前缀时的增量查询。",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "game_count": bundle_readback["game_count"],
        "files": manifest_entries,
        "bundle_sha256": sha256_file(bundle_path),
    }
    (OUT_UNRELATED / "MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    ledger.append(
        {
            "deliverable": str(bundle_path.relative_to(ROOT)),
            "kind": "unrelated-confirmed-corpus",
            "status": "signed-confirmed",
            "sha256": manifest["bundle_sha256"],
            "game_count": bundle_readback["game_count"],
            "readback_ok": all(g["ok"] for g in bundle_readback["games"]),
        }
    )
    return manifest


def main() -> int:
    for directory in (
        OUT_CONFIRMED,
        OUT_PENDING,
        OUT_REPLAY,
        OUT_UNRELATED,
    ):
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True, exist_ok=True)

    canonical = json.loads((CASE_DIR / "canonical_archive.json").read_text("utf-8"))
    deep_case = json.loads((CASE_DIR / "deep_terminal_case.json").read_text("utf-8"))
    combined = {"games": canonical["games"] + deep_case["games"]}
    (ROOT / "case" / "scan_archive_combined.json").write_text(
        json.dumps(combined, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    report = assemble_archive(combined)

    checks: list[dict] = []
    ledger: list[dict] = []
    combined_blocks: list[str] = []
    build_summary = {"generated_at": datetime.now(timezone.utc).isoformat(), "games": {}}

    confirmed_specs = {
        "A": ("game_A_main_with_variations", "A 主线与一/二层变着、重叠否认、注释结果文字"),
        "C": ("game_C_overlap_merged", "C 正重叠认领合并同一物理着 Nc6"),
        "D": ("game_D_deep_terminal_annotation", "D 第2活动层深层批注含终局/结果字样"),
    }

    for game_id, (slug, title) in confirmed_specs.items():
        result = report.games[game_id]
        if len(result.assemblies) != 1:
            raise RuntimeError(f"已确认局 {game_id} 装配数异常：{len(result.assemblies)}")
        assembly = result.assemblies[0]
        tags = base_tags(game_id, title, "signed-confirmed")
        pgn_text = render_pgn(assembly, include_provenance=True, game_tags=tags)
        pgn_text = add_provenance_summary(pgn_text, assembly)
        path = OUT_CONFIRMED / f"{slug}.pgn"
        write_pgn(path, pgn_text, checks)
        combined_blocks.append(pgn_text.strip())

        fragments = [
            sim.fragment
            for sim in report.simulations.values()
            if sim.fragment.game_id == game_id
        ]
        manifest = manifest_for_game(game_id, assembly, fragments, verify=True)
        manifest_path = OUT_REPLAY / f"segments_{game_id}.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        replay_ok = manifest["verification"]["failures"] == [] and (
            manifest["verification"]["replayed_ok"] == manifest["segment_count"]
        )
        ledger.append(
            {
                "deliverable": str(path.relative_to(ROOT)),
                "replay_manifest": str(manifest_path.relative_to(ROOT)),
                "kind": "confirmed-game",
                "game_id": game_id,
                "title": title,
                "status": "signed-confirmed",
                "sign_condition": "完整 FEN 锚点与活动层接合一致、认领成立、实际 pgn-read 整局重读无错误、逐段重放全部复算一致",
                "sha256": sha256_file(path),
                "segment_count": manifest["segment_count"],
                "segment_replay_ok": replay_ok,
                "rejected_fragments": result.rejected,
            }
        )
        build_summary["games"][game_id] = {
            "assemblies": 1,
            "segments": manifest["segment_count"],
            "segment_replay": manifest["verification"],
            "rejected": result.rejected,
            "pgn_sha256": sha256_file(path),
        }

    # B 局：两种同样满足全部证据的装配，各出一份可核验结果（待核方案）。
    b_result = report.games["B"]
    if len(b_result.assemblies) != 2:
        raise RuntimeError(f"B 局应恰有两个候选，实际 {len(b_result.assemblies)}")
    # 按挂接宿主在阅读顺序中的令牌下标排序：挂在首个 Nf3 的方案为备选 1。
    b_with_attachment = [
        (assembly, find_b2_attachment(assembly))
        for assembly in b_result.assemblies
    ]

    def host_sort_key(item):
        attachment = item[1]
        occ = attachment.get("host_occurrences", ["B1#99"])[0]
        try:
            return int(occ.split("#")[1])
        except (IndexError, ValueError):
            return 99

    b_with_attachment.sort(key=host_sort_key)
    b_labels = []
    for index, (assembly, attachment) in enumerate(b_with_attachment, start=1):
        host_occ = attachment.get("host_occurrences", ["?"])[0].replace("#", "-")
        slug = f"game_B_alternative_{index}_attach_{host_occ}"
        title = f"B 歧义双方案之 {index}（B2 e4 挂接于 {attachment.get('host_occurrences')} 的 {attachment.get('host_san')}）"
        tags = base_tags("B", f"ambiguous assembly {index}", "pending-verification")
        tags.append(("Reconstruction", f"alternative {index}"))
        host_occ = attachment.get("host_occurrences", ["?"])[0]
        tags.append(
            (
                "Attachment",
                f"layer1-B2-e4-on-{host_occ}-{attachment.get('host_san', '')}"
                "-prefen-standard-start",
            )
        )
        pgn_text = render_pgn(assembly, include_provenance=True, game_tags=tags)
        pgn_text = add_provenance_summary(pgn_text, assembly)
        path = OUT_PENDING / f"{slug}.pgn"
        write_pgn(path, pgn_text, checks)
        combined_blocks.append(pgn_text.strip())

        fragments = [
            sim.fragment
            for sim in report.simulations.values()
            if sim.fragment.game_id == "B"
        ]
        manifest = manifest_for_game(f"B#alternative-{index}", assembly, fragments, verify=True)
        manifest_path = OUT_REPLAY / f"segments_B_alternative_{index}.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        replay_ok = manifest["verification"]["failures"] == [] and (
            manifest["verification"]["replayed_ok"] == manifest["segment_count"]
        )
        entry = {
            "deliverable": str(path.relative_to(ROOT)),
            "replay_manifest": str(manifest_path.relative_to(ROOT)),
            "kind": "pending-alternative",
            "game_id": "B",
            "alternative": index,
            "attachment": attachment,
            "status": "pending-verification",
            "pending_reason": "B2 锚点（标准开局四字段身份）同时等于 B1 首着 Nf3 与行程回到开局后末着 Nf3 的前置局面；档案未提供能区分两个挂接点的活动层/重叠证据，两种拼法都满足全部原证据",
            "sha256": sha256_file(path),
            "segment_count": manifest["segment_count"],
            "segment_replay_ok": replay_ok,
        }
        ledger.append(entry)
        b_labels.append(entry)
        build_summary["games"][f"B-alt{index}"] = {
            "segments": manifest["segment_count"],
            "segment_replay": manifest["verification"],
            "attachment": attachment,
            "pgn_sha256": sha256_file(path),
        }
    build_summary["games"]["B"] = {"assembly_count": len(b_result.assemblies), "alternatives": b_labels}

    # 被拒绝的错误分支（A_DECOY）也留档说明。
    reject_path = OUT_PENDING / "game_A_rejected_decoy_A_DECOY.json"
    reject_path.write_text(
        json.dumps(
            {
                "game_id": "A",
                "rejected_fragments": report.games["A"].rejected,
                "explanation": (
                    "A_DECOY 的 c3 从仅含 KQ 易位权的 FEN 重放本身合法，"
                    "棋步看似可走；但其起始锚点的完整 FEN 身份（易位权字段 KQ）"
                    "不等于 A 局根局面 KQkq，也不出现在任何已验证着法终点中"
                    "（王与车均未移动，易位权始终 KQkq），故不能接合，"
                    "是同记号 c3、易位权不同的错误分支。"
                ),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    unrelated_manifest = build_unrelated_bundle(checks, ledger)

    combined_path = ROOT / "deliverables" / "reconstructed_all.pgn"
    combined_path.write_text("\n\n".join(combined_blocks) + "\n", encoding="utf-8")
    combined_check = readback_check(combined_path)
    checks.append(combined_check)

    ledger_path = ROOT / "deliverables" / "DELIVERY_LEDGER.json"
    ledger_path.write_text(
        json.dumps(
            {
                "task": "reczz28kWSsB1Jip pgn fragment recovery",
                "generated_at": build_summary["generated_at"],
                "pgn_read": {
                    "package_file": str(
                        __import__("pgn_read").__file__
                    ),
                },
                "sign_off_order": [
                    "A confirmed（锚点/层/认领唯一确定）",
                    "C confirmed（正重叠合并）",
                    "D confirmed（深层终局批注）",
                    "B alternatives 1/2 pending（证据等价，两份可核验结果）",
                ],
                "deliverables": ledger,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    build_summary["readback_checks"] = checks
    build_summary["unrelated"] = {
        "game_count": unrelated_manifest["game_count"],
        "bundle_sha256": unrelated_manifest["bundle_sha256"],
    }
    (ROOT / "deliverables" / "build_report.json").write_text(
        json.dumps(build_summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    all_ok = all(
        c["game_count"] >= 1 and all(g["ok"] for g in c["games"])
        for c in checks
    )
    print(json.dumps({"build_ok": all_ok, "checks": len(checks),
                      "ledger_entries": len(ledger)}, ensure_ascii=False, indent=2))
    if not all_ok:
        for check in checks:
            if not all(g["ok"] for g in check["games"]):
                print("READBACK FAILURE", check, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
