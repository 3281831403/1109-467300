import pickle

import numpy as np

from .. import kinds
from .. import units as pq
from ..quantity import Quantity
from ..uncertainquantity import UncertainQuantity
from .common import TestCase


class KindTestCase(TestCase):
    """Isolate the singleton kind registry for each test."""

    def setUp(self):
        super().setUp()
        registry = kinds.kind_registry
        self._saved = (
            dict(registry._kinds),
            dict(registry._unit_kinds),
            {key: list(value) for key, value in registry._rules.items()},
            dict(registry._rule_by_name),
        )
        registry._kinds.clear()
        registry._unit_kinds.clear()
        for value in registry._rules.values():
            value.clear()
        registry._rule_by_name.clear()

        self.rotation = registry.register_kind(kinds.Kind('rotation'))
        self.signal = registry.register_kind(kinds.Kind('signal_frequency'))
        self.activity = registry.register_kind(kinds.Kind('activity'))
        self.count = registry.register_kind(kinds.Kind('event_count'))
        self.activity_ratio = registry.register_kind(
            kinds.Kind('activity_ratio')
        )

        self.rotation.bind_unit(pq.rpm)
        self.signal.bind_unit(pq.Hz)
        self.activity.bind_unit(pq.Bq)
        self.count.bind_unit(pq.count)

        self.signal.register_rule(
            '*', (self.signal, pq.s), self.count,
            name='frequency_times_time'
        )
        self.count.register_rule(
            '/', (self.count, pq.s), self.signal,
            name='count_divided_by_window'
        )
        self.activity.register_rule(
            '/', (self.activity, self.activity), self.activity_ratio,
            name='activity_over_activity'
        )

    def tearDown(self):
        registry = kinds.kind_registry
        saved_kinds, saved_units, saved_rules, saved_rule_names = self._saved
        registry._kinds.clear()
        registry._kinds.update(saved_kinds)
        registry._unit_kinds.clear()
        registry._unit_kinds.update(saved_units)
        for key in registry._rules:
            registry._rules[key][:] = saved_rules[key]
        registry._rule_by_name.clear()
        registry._rule_by_name.update(saved_rule_names)
        super().tearDown()


class TestRegistration(KindTestCase):

    def test_kind_registration_and_lookup(self):
        registry = kinds.kind_registry
        self.assertIs(registry.get('activity'), self.activity)
        with self.assertRaises(KeyError):
            registry.register_kind(kinds.Kind('activity'))

    def test_unit_cannot_express_two_kinds(self):
        with self.assertRaises(KeyError):
            self.rotation.bind_unit(pq.Hz)

    def test_generic_si_unit_is_not_bound(self):
        # 1/s must remain generic: kinds are never inferred from it.
        generic = Quantity(1.0, '1/s')
        self.assertIs(
            kinds.kind_registry.kind_of_dimensionality(generic.dimensionality),
            kinds.PENDING
        )

    def test_kind_is_never_guessed_from_unit_name(self):
        legacy = Quantity(1.0, pq.Hz)
        self.assertIs(legacy.kind, kinds.PENDING)
        # Even though Hz is bound to signal, an undeclared reading stays
        # pending and can still be rescaled on dimensional grounds alone.
        self.assertQuantityEqual(legacy.rescale(pq.Bq), 1.0 * pq.Bq)

    def test_declaring_kind_on_foreign_bound_unit_fails(self):
        rpm_reading = Quantity(60.0, pq.rpm)
        with self.assertRaises(ValueError):
            rpm_reading.declare_kind(self.signal)


class TestUnitScaling(KindTestCase):

    def test_per_minute_to_per_second_keeps_signal_kind(self):
        reading = (60 / pq.min).declare_kind(self.signal)
        self.assertEqual(reading.kind, self.signal)

        scaled = reading.rescale('1/s')
        # Numeric value validated before and after scaling.
        self.assertQuantityEqual(reading, 60.0 / pq.min)
        self.assertQuantityEqual(scaled, 1.0 / pq.s)
        self.assertEqual(scaled.kind, self.signal)
        self.assertEqual(scaled.derivation, 'declared')

        in_hertz = scaled.rescale(pq.Hz)
        self.assertQuantityEqual(in_hertz, 1.0 * pq.Hz)
        self.assertEqual(in_hertz.kind, self.signal)

    def test_rpm_is_rotational_speed_not_signal(self):
        reading = Quantity(60.0, pq.rpm).declare_kind(self.rotation)
        scaled = reading.rescale('1/s')
        self.assertEqual(scaled.kind, self.rotation)
        with self.assertRaises(ValueError):
            reading.declare_kind(self.signal)

    def test_activity_cannot_be_rescaled_into_frequency_column(self):
        activity = Quantity(1.0, pq.Bq).declare_kind(self.activity)
        simplified = activity.simplified
        # Simplifying to 1/s must not erase the activity kind.
        self.assertEqual(simplified.kind, self.activity)
        with self.assertRaises(ValueError):
            activity.rescale(pq.Hz)

    def test_declared_activity_can_use_generic_si_units(self):
        activity = Quantity(1.0, pq.Bq).declare_kind(self.activity)
        generic = activity.rescale('1/s')
        self.assertQuantityEqual(generic, 1.0 / pq.s)
        self.assertEqual(generic.kind, self.activity)
        # And back again, still activity.
        self.assertEqual(generic.rescale(pq.Bq).kind, self.activity)

    def test_rescale_to_same_units_keeps_kind(self):
        readings = Quantity([1.0, 2.0], pq.Hz).declare_kind(self.signal)
        rescaled = readings.rescale(pq.Hz)
        self.assertEqual(rescaled.kind, self.signal)
        self.assertEqual(
            [kind for kind, _ in kinds.audit(rescaled)],
            [self.signal, self.signal]
        )


class TestDerivationRules(KindTestCase):

    def test_activity_ratio_same_kind_is_dimensionless(self):
        numerator = Quantity(4.0, pq.Bq).declare_kind(self.activity)
        denominator = Quantity(2.0, pq.Bq).declare_kind(self.activity)
        ratio = numerator / denominator
        self.assertFalse(ratio.dimensionality)
        self.assertEqual(ratio.kind, self.activity_ratio)
        self.assertEqual(ratio.derivation, 'activity_over_activity')
        self.assertEqual(ratio.magnitude, 2.0)

    def test_activity_over_frequency_is_not_approved_ratio(self):
        numerator = Quantity(4.0, pq.Bq).declare_kind(self.activity)
        denominator = Quantity(2.0, pq.Hz).declare_kind(self.signal)
        ratio = numerator / denominator
        # The numeric ratio exists, even dimensionless once simplified...
        self.assertEqual(ratio.simplified.magnitude, 2.0)
        self.assertFalse(ratio.simplified.dimensionality)
        # ...but no registered rule approves it for the activity ratio field.
        self.assertIs(ratio.kind, kinds.PENDING)
        column = kinds.Column('ratios', self.activity_ratio)
        admissions = column.admit(ratio, source='mixed-ratio')
        self.assertFalse(admissions[0].accepted)
        self.assertEqual(len(column), 0)

    def test_frequency_times_time_gives_count(self):
        frequency = Quantity(60.0, pq.Hz).declare_kind(self.signal)
        counts = frequency * Quantity(1.0, pq.s)
        self.assertEqual(counts.kind, self.count)
        self.assertEqual(counts.derivation, 'frequency_times_time')
        self.assertEqual(counts.simplified.magnitude, 60.0)

    def test_inverse_rule_only_through_registration(self):
        counts = (Quantity(60.0, pq.Hz).declare_kind(self.signal)
                  * Quantity(2.0, pq.s))
        # Registered inverse: counts divided by a time window.
        frequency = counts / Quantity(2.0, pq.s)
        self.assertEqual(frequency.kind, self.signal)
        self.assertEqual(frequency.derivation, 'count_divided_by_window')

        # Dividing by a different dimensionality has no registered inverse.
        unapproved = counts / Quantity(2.0, pq.m)
        self.assertIs(unapproved.kind, kinds.PENDING)

    def test_scaling_keeps_kind(self):
        frequency = Quantity(3.0, pq.Hz).declare_kind(self.signal)
        self.assertEqual((2 * frequency).kind, self.signal)
        self.assertEqual((frequency / 2).kind, self.signal)

    def test_different_kinds_cannot_be_added(self):
        frequency = Quantity(3.0, pq.Hz).declare_kind(self.signal)
        activity = Quantity(3.0, pq.Bq).declare_kind(self.activity)
        for operation in (
            lambda a, b: a + b, lambda a, b: a - b, lambda a, b: a < b
        ):
            with self.assertRaises(ValueError):
                operation(frequency, activity)


class TestArraySemantics(KindTestCase):

    def _mixed_readings(self):
        readings = Quantity([2.0, 4.0, 3.0, 8.0], '1/s')
        readings.assign_kind(0, self.activity)
        readings.assign_kind(1, self.signal)
        readings.assign_kind(2, self.activity)
        readings.assign_kind(3, self.signal)
        return readings

    def test_mixed_kinds_in_one_array(self):
        readings = self._mixed_readings()
        self.assertEqual(
            readings.kind.tolist(),
            [self.activity, self.signal, self.activity, self.signal]
        )

    def test_position_based_broadcast_ratio(self):
        readings = self._mixed_readings()
        numerator = readings[[2, 0]]
        denominator = readings[[0, 2]]
        # Both slices are activity/activity, so the ratio is approved.
        ratio = numerator / denominator
        ratio_kinds = [kind for kind, _ in kinds.audit(ratio)]
        self.assertEqual(ratio_kinds,
                         [self.activity_ratio, self.activity_ratio])
        np.testing.assert_allclose(ratio.magnitude, [1.5, 2.0 / 3.0])

    def test_cross_kind_denominator_is_rejected_per_element(self):
        readings = self._mixed_readings()
        numerator = readings[[0, 2]]      # activity
        denominator = readings[[1, 3]]    # signal
        ratio = numerator / denominator
        ratio_kinds = [kind for kind, _ in kinds.audit(ratio)]
        self.assertTrue(
            all(kind is kinds.PENDING for kind in ratio_kinds)
        )
        # The rejected slice still identifies its original source field.
        self.assertEqual(
            [kind for kind, _ in kinds.audit(denominator)],
            [self.signal, self.signal]
        )

    def test_reorder_and_rescale_preserve_kinds(self):
        readings = self._mixed_readings()
        reordered = readings[[3, 2, 1, 0]]
        self.assertEqual(
            reordered.kind.tolist(),
            [self.signal, self.activity, self.signal, self.activity]
        )
        per_minute = readings.rescale('1/min')
        self.assertEqual(
            per_minute.kind.tolist(),
            [self.activity, self.signal, self.activity, self.signal]
        )
        np.testing.assert_allclose(
            per_minute.magnitude, [120.0, 240.0, 180.0, 480.0]
        )


class TestColumnAdmission(KindTestCase):

    def test_per_value_outcomes_and_reasons(self):
        column = kinds.Column('sample_activity', self.activity, units=pq.Bq)
        batch = Quantity([4.0, 5.0, 6.0], pq.Bq)
        batch.assign_kind(0, self.activity)
        batch.assign_kind(2, self.activity)
        # Element 1 is a legacy reading with no registered kind.
        admissions = column.admit(batch, source='batch-1')
        self.assertTrue(admissions[0].accepted)
        self.assertFalse(admissions[1].accepted)
        self.assertIn('pending', admissions[1].reason)
        self.assertTrue(admissions[2].accepted)
        self.assertEqual(len(column), 2)
        self.assertQuantityEqual(column.data, [4.0, 6.0] * pq.Bq)
        self.assertEqual(column.data.kind, self.activity)

    def test_legacy_value_does_not_clear_legal_readings(self):
        column = kinds.Column('sample_activity', self.activity)
        good = Quantity([4.0, 6.0], pq.Bq).declare_kind(self.activity)
        column.admit(good, source='batch-1')
        legacy = Quantity(5.0, pq.Hz)  # pending, must not be guessed
        rejected = column.admit(legacy, source='batch-2')
        self.assertFalse(rejected[0].accepted)
        self.assertEqual(len(column), 2)

    def test_wrong_kind_is_rejected_with_source_field(self):
        column = kinds.Column('sample_activity', self.activity)
        frequency = Quantity(7.0, pq.Hz).declare_kind(self.signal)
        admissions = column.admit(frequency, source='batch-3')
        self.assertFalse(admissions[0].accepted)
        self.assertIn('signal_frequency', admissions[0].reason)
        self.assertEqual(admissions[0].source, 'batch-3')

    def test_setitem_legacy_marks_only_target_pending(self):
        readings = Quantity([1.0, 2.0, 3.0], pq.Hz).declare_kind(self.signal)
        readings[1] = Quantity(9.0, pq.Hz)  # legacy, undeclared value
        self.assertEqual(readings.kind.tolist(),
                         [self.signal, kinds.PENDING, self.signal])


class TestRouteVerification(KindTestCase):

    def test_two_routes_same_number_different_kind(self):
        activity_route = Quantity(1.0, '1/s').declare_kind(self.activity)
        signal_route = Quantity(1.0, pq.Hz).declare_kind(self.signal)
        # Numerically and dimensionally identical once scaled...
        self.assertTrue(np.array_equal(
            activity_route.rescale('1/s').magnitude,
            signal_route.rescale('1/s').magnitude
        ))
        # ...but the routes are not the same field.
        self.assertFalse(kinds.same_route(activity_route, signal_route))
        self.assertEqual(activity_route.kind, self.activity)
        self.assertEqual(signal_route.kind, self.signal)

    def test_audit_reports_kind_and_derivation(self):
        counts = (Quantity(60.0, pq.Hz).declare_kind(self.signal)
                  * Quantity(1.0, pq.s))
        kind, derivation = kinds.audit(counts)[0]
        self.assertEqual(kind, self.count)
        self.assertEqual(derivation, 'frequency_times_time')

    def test_kinded_pickle_roundtrip(self):
        readings = Quantity([1.0, 2.0], pq.Hz).declare_kind(self.signal)
        restored = pickle.loads(pickle.dumps(readings))
        self.assertEqual(restored.kind, self.signal)
        np.testing.assert_array_equal(restored._kinds, readings._kinds)


class TestLegacyBehaviour(KindTestCase):

    def test_quantity_without_kind_is_dimensionality_only(self):
        plain = 3 * pq.m
        self.assertIs(plain.kind, kinds.PENDING)
        self.assertIsNone(plain.derivation)
        # Existing dimensionality arithmetic is unchanged.
        velocity = plain / (2 * pq.s)
        self.assertIs(velocity.kind, kinds.PENDING)
        self.assertEqual(velocity.dimensionality, (pq.m / pq.s).dimensionality)

    def test_uncertain_quantity_carries_kind(self):
        uncertain = UncertainQuantity(
            [60.0, 120.0], pq.Hz, [1.0, 2.0]
        ).declare_kind(self.signal)
        self.assertEqual(uncertain[0].kind, self.signal)
        rescaled = uncertain.rescale('1/s')
        self.assertEqual(rescaled.kind, self.signal)
        self.assertQuantityEqual(
            rescaled.uncertainty, [1.0, 2.0] / pq.s
        )

    def test_uncertain_quantity_units_setter(self):
        # Regression: this setter previously called a missing _set_units.
        uncertain = UncertainQuantity(1.0, pq.m, 0.1)
        uncertain.units = pq.ft
        self.assertQuantityEqual(uncertain, 3.280839895 * pq.ft, delta=1e-9)
