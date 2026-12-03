"""Archive-side placement audit for pyembroidery flower pieces.

The quality constraint is the number of needle holes that physically land in
each backing grid cell, not how many times a stitch path crosses that cell.
Only real needle commands make a hole: STITCH, SEW_TO and NEEDLE_AT. JUMP and
TRIM move the frame without punching, and anything after END is debug data that
never reaches the machine.
"""

from __future__ import annotations

import itertools
import json
import math
import os

from pyembroidery import (
    COMMAND_MASK,
    END,
    JUMP,
    TRIM,
    EmbPattern,
    decode_embroidery_command,
    get_common_name_dictionary,
    read,
    write,
)
from pyembroidery.EmbConstant import NEEDLE_AT, SEW_TO, STITCH

# Commands that actually put the needle through the backing.
ACTUAL_COMMANDS = frozenset({STITCH, SEW_TO, NEEDLE_AT})
# Frame movements that must never be counted as holes.
MOVEMENT_COMMANDS = frozenset({JUMP, TRIM})
QUARTER_TURNS = (0, 1, 2, 3)

_COMMAND_NAMES = get_common_name_dictionary()


def command_name(command):
    """Human readable name for a (possibly flag-bearing) command word."""
    flag = command & COMMAND_MASK
    return _COMMAND_NAMES.get(flag, "UNKNOWN_%s" % flag)


def grid_cell(x, y):
    """Half-open unit cell [floor(x), floor(x)+1) x [floor(y), floor(y)+1).

    A point on a right boundary belongs to the cell to its right and a point on
    a negative grid line (e.g. -1) belongs to the cell starting on that line,
    because floor() implements lower-inclusive / upper-exclusive semantics.
    """
    return math.floor(x), math.floor(y)


def rotate_quarter(x, y, turns):
    """Rotate a point by ``turns`` quarter turns about the origin.

    Convention matches EmbMatrix.get_rotate in screen coordinates (y points
    down): one positive quarter turn maps (1, 0) -> (0, 1). Integer input stays
    integral, so no floating-point residue can shift a grid boundary.
    """
    turn = turns % 4
    if turn == 0:
        return x, y
    if turn == 1:
        return -y, x
    if turn == 2:
        return -x, -y
    return y, -x


def place_point(x, y, turn, dx, dy):
    """Apply a quarter turn then an integer translation to one point."""
    rx, ry = rotate_quarter(x, y, turn)
    return rx + dx, ry + dy


def manhattan(dx, dy):
    return abs(dx) + abs(dy)


def pre_end_commands(pattern):
    """Yield (index, x, y, command) for every command at or before the first END.

    Commands after END are debug records and never participate in machine
    counting, so iteration stops there.
    """
    for index, stitch in enumerate(pattern.stitches):
        x, y, data = stitch[0], stitch[1], stitch[2]
        command = data & COMMAND_MASK
        if command == END:
            return
        yield index, x, y, command, data


def actual_needles(pattern, piece_id):
    """Extract the real needle drops of one source pattern.

    Returns a list of records with the source command index and the 1-based
    needle ordinal, so any backing cell can be traced back to an original
    needle number.
    """
    needles = []
    needle_no = 0
    for index, x, y, command, _data in pre_end_commands(pattern):
        if command in ACTUAL_COMMANDS:
            needle_no += 1
            needles.append(
                {
                    "piece": piece_id,
                    "command_index": index,
                    "needle_no": needle_no,
                    "command": command_name(command),
                    "x": x,
                    "y": y,
                }
            )
    return needles


def movement_records(pattern, piece_id):
    """Non-punching commands (JUMP/TRIM) kept only to prove they are not holes."""
    records = []
    for index, x, y, command, _data in pre_end_commands(pattern):
        if command in MOVEMENT_COMMANDS:
            records.append(
                {
                    "piece": piece_id,
                    "command_index": index,
                    "command": command_name(command),
                    "x": x,
                    "y": y,
                }
            )
    return records


class Piece:
    """One flower piece with its source pattern and approved placements.

    ``placements`` keeps work-order order; each entry is a dict with integer
    ``turn`` (0..3 quarter turns), ``dx`` and ``dy``.
    """

    def __init__(self, piece_id, pattern, placements, label=None):
        self.piece_id = piece_id
        self.label = label or piece_id
        if isinstance(pattern, str):
            pattern = EmbPattern(pattern)
        self.pattern = pattern
        approved = []
        for order, placement in enumerate(placements):
            turn = int(placement["turn"]) % 4
            dx = int(placement["dx"])
            dy = int(placement["dy"])
            approved.append(
                {
                    "order": order,
                    "turn": turn,
                    "dx": dx,
                    "dy": dy,
                    "manhattan": manhattan(dx, dy),
                }
            )
        self.placements = approved
        self.needles = actual_needles(pattern, piece_id)
        self.movements = movement_records(pattern, piece_id)

    def placed_hits(self, placement):
        """Actual needle drops produced by one approved placement."""
        turn, dx, dy = placement["turn"], placement["dx"], placement["dy"]
        hits = []
        for needle in self.needles:
            nx, ny = place_point(needle["x"], needle["y"], turn, dx, dy)
            hit = dict(needle)
            hit["placed_x"] = nx
            hit["placed_y"] = ny
            hit["cell"] = grid_cell(nx, ny)
            hits.append(hit)
        return hits


class WorkOrder:
    """Base embroidery already on the backing plus the movable pieces."""

    def __init__(self, cell_limits, pieces, base_pattern=None, base_id="base"):
        self.cell_limits = {
            grid_cell(int(cx), int(cy)): int(limit)
            for (cx, cy), limit in cell_limits.items()
        }
        self.pieces = list(pieces)
        self.base_id = base_id
        if base_pattern is None:
            self.base_hits = []
            self.base_movements = []
            self.base_pattern = None
        else:
            if isinstance(base_pattern, str):
                base_pattern = EmbPattern(base_pattern)
            self.base_pattern = base_pattern
            self.base_hits = actual_needles(base_pattern, base_id)
            for hit in self.base_hits:
                hit["placed_x"] = hit["x"]
                hit["placed_y"] = hit["y"]
                hit["cell"] = grid_cell(hit["x"], hit["y"])
            self.base_movements = movement_records(base_pattern, base_id)

    def limit_for(self, cell):
        return self.cell_limits.get(cell)


def _deposit(order, base_hits, chosen):
    """Deposit base + chosen piece hits and build the per-cell audit maps."""
    cell_counts = {}
    cell_hits = {}
    deposition = []

    def add(hit):
        cell = hit["cell"]
        cell_counts[cell] = cell_counts.get(cell, 0) + 1
        cell_hits.setdefault(cell, []).append(hit)
        deposition.append(hit)

    for hit in base_hits:
        add(hit)
    for piece, placement in chosen:
        for hit in piece.placed_hits(placement):
            add(hit)
    return cell_counts, cell_hits, deposition


def _duplicates(cell_hits):
    """Every repeated drop is listed individually, not just cell totals."""
    repeated = []
    for cell in sorted(cell_hits):
        hits = cell_hits[cell]
        if len(hits) < 2:
            continue
        first = hits[0]
        for hit in hits[1:]:
            repeated.append(
                {
                    "cell": cell,
                    "multiplicity": len(hits),
                    "needle": _needle_ref(hit),
                    "coincides_with": _needle_ref(first),
                }
            )
    return repeated


def _needle_ref(hit):
    return {
        "piece": hit["piece"],
        "command_index": hit["command_index"],
        "needle_no": hit["needle_no"],
        "command": hit["command"],
        "placed": [hit["placed_x"], hit["placed_y"]],
    }


def _violations(order, cell_counts, cell_hits):
    """Limited cells whose actual hole count exceeds their tolerance."""
    violations = []
    for cell in sorted(cell_counts):
        limit = order.limit_for(cell)
        if limit is None:
            continue
        count = cell_counts[cell]
        if count > limit:
            violations.append(
                {
                    "cell": cell,
                    "count": count,
                    "limit": limit,
                    "excess": count - limit,
                    "actual_needles": [_needle_ref(hit) for hit in cell_hits[cell]],
                }
            )
    return violations


def audit_combination(order, chosen):
    """Full audit for one (piece -> placement) selection."""
    cell_counts, cell_hits, deposition = _deposit(order, order.base_hits, chosen)
    violations = _violations(order, cell_counts, cell_hits)
    max_count = max(cell_counts.values()) if cell_counts else 0
    max_cells = sorted(cell for cell, count in cell_counts.items() if count == max_count)
    return {
        "feasible": not violations,
        "cell_counts": {f"{cx},{cy}": count for (cx, cy), count in sorted(cell_counts.items())},
        "cell_hits": {
            f"{cx},{cy}": [_needle_ref(hit) for hit in cell_hits[(cx, cy)]]
            for (cx, cy) in sorted(cell_hits)
        },
        "cell_limits": {
            f"{cx},{cy}": limit for (cx, cy), limit in sorted(order.cell_limits.items())
        },
        "max_needle_count": max_count,
        "max_cells": [list(cell) for cell in max_cells],
        "violations": violations,
        "duplicates": _duplicates(cell_hits),
        "deposition_order": [_needle_ref(hit) for hit in deposition],
    }


def solve(order):
    """Search every approved placement combination.

    Primary key is total translation Manhattan length; ties resolve by the
    work-order placement order of each piece in piece order. All pieces are
    checked together against the fixed base embroidery.
    """
    options = [list(enumerate(piece.placements)) for piece in order.pieces]
    if any(not option for option in options):
        # A piece has no approved placement, so no full set can be formed.
        audit = audit_combination(order, [])
        return _solution_record(order, [], audit, feasible=False, least_bad=None)

    best = None
    least_bad = None

    for selection in itertools.product(*options):
        chosen = [
            (order.pieces[index], placement)
            for index, (_option_index, placement) in enumerate(selection)
        ]
        audit = audit_combination(order, chosen)
        total_manhattan = sum(placement["manhattan"] for _piece, placement in chosen)
        option_tuple = tuple(placement["order"] for _piece, placement in chosen)
        total_excess = sum(item["excess"] for item in audit["violations"])
        over_cells = len(audit["violations"])
        badness = (total_excess, over_cells, total_manhattan, option_tuple)

        if least_bad is None or badness < least_bad[0]:
            least_bad = (badness, chosen, audit)

        if audit["feasible"]:
            key = (total_manhattan, option_tuple)
            if best is None or key < best[0]:
                best = (key, chosen, audit)

    if best is not None:
        _key, chosen, audit = best
        return _solution_record(order, chosen, audit, feasible=True, least_bad=None)

    _badness, chosen, audit = least_bad
    return _solution_record(order, chosen, audit, feasible=False, least_bad=least_bad)


def _placement_record(piece, placement):
    return {
        "piece": piece.piece_id,
        "label": piece.label,
        "order": placement["order"],
        "turn": placement["turn"],
        "dx": placement["dx"],
        "dy": placement["dy"],
        "manhattan": placement["manhattan"],
    }


def _solution_record(order, chosen, audit, feasible, least_bad):
    placements = [
        _placement_record(piece, placement) for piece, placement in chosen
    ]
    total_manhattan = sum(item["manhattan"] for item in placements)
    record = {
        "feasible": feasible,
        "total_manhattan": total_manhattan,
        "placements": placements,
        "max_needle_count": audit["max_needle_count"],
        "max_cells": audit["max_cells"],
        "cell_counts": audit["cell_counts"],
        "cell_limits": audit["cell_limits"],
        "violations": audit["violations"],
        "duplicates": audit["duplicates"],
        "reverse_lookup": audit["cell_hits"],
        "deposition_order": audit["deposition_order"],
        "ignored_movements": _ignored_movements(order),
    }
    if not feasible:
        record["pressure_report"] = _pressure_report(order, chosen, audit)
    return record


def _ignored_movements(order):
    """JUMP/TRIM records shown separately so they are never mistaken for holes."""
    ignored = []
    for record in order.base_movements:
        ignored.append(_movement_ref(record))
    for piece in order.pieces:
        for record in piece.movements:
            ignored.append(_movement_ref(record))
    return ignored


def _movement_ref(record):
    return {
        "piece": record["piece"],
        "command_index": record["command_index"],
        "command": record["command"],
        "at": [record["x"], record["y"]],
        "counts_as_hole": False,
    }


def _pressure_report(order, chosen, audit):
    """For an infeasible order: pressured real cells and the actual needles."""
    pressured = []
    for violation in audit["violations"]:
        pressured.append(
            {
                "cell": list(violation["cell"]),
                "limit": violation["limit"],
                "actual_count": violation["count"],
                "actual_needles": violation["actual_needles"],
            }
        )
    return {
        "pressured_cells": pressured,
        "note": "Only STITCH/SEW_TO/NEEDLE_AT drops are listed; JUMP and TRIM "
        "are frame movements and make no hole.",
    }


def build_placed_pattern(order, placements):
    """Build the machine-ready combined pattern for a chosen placement set.

    Every pre-END command of each source is transformed with that source's own
    placement (each original command keeps its owning placement), the fixed
    base is emitted first, and a single final END closes the design.
    """
    combined = EmbPattern()
    if order.base_pattern is not None:
        for _index, x, y, _command, data in pre_end_commands(order.base_pattern):
            combined.add_stitch_absolute(data, x, y)

    by_id = {piece.piece_id: piece for piece in order.pieces}
    for record in placements:
        piece = by_id[record["piece"]]
        turn, dx, dy = record["turn"], record["dx"], record["dy"]
        for _index, x, y, _command, data in pre_end_commands(piece.pattern):
            nx, ny = place_point(x, y, turn, dx, dy)
            combined.add_stitch_absolute(data, nx, ny)
    combined.add_command(END)
    return combined


def write_audit_record(record, order, path):
    """Write one JSON file that is both an audit record and pyembroidery-readable.

    The ``stitches``/``threadlist``/``extras`` block is a normal pyembroidery
    JSON document, so ``pyembroidery.read`` opens it through the original read
    port. Audit fields live alongside it and are ignored by that reader.
    """
    combined = build_placed_pattern(order, record["placements"])
    temp_path = path + ".stitch.json"
    write(combined, temp_path)
    try:
        with open(temp_path, "r") as stream:
            stitch_document = json.load(stream)
    finally:
        os.remove(temp_path)

    document = dict(stitch_document)
    document["placement_audit"] = record
    with open(path, "w") as stream:
        json.dump(document, stream, indent=2)


def read_back_needles(path):
    """Read the placed document through pyembroidery and return real needles."""
    pattern = read(path)
    return actual_needles(pattern, "readback")
