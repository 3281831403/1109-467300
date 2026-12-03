from __future__ import annotations

import math
import os
import tempfile
import unittest

from pyembroidery import (
    END,
    JUMP,
    NEEDLE_AT,
    SEW_TO,
    STITCH,
    TRIM,
    EmbMatrix,
    EmbPattern,
    read,
    write,
)

from placement.engine import (
    Piece,
    WorkOrder,
    actual_needles,
    build_placed_pattern,
    grid_cell,
    place_point,
    read_back_needles,
    rotate_quarter,
    solve,
    write_audit_record,
)


def pattern_from_commands(commands):
    pattern = EmbPattern()
    for command, x, y in commands:
        pattern.add_stitch_absolute(command, x, y)
    return pattern


class TestGridCell(unittest.TestCase):
    def test_lower_inclusive_upper_exclusive(self):
        self.assertEqual(grid_cell(0, 0), (0, 0))
        self.assertEqual(grid_cell(0.999, 0.2), (0, 0))
        # A point exactly on the right boundary belongs to the cell to the right.
        self.assertEqual(grid_cell(1, 0), (1, 0))
        self.assertEqual(grid_cell(2, 1), (2, 1))

    def test_negative_grid_lines(self):
        # A point on a negative grid line starts the cell there, never the cell above.
        self.assertEqual(grid_cell(-1, 0), (-1, 0))
        self.assertEqual(grid_cell(-0.001, -0.001), (-1, -1))
        self.assertEqual(grid_cell(-2, -3), (-2, -3))


class TestQuarterTurns(unittest.TestCase):
    def test_turns_are_origin_quarter_rotations(self):
        self.assertEqual(rotate_quarter(1, 0, 0), (1, 0))
        self.assertEqual(rotate_quarter(1, 0, 1), (0, 1))
        self.assertEqual(rotate_quarter(1, 0, 2), (-1, 0))
        self.assertEqual(rotate_quarter(1, 0, 3), (0, -1))
        self.assertEqual(rotate_quarter(2, 3, 5), rotate_quarter(2, 3, 1))

    def test_matches_embmatrix_90_degree_rotation(self):
        matrix = EmbMatrix()
        matrix.post_rotate(90)
        point = [3, -2]
        matrix.apply(point)
        rotated = rotate_quarter(3, -2, 1)
        self.assertTrue(math.isclose(point[0], rotated[0], abs_tol=1e-9))
        self.assertTrue(math.isclose(point[1], rotated[1], abs_tol=1e-9))

    def test_integer_coordinates_stay_integral(self):
        for turn in range(4):
            x, y = place_point(5, -7, turn, 2, -3)
            self.assertIsInstance(x, int)
            self.assertIsInstance(y, int)


class TestNeedleExtraction(unittest.TestCase):
    def test_only_real_needles_count_and_end_cuts_off_debug(self):
        pattern = pattern_from_commands(
            [
                (JUMP, 0, 0),
                (TRIM, 1, 0),
                (STITCH, 1, 0),
                (SEW_TO, 1, 0),
                (NEEDLE_AT, 2, 0),
                (END, 0, 0),
                # Everything below is debug data after END.
                (STITCH, 9, 9),
                (TRIM, 8, 8),
            ]
        )
        needles = actual_needles(pattern, "p")
        self.assertEqual([n["needle_no"] for n in needles], [1, 2, 3])
        self.assertEqual(
            [n["command"] for n in needles], ["STITCH", "SEW_TO", "NEEDLE_AT"]
        )
        self.assertEqual([(n["x"], n["y"]) for n in needles], [(1, 0), (1, 0), (2, 0)])
        # Source command indices are retained for reverse tracing.
        self.assertEqual([n["command_index"] for n in needles], [2, 3, 4])


class TestNarrativeOrder(unittest.TestCase):
    def _build(self, b_placements=None):
        base = pattern_from_commands(
            [(STITCH, 0, 0), (STITCH, 0, 0), (END, 0, 0), (JUMP, 7, 7)]
        )
        piece_a = pattern_from_commands(
            [
                (JUMP, 0, 0),
                (TRIM, 1, 0),
                (STITCH, 1, 0),
                (STITCH, 1, 0),
                (END, 0, 0),
                (TRIM, 9, 9),
            ]
        )
        piece_b = pattern_from_commands([(STITCH, 0, 0), (END, 0, 0), (JUMP, 3, 3)])
        if b_placements is None:
            b_placements = [
                {"turn": 0, "dx": 1, "dy": 0},
                {"turn": 0, "dx": 0, "dy": 1},
                {"turn": 1, "dx": 2, "dy": 0},
            ]
        order = WorkOrder(
            {grid_cell(0, 0): 2, grid_cell(1, 0): 2, grid_cell(0, 1): 2},
            [
                Piece(
                    "A",
                    piece_a,
                    [
                        {"turn": 0, "dx": 0, "dy": 0},
                        {"turn": 1, "dx": 0, "dy": 0},
                        {"turn": 2, "dx": 0, "dy": 0},
                        {"turn": 0, "dx": 0, "dy": -2},
                    ],
                ),
                Piece("B", piece_b, b_placements),
            ],
            base_pattern=base,
        )
        return order

    def test_default_collision_over_limit_forces_alternate(self):
        result = solve(self._build())
        self.assertTrue(result["feasible"])
        chosen = {(p["piece"]): p for p in result["placements"]}
        # A keeps its original orientation (Manhattan 0); B must move off (1,0).
        self.assertEqual((chosen["A"]["turn"], chosen["A"]["dx"], chosen["A"]["dy"]), (0, 0, 0))
        self.assertEqual((chosen["B"]["dx"], chosen["B"]["dy"]), (0, 1))
        self.assertEqual(result["total_manhattan"], 1)
        self.assertEqual(result["cell_counts"], {"0,0": 2, "0,1": 1, "1,0": 2})
        self.assertEqual(result["max_needle_count"], 2)

    def test_base_and_adjacent_cells_hold_expected_counts(self):
        result = solve(self._build())
        self.assertEqual(result["cell_counts"]["0,0"], 2)
        self.assertEqual(result["cell_counts"]["1,0"], 2)

    def test_repeated_drops_are_listed_individually(self):
        result = solve(self._build())
        cells = {tuple(d["cell"]): d for d in result["duplicates"]}
        # Two separate duplicate records for the two stitches stacked in each cell.
        base_dupes = [d for d in result["duplicates"] if d["needle"]["piece"] == "base"]
        a_dupes = [d for d in result["duplicates"] if d["needle"]["piece"] == "A"]
        self.assertEqual(len(base_dupes), 1)
        self.assertEqual(len(a_dupes), 1)
        self.assertEqual(cells[(0, 0)]["multiplicity"], 2)
        self.assertEqual(cells[(1, 0)]["multiplicity"], 2)

    def test_reverse_lookup_returns_original_needle_numbers(self):
        result = solve(self._build())
        origin = result["reverse_lookup"]["0,0"]
        self.assertEqual([h["piece"] for h in origin], ["base", "base"])
        self.assertEqual([h["needle_no"] for h in origin], [1, 2])
        neighbor = result["reverse_lookup"]["1,0"]
        self.assertTrue(all(h["piece"] == "A" for h in neighbor))
        self.assertEqual([h["needle_no"] for h in neighbor], [1, 2])

    def test_jump_and_trim_are_not_holes(self):
        result = solve(self._build())
        ignored = {(i["piece"], i["command"]) for i in result["ignored_movements"]}
        self.assertIn(("A", "JUMP"), ignored)
        self.assertIn(("A", "TRIM"), ignored)
        # No JUMP/TRIM ever appears in the needle reverse lookup.
        for hits in result["reverse_lookup"].values():
            self.assertTrue(all(h["command"] in {"STITCH", "SEW_TO", "NEEDLE_AT"} for h in hits))

    def test_manhattan_then_work_order_tie_break(self):
        # Two B placements share Manhattan length 1; the earlier work-order entry wins.
        order = self._build(
            b_placements=[
                {"turn": 0, "dx": 1, "dy": 0},   # collides, infeasible
                {"turn": 0, "dx": 0, "dy": 1},   # feasible, order 1, manhattan 1
                {"turn": 0, "dx": -1, "dy": 0},  # feasible, order 2, manhattan 1
            ]
        )
        result = solve(order)
        chosen_b = next(p for p in result["placements"] if p["piece"] == "B")
        self.assertEqual(chosen_b["order"], 1)

    def test_infeasible_order_reports_pressured_cells_and_actual_needles(self):
        order = self._build()
        order.cell_limits[grid_cell(1, 0)] = 0
        order.cell_limits[grid_cell(0, 1)] = 0
        order.cell_limits[grid_cell(2, 0)] = 0
        result = solve(order)
        self.assertFalse(result["feasible"])
        pressured = {tuple(c["cell"]): c for c in result["pressure_report"]["pressured_cells"]}
        self.assertIn((1, 0), pressured)
        self.assertEqual(pressured[(1, 0)]["actual_count"], 1)
        self.assertEqual(pressured[(1, 0)]["actual_needles"][0]["piece"], "B")

    def test_each_source_command_uses_its_own_placement(self):
        order = self._build()
        result = solve(order)
        combined = build_placed_pattern(order, result["placements"])
        # A stays at origin; B is translated to (0, 1). Both keep their own transforms.
        actual = [(s[0], s[1], s[2]) for s in combined.stitches if s[2] == STITCH]
        self.assertIn((0, 0, STITCH), actual)  # base
        self.assertIn((1, 0, STITCH), actual)  # A
        self.assertIn((0, 1, STITCH), actual)  # B translated, not its raw (0, 0)


class TestBoundaryPlacement(unittest.TestCase):
    def test_right_edge_and_negative_line_enter_correct_cells(self):
        # Source needle sits on the unit right edge x = 1.
        right_edge = Piece(
            "edge",
            pattern_from_commands([(STITCH, 1, 0), (END, 0, 0)]),
            [{"turn": 0, "dx": 0, "dy": 0}],
        )
        # Source needle at origin, shifted onto the negative grid line y = -1.
        negative_line = Piece(
            "neg",
            pattern_from_commands([(STITCH, 0, 0), (END, 0, 0)]),
            [{"turn": 0, "dx": 0, "dy": -1}],
        )
        order = WorkOrder({}, [right_edge, negative_line])
        edge_hit = right_edge.placed_hits(right_edge.placements[0])[0]
        neg_hit = negative_line.placed_hits(negative_line.placements[0])[0]
        # Right edge is excluded from (0, 0) and enters (1, 0).
        self.assertEqual(edge_hit["cell"], (1, 0))
        # Negative line belongs to the cell starting on that line, not (0, 0).
        self.assertEqual(neg_hit["cell"], (0, -1))


class TestReadPortRoundTrip(unittest.TestCase):
    def test_audit_document_reopens_through_pyembroidery(self):
        base = pattern_from_commands([(STITCH, 0, 0), (STITCH, 0, 0), (END, 0, 0)])
        piece = pattern_from_commands(
            [(JUMP, 0, 0), (TRIM, 1, 0), (STITCH, 1, 0), (STITCH, 1, 0), (END, 0, 0)]
        )
        order = WorkOrder(
            {grid_cell(0, 0): 2, grid_cell(1, 0): 2},
            [Piece("A", piece, [{"turn": 0, "dx": 0, "dy": 0}])],
            base_pattern=base,
        )
        result = solve(order)

        with tempfile.TemporaryDirectory() as directory:
            audit_path = os.path.join(directory, "audit.json")
            write_audit_record(result, order, audit_path)

            # The same file is a valid pyembroidery JSON document.
            reopened = read(audit_path)
            stitch_commands = [s[2] for s in reopened.stitches if s[2] == STITCH]
            self.assertEqual(len(stitch_commands), 4)

            reread = read_back_needles(audit_path)
            self.assertEqual(len(reread), len(result["deposition_order"]))
            cells = sorted(grid_cell(n["x"], n["y"]) for n in reread)
            self.assertEqual(cells, [(0, 0), (0, 0), (1, 0), (1, 0)])


if __name__ == "__main__":
    unittest.main()
