"""Command line entry point:

    python -m axisview_check.cli header FILE.npy [--json]
    python -m axisview_check.cli verify MANIFEST.json [--out result.json]
                                            [--markdown] [--base-dir DIR]
    python -m axisview_check.cli matrix MANIFEST.json

The check is read-only with respect to the canonical NPY files: headers are
parsed and a few witness scalars may be read, but nothing is written.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .manifest import load_manifest, run_manifest
from .npy_header import read_npy_header
from .report import render_result_markdown, render_result_text, render_header_info


def _cmd_header(args: argparse.Namespace) -> int:
    header = read_npy_header(args.path)
    if args.json:
        print(json.dumps(header.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_header_info(header))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    result = run_manifest(
        manifest,
        manifest_path=args.manifest,
        base_dir=args.base_dir,
        read_bytes=not args.no_bytes,
    )
    if args.out:
        Path(args.out).write_text(
            json.dumps(result.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"wrote {args.out}", file=sys.stderr)
    if args.markdown:
        print(render_result_markdown(result))
    else:
        print(render_result_text(result))
    return 0 if result.expectations_met else 1


def _cmd_matrix(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    manifest["include_matrix"] = True
    result = run_manifest(manifest, manifest_path=args.manifest)
    print(render_result_markdown(result, matrix=True))
    return 0 if result.expectations_met else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="axisview_check",
        description="Verify byte-only NPY axis views against append-batch manifests.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_header = sub.add_parser("header", help="read and print a real NPY header")
    p_header.add_argument("path", help="path to a .npy file")
    p_header.add_argument("--json", action="store_true", help="emit header as JSON")
    p_header.set_defaults(func=_cmd_header)

    p_verify = sub.add_parser("verify", help="run a manifest checklist")
    p_verify.add_argument("manifest", help="manifest JSON path")
    p_verify.add_argument("--out", help="write full JSON result to this path")
    p_verify.add_argument("--markdown", action="store_true", help="render Markdown")
    p_verify.add_argument("--base-dir", help="override manifest base directory")
    p_verify.add_argument("--no-bytes", action="store_true", help="never read payload bytes")
    p_verify.set_defaults(func=_cmd_verify)

    p_matrix = sub.add_parser("matrix", help="render the full permutation x order table")
    p_matrix.add_argument("manifest", help="manifest JSON path")
    p_matrix.set_defaults(func=_cmd_matrix)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
