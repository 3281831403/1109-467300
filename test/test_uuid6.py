import unittest
from time import time_ns
from unittest.mock import patch
from uuid import RFC_4122, uuid1

from uuid6 import (
    UUID,
    uuid1_scan_plan,
    uuid6,
    uuid6_scan_plan,
    uuid7,
    uuid8,
    scan_plan,
    uuid1_to_uuid6,
)

REGEX_UUID6 = r"^[0-9a-f]{8}-[0-9a-f]{4}-6[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
REGEX_UUID7 = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
REGEX_UUID8 = r"^[0-9a-f]{8}-[0-9a-f]{4}-8[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
YEAR_IN_NS = 3600 * 24 * 36525 * 10**7


class UUIDTests(unittest.TestCase):
    def test_uuid6_generation(self):
        uuid6_1 = uuid6()
        self.assertEqual(uuid6_1.version, 6)
        for _ in range(1000):
            self.assertRegex(str(uuid6_1), REGEX_UUID6)
            uuid6_2 = uuid6()
            self.assertLess(uuid6_1, uuid6_2)
            uuid6_1 = uuid6_2

    def test_uuid7_generation(self):
        uuid7_1 = uuid7()
        self.assertEqual(uuid7_1.version, 7)
        for _ in range(1000):
            self.assertRegex(str(uuid7_1), REGEX_UUID7)
            uuid7_2 = uuid7()
            self.assertLess(uuid7_1, uuid7_2)
            uuid7_1 = uuid7_2

    def test_uuid8_generation(self):
        uuid8_1 = uuid8()
        self.assertEqual(uuid8_1.version, 8)
        for _ in range(1000):
            self.assertRegex(str(uuid8_1), REGEX_UUID8)
            uuid8_2 = uuid8()
            self.assertLess(uuid8_1, uuid8_2)
            uuid8_1 = uuid8_2

    def test_uuid1_to_uuid6_generation(self):
        uuid6_1 = None
        for _ in range(1000):
            uuid_1 = uuid1()
            uuid6_2 = uuid1_to_uuid6(uuid_1)
            self.assertEqual(uuid6_2.version, 6)
            self.assertEqual(uuid6_2.node, uuid_1.node)
            self.assertEqual(uuid6_2.clock_seq, uuid_1.clock_seq)
            self.assertEqual(uuid6_2.time, uuid_1.time)
            if uuid6_1 is not None:
                self.assertLess(uuid6_1, uuid6_2)
            uuid6_1 = uuid6_2

    def test_invalid_int(self):
        with self.assertRaises(ValueError):
            _ = UUID(int=-1)
        with self.assertRaises(ValueError):
            _ = UUID(int=1 << 128)

    def test_valid_int(self):
        test_uuid = UUID(int=0)
        self.assertEqual(test_uuid.version, None)
        self.assertEqual(test_uuid.time, 0)
        test_uuid = UUID(int=(1 << 128) - 1)
        self.assertEqual(test_uuid.version, None)

    def test_invalid_version(self):
        with self.assertRaises(ValueError):
            _ = UUID(int=1, version=420)

    @patch("uuid6._last_v7_timestamp", 1)
    @patch("time.time_ns", return_value=1234)
    def test_uuid7_same_nanosecond(self, mocktime):
        uuid7_1 = uuid7()
        for _ in range(1000):
            uuid7_2 = uuid7()
            self.assertLess(uuid7_1, uuid7_2)
            uuid7_1 = uuid7_2

    @patch("uuid6._last_v8_timestamp", 1)
    @patch("time.time_ns", return_value=1234)
    def test_uuid8_same_nanosecond(self, mocktime):
        uuid8_1 = uuid8()
        for _ in range(1000):
            uuid8_2 = uuid8()
            self.assertLess(uuid8_1, uuid8_2)
            uuid8_1 = uuid8_2

    @patch("uuid6._last_v6_timestamp", 1)
    @patch("secrets.randbits", return_value=678)
    @patch("time.time_ns", return_value=12345)
    def test_uuid6_fields_without_randomness(self, mocktime, mockrand):
        uuid6_1 = uuid6(clock_seq=123)
        for _ in range(10):
            uuid6_2 = uuid6(clock_seq=123)
            self.assertLess(uuid6_1, uuid6_2)
            self.assertEqual(uuid6_1.fields[0], uuid6_2.fields[0])
            self.assertEqual(uuid6_1.fields[1], uuid6_2.fields[1])
            self.assertEqual(uuid6_1.fields[2], uuid6_2.fields[2] - 1)
            self.assertEqual(uuid6_1.fields[3], uuid6_2.fields[3])
            self.assertEqual(uuid6_1.fields[4], uuid6_2.fields[4])
            self.assertEqual(uuid6_1.fields[5], uuid6_2.fields[5])
            uuid6_1 = uuid6_2

    @patch("uuid6._last_v6_timestamp", 1)
    def test_uuid6_far_in_future(self):
        with patch("time.time_ns", return_value=1):
            uuid_prev = uuid6()
        for i in range(1, 3260, 10):
            with patch("time.time_ns", return_value=i * YEAR_IN_NS):
                uuid_cur = uuid6()
                self.assertLess(uuid_prev, uuid_cur)
                uuid_prev = uuid_cur

        # Overflow
        with patch("time.time_ns", return_value=3270 * YEAR_IN_NS):
            uuid_3270y_from_epoch = uuid6()
        self.assertLess(uuid_3270y_from_epoch, uuid_prev)

    @patch("uuid6._last_v7_timestamp", 1)
    def test_uuid7_far_in_future(self):
        with patch("time.time_ns", return_value=1):
            uuid_prev = uuid7()
        for i in range(1, 8000, 10):
            with patch("time.time_ns", return_value=i * YEAR_IN_NS):
                uuid_cur = uuid7()
                self.assertLess(uuid_prev, uuid_cur)
                uuid_prev = uuid_cur

    @patch("uuid6._last_v8_timestamp", 1)
    def test_uuid8_far_in_future(self):
        with patch("time.time_ns", return_value=1):
            uuid_prev = uuid8()
        for i in range(1, 8000, 10):
            with patch("time.time_ns", return_value=i * YEAR_IN_NS):
                uuid_cur = uuid8()
                self.assertLess(uuid_prev, uuid_cur)
                uuid_prev = uuid_cur

    def test_time(self):
        uuid_1 = uuid1()
        uuid_6 = uuid6()
        self.assertAlmostEqual(uuid_6.time / 10**7, uuid_1.time / 10**7, 3)
        cur_time = time_ns()
        uuid_7 = uuid7()
        self.assertAlmostEqual(uuid_7.time / 10**3, cur_time / 10**9, 2)
        uuid_8 = uuid8()
        self.assertAlmostEqual(uuid_8.time / 10**9, cur_time / 10**9, 3)

    def test_zero_time(self):
        uuid_6 = UUID(hex="00000000-0000-6000-8000-000000000000")
        self.assertEqual(uuid_6.time, 0)
        uuid_7 = UUID(hex="00000000-0000-7000-8000-000000000000")
        self.assertEqual(uuid_7.time, 0)
        uuid_8 = UUID(hex="00000000-0000-8000-8000-000000000000")
        self.assertEqual(uuid_8.time, 0)

    def test_max_time(self):
        uuid_6 = UUID(hex="ffffffff-ffff-6fff-bfff-ffffffffffff")
        self.assertEqual(uuid_6.time, 1152921504606846975)
        uuid_7 = UUID(hex="ffffffff-ffff-7fff-bfff-ffffffffffff")
        self.assertEqual(uuid_7.time, 281474976710655)
        uuid_8 = UUID(hex="ffffffff-ffff-8fff-bfff-ffffffffffff")
        self.assertEqual(uuid_8.time, 281474976710656000000)

    def test_multiple_arguments(self):
        with self.assertRaises(TypeError):
            _ = UUID(int=0, hex="061d0edc-bea0-75cc-9892-f6295fd7d295")

    def test_convert_invalid_version(self):
        with self.assertRaises(ValueError):
            _ = uuid1_to_uuid6(uuid7())


class ScanPlanTests(unittest.TestCase):
    def test_empty_window(self):
        self.assertEqual(len(uuid1_scan_plan(5, 5)), 0)
        self.assertEqual(len(uuid6_scan_plan(5, 5)), 0)
        self.assertEqual(list(scan_plan(6, 5, 5)), [])

    def test_v1_low_wrap(self):
        plan = uuid1_scan_plan(2**32 - 1, 2**32 + 1)
        self.assertEqual(len(plan), 2)
        first, second = plan[0], plan[1]
        self.assertEqual(first.start_uuid.version, 1)
        self.assertEqual(first.end_uuid.version, 1)
        self.assertEqual(first.start_tick, 2**32)
        self.assertEqual(first.end_tick, 2**32)
        self.assertEqual(second.start_tick, 2**32 - 1)
        self.assertEqual(second.end_tick, 2**32 - 1)
        self.assertEqual(first.start_uuid.time_low, 0)
        self.assertEqual(first.start_tick, 2**32)
        self.assertLess(first.start_bytes, second.start_bytes)

    def test_v6_spanning_two_ticks(self):
        plan = uuid6_scan_plan(2**32 - 1, 2**32 + 1)
        self.assertEqual(len(plan), 1)
        segment = plan[0]
        self.assertEqual(segment.start_tick, 2**32 - 1)
        self.assertEqual(segment.end_tick, 2**32)
        self.assertEqual(segment.start_uuid.version, 6)
        self.assertEqual(segment.end_uuid.version, 6)

    def test_v1_mid_wrap(self):
        plan = uuid1_scan_plan(2**48 - 1, 2**48 + 1)
        self.assertEqual(len(plan), 2)
        self.assertEqual(plan[0].start_tick, 2**48)
        self.assertEqual(plan[1].start_tick, 2**48 - 1)

    def test_adjacent_legal_keys_not_covered(self):
        plan = uuid1_scan_plan(2**32 - 1, 2**32 + 1)
        before = UUID(
            bytes=(
                uuid1_scan_plan(2**32 - 2, 2**32 - 1)[0].start_bytes
            )
        )
        after = UUID(
            bytes=uuid1_scan_plan(2**32 + 1, 2**32 + 2)[0].start_bytes
        )
        self.assertLess(before.bytes, plan[1].start_bytes)
        self.assertGreater(after.bytes, plan[0].end_bytes)

    def test_segment_endpoints_are_legal_keys(self):
        plan = uuid1_scan_plan(2**32 - 5, 2**32 + 5)
        for segment in plan:
            self.assertEqual(segment.start_uuid.version, 1)
            self.assertEqual(segment.end_uuid.version, 1)
            self.assertEqual(segment.start_uuid.variant, RFC_4122)
            self.assertEqual(segment.end_uuid.variant, RFC_4122)

    def test_long_window_is_lazy(self):
        plan = uuid1_scan_plan(0, 10**8)
        self.assertEqual(len(plan), 10**8)
        self.assertEqual(plan.count, len(plan))
        self.assertEqual(plan[-1].start_tick, 10**8 - 1)
        self.assertEqual(plan.last_segment.start_tick, 10**8 - 1)
        self.assertEqual(len(plan[-3:]), 3)

    def test_lazy_index_after_v1_wrap(self):
        plan = uuid1_scan_plan(0, 2**32 + 3)
        self.assertEqual(len(plan), 2**32 + 3)
        self.assertEqual(plan[0].start_tick, 0)
        self.assertEqual(plan[1].start_tick, 2**32)
        self.assertEqual(plan[2].start_tick, 1)
        self.assertEqual(plan[-1].start_tick, 2**32 - 1)
        self.assertEqual(plan[2**32 + 2].start_tick, 2**32 - 1)

    def test_scan_plan_alias_and_argument_order(self):
        self.assertEqual(len(scan_plan(1, 0, 4)), 4)
        self.assertEqual(len(scan_plan(0, 4, 1)), 4)
        self.assertEqual(len(scan_plan("v6", 0, 4)), 1)
        self.assertEqual(len(scan_plan(version=1, start=0, stop=4)), 4)
        self.assertEqual(len(scan_plan(partition="v6", start=0, stop=4)), 1)
        self.assertEqual(len(scan_plan(0, 4)), 1)


if __name__ == "__main__":
    unittest.main()
