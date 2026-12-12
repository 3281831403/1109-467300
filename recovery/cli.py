"""命令行入口：证据查询与逐段重放。

用法示例：

    python -m recovery.cli query case/canonical_archive.json ids
    python -m recovery.cli query case/canonical_archive.json position V1
    python -m recovery.cli query case/canonical_archive.json claims A
    python -m recovery.cli query case/canonical_archive.json layers V1
    python -m recovery.cli replay case/canonical_archive.json --game A
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .engine import assemble_archive
from .query import EvidenceQuery
from .replay import manifest_for_game


def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="recovery")
    sub = parser.add_subparsers(dest="command", required=True)

    q = sub.add_parser("query", help="查询原材料可信证据")
    q.add_argument("archive")
    q.add_argument(
        "channel",
        choices=["ids", "position", "after", "claims", "layers", "summary"],
    )
    q.add_argument("argument", nargs="?")

    r = sub.add_parser("replay", help="逐段重放并复核一局")
    r.add_argument("archive", nargs="+")
    r.add_argument("--game")
    r.add_argument("--out")

    args = parser.parse_args(argv)

    if args.command == "query":
        query = EvidenceQuery.from_file(args.archive)
        if args.channel == "ids":
            _print_json(query.game_ids())
        elif args.channel == "position":
            if not args.argument:
                parser.error("position 需要片段 id")
            _print_json(query.position_before(args.argument))
        elif args.channel == "after":
            if not args.argument:
                parser.error("after 需要片段 id")
            _print_json(query.position_after(args.argument))
        elif args.channel == "claims":
            _print_json(query.overlap_claims(args.argument))
        elif args.channel == "layers":
            if not args.argument:
                parser.error("layers 需要片段 id")
            _print_json(query.active_layer(args.argument))
        else:
            _print_json(query.evidence_summary())
        return 0

    # replay：可传入一个或多个档案（规范档案 + 补充案）。
    document = {"games": []}
    for path in args.archive:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        document["games"].extend(data["games"])
    report = assemble_archive(document)
    wanted = args.game
    manifests = {}
    for game_id, result in report.games.items():
        if wanted and game_id != wanted:
            continue
        if not result.assemblies:
            manifests[game_id] = {"rejected": result.rejected}
            continue
        # 无歧义局取唯一装配；歧义局对每个候选分别出清单。
        for index, assembly in enumerate(result.assemblies):
            fragments = [
                sim.fragment
                for sim in report.simulations.values()
                if sim.fragment.game_id == game_id
            ]
            manifest = manifest_for_game(
                game_id, assembly, fragments, verify=True
            )
            if len(result.assemblies) > 1:
                manifests[f"{game_id}#alternative-{index + 1}"] = manifest
            else:
                manifests[game_id] = manifest
    if args.out:
        Path(args.out).write_text(
            json.dumps(manifests, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        _print_json(manifests)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
