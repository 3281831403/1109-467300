"""Command line entry point: ``python -m odmlib.archive_check check ...``."""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

from .checker import run_check
from .report import render_text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m odmlib.archive_check",
        description="接收端试验档案交齐核查：目录绑定附件位置与条件 OID，安全求值 and/or/相等/is_null 规则。",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="按目录核查逐访视附件交齐情况")
    check.add_argument("--catalog", required=True, help="目录文件（.json 或 .xml）")
    check.add_argument("--template", required=False, help="ODM 模板文件（.xml/.json，含 ConditionDef 与 CollectionExceptionConditionOID）")
    check.add_argument(
        "--record",
        action="append",
        default=[],
        help="手工记录文件（ODM XML/JSON 或手工 JSON），按传入顺序作为基础与补单应用；可重复",
    )
    check.add_argument("--receipts", required=False, help="收件台账 JSON")
    check.add_argument("--format", choices=["text", "json"], default="text", help="报告格式")
    check.add_argument("--output", required=False, help="把报告写入文件（默认输出到 stdout）")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "check":  # pragma: no cover
        parser.print_help()
        return 2
    report = run_check(
        catalog_path=args.catalog,
        template_path=args.template,
        record_paths=args.record,
        receipts_path=args.receipts,
    )
    if args.format == "json":
        output = report.to_json()
    else:
        output = render_text(report)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(output)
        print(f"报告已写入 {args.output}")
    else:
        sys.stdout.write(output + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
