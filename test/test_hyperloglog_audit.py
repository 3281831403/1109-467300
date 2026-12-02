import unittest
import warnings

import numpy as np

from datasketch.hyperloglog import HyperLogLog, HyperLogLogPlusPlus
from datasketch.hyperloglog_audit import (
    DEFAULT_BOUNDARY_TOLERANCE,
    AuditStatus,
    BatchAuditReport,
    HLLMode,
    RegisterAudit,
    _classify_32bit,
    audit_register,
    audit_snapshots,
)
from datasketch.hyperloglog_const import _thresholds

NORMAL_RANGE_UPPER_BOUND_32 = (1.0 / 30.0) * (1 << 32)


def _independent_raw_estimate(sketch_class, p, reg):
    """The raw harmonic-mean estimate computed independently of the audit."""
    alpha = sketch_class(p).alpha
    m = 1 << p
    harmonic_sum = np.sum(2.0 ** (-reg.astype(np.float64)))
    return alpha * float(m * m) / float(harmonic_sum)


def _reg_with_outlier(p, base_rank, outlier_position, outlier_rank):
    """m-1 registers at ``base_rank`` plus one register at ``outlier_rank``."""
    reg = np.full((1 << p,), base_rank, dtype=np.int16)
    reg[outlier_position] = outlier_rank
    return reg


class TestAuditRegister(unittest.TestCase):
    def test_legitimate_live_sketch_is_usable_and_unchanged(self):
        sketch = HyperLogLog(p=8)
        for value in range(1000):
            sketch.update(("item-%d" % value).encode("utf-8"))
        original = sketch.reg.copy()
        original_bytes = sketch.reg.tobytes()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            audit = audit_register(sketch.reg, mode=HLLMode.HLL32)

        self.assertIsInstance(audit, RegisterAudit)
        self.assertEqual(audit.mode, HLLMode.HLL32)
        self.assertEqual(audit.p, 8)
        self.assertEqual(audit.m, 256)
        self.assertEqual(audit.max_rank, 24)
        self.assertIn(audit.status, (AuditStatus.NORMAL, AuditStatus.NEAR_BOUNDARY))
        self.assertTrue(audit.is_usable)
        # The audit must not leak the count() threshold warning; it has its own notes.
        self.assertEqual(caught, [])
        # Usable value must be exactly what the untouched estimator produces.
        expected = HyperLogLog(reg=original.copy()).count()
        self.assertEqual(audit.usable_estimate, expected)
        # The archived registers are never mutated.
        self.assertEqual(sketch.reg.tobytes(), original_bytes)
        np.testing.assert_array_equal(sketch.reg, original)

    def test_raw_estimate_matches_register_contributions_and_constant(self):
        p = 8
        reg = _reg_with_outlier(p, base_rank=12, outlier_position=3, outlier_rank=1)
        audit = audit_register(reg, mode=HyperLogLog)

        expected_raw = _independent_raw_estimate(HyperLogLog, p, reg)
        self.assertEqual(audit.raw_estimate, expected_raw)
        # Explicit harmonic contribution check: sum(2^-rank) against alpha*m^2.
        alpha = HyperLogLog(p).alpha
        harmonic_sum = float(np.sum(np.power(0.5, reg.astype(np.float64))))
        self.assertEqual(audit.raw_estimate, alpha * (1 << p) ** 2 / harmonic_sum)

    def test_near_boundary_snapshot_keeps_corrected_value_and_warns(self):
        # 255 registers at rank 20 plus one rank-13 register: raw estimate lands
        # just below (within 15% of) the 32-bit normal-range upper boundary.
        reg = _reg_with_outlier(8, base_rank=20, outlier_position=0, outlier_rank=13)
        raw = _independent_raw_estimate(HyperLogLog, 8, reg)
        self.assertLess(raw, NORMAL_RANGE_UPPER_BOUND_32)
        self.assertLessEqual(
            (NORMAL_RANGE_UPPER_BOUND_32 - raw) / NORMAL_RANGE_UPPER_BOUND_32,
            DEFAULT_BOUNDARY_TOLERANCE,
        )

        audit = audit_register(reg, mode=HLLMode.HLL32)
        self.assertEqual(audit.status, AuditStatus.NEAR_BOUNDARY)
        self.assertTrue(audit.is_usable)
        # Inside the normal interval count() returns the raw figure unchanged.
        self.assertEqual(audit.usable_estimate, audit.raw_estimate)
        self.assertTrue(any("upper boundary" in note for note in audit.notes))
        self.assertIsNone(audit.first_bad_position)

    def test_saturated_snapshot_only_reports_saturation_and_evidence(self):
        # Same precision and shape as the near-boundary case, but the lone
        # outlier moves the raw estimate across the hash-space boundary.
        reg = _reg_with_outlier(8, base_rank=20, outlier_position=0, outlier_rank=14)
        raw = _independent_raw_estimate(HyperLogLog, 8, reg)
        self.assertGreater(raw, NORMAL_RANGE_UPPER_BOUND_32)

        audit = audit_register(reg, mode=HLLMode.HLL32)
        self.assertEqual(audit.status, AuditStatus.SATURATED)
        self.assertFalse(audit.is_usable)
        self.assertIsNone(audit.usable_estimate)
        # The raw figure and the registers remain available as evidence.
        self.assertEqual(audit.raw_estimate, raw)
        self.assertTrue(any("saturated" in note for note in audit.notes))
        # No zero registers means linear counting cannot prove a finite bound.
        self.assertEqual(audit.observed_lower_bound, float("inf"))
        self.assertIsNone(audit.first_bad_position)

    def test_float_tie_on_boundary_follows_open_interval_convention(self):
        boundary = NORMAL_RANGE_UPPER_BOUND_32
        # Exactly on the edge: the existing estimator's ``e <= boundary`` branch
        # still treats it as normal, so the audit must not call it saturated.
        status_on_edge, _ = _classify_32bit(8, 256, boundary, DEFAULT_BOUNDARY_TOLERANCE)
        self.assertEqual(status_on_edge, AuditStatus.NEAR_BOUNDARY)

        epsilon = np.spacing(boundary)
        status_above, _ = _classify_32bit(8, 256, boundary + epsilon, DEFAULT_BOUNDARY_TOLERANCE)
        self.assertEqual(status_above, AuditStatus.SATURATED)
        status_below, _ = _classify_32bit(8, 256, boundary - epsilon, DEFAULT_BOUNDARY_TOLERANCE)
        self.assertEqual(status_below, AuditStatus.NEAR_BOUNDARY)

    def test_declared_32bit_corruption_is_reported_not_reinterpreted(self):
        # Rank 33 is unreachable under 32-bit mode (stored range ends at the
        # sentinel 25 at p=8) but legal under 64-bit mode (range ends at 57).
        reg = _reg_with_outlier(8, base_rank=5, outlier_position=9, outlier_rank=33)
        original_bytes = reg.tobytes()

        audit_32 = audit_register(reg, mode=HLLMode.HLL32)
        self.assertEqual(audit_32.status, AuditStatus.CORRUPT)
        self.assertEqual(audit_32.max_rank, 24)
        self.assertEqual(audit_32.first_bad_position, 9)
        self.assertEqual(audit_32.bad_positions, (9,))
        self.assertIsNone(audit_32.raw_estimate)
        self.assertIsNone(audit_32.usable_estimate)
        self.assertTrue(any("not reachable" in note for note in audit_32.notes))
        # The corrupt array must not be silently converted or modified.
        self.assertEqual(reg.tobytes(), original_bytes)

        audit_64 = audit_register(reg, mode=HLLMode.HLL64)
        self.assertNotIn(audit_64.status, (AuditStatus.CORRUPT, AuditStatus.UNVERIFIED))
        self.assertTrue(audit_64.is_usable)
        self.assertEqual(audit_64.max_rank, 56)
        self.assertEqual(
            audit_64.usable_estimate,
            HyperLogLogPlusPlus(reg=reg.copy()).count(),
        )

    def test_missing_declaration_is_unverified_even_when_64bit_would_fit(self):
        reg = _reg_with_outlier(8, base_rank=5, outlier_position=9, outlier_rank=33)
        audit = audit_register(reg)
        self.assertEqual(audit.status, AuditStatus.UNVERIFIED)
        self.assertIsNone(audit.mode)
        self.assertIsNone(audit.max_rank)
        self.assertIsNone(audit.usable_estimate)
        self.assertIsNone(audit.first_bad_position)
        # The raw figure is still computed as evidence, but carries no basis.
        self.assertIsNotNone(audit.raw_estimate)

    def test_missing_declaration_with_unreachable_register_reports_position(self):
        # The 64-bit reachable stored range at p=8 ends at the sentinel rank 57;
        # rank 58 cannot be produced by either estimator.
        reg = _reg_with_outlier(8, base_rank=4, outlier_position=2, outlier_rank=58)
        audit = audit_register(reg)
        self.assertEqual(audit.status, AuditStatus.UNVERIFIED)
        self.assertEqual(audit.first_bad_position, 2)
        self.assertEqual(audit.bad_positions, (2,))
        self.assertIsNone(audit.raw_estimate)
        self.assertIsNone(audit.usable_estimate)

    def test_sentinel_rank_is_reachable_in_each_mode(self):
        # _get_rank(0) emits max_rank + 1; the stored reachable upper ends are
        # 25 (32-bit) and 57 (64-bit) at p=8.
        reg_32 = _reg_with_outlier(8, base_rank=3, outlier_position=0, outlier_rank=25)
        audit_32 = audit_register(reg_32, mode=HLLMode.HLL32)
        self.assertEqual(audit_32.max_rank, 24)
        self.assertNotEqual(audit_32.status, AuditStatus.CORRUPT)
        self.assertIsNone(audit_32.first_bad_position)

        reg_64 = _reg_with_outlier(8, base_rank=3, outlier_position=0, outlier_rank=57)
        audit_64 = audit_register(reg_64, mode=HLLMode.HLL64)
        self.assertEqual(audit_64.max_rank, 56)
        self.assertNotEqual(audit_64.status, AuditStatus.CORRUPT)

        # One above the sentinel is unreachable under the declared 32-bit mode.
        reg_corrupt = _reg_with_outlier(8, base_rank=3, outlier_position=0, outlier_rank=26)
        audit_corrupt = audit_register(reg_corrupt, mode=HLLMode.HLL32)
        self.assertEqual(audit_corrupt.status, AuditStatus.CORRUPT)
        self.assertEqual(audit_corrupt.first_bad_position, 0)

    def test_observed_lower_bound_uses_zero_registers(self):
        reg = np.zeros((16,), dtype=np.int8)
        reg[0] = 3
        audit = audit_register(reg, mode=HLLMode.HLL32)
        num_zero = 15
        expected_bound = 16 * np.log(16 / num_zero)
        self.assertEqual(audit.observed_lower_bound, float(expected_bound))
        self.assertTrue(audit.is_usable)

    def test_64bit_boundary_warning(self):
        p = 6
        m = 1 << p
        # Place the raw estimate next to the 5m bias-correction boundary.
        target_raw = 5.0 * m * 0.95
        alpha = HyperLogLogPlusPlus(p).alpha
        uniform_rank = int(round(np.log2(target_raw / (alpha * m))))
        reg = np.full((m,), uniform_rank, dtype=np.int16)
        raw = _independent_raw_estimate(HyperLogLogPlusPlus, p, reg)
        self.assertLess(abs(raw - 5.0 * m) / (5.0 * m), DEFAULT_BOUNDARY_TOLERANCE)

        audit = audit_register(reg, mode=HLLMode.HLL64)
        self.assertEqual(audit.status, AuditStatus.NEAR_BOUNDARY)
        self.assertTrue(audit.is_usable)
        self.assertTrue(any("bias-correction" in note for note in audit.notes))
        self.assertEqual(
            audit.usable_estimate,
            HyperLogLogPlusPlus(reg=reg.copy()).count(),
        )

    def test_64bit_linear_counting_threshold_is_known(self):
        self.assertEqual(_thresholds[8 - 4], 220)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            audit_register(np.array([1, 2, 3], dtype=np.int8))
        with self.assertRaises(ValueError):
            audit_register(np.array([1.0, 2.0], dtype=np.float64), mode=HLLMode.HLL32)
        with self.assertRaises(ValueError):
            audit_register(np.ones((4, 4), dtype=np.int8), mode=HLLMode.HLL32)
        with self.assertRaises(TypeError):
            audit_register(np.ones((16,), dtype=np.int8), mode="hll32")
        with self.assertRaises(ValueError):
            audit_register(np.ones((16,), dtype=np.int8), mode=HLLMode.HLL32, boundary_tolerance=1.5)
        with self.assertRaises(ValueError):
            audit_register([1] * 16, mode=HLLMode.HLL32)

    def test_mode_accepts_sketch_classes(self):
        reg = np.ones((16,), dtype=np.int8)
        audit_32 = audit_register(reg, mode=HyperLogLog)
        audit_64 = audit_register(reg, mode=HyperLogLogPlusPlus)
        self.assertEqual(audit_32.mode, HLLMode.HLL32)
        self.assertEqual(audit_64.mode, HLLMode.HLL64)


class TestAuditSnapshots(unittest.TestCase):
    def test_batch_report_aggregates_safe_values_and_first_bad_location(self):
        p = 8
        healthy = HyperLogLog(p=p)
        for value in range(500):
            healthy.update(("batch-%d" % value).encode("utf-8"))
        healthy_reg = healthy.reg.copy()
        healthy_bytes = healthy_reg.tobytes()

        near_reg = _reg_with_outlier(p, 20, 0, 13)
        saturated_reg = _reg_with_outlier(p, 20, 0, 14)
        corrupt_reg = _reg_with_outlier(p, 5, 9, 33)
        undeclared_reg = np.ones((1 << p,), dtype=np.int8)

        snapshots = [
            (healthy_reg, HLLMode.HLL32),
            (near_reg, HyperLogLog),
            (saturated_reg, HLLMode.HLL32),
            (corrupt_reg, HLLMode.HLL32),
            undeclared_reg,
        ]
        report = audit_snapshots(snapshots)

        self.assertIsInstance(report, BatchAuditReport)
        self.assertEqual(len(report.results), 5)
        self.assertEqual(
            [result.status for result in report.results],
            [
                AuditStatus.NORMAL,
                AuditStatus.NEAR_BOUNDARY,
                AuditStatus.SATURATED,
                AuditStatus.CORRUPT,
                AuditStatus.UNVERIFIED,
            ],
        )
        self.assertFalse(report.all_usable)
        self.assertEqual(report.first_bad_location, (3, 9))
        safe_values = report.usable_estimates
        self.assertIsNotNone(safe_values[0])
        self.assertIsNotNone(safe_values[1])
        self.assertIsNone(safe_values[2])
        self.assertIsNone(safe_values[3])
        self.assertIsNone(safe_values[4])
        # Lower bounds: saturated high-rank array has no zero registers (inf);
        # the undeclared all-ones array likewise has no zeros.
        self.assertEqual(report.observed_lower_bounds[2], float("inf"))
        self.assertTrue(np.isfinite(report.observed_lower_bounds[0]))
        # Inputs remain untouched after the batch read.
        self.assertEqual(healthy_reg.tobytes(), healthy_bytes)

    def test_batch_default_mode_applies_to_bare_arrays(self):
        reg = np.ones((16,), dtype=np.int8)
        report = audit_snapshots([reg], default_mode=HLLMode.HLL64)
        self.assertEqual(report.results[0].mode, HLLMode.HLL64)
        self.assertTrue(report.all_usable)
        self.assertIsNone(report.first_bad_location)

    def test_batch_rejects_malformed_pairs(self):
        with self.assertRaises(ValueError):
            audit_snapshots([(np.ones((16,), dtype=np.int8), HLLMode.HLL32, "extra")])


if __name__ == "__main__":
    unittest.main()
