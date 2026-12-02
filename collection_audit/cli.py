"""Command line entry point for the collection effective-date audit.

Examples
--------
Generate the first report from the initial saved responses::

    python -m collection_audit report \\
        --effective-date 2026-05-15 \\
        --inputs audit_data/scenario/batch-1 \\
        --label scenario-v1 \\
        --title "年度馆藏生效日核对报告（第一版）" \\
        --report-date 2026-05-16 \\
        --out-prefix audit_data/reports/scenario-report-v1

Regenerate the new report with the supplementary response and carry the
previous pending status forward for traceability::

    python -m collection_audit report \\
        --effective-date 2026-05-15 \\
        --inputs audit_data/scenario/batch-1 audit_data/scenario/batch-2 \\
        --label scenario-v2 \\
        --title "年度馆藏生效日核对报告（第二版，含乙的补充应答）" \\
        --report-date 2026-05-25 \\
        --previous audit_data/reports/scenario-report-v1.json \\
        --out-prefix audit_data/reports/scenario-report-v2
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .classify import CATEGORY_ORDER, CATEGORY_LABELS, classify_work
from .dates import parse_effective_date
from .ingest import load_corpus
from .report import build_report, load_previous_report, write_report


def _add_report_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--effective-date",
        required=True,
        help="政策生效日，精确到日，YYYY-MM-DD；生效当天算生效一侧",
    )
    parser.add_argument(
        "--inputs",
        nargs="+",
        required=True,
        help="保存的 Crossref works 应答 JSON 文件或目录（可多个，目录递归）",
    )
    parser.add_argument("--label", required=True, help="报告标签，如 scenario-v1")
    parser.add_argument("--title", required=True, help="报告标题")
    parser.add_argument(
        "--report-date",
        default=None,
        help="报告核账日期 YYYY-MM-DD；缺省取今天（仅用于报告标注）",
    )
    parser.add_argument(
        "--out-prefix",
        required=True,
        help="输出路径前缀，会写出 <prefix>.json 与 <prefix>.md",
    )
    parser.add_argument(
        "--previous",
        default=None,
        help="上一版报告 JSON 路径；提供后在新报告中保留其逐作品状态供回查",
    )
    parser.add_argument(
        "--dataset-note",
        default=None,
        help="可选的数据集说明，写入报告 JSON",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="collection_audit",
        description="用保存的 Crossref works 应答核对馆藏首次出版是否在政策生效日当天或以后。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    report_parser = sub.add_parser("report", help="生成三类名单报告（JSON + Markdown）")
    _add_report_arguments(report_parser)

    classify_parser = sub.add_parser(
        "classify", help="只打印每个 DOI 的判定与原日期表达（不写报告文件）"
    )
    classify_parser.add_argument("--effective-date", required=True)
    classify_parser.add_argument("--inputs", nargs="+", required=True)

    return parser


def _run_report(args: argparse.Namespace) -> int:
    effective = parse_effective_date(args.effective_date)
    corpus = load_corpus(args.inputs)
    classifications = [
        classify_work(state, effective) for state in corpus.states.values()
    ]
    previous = load_previous_report(args.previous)

    out_prefix = Path(args.out_prefix)
    report = build_report(
        label=args.label,
        title=args.title,
        effective_date=effective.isoformat(),
        classifications=classifications,
        input_paths=[str(Path(path)) for path in args.inputs],
        source_count=len(corpus.sources),
        errors=corpus.errors,
        report_date=args.report_date,
        previous_report=previous,
        dataset_note=args.dataset_note,
    )

    json_path, md_path = write_report(
        report, out_prefix.with_suffix(".json"), out_prefix.with_suffix(".md")
    )

    counts = report["counts"]
    print(f"报告标签: {report['label']}")
    print(
        f"生效日: {report['effective_date']}  输入应答文件: {report['saved_response_file_count']}"
    )
    print(
        f"总数 -> 必在生效日或以后: {counts['effective_on_or_after']} | "
        f"必在日前: {counts['before_effective']} | "
        f"待核: {counts['undetermined']} | "
        f"撤回移出: {counts['withdrawn_removed']}"
    )
    for category in CATEGORY_ORDER:
        for entry in report["lists"][category]:
            raw = ", ".join(
                f"{item['form']}={item['raw_expression']}"
                for item in entry["date_evidence"]
            )
            print(f"  [{CATEGORY_LABELS[category]}] {entry['doi']}  ({raw})")
    for entry in report["withdrawn"]:
        print(f"  [{CATEGORY_LABELS['withdrawn']}] {entry['doi']}")
    if corpus.errors:
        print(
            f"提示: {len(corpus.errors)} 条载入/解析问题，详见报告 ingest_errors",
            file=sys.stderr,
        )
    print(f"已写出: {json_path}")
    print(f"已写出: {md_path}")
    return 0


def _run_classify(args: argparse.Namespace) -> int:
    effective = parse_effective_date(args.effective_date)
    corpus = load_corpus(args.inputs)
    for state in sorted(corpus.states.values(), key=lambda item: item.doi):
        result = classify_work(state, effective)
        raw = (
            ", ".join(f"{item.form}:{item.expression.raw}" for item in result.evidence)
            or "无日期声明"
        )
        print(f"{result.doi}\t{result.category}\t{raw}")
    for error in corpus.errors:
        print(f"ERROR {error}", file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "report":
        return _run_report(args)
    if args.command == "classify":
        return _run_classify(args)
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
