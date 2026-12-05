import os
import inspect
import unittest
from copy import copy

from testutils import add_pygcode_to_path
add_pygcode_to_path()

from pygcode.machine import Machine, Position
from pygcode.line import Line
from pygcode.exceptions import MachineInvalidState


_this_path = os.path.dirname(os.path.abspath(inspect.getfile(inspect.currentframe())))
_offsets_dir = os.path.join(_this_path, 'test-files', 'offsets')


def run_file(machine, filename, up_to=None):
    path = os.path.join(_offsets_dir, filename)
    with open(path, 'r') as fh:
        for line_str in fh:
            line = Line(line_str)
            if line.block and line.block.gcodes:
                machine.process_block(line.block)
            if up_to and up_to in line_str:
                break


def run_lines(machine, lines):
    for line_str in lines:
        line = Line(line_str)
        if line.block and line.block.gcodes:
            machine.process_block(line.block)


class CoordinateSystemOffsetTests(unittest.TestCase):
    def test_g10_l2_changes_work_not_absolute_position(self):
        m = Machine()
        m.process_str('G10 L2 P1 X10 Y20 Z0')
        self.assertEqual(m.abs_pos, Position(axes='XYZ', X=0, Y=0, Z=0))
        self.assertEqual(m.pos, Position(axes='XYZ', X=-10, Y=-20, Z=0))
        self.assertEqual(m.state.coord_systems[1].offset, Position(axes='XYZ', X=10, Y=20, Z=0))

    def test_g10_l2_partial_axes_keep_other_offsets(self):
        m = Machine()
        run_lines(m, ['G10 L2 P1 X10 Y20 Z0', 'G1 X15 Y25 Z0', 'G10 L2 P1 Z5'])
        self.assertEqual(m.pos, Position(axes='XYZ', X=15, Y=25, Z=-5))

    def test_g10_l20_reanchors_at_current_absolute_point(self):
        m = Machine()
        run_lines(m, ['G10 L2 P1 X10 Y20 Z0', 'G1 X21 Y25 Z0', 'G10 L20 P1 X0 Y0 Z0'])
        self.assertEqual(m.abs_pos, Position(axes='XYZ', X=31, Y=45, Z=0))
        self.assertEqual(m.pos, Position(axes='XYZ', X=0, Y=0, Z=0))
        self.assertEqual(m.state.coord_systems[1].offset, Position(axes='XYZ', X=31, Y=45, Z=0))

    def test_g10_l20_partial_axes_keep_other_work_readings(self):
        m = Machine()
        run_lines(m, ['G10 L2 P1 X10 Y20 Z0', 'G1 X21 Y25 Z0', 'G10 L20 P1 X1 Z0'])
        self.assertEqual(m.pos, Position(axes='XYZ', X=1, Y=25, Z=0))

    def test_g92_is_temporary_and_separate_from_coord_system(self):
        m = Machine()
        run_lines(m, ['G10 L2 P1 X10 Y20 Z0', 'G1 X21 Y25 Z0', 'G92 X21'])
        self.assertEqual(m.abs_pos, Position(axes='XYZ', X=31, Y=45, Z=0))
        self.assertEqual(m.pos, Position(axes='XYZ', X=21, Y=25, Z=0))
        self.assertEqual(m.state.offset, Position(axes='XYZ', X=0, Y=0, Z=0))

    def test_g92_reset_and_restore(self):
        m = Machine()
        run_lines(m, ['G10 L2 P1 X10 Y20 Z0', 'G1 X21 Y25 Z0', 'G92 X16'])
        saved_pos = m.pos
        m.process_str('G92.2')
        self.assertEqual(m.pos, Position(axes='XYZ', X=21, Y=25, Z=0))
        m.process_str('G92.3')
        self.assertEqual(m.pos, saved_pos)
        m.process_str('G92.1')
        self.assertEqual(m.pos, Position(axes='XYZ', X=21, Y=25, Z=0))

    def test_g92_restore_without_save_fails_loudly(self):
        m = Machine()
        with self.assertRaises(MachineInvalidState):
            m.process_str('G92.3')

    def test_unsupported_g10_modes_fail_loudly(self):
        m = Machine()
        for line in ['G10 L1 P1 X1', 'G10 L2 X1', 'G10 L2 P1 R90 X1']:
            with self.assertRaises(MachineInvalidState):
                m.process_str(line)

    def test_state_copy_keeps_coordinate_system_keys(self):
        m = Machine()
        run_lines(m, ['G10 L2 P2 X10 Y20 Z0', 'G55'])
        copied = copy(m.state)
        self.assertEqual(set(copied.coord_systems), set(range(1, 10)))
        self.assertEqual(copied.cur_coord_sys, 2)
        self.assertEqual(copied.coord_sys, copied.coord_systems[2])
        copied.coord_systems[2].offset.X = 99
        self.assertEqual(m.state.coord_systems[2].offset.X, 10)


class CompleteSampleTests(unittest.TestCase):
    def _machine_after(self, filename):
        m = Machine()
        run_file(m, filename)
        return m

    def test_direct_reuse_sample(self):
        m = self._machine_after('direct-reuse.gcode')
        self.assertEqual(m.abs_pos, Position(axes='XYZ', X=31, Y=60, Z=5))
        self.assertEqual(m.pos, Position(axes='XYZ', X=21, Y=40, Z=5))

    def test_unregistered_spare_origin_diverges_only_after_later_axis_move(self):
        direct = self._machine_after('direct-reuse.gcode')
        spare = self._machine_after('spare-origin-unregistered.gcode')
        # Both candidates arrive at the same absolute point...
        self.assertEqual(direct.abs_pos, spare.abs_pos)
        # ...but the work reading already differs, and the Y-only move keeps it.
        self.assertEqual(direct.pos, Position(axes='XYZ', X=21, Y=40, Z=5))
        self.assertEqual(spare.pos, Position(axes='XYZ', X=26, Y=40, Z=5))

    def test_explicit_override_line_reconverges_candidates(self):
        direct = self._machine_after('direct-reuse.gcode')
        reanchored = self._machine_after('spare-origin-reanchored.gcode')
        self.assertEqual(direct.abs_pos, reanchored.abs_pos)
        self.assertEqual(direct.pos, reanchored.pos)
        self.assertEqual(
            reanchored.state.coord_systems[2].offset,
            direct.state.coord_systems[2].offset,
        )

    def test_override_line_restores_work_readings_without_absolute_jump(self):
        m = Machine()
        run_file(m, 'spare-origin-reanchored.gcode', up_to='G10 L20')
        abs_before = copy(m.abs_pos)
        m.process_str('G10 L20 P2 X21 Y30 Z5')
        self.assertEqual(m.abs_pos, abs_before)
        self.assertEqual(m.pos, Position(axes='XYZ', X=21, Y=30, Z=5))


if __name__ == '__main__':
    unittest.main()
