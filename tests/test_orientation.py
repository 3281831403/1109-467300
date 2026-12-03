import json
import unittest
from pathlib import Path

from pywavefront.orientation import (
    FaceStatus,
    ObjIndexError,
    OrientationVerificationError,
    check_plan,
    normalize_obj,
    parse_obj,
    parse_obj_text,
    plan_orientation,
    write_normalized,
)


FIXTURE_PATH = Path(__file__).parent.absolute() / 'fixtures'
TEMP_PATH = Path(__file__).parent.absolute() / '_orientation_tmp'


def fixture(name):
    return Path(FIXTURE_PATH, name)


def temp(name):
    TEMP_PATH.mkdir(exist_ok=True)
    return Path(TEMP_PATH, name)


def as_plane(first, second, third, fourth):
    return "\n".join([
        "v {} {} {}".format(*first),
        "v {} {} {}".format(*second),
        "v {} {}".format(*third),
        "v {} {} {}".format(*fourth),
        "",
    ])


class TestSharedEdgeFlip(unittest.TestCase):

    def test_same_direction_locked_a_flips_b(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "vt 0 0",
            "vt 1 0",
            "vt 0 1",
            "vt 1 1",
            "vn 0 0 1",
            "vn 0 1 0",
            "f 1/1/1 2/2/1 3/3/1",
            "f 1/1/2 2/2/2 4/4/2",
        ])
        plan = plan_orientation(parse_obj_text(text), locked=[1])
        self.assertEqual(plan.flipped_numbers, [2])
        self.assertEqual(plan.normalized_numbers, [1, 2])
        self.assertTrue(plan.solved)
        flipped = plan.record(2)
        self.assertEqual(
            [corner.format_token() for corner in flipped.corners],
            ["1/1/2", "4/4/2", "2/2/2"],
        )

    def test_flipped_face_keeps_first_corner_and_own_vt_vn(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "vt 0 0",
            "vt 1 0",
            "vt 0 1",
            "vt 1 1",
            "vn 0 0 1",
            "vn 0 1 0",
            "f 1/1/1 2/2/1 3/3/1",
            "f 1/1/2 2/2/2 4/4/2",
        ])
        plan = plan_orientation(parse_obj_text(text), locked=[1])
        record = plan.record(2)
        original = record.face.corners
        planned = record.corners
        self.assertEqual(planned[0], original[0])
        for corner in planned:
            self.assertEqual(
                (corner.texcoord, corner.normal),
                next((item.texcoord, item.normal) for item in original
                     if item.position == corner.position),
            )

    def test_opposite_directions_need_no_flip(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 2 1 4",
        ])
        plan = plan_orientation(parse_obj_text(text))
        self.assertEqual(plan.flipped_numbers, [])
        self.assertTrue(plan.solved)


class TestSharedEdgeIdentity(unittest.TestCase):

    def test_same_coordinates_do_not_make_a_shared_edge(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 0",
            "v 1 0 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 4 5 6",
        ])
        plan = plan_orientation(parse_obj_text(text))
        self.assertEqual(plan.edges, {(1, 2): (1,), (1, 3): (1,), (2, 3): (1,),
                                      (4, 5): (2,), (4, 6): (2,), (5, 6): (2,)})
        self.assertEqual(plan.flipped_numbers, [])
        self.assertTrue(plan.solved)

    def test_single_neighbor_is_open_boundary(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "f 1 2 3",
        ])
        plan = plan_orientation(parse_obj_text(text))
        self.assertEqual(plan.flipped_numbers, [])
        self.assertTrue(plan.solved)


class TestThirdNeighbor(unittest.TestCase):

    def test_three_faces_on_one_edge_are_pending(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "v 0 0 -1",
            "f 1 2 3",
            "f 1 2 4",
            "f 1 2 5",
        ])
        plan = plan_orientation(parse_obj_text(text))
        self.assertEqual(plan.pending_numbers, [1, 2, 3])
        self.assertEqual(plan.flipped_numbers, [])
        self.assertEqual(len(plan.pending_edges), 1)
        self.assertEqual(plan.pending_edges[0].face_numbers, (1, 2, 3))
        self.assertEqual(plan.pending_edges[0].vertices, (1, 2))
        self.assertFalse(plan.solved)

    def test_independent_patch_still_normalized_next_to_pending_patch(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "v 0 0 -1",
            "f 1 2 3",
            "f 1 2 4",
            "f 1 2 5",
            "o Independent",
            "v 10 0 0",
            "v 11 0 0",
            "v 10 1 0",
            "v 10 0 1",
            "f 6 7 8",
            "f 6 7 9",
        ])
        plan = plan_orientation(parse_obj_text(text))
        self.assertEqual(plan.pending_numbers, [1, 2, 3])
        self.assertEqual(plan.normalized_numbers, [4, 5])
        self.assertEqual(plan.flipped_numbers, [5])
        self.assertFalse(plan.solved)


class TestLockConflicts(unittest.TestCase):

    def test_two_locked_connected_faces_cannot_both_keep_original(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 1 2 4",
        ])
        plan = plan_orientation(parse_obj_text(text), locked=[1, 2])
        self.assertEqual(plan.conflict_numbers, [1, 2])
        self.assertTrue(plan.has_conflicts)
        conflict = plan.conflicts[0]
        self.assertEqual(conflict.edge, (1, 2))
        self.assertEqual(conflict.face_numbers, (1, 2))
        self.assertFalse(plan.solved)

    def test_pending_and_conflict_patches_reported_separately(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f 1 2 3",
            "o Other",
            "v 10 0 0",
            "v 11 0 0",
            "v 10 1 0",
            "v 10 0 1",
            "f 5 6 7",
            "f 5 6 8",
        ])
        plan = plan_orientation(parse_obj_text(text), locked=[2, 3])
        self.assertEqual(plan.conflict_numbers, [2, 3])
        self.assertEqual(plan.normalized_numbers, [1])


class TestActualThirdNeighborWithLock(unittest.TestCase):

    def test_locked_patch_cannot_greenlight_two_of_three_faces(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "v 0 0 -1",
            "f 1 2 3",
            "f 1 2 4",
            "f 1 2 5",
        ])
        plan = plan_orientation(parse_obj_text(text), locked=[1, 2])
        self.assertEqual(plan.pending_numbers, [1, 2, 3])
        self.assertEqual(plan.conflict_numbers, [])
        self.assertFalse(plan.solved)


class TestNegativeIndexIdentity(unittest.TestCase):

    def test_negative_indices_are_frozen_at_the_face_line(self):
        text = "\n".join([
            "o Negative",
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f -4 -3 -2",
            "v 9 9 9",
            "v 8 8 8",
            "f -4 -3 -2",
        ])
        document = parse_obj_text(text)
        self.assertEqual(
            [corner.position for corner in document.faces[0].corners], [1, 2, 3])
        self.assertEqual(
            [corner.position for corner in document.faces[1].corners], [3, 4, 5])

    def test_appending_vertices_after_f_does_not_change_identity(self):
        text = "\n".join([
            "o Negative",
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f -4 -3 -2",
            "v 9 9 9",
            "v 8 8 8",
            "v 7 7 7",
            "v 6 6 6",
            "v 5 5 5",
        ])
        document = parse_obj_text(text)
        self.assertEqual(
            [corner.position for corner in document.faces[0].corners], [1, 2, 3])

    def test_truncated_negative_reference_raises(self):
        with self.assertRaises(ObjIndexError):
            parse_obj_text("v 0 0 0\nf -1 -2 -3\n")


class TestCostSelection(unittest.TestCase):

    def test_cheapest_flip_count(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 1 2 4",
        ])
        plan = plan_orientation(parse_obj_text(text), costs={1: 1, 2: 10})
        self.assertEqual(plan.flipped_numbers, [1])
        self.assertEqual(plan.selected_cost, 1)
        plan = plan_orientation(parse_obj_text(text), costs={1: 10, 2: 1})
        self.assertEqual(plan.flipped_numbers, [2])
        self.assertEqual(plan.selected_cost, 1)

    def test_cost_tie_keeps_earliest_face_original(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 1 2 4",
        ])
        plan = plan_orientation(parse_obj_text(text), costs={1: 1, 2: 1})
        self.assertEqual(plan.flipped_numbers, [2])
        self.assertEqual(plan.selected_cost, 1)

    def test_no_solution_reports_original_faces_and_edge(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 1 2 4",
        ])
        plan = plan_orientation(parse_obj_text(text), locked=[1, 2])
        self.assertFalse(plan.solved)
        self.assertEqual(plan.conflicts[0].face_numbers, (1, 2))
        self.assertEqual(plan.conflicts[0].edge, (1, 2))


class TestRoundTrip(unittest.TestCase):

    def test_written_copy_reimports_with_same_corner_payloads(self):
        result = normalize_obj(
            fixture('simple.obj'), temp('simple_norm.obj'))
        self.assertTrue(result.verification['ok'])
        self.assertEqual(result.verification['verified_faces'], [1, 2])
        self.assertEqual(result.report['invariant_violations'], [])

    def test_flipped_face_survives_pywavefront_import(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "vt 0 0",
            "vt 1 0",
            "vt 0 1",
            "vt 1 1",
            "vn 0 0 1",
            "vn 0 1 0",
            "f 1/1/1 2/2/1 3/3/1",
            "f 1/1/2 2/2/2 4/4/2",
        ])
        source = temp('shared_source.obj')
        with open(str(source), 'w') as handle:
            handle.write(text + "\n")
        result = normalize_obj(source, temp('shared_norm.obj'), locked=[1])
        self.assertEqual(result.plan.flipped_numbers, [2])
        self.assertTrue(result.verification['ok'])
        self.assertEqual(result.verification['verified_faces'], [1, 2])
        with open(str(result.output)) as handle:
            written = handle.read()
        self.assertIn("f 1/1/2 4/4/2 2/2/2\n", written)

    def test_negative_index_copy_keeps_original_corner_identity(self):
        text = "\n".join([
            "o Negative",
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f -4 -3 -2",
            "v 9 9 9",
            "v 8 8 8",
            "v 7 7 7",
        ])
        source = temp('negative_source.obj')
        with open(str(source), 'w') as handle:
            handle.write(text + "\n")
        result = normalize_obj(source, temp('negative_norm.obj'))
        self.assertTrue(result.verification['ok'])
        self.assertEqual(result.verification['verified_faces'], [1])

    def test_pending_faces_keep_original_order_in_copy(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "v 0 0 -1",
            "f 1 2 3",
            "f 1 2 4",
            "f 1 2 5",
        ])
        source = temp('pending_source.obj')
        with open(str(source), 'w') as handle:
            handle.write(text + "\n")
        result = normalize_obj(source, temp('pending_norm.obj'))
        self.assertEqual(result.plan.pending_numbers, [1, 2, 3])
        self.assertEqual(result.plan.flipped_numbers, [])
        with open(str(result.output)) as handle:
            written = handle.read()
        self.assertIn("f 1 2 3\n", written)
        self.assertIn("f 1 2 4\n", written)
        self.assertTrue(result.verification['ok'])

    def test_check_plan_detects_direction_errors(self):
        text = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 1 2 4",
        ])
        plan = plan_orientation(parse_obj_text(text))
        self.assertEqual(check_plan(plan), [])
        plan.record(2).flipped = False
        violations = check_plan(plan)
        self.assertEqual(violations[0]['edge'], [1, 2])


if __name__ == '__main__':
    unittest.main()
