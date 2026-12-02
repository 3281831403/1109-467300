"""Command-line entry point for the sparse inventory query endpoint."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from inventory_query.core import compressed_regions, decode_v8_array
from inventory_query.fixtures import (
    build_node_fixtures,
    build_python_fixtures,
    default_data_dir,
)
from inventory_query.ledger import load_manifest
from inventory_query.query import build_range_report, crosscheck_report, report_to_dict
from inventory_query.report import (
    build_json_bundle,
    render_answer_markdown,
    render_query_markdown,
    v8serialize_version,
)


def _v8serialize_version() -> str:
    return v8serialize_version()


def parse_range(text: str) -> tuple[int, int]:
    normalized = text.replace("..", ":").replace("-", ":")
    if ":" not in normalized:
        raise argparse.ArgumentTypeError(
            f"range must look like 'start:end' (half-open), got {text!r}"
        )
    start_text, end_text = normalized.split(":", 1)
    try:
        start, end = int(start_text), int(end_text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"range endpoints must be integers: {text!r}"
        ) from exc
    if start < 0 or end < start:
        raise argparse.ArgumentTypeError(f"invalid range: {text!r}")
    return start, end


def _cmd_decode(args: argparse.Namespace) -> int:
    decoded = decode_v8_array(args.payload)
    print(f"source: {decoded.source}")
    print(f"sha256: {decoded.sha256}")
    print(
        f"JSArray length: {decoded.length} | explicit entries: {len(decoded.entries)}"
    )
    regions = compressed_regions(decoded.length, decoded.entries)
    print("compressed shelf regions:")
    for region in regions:
        print(f"  {region.range_label():<16} {region.state.label_zh()}")
    if decoded.named_properties:
        print("named (non-index) properties attached to the array object:")
        for key, value in decoded.named_properties.items():
            print(
                f"  {key!r}: {value!r}  -> stays a string property, never a shelf index"
            )
    if args.json:
        print(
            json.dumps(
                {
                    "source": decoded.source,
                    "sha256": decoded.sha256,
                    "length": decoded.length,
                    "shelf_table": decoded.shelf_table(),
                    "properties": decoded.property_table(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


def _cmd_query(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    start, end = (
        parse_range(args.range)
        if args.range
        else (
            manifest.range_start,
            manifest.range_end,
        )
    )
    report = build_range_report(
        manifest,
        range_start=start,
        range_end=end,
        include_confirmations=args.confirm,
    )
    if args.json:
        output = json.dumps(report_to_dict(report), ensure_ascii=False, indent=2)
    else:
        output = render_query_markdown(report)
    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(output)
    return 0


def _cmd_build_fixtures(args: argparse.Namespace) -> int:
    data_dir = args.data_dir or str(default_data_dir())
    py_paths = build_python_fixtures(data_dir)
    print("Python v8serialize fixtures:")
    for name, path in py_paths.items():
        print(f"  {name}: {path} ({path.stat().st_size} bytes)")
    if args.with_node:
        node_info = build_node_fixtures(data_dir)
        print("Node v8 fixtures:")
        for name, path in node_info.items():
            if isinstance(path, Path):
                print(f"  {name}: {path} ({path.stat().st_size} bytes)")
        if node_info.get("stdout"):
            print(node_info["stdout"])
    return 0


def run_scenario(
    *,
    data_dir: str | Path | None = None,
    output_root: str | Path = "deliverables",
    version: str = "v1",
    overwrite: bool = False,
) -> Path:
    """Run the full documented workflow and write a versioned delivery."""
    data_path = Path(data_dir) if data_dir is not None else default_data_dir()
    manifest_path = data_path / "manifest.json"
    manifest = load_manifest(manifest_path)

    base = build_range_report(manifest)
    confirmed = build_range_report(manifest, include_confirmations=True)
    crosscheck = crosscheck_report(manifest)
    bundle = build_json_bundle(manifest, base, confirmed, crosscheck)
    answer = render_answer_markdown(manifest, base, confirmed, crosscheck)

    delivery_dir = Path(output_root) / version
    delivery_dir.mkdir(parents=True, exist_ok=True)
    target_files = {
        "answer.md": answer,
        "query-result.json": json.dumps(bundle, ensure_ascii=False, indent=2),
        "crosscheck-two-orders.json": json.dumps(
            bundle["crosscheck"], ensure_ascii=False, indent=2
        ),
        "decoded-tables.json": json.dumps(
            bundle["decoded_tables"], ensure_ascii=False, indent=2
        ),
        "run-info.json": json.dumps(
            {
                "task_id": manifest.task_id,
                "version": version,
                "manifest": str(manifest_path),
                "base_legal_orders": len(base.legal_orders),
                "base_rejected_orders": len(base.rejected_orders),
                "confirmed_legal_orders": len(confirmed.legal_orders),
                "base_uncertain_shelves": [
                    row.start for row in base.rows if not row.guaranteed
                ],
                "v8serialize": _v8serialize_version(),
            },
            ensure_ascii=False,
            indent=2,
        ),
    }

    existing = [name for name in target_files if (delivery_dir / name).exists()]
    if existing and not overwrite:
        raise FileExistsError(
            f"delivery directory {delivery_dir} already contains {existing}; "
            "old versions are retained — bump --version or pass overwrite=True"
        )

    for name, content in target_files.items():
        (delivery_dir / name).write_text(content, encoding="utf-8")

    return delivery_dir


def _cmd_run_scenario(args: argparse.Namespace) -> int:
    delivery_dir = run_scenario(
        data_dir=args.data_dir,
        output_root=args.output_root,
        version=args.version,
        overwrite=args.overwrite,
    )
    print(f"delivery written to {delivery_dir.resolve()}")
    print(
        "files: "
        + ", ".join(sorted(p.name for p in delivery_dir.iterdir() if p.is_file()))
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m inventory_query",
        description="V8 sparse inventory dual-terminal reconciliation query endpoint.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    decode_parser = subparsers.add_parser(
        "decode", help="Decode one V8 JSArray payload."
    )
    decode_parser.add_argument("payload", help="path to a .v8.bin serialized payload")
    decode_parser.add_argument("--json", action="store_true", help="print JSON table")
    decode_parser.set_defaults(func=_cmd_decode)

    query_parser = subparsers.add_parser(
        "query", help="Query a shelf range over all legal orders."
    )
    query_parser.add_argument(
        "--manifest", required=True, help="path to scenario manifest.json"
    )
    query_parser.add_argument(
        "--range", default=None, help="half-open range 'start:end'"
    )
    query_parser.add_argument(
        "--confirm",
        action="store_true",
        help="include confirmation pins (e.g. increment after expand)",
    )
    query_parser.add_argument(
        "--json", action="store_true", help="emit JSON instead of Markdown"
    )
    query_parser.add_argument("--out", default=None, help="write output to this file")
    query_parser.set_defaults(func=_cmd_query)

    fixtures_parser = subparsers.add_parser(
        "build-fixtures", help="(Re)generate scenario fixtures."
    )
    fixtures_parser.add_argument(
        "--data-dir", default=None, help="scenario data directory"
    )
    fixtures_parser.add_argument(
        "--with-node",
        action="store_true",
        help="also run Node v8.serialize to produce authentic bytes",
    )
    fixtures_parser.set_defaults(func=_cmd_build_fixtures)

    run_parser = subparsers.add_parser(
        "run-scenario", help="Run the full workflow and write deliverables."
    )
    run_parser.add_argument("--data-dir", default=None, help="scenario data directory")
    run_parser.add_argument(
        "--output-root", default="deliverables", help="deliverables root"
    )
    run_parser.add_argument(
        "--version", default="v1", help="versioned delivery directory"
    )
    run_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="overwrite files inside the same version directory",
    )
    run_parser.set_defaults(func=_cmd_run_scenario)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
