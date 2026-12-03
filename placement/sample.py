"""Narrative sample built and audited only with the local pyembroidery.

Reproduces the stated job:

* base embroidery: two real stitches already punched at (0, 0), cell limit 2;
* trial piece A: JUMP (0,0), TRIM (1,0), two real STITCH drops at (1,0);
* second piece B: one real STITCH whose default placement also lands on (1,0);
* debug commands written after END, which must never reach the count.

Run with:  .venv/bin/python -m placement.sample
"""

from __future__ import annotations

import json
import os

from pyembroidery import END, JUMP, STITCH, TRIM, EmbPattern, read, write

from .engine import Piece, WorkOrder, grid_cell, read_back_needles, solve, write_audit_record

SAMPLE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample")


def build_sources():
    """Write the three pyembroidery source programs and return their paths."""
    os.makedirs(SAMPLE_DIR, exist_ok=True)

    base = EmbPattern()
    base.add_stitch_absolute(STITCH, 0, 0)
    base.add_stitch_absolute(STITCH, 0, 0)
    base.add_command(END)
    # Debug record after END: must be ignored by every machine count.
    base.add_stitch_absolute(JUMP, 7, 7)
    base_path = os.path.join(SAMPLE_DIR, "base.json")
    write(base, base_path)

    piece_a = EmbPattern()
    piece_a.add_stitch_absolute(JUMP, 0, 0)
    piece_a.add_stitch_absolute(TRIM, 1, 0)
    piece_a.add_stitch_absolute(STITCH, 1, 0)
    piece_a.add_stitch_absolute(STITCH, 1, 0)
    piece_a.add_command(END)
    # Debug record after END.
    piece_a.add_stitch_absolute(TRIM, 9, 9)
    a_path = os.path.join(SAMPLE_DIR, "piece_a.json")
    write(piece_a, a_path)

    piece_b = EmbPattern()
    piece_b.add_stitch_absolute(STITCH, 0, 0)
    piece_b.add_command(END)
    piece_b.add_stitch_absolute(JUMP, 3, 3)
    b_path = os.path.join(SAMPLE_DIR, "piece_b.json")
    write(piece_b, b_path)

    return base_path, a_path, b_path


def build_order():
    base_path, a_path, b_path = build_sources()

    # Read the sources back through the original pyembroidery read port.
    base_pattern = read(base_path)
    piece_a = Piece(
        "A",
        read(a_path),
        placements=[
            {"turn": 0, "dx": 0, "dy": 0},   # original orientation, Manhattan 0
            {"turn": 1, "dx": 0, "dy": 0},   # quarter turn -> (0, 1)
            {"turn": 2, "dx": 0, "dy": 0},   # half turn -> negative x (-1, 0)
            {"turn": 0, "dx": 0, "dy": -2},  # shifted onto a negative y line
        ],
        label="trial-piece",
    )
    piece_b = Piece(
        "B",
        read(b_path),
        placements=[
            {"turn": 0, "dx": 1, "dy": 0},   # lands on (1, 0): collides with A
            {"turn": 0, "dx": 0, "dy": 1},   # approved alternate -> (0, 1)
            {"turn": 1, "dx": 2, "dy": 0},   # rotated alternative
        ],
        label="second-piece",
    )

    cell_limits = {
        grid_cell(0, 0): 2,
        grid_cell(1, 0): 2,
        grid_cell(0, 1): 2,
    }
    return WorkOrder(cell_limits, [piece_a, piece_b], base_pattern=base_pattern)


def run():
    order = build_order()
    result = solve(order)

    audit_path = os.path.join(SAMPLE_DIR, "placement_audit.json")
    write_audit_record(result, order, audit_path)

    # Prove the written document reopens through the original read port and
    # that the re-read real-needle count matches the audited deposition.
    reread = read_back_needles(audit_path)
    expected_needles = sum(
        1 for item in result["deposition_order"]
    )
    assert len(reread) == expected_needles, (len(reread), expected_needles)

    return order, result, audit_path


def run_overtight():
    """A variant with no legal full set, used to show the pressure report."""
    order = build_order()
    # Every approved B placement lands in one of these cells; closing all of
    # them makes every (A, B) combination illegal.
    order.cell_limits[grid_cell(1, 0)] = 0
    order.cell_limits[grid_cell(0, 1)] = 0
    order.cell_limits[grid_cell(2, 0)] = 0
    return solve(order)


def main():
    order, result, audit_path = run()
    print("=== feasible work order ===")
    print(json.dumps(result, indent=2))
    print("audit record written to:", audit_path)

    tight = run_overtight()
    print("\n=== over-tight work order (no legal full set) ===")
    print("feasible:", tight["feasible"])
    print(json.dumps(tight["pressure_report"], indent=2))


if __name__ == "__main__":
    main()
