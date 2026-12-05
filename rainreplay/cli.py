"""Command line entry point: ``python -m rainreplay.cli ...``."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .query import (query_edge_handovers, query_signings, query_state_at,
                    query_timeline, query_two_issuances, render_table)
from .replay import publish_combined, run_correction, run_first


def _add_db_query_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db", required=True, help="path to attachments.sqlite")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rainreplay",
        description="雨量更正回条补表：D-infinity 实流比例 + 分钟耗时 + 监测口限量值班签收 + 回条版本核对",
    )
    parser.add_argument("--version", action="version", version=f"rainreplay {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    first = sub.add_parser("first", help="首版读取完整来件，生成报表与封档回条")
    first.add_argument("--bundle", required=True, help="来件目录（含 graph.json 与 rain_pages/）")
    first.add_argument("--out", required=True, help="首版输出目录（run dir）")
    first.add_argument("--issuance", default="V1")
    first.add_argument("--label", default="首版原签发")

    correct = sub.add_parser("correct", help="只用更正页与上一版回条继续核出新版本")
    correct.add_argument("--previous", required=True, help="上一版 run 目录")
    correct.add_argument("--corrections", nargs="+", required=True, help="更正页 JSON 文件（可多张）")
    correct.add_argument("--out", required=True, help="新版本输出目录")
    correct.add_argument("--issuance", default=None)
    correct.add_argument("--label", default="更正签发")
    correct.add_argument("--combined-db", default=None, help="可选：两次签发合并附件 SQLite 路径")

    attach = sub.add_parser("attach", help="把多个 run 目录合并为可查询的两次签发附件库")
    attach.add_argument("--runs", nargs="+", required=True)
    attach.add_argument("--db", required=True)
    attach.add_argument("--diff-json", default=None)

    signings = sub.add_parser("query-signings", help="查签发记录：源号 / 接受口 / 签收分钟")
    _add_db_query_arguments(signings)
    signings.add_argument("--issuance")
    signings.add_argument("--source")
    signings.add_argument("--port")
    signings.add_argument("--csv", action="store_true", help="输出 CSV")

    state = sub.add_parser("state-at", help="查某分钟时点的已首收 / 在途 / 实际出图")
    _add_db_query_arguments(state)
    state.add_argument("--minute", type=int, required=True)
    state.add_argument("--issuance")
    state.add_argument("--csv", action="store_true")

    timeline = sub.add_parser("timeline", help="查单个原源的全部签收与原边交接时间线")
    _add_db_query_arguments(timeline)
    timeline.add_argument("--source", required=True)
    timeline.add_argument("--issuance")

    compare = sub.add_parser("compare", help="查两次签发的源号-接受口-分钟对照视图")
    _add_db_query_arguments(compare)
    compare.add_argument("--csv", action="store_true")

    edges = sub.add_parser("edge-handovers", help="查沿原边的交接量、分流分钟与边耗时")
    _add_db_query_arguments(edges)
    edges.add_argument("--edge")
    edges.add_argument("--issuance")
    edges.add_argument("--csv", action="store_true")

    dinf = sub.add_parser("dinf-extract", help="用 pysheds 从 DEM 提取 D-infinity 实流比例表")
    dinf.add_argument("--dem", required=True)
    dinf.add_argument("--out", required=True, help="输出 CSV 路径")
    dinf.add_argument("--limit", type=int, default=0, help="最多写入行数（0=全部）")

    return parser


def _print_rows(rows, as_csv: bool = False) -> None:
    if as_csv:
        if not rows:
            return
        writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0].keys()), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    else:
        print(render_table(rows))


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "first":
        run = run_first(args.bundle, args.out, issuance=args.issuance, label=args.label)
        print(f"[rainreplay] first issuance {run.issuance} sealed at {run.run_dir}")
        print(f"[rainreplay] report: {run.run_dir / 'report.md'}")
        print(f"[rainreplay] receipts: {run.run_dir / 'receipts.jsonl'}")
        print(f"[rainreplay] attachment: {run.run_dir / 'attachments.sqlite'}")
        return 0

    if args.command == "correct":
        new_run, diff = run_correction(
            args.previous, args.corrections, args.out,
            issuance=args.issuance, label=args.label, combined_db=args.combined_db,
        )
        changed = [row for row in diff.destination_changes if row["status"] != "unchanged"]
        print(f"[rainreplay] correction issuance {new_run.issuance} written at {new_run.run_dir}")
        print(f"[rainreplay] issuance report: {new_run.run_dir / 'report.md'}")
        print(f"[rainreplay] diff report: {new_run.run_dir / 'diff' / 'diff_report.md'}")
        print(f"[rainreplay] blast radius sources: {', '.join(diff.blast_radius_sources)}")
        print(f"[rainreplay] unaffected (verbatim old receipts): {', '.join(diff.unaffected_sources)}")
        for row in changed:
            print(f"  - {row['source_id']}: {row['status']} (corrected={row['corrected']}, propagated={row['propagated']})")
        violations = [
            row["source_id"] for row in diff.carry_forward
            if not row["identical"] and not row["in_blast_radius"]
        ]
        if violations or not diff.receipt_carry_guarantee:
            print(f"[rainreplay] ERROR unaffected-branch carry-forward mismatch: {violations}")
            return 2
        print("[rainreplay] carry-forward guarantee passed: all sources outside the affected branch match the previous receipts exactly")
        return 0

    if args.command == "attach":
        db = publish_combined(args.runs, args.db, args.diff_json)
        print(f"[rainreplay] combined attachment: {db}")
        return 0

    if args.command == "query-signings":
        rows = query_signings(args.db, issuance=args.issuance, source_id=args.source, port_id=args.port)
        _print_rows(rows, args.csv)
        return 0

    if args.command == "state-at":
        rows = query_state_at(args.db, args.minute, issuance=args.issuance)
        _print_rows(rows, args.csv)
        return 0

    if args.command == "timeline":
        rows = query_timeline(args.db, args.source, issuance=args.issuance)
        _print_rows(rows)
        return 0

    if args.command == "compare":
        rows = query_two_issuances(args.db)
        _print_rows(rows, args.csv)
        return 0

    if args.command == "edge-handovers":
        rows = query_edge_handovers(args.db, edge_id=args.edge, issuance=args.issuance)
        _print_rows(rows, args.csv)
        return 0

    if args.command == "dinf-extract":
        from .dinf import compute_dinf_splits, split_table_rows

        splits = compute_dinf_splits(args.dem)
        rows = split_table_rows(splits)
        if args.limit:
            rows = rows[: args.limit]
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"[rainreplay] wrote {len(rows)} D-infinity split cells to {out}")
        return 0

    parser.error(f"unknown command {args.command}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
