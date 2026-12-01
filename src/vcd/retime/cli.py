"""Command line entry point for ``python -m vcd.retime``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .io import (
    apply_json_work_order,
    load_json,
    manifest,
    parse_waveform,
    render_manifest,
    save_json,
    verify_roll,
    write_roll,
)
from .model import InfeasibleWorkOrder
from .solver import solve


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vcd.retime",
        description=(
            "Re-time a 1 ns VCD onto a 10 ns grid while honoring each edge's "
            "closed ticket interval and the signed same-tick / ordered "
            "constraints, minimizing total absolute movement."
        ),
    )
    parser.add_argument("input_vcd", type=Path, help="original 1 ns VCD (read-only)")
    parser.add_argument(
        "work_order_json",
        type=Path,
        help="JSON document with 'tickets' and 'constraints'",
    )
    parser.add_argument("output_vcd", type=Path, help="destination 10 ns VCD")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="optional JSON report path (original time, actual tick, ticket)",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "scipy", "python"),
        default="auto",
        help="optimization backend (default: scipy when available, else python)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    parsed = parse_waveform(args.input_vcd)
    spec = load_json(args.work_order_json)
    order = apply_json_work_order(parsed, spec)

    try:
        roll = solve(order, backend=args.backend)
    except InfeasibleWorkOrder as exc:
        print(str(exc), file=sys.stderr)
        for edge in exc.edges:
            print(f"  conflicting physical edge: {edge}", file=sys.stderr)
        return 2

    write_roll(args.output_vcd, parsed, roll)
    verify_roll(args.output_vcd, roll)
    print(render_manifest(roll), end="")
    if args.manifest is not None:
        save_json(args.manifest, manifest(roll))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
