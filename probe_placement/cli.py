"""Command line entry point: solve a roster, diagnose infeasibility, build grids."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .grids import FlowGrid
from .report import write_scenario_outputs
from .roster import build_domains, load_grids, load_roster
from .solver import diagnose_roster, solve_assignment


def _cmd_solve(args: argparse.Namespace) -> int:
    roster = load_roster(args.roster)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    result = solve_assignment(roster, grids, domains)
    paths = write_scenario_outputs(roster, grids, result, args.outdir)
    summary = {
        "scenario": roster.name,
        "status": result.status,
        "total_displacement_crs_units": result.total_cost,
        "assignment": {
            pid: {
                "grid": f"R{cand.row:03d}C{cand.col:03d}",
                "gid": cand.gid,
                "displacement": cand.cost,
            }
            for pid, cand in result.assignment.items()
        },
        "outputs": paths,
        "stuck_constraints": result.diagnosis.stuck_constraint_ids if result.diagnosis else [],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if result.status == "optimal" else 2


def _cmd_diagnose(args: argparse.Namespace) -> int:
    roster = load_roster(args.roster)
    grids = load_grids(roster)
    domains = build_domains(roster, grids)
    diagnosis = diagnose_roster(roster, grids, domains)
    out = {
        "scenario": roster.name,
        "stuck_constraint_ids": diagnosis.stuck_constraint_ids,
        "notes": diagnosis.notes,
        "pair_diagnostics": [
            {
                "constraint": pd.constraint_id,
                "feasible_pairs": pd.feasible_pairs,
                "stuck": pd.stuck,
                "pairs": pd.pair_rows,
            }
            for pd in diagnosis.pair_diagnoses
        ],
        "season_dump_version": diagnosis.season_dump_version,
        "season_dump_text": diagnosis.season_dump_text,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _cmd_build_season2(args: argparse.Namespace) -> int:
    from .pipeline import build_season2_grid

    out_path = build_season2_grid(
        workspace=Path(args.workspace),
        dem_path=Path(args.dem) if args.dem else None,
        out_path=Path(args.out),
    )
    print(json.dumps({"season2_grid": str(out_path)}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="probe_placement",
        description="Place probes on qualified D8 cells under dual-network constraints.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_solve = sub.add_parser("solve", help="Solve a roster and write report artifacts.")
    p_solve.add_argument("--roster", required=True, help="Path to roster JSON.")
    p_solve.add_argument("--outdir", required=True, help="Output directory.")
    p_solve.set_defaults(func=_cmd_solve)

    p_diag = sub.add_parser("diagnose", help="List stuck relations and per-version flow facts.")
    p_diag.add_argument("--roster", required=True, help="Path to roster JSON.")
    p_diag.set_defaults(func=_cmd_diagnose)

    p_build = sub.add_parser("build-season2", help="Regenerate the pysheds D8 season-2 grid.")
    p_build.add_argument("--workspace", default=".", help="Repository/workspace root.")
    p_build.add_argument("--dem", default=None, help="DEM raster (default data/dem.tif).")
    p_build.add_argument("--out", default="reports/grids/season2_pysheds_d8.asc")
    p_build.set_defaults(func=_cmd_build_season2)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"error: file not found: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
