# -*- coding: utf-8 -*-
"""Command line entry point for the sensor BER re-registration handover tool.

Examples
--------
Build and analyze the self-contained canonical cabinet (writes the example
package plus report.json/report.md)::

    python -m sensor_registry demo

Analyze a real handover package directory containing ``package.json`` and the
original roll::

    python -m sensor_registry analyze /path/to/question/package

Inspect the raw python-asn1 boundary tree of a roll::

    python -m sensor_registry inspect cabinet.ber
"""

from __future__ import absolute_import

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .analyzer import analyze_package
from .boundary import walk_roll
from .builder import write_example_package
from .manifest import load_package
from .report import render_markdown, write_json_report


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEMO_DIR = REPO_ROOT / "examples" / "sensor-cabinet"


def _cmd_demo(args: argparse.Namespace) -> int:
    out_dir = Path(args.out) if args.out else DEFAULT_DEMO_DIR
    package_dir = write_example_package(str(out_dir))
    pkg = load_package(str(package_dir))
    problems = pkg.validate()
    report = analyze_package(pkg)
    json_path = write_json_report(report, package_dir / "report.json")
    md_path = package_dir / "report.md"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print("demo package written to: %s" % package_dir)
    print("json report: %s" % json_path)
    print("markdown report: %s" % md_path)
    print(json.dumps(report.summary, ensure_ascii=False, indent=2))
    if problems:
        print("manifest problems: %s" % problems, file=sys.stderr)
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    pkg = load_package(args.package)
    if args.roll:
        pkg.roll_path = Path(args.roll)
        if not pkg.roll_path.is_absolute():
            pkg.roll_path = pkg.source_dir / pkg.roll_path
    problems = pkg.validate()
    for problem in problems:
        print("manifest warning: %s" % problem, file=sys.stderr)
    report = analyze_package(pkg)
    out_dir = Path(args.out) if args.out else pkg.source_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = write_json_report(report, out_dir / "report.json")
    md_path = out_dir / "report.md"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print("report json: %s" % json_path)
    print("report markdown: %s" % md_path)
    print(json.dumps(report.summary, ensure_ascii=False, indent=2))
    for conflict in report.conflicts:
        print("CONFLICT %s seq=%s: %s" % (
            conflict.box_id, conflict.seq,
            " vs ".join(c["object_number"] for c in conflict.candidate_values)))
    return 0 if not problems else 2


def _cmd_inspect(args: argparse.Namespace) -> int:
    roll_path = Path(args.roll)
    roll = roll_path.read_bytes()
    walker = walk_roll(roll)

    def emit(node, indent: int = 0) -> None:
        pad = "  " * indent
        tag = node.tag
        tag_text = "EOC" if node.kind == "eoc" else (
            "%s:%s%s" % (
                tag.cls.name.lower() if tag is not None and tag.cls is not None else "?",
                int(tag.nr) if tag is not None else "?",
                "/C" if tag is not None and tag.typ is not None and tag.typ.value == 0x20 else "/P",
            )
        )
        rng = node.tlv_range.to_dict() if node.tlv_range else {}
        extra = ""
        if node.indefinite:
            extra = " indefinite eoc=%s" % (node.eoc_range.to_dict() if node.eoc_range else None)
        if node.content is not None and not args.raw:
            extra += " content=%s" % node.content.hex()[:80]
        print("%s%s [%s,%s) len=%s%s" % (
            pad, tag_text, rng.get("start"), rng.get("end"),
            rng.get("length"), extra))
        for child in node.children:
            emit(child, indent + 1)

    for root in walker.roots:
        emit(root)
    if args.json:
        print(json.dumps([r.to_dict(roll) for r in walker.roots], ensure_ascii=False, indent=2))
    return 0


def build_parser(argv: Optional[List[str]] = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sensor_registry",
        description="Re-register old sensor BER entries with boundary-safe dual-version adjudication.",
    )
    parser.add_argument("--version", action="version", version="sensor_registry %s" % __version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="build the canonical fixture cabinet and analyze it")
    p_demo.add_argument("--out", help="output package directory (default examples/sensor-cabinet)")
    p_demo.set_defaults(func=_cmd_demo)

    p_an = sub.add_parser("analyze", help="analyze a handover package directory")
    p_an.add_argument("package", help="package directory containing package.json")
    p_an.add_argument("--roll", help="override the roll file path")
    p_an.add_argument("--out", help="report output directory (default: package directory)")
    p_an.set_defaults(func=_cmd_analyze)

    p_insp = sub.add_parser("inspect", help="print the python-asn1 boundary tree of a BER roll")
    p_insp.add_argument("roll", help="BER roll file")
    p_insp.add_argument("--json", action="store_true", help="print full JSON boundary tree")
    p_insp.add_argument("--raw", action="store_true", help="do not truncate content hex in text view")
    p_insp.set_defaults(func=_cmd_inspect)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser(argv)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
