import unittest

from cobs import cobs, cobsr, planning
from cobs.planning import Frame, measure_body, plan_round, repeat


def wire_lengths(bodies, variant):
    encode = cobs.encode if variant == planning.COBS else cobsr.encode
    return {
        name: len(encode(body)) + 1 for name, body in bodies.items()
    }


class TwoFrameExampleTests(unittest.TestCase):
    def setUp(self):
        self.frames = [
            Frame('A', {'jia': b'\x01\x02', 'yi': b'\x01\x04'}),
            Frame('B', {'jia': b'\x01\x01\x04', 'yi': b'\x01\x01\x02'}),
        ]
        self.states = ('jia', 'yi')

    def test_cross_check_with_encoders(self):
        for state, bodies in (
            ('jia', {'A': b'\x01\x02', 'B': b'\x01\x01\x04'}),
            ('yi', {'A': b'\x01\x04', 'B': b'\x01\x01\x02'}),
        ):
            for variant in planning.VARIANTS:
                lengths = wire_lengths(bodies, variant)
                plan = plan_round(self.frames, self.states, variant=variant)
                state_plan = plan.per_state[state]
                self.assertEqual(
                    {frame.name: frame.frame_bytes for frame in state_plan.frames},
                    lengths,
                )
                self.assertEqual(state_plan.total_bytes, sum(lengths.values()))

    def test_cobsr_round_is_eight(self):
        plan = plan_round(self.frames, self.states, variant=planning.COBSR)
        self.assertEqual(plan.min_total_bytes, 8)
        self.assertEqual(plan.max_total_bytes, 8)
        self.assertEqual(
            {state: plan.per_state[state].total_bytes for state in self.states},
            {'jia': 8, 'yi': 8},
        )
        self.assertEqual(
            [frame.frame_bytes for frame in plan.per_state['jia'].frames],
            [4, 4],
        )
        self.assertEqual(
            [frame.frame_bytes for frame in plan.per_state['yi'].frames],
            [3, 5],
        )

    def test_plain_cobs_round_is_nine(self):
        plan = plan_round(self.frames, self.states, variant=planning.COBS)
        self.assertEqual(plan.min_total_bytes, 9)
        self.assertEqual(plan.max_total_bytes, 9)

    def test_savings_are_per_frame(self):
        plan = plan_round(self.frames, self.states, variant=planning.COBSR)
        saved = {
            state: sum(frame.measurement.saved_bytes for frame in plan.per_state[state].frames)
            for state in self.states
        }
        self.assertEqual(saved, {'jia': 1, 'yi': 1})


class DecompositionTests(unittest.TestCase):
    def test_254_nonzero_body(self):
        body = bytes(range(1, 255))
        for variant, encode in (
            (planning.COBS, cobs.encode),
            (planning.COBSR, cobsr.encode),
        ):
            measurement = measure_body(body, variant)
            self.assertEqual(measurement.encoded_bytes, len(encode(body)))
            self.assertEqual(measurement.frame_bytes, len(encode(body)) + 1)
            self.assertEqual(measurement.body_bytes, 254)
            self.assertEqual(measurement.body_zeros, 0)
            self.assertEqual(measurement.base_code_bytes, 1)
            self.assertEqual(measurement.extension_code_bytes, 0)
            self.assertEqual(measurement.encoded_bytes, 255)
            self.assertEqual(measurement.frame_bytes, 256)

    def test_254_nonzero_body_plus_zero(self):
        body = bytes(range(1, 255)) + b'\x00'
        for variant, encode in (
            (planning.COBS, cobs.encode),
            (planning.COBSR, cobsr.encode),
        ):
            measurement = measure_body(body, variant)
            self.assertEqual(measurement.encoded_bytes, len(encode(body)))
            self.assertEqual(measurement.body_bytes, 255)
            self.assertEqual(measurement.body_zeros, 1)
            self.assertEqual(measurement.base_code_bytes, 1)
            self.assertEqual(measurement.zero_code_bytes, 1)
            self.assertEqual(measurement.extension_code_bytes, 1)
            self.assertEqual(measurement.saved_bytes, 0)
            self.assertEqual(measurement.delimiter_bytes, 1)
            self.assertEqual(measurement.encoded_bytes, 257)
            self.assertEqual(measurement.frame_bytes, 258)

    def test_cobsr_saves_on_254_ff(self):
        body = b'\xff' * 254
        plain = measure_body(body, planning.COBS)
        reduced = measure_body(body, planning.COBSR)
        self.assertEqual(plain.encoded_bytes, 255)
        self.assertEqual(reduced.encoded_bytes, 254)
        self.assertEqual(reduced.saved_bytes, 1)
        self.assertEqual(reduced.delimiter_bytes, 1)
        self.assertEqual(reduced.frame_bytes, 255)

    def test_identity_holds_for_random_bodies(self):
        bodies = (
            b'',
            b'\x00',
            b'a\x00b',
            b'a\x00b\x00',
            b'\x00abc',
            b'\x01' * 509,
            b'\x01' * 509 + b'\x00',
        )
        for body in bodies:
            for variant in planning.VARIANTS:
                measurement = measure_body(body, variant)
                self.assertEqual(
                    measurement.encoded_bytes,
                    measurement.non_zero_data_bytes
                    + measurement.code_bytes
                    - measurement.saved_bytes,
                )
                self.assertEqual(
                    measurement.code_bytes,
                    1 + measurement.body_zeros + measurement.extension_code_bytes,
                )


class RepeatTests(unittest.TestCase):
    def test_small_repeats_match_encoders(self):
        patterns = (b'\xff', b'\x01', b'\x01\x00', b'\x00\x01', b'\xff' * 254)
        counts = (1, 2, 3, 5, 17, 253, 254, 255, 256)
        for pattern in patterns:
            for count in counts:
                body = pattern * count
                for variant, encode in (
                    (planning.COBS, cobs.encode),
                    (planning.COBSR, cobsr.encode),
                ):
                    measurement = measure_body(repeat(pattern, count), variant)
                    self.assertEqual(measurement.encoded_bytes, len(encode(body)))

    def test_large_repeat_is_not_expanded(self):
        count = 10 ** 12
        measurement = measure_body(repeat(b'\xff', count), planning.COBSR)
        self.assertEqual(measurement.body_bytes, count)
        self.assertEqual(
            measurement.encoded_bytes,
            count + 1 + ((count - 1) // 254) - 1,
        )


class StateCorrelationTests(unittest.TestCase):
    def test_per_state_max_is_not_sum_of_frame_maxima(self):
        frames = [
            Frame('A', {'x': b'\x01\x01', 'y': b'\x01\xff'}),
            Frame('B', {'x': b'\x01\x01\xff', 'y': b'\x01\x01\x01'}),
        ]
        plan = plan_round(frames, ('x', 'y'), variant=planning.COBSR)
        self.assertEqual(plan.per_state['x'].total_bytes, 8)
        self.assertEqual(plan.per_state['y'].total_bytes, 8)
        frame_maxima = [
            max(plan.per_state[state].frames[i].frame_bytes for state in plan.states)
            for i in range(len(frames))
        ]
        self.assertEqual(sum(frame_maxima), 9)
        self.assertEqual(plan.max_total_bytes, 8)


class BudgetTests(unittest.TestCase):
    def test_overrun_lists_states_and_frames(self):
        frames = [
            Frame('A', {'jia': b'\x01\x02', 'yi': b'\x01\x04'}),
            Frame('B', {'jia': b'\x01\x01\x04', 'yi': b'\x01\x01\x02'}),
        ]
        plan = plan_round(
            frames, ('jia', 'yi'), variant=planning.COBSR, budget=7
        )
        self.assertFalse(plan.within_budget)
        self.assertEqual([overrun.state for overrun in plan.overruns], ['jia', 'yi'])
        self.assertEqual(
            [(overrun.state, overrun.total_bytes, overrun.overage_bytes)
             for overrun in plan.overruns],
            [('jia', 8, 1), ('yi', 8, 1)],
        )
        self.assertEqual(
            [[frame.name for frame in overrun.grown_frames] for overrun in plan.overruns],
            [['A'], ['B']],
        )

    def test_budget_of_eight_passes(self):
        frames = [
            Frame('A', {'jia': b'\x01\x02', 'yi': b'\x01\x04'}),
            Frame('B', {'jia': b'\x01\x01\x04', 'yi': b'\x01\x01\x02'}),
        ]
        plan = plan_round(
            frames, ('jia', 'yi'), variant=planning.COBSR, budget=8
        )
        self.assertTrue(plan.within_budget)
        self.assertEqual(plan.overruns, ())


if __name__ == '__main__':
    unittest.main()
