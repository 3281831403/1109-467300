"""Command line entry point.

    python -m coarse_d8.run workorders/stalemate.json --outdir deliveries

Feasible work orders produce an elevation table and the directly readable
arrow table; infeasible ones produce a rejection naming the original cells and
ranges that lock against each other.
"""

import argparse
import os

from .io_json import load_work_order, write_deliverable, write_rejection
from .model import solve, diagnose
from .pysheds_io import verify


def run(path, outdir):
    wo = load_work_order(path)
    result = solve(wo)
    os.makedirs(outdir, exist_ok=True)
    out_path = os.path.join(outdir, f"{wo.name}.json")
    if not result.feasible:
        diagnostics = result.diagnostics or diagnose(wo)
        write_rejection(out_path, wo, diagnostics)
        return wo, result, None
    verification = verify(wo, result)
    if not verification["ok"]:
        # a failed read-back after cutting is itself an inconsistency worth
        # reporting against the original cells, never silently papered over
        result.feasible = False
        result.diagnostics = verification["issues"]
        write_rejection(out_path, wo, verification["issues"]
                        + result.diagnostics)
        return wo, result, verification
    write_deliverable(out_path, wo, result, verification)
    return wo, result, verification


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work_order")
    parser.add_argument("--outdir", default="deliveries")
    args = parser.parse_args()
    wo, result, verification = run(args.work_order, args.outdir)
    if not result.feasible:
        print(f"REJECTED {wo.name}")
        for note in result.diagnostics:
            print(f"  - {note}")
        return 1
    print(f"DELIVERED {wo.name} -> {os.path.join(args.outdir, wo.name + '.json')}")
    print(f"  arrows changed vs previous issue: {result.changed_arrow_count}")
    print(f"  total |elevation change|: {result.total_abs_elev_change}")
    for rep in verification["routes"]:
        status = "OK " if rep["ok"] else "BAD"
        print(f"  route [{status}]: {rep['path']} {rep['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
