#!/usr/bin/env python
# -*- coding: utf8 -*-

import os
import shutil
import unittest
from decimal import Decimal

import agate
import agatedbf  # noqa: F401 registers Table.from_dbf

from agatedbf.dispatch import (
    ColumnSpec,
    DeliveryPlanError,
    DeliveryPlanner,
    RouteSpec,
    greedy_fill_first,
    numeric_requirements,
    numeric_token,
    read_raw_fields,
    read_source_rows,
    token_amount,
    write_dbf,
)


class DomainTests(unittest.TestCase):
    def test_dotless_supplier_keeps_full_domain(self):
        dotless = ColumnSpec('SUPPF', 'N', 6, 2, require_point=False)
        self.assertEqual(dotless.max_amount, Decimal('9999.99'))
        self.assertEqual(dotless.min_amount, Decimal('-9999.99'))

    def test_mandatory_point_shrinks_domain_by_one_byte(self):
        forced = ColumnSpec('POINTS', 'N', 6, 2, require_point=True)
        self.assertEqual(forced.max_amount, Decimal('999.99'))
        self.assertEqual(forced.min_amount, Decimal('-999.99'))

    def test_width_five_scale_zero(self):
        column = ColumnSpec('WIDE0', 'N', 5, 0)
        self.assertEqual(column.max_amount, Decimal('99999'))

    def test_width_five_scale_three_forced_point(self):
        column = ColumnSpec('SCALE3', 'N', 5, 3, require_point=True)
        self.assertEqual(column.max_amount, Decimal('9.999'))

    def test_forced_point_needs_room(self):
        with self.assertRaises(ValueError):
            ColumnSpec('BAD', 'N', 3, 3, require_point=True)


class FootprintTests(unittest.TestCase):
    def setUp(self):
        self.wide0 = ColumnSpec('WIDE0', 'N', 5, 0)
        self.scale3 = ColumnSpec('SCALE3', 'N', 5, 3, require_point=True)
        self.r1 = RouteSpec('R1', 3, 8, 10, 4)
        self.r2 = RouteSpec('R2', 3, 7, 9, 2)
        self.r0 = RouteSpec('R0', 0, 6, 6, 2)

    def test_positive_boundaries_each_occupy_six_bytes_on_native_scale(self):
        self.assertEqual(numeric_requirements(self.wide0, self.r0), (5, 6))
        self.assertEqual(numeric_requirements(self.scale3, self.r1), (4, 6))

    def test_scale_three_encoding_of_integer_column(self):
        digits, length = numeric_requirements(self.wide0, self.r1)
        self.assertEqual((digits, length), (8, 10))
        token = numeric_token(Decimal('99999'), self.wide0, self.r1)
        self.assertEqual(token, '+99999.000')
        self.assertEqual(len(token), 10)

    def test_route_two_precision_and_width_rejects_wide_column(self):
        planner = DeliveryPlanner([self.wide0, self.scale3],
                                  [self.r1, self.r2])
        self.assertIsNone(planner.route_rejection(self.wide0, self.r1))
        reason = planner.route_rejection(self.wide0, self.r2)
        self.assertIn('precision 7', reason)
        self.assertIn('width 9', reason)
        self.assertIsNone(planner.route_rejection(self.scale3, self.r2))

    def test_scale_zero_route_has_no_point(self):
        token = numeric_token(Decimal('99999'), self.wide0, self.r0)
        self.assertEqual(token, '+99999')
        self.assertEqual(len(token), 6)

    def test_small_positive_piece_keeps_leading_zeros(self):
        token = numeric_token(Decimal('0.001'), self.scale3, self.r1)
        self.assertEqual(token, '+0.001')
        self.assertEqual(token_amount(token, 3), Decimal('0.001'))

    def test_negative_and_zero_tokens(self):
        self.assertEqual(
            numeric_token(Decimal('-9.999'), self.scale3, self.r1),
            '-9.999')
        self.assertEqual(
            numeric_token(Decimal('0'), self.scale3, self.r1), '+0.000')

    def test_never_rounds(self):
        finer = ColumnSpec('FINE', 'N', 6, 4, require_point=True)
        with self.assertRaises(DeliveryPlanError):
            numeric_token(Decimal('0.0001'), finer, self.r1)
        planner = DeliveryPlanner([finer], [self.r1])
        self.assertIn('no rounding',
                      planner.route_rejection(finer, self.r1))


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.wide0 = ColumnSpec('WIDE0', 'N', 5, 0)
        self.scale3 = ColumnSpec('SCALE3', 'N', 5, 3, require_point=True)
        self.suppf = ColumnSpec('SUPPF', 'N', 6, 2)
        self.lowsc = ColumnSpec('LOWSC', 'N', 5, 0)
        self.grpa = ColumnSpec('GRPA', 'N', 5, 1)
        self.grpb = ColumnSpec('GRPB', 'N', 5, 1)
        self.code = ColumnSpec('CODE001', 'C', 3)
        self.columns = [self.wide0, self.scale3, self.suppf, self.lowsc,
                        self.grpa, self.grpb, self.code]
        self.r1 = RouteSpec('R1', 3, 8, 10, 5, cost=0, paid=True,
                            declaration_order=1)
        self.r2 = RouteSpec('R2', 3, 7, 9, 2, cost=0, paid=True,
                            declaration_order=2)
        self.r3 = RouteSpec('R3', 3, 8, 10, 8, cost=25, paid=False,
                            declaration_order=3)
        self.routes = [self.r1, self.r2, self.r3]

    def test_full_scenario_uses_paid_routes_only(self):
        planner = DeliveryPlanner(
            self.columns, self.routes,
            colocation_groups=[('GRPA', 'GRPB')])
        assignment = planner.plan()
        self.assertEqual(assignment['R3'], [])
        self.assertEqual(
            sorted(assignment['R1']),
            sorted(['GRPA', 'GRPB', 'WIDE0', 'SCALE3', 'LOWSC']))
        self.assertEqual(
            sorted(assignment['R2']), sorted(['SUPPF', 'CODE001']))

    def test_colocation_group_never_splits(self):
        planner = DeliveryPlanner(
            self.columns, self.routes,
            colocation_groups=[('GRPA', 'GRPB')])
        assignment = planner.plan()
        route_of = {}
        for route_name, names in assignment.items():
            for name in names:
                route_of[name] = route_name
        self.assertEqual(route_of['GRPA'], route_of['GRPB'])

    def test_greedy_first_fill_opens_costly_route_but_search_does_not(self):
        groups = [('GRPA', 'GRPB')]
        greedy = greedy_fill_first(self.columns, self.routes, groups)
        optimal = DeliveryPlanner(self.columns, self.routes, groups).plan()
        self.assertIn('LOWSC', greedy['R3'])
        self.assertEqual(optimal['R3'], [])

    def test_single_text_slot_per_route(self):
        text_a = ColumnSpec('TA', 'C', 2)
        text_b = ColumnSpec('TB', 'C', 2)
        text_c = ColumnSpec('TC', 'C', 2)
        only_route = RouteSpec('R1', 0, 5, 5, 5)
        planner = DeliveryPlanner([text_a, text_b, text_c], [only_route])
        with self.assertRaises(DeliveryPlanError) as caught:
            planner.plan()
        self.assertIn('one text slot', str(caught.exception))
        two_routes = [only_route,
                      RouteSpec('R2', 0, 5, 5, 5, declaration_order=2)]
        assignment = DeliveryPlanner(
            [text_a, text_b], two_routes).plan()
        self.assertEqual(len(assignment['R1']), 1)
        self.assertEqual(len(assignment['R2']), 1)

    def test_column_count_capacity(self):
        numeric = [ColumnSpec('N%d' % i, 'N', 3, 0) for i in range(3)]
        small = RouteSpec('R1', 0, 4, 4, 2)
        with self.assertRaises(DeliveryPlanError):
            DeliveryPlanner(numeric, [small]).plan()

    def test_paid_route_preferred_over_costly_route(self):
        column = ColumnSpec('ONLY', 'N', 4, 0)
        costly_first = RouteSpec('R1', 0, 5, 5, 2, cost=20,
                                 declaration_order=1)
        paid_later = RouteSpec('R2', 0, 5, 5, 2, cost=0, paid=True,
                               declaration_order=2)
        assignment = DeliveryPlanner(
            [column], [costly_first, paid_later]).plan()
        self.assertEqual(assignment['R2'], ['ONLY'])
        self.assertEqual(assignment['R1'], [])

    def test_equal_cost_settled_by_declaration_order(self):
        column = ColumnSpec('ONLY', 'N', 4, 0)
        first = RouteSpec('R1', 0, 5, 5, 2, cost=0, declaration_order=1)
        second = RouteSpec('R2', 0, 5, 5, 2, cost=0, declaration_order=2)
        assignment = DeliveryPlanner(
            [column], [second, first]).plan()
        self.assertEqual(assignment['R1'], ['ONLY'])

    def test_unsatisfiable_diagnosis_names_column_and_constraints(self):
        big = ColumnSpec('BIG', 'N', 8, 0)
        memo = ColumnSpec('MEMO', 'C', 12)
        cramped = RouteSpec('R1', 0, 4, 6, 1)
        planner = DeliveryPlanner(
            [big, memo], [cramped], colocation_groups=[('BIG', 'MEMO')])
        with self.assertRaises(DeliveryPlanError) as caught:
            planner.plan()
        message = str(caught.exception)
        self.assertIn('BIG', message)
        self.assertIn('MEMO', message)
        self.assertIn('precision 4', message)
        self.assertIn('slot width 6', message)
        self.assertIn('column capacity 1', message)

    def test_individually_verifiable_elsewhere(self):
        big = ColumnSpec('BIG', 'N', 8, 0)
        memo = ColumnSpec('MEMO', 'C', 12)
        roomy = RouteSpec('RX', 0, 10, 12, 2)
        planner = DeliveryPlanner([big, memo], [roomy])
        self.assertIsNone(planner.route_rejection(big, roomy))
        self.assertIsNone(planner.route_rejection(memo, roomy))


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.join(os.path.dirname(__file__), '.tmp_dispatch')
        if os.path.exists(self.tmp):
            shutil.rmtree(self.tmp)
        os.makedirs(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def test_write_and_reread_through_agate_dbf(self):
        fields = [
            ('WIDE0', 'N', 6, 0),
            ('SCALE3', 'N', 6, 3),
            ('CODE001', 'C', 3, 0),
        ]
        rows = [
            ('+99999', '+9.999', '001'),
            ('+1', '+0.001', ''),
            (None, None, None),
            ('-99999', '-9.999', '010'),
            ('+0', '+0.000', '000'),
        ]
        target = self.path('sample.dbf')
        write_dbf(target, fields, rows)

        table = agate.Table.from_dbf(target)
        self.assertSequenceEqual(
            table.column_names, ['WIDE0', 'SCALE3', 'CODE001'])
        reread_fields, reread_rows = read_raw_fields(target)
        self.assertEqual(reread_fields, fields)
        self.assertEqual(len(reread_rows), 5)

        _, decoded = read_source_rows(target)
        self.assertEqual(decoded[0]['WIDE0'], Decimal('99999'))
        self.assertEqual(decoded[0]['SCALE3'], Decimal('9.999'))
        self.assertEqual(decoded[0]['CODE001'], '001')
        self.assertEqual(decoded[1]['WIDE0'], Decimal('1'))
        self.assertEqual(decoded[1]['SCALE3'], Decimal('0.001'))
        self.assertEqual(decoded[1]['CODE001'], '')
        self.assertIsNone(decoded[2]['WIDE0'])
        self.assertIsNone(decoded[2]['SCALE3'])
        self.assertEqual(decoded[2]['CODE001'], '')
        self.assertEqual(decoded[3]['WIDE0'], Decimal('-99999'))
        self.assertEqual(decoded[4]['WIDE0'], Decimal('0'))
        self.assertEqual(decoded[4]['SCALE3'], Decimal('0.000'))
        self.assertEqual(decoded[4]['CODE001'], '000')

    def test_boundary_tokens_round_trip_for_every_manifest_column(self):
        route = RouteSpec('R1', 3, 8, 10, 8)
        specs = [
            ColumnSpec('WIDE0', 'N', 5, 0),
            ColumnSpec('SCALE3', 'N', 5, 3, require_point=True),
            ColumnSpec('SUPPF', 'N', 6, 2),
        ]
        for spec in specs:
            low = numeric_token(spec.min_amount, spec, route)
            high = numeric_token(spec.max_amount, spec, route)
            step = Decimal(1).scaleb(-spec.scale)
            beyond = numeric_token(spec.max_amount + step, spec, route)
            self.assertGreater(len(beyond), len(high))
            target = self.path('probe_%s.dbf' % spec.name)
            write_dbf(target,
                      [('LO', 'N', len(low), route.scale),
                       ('HI', 'N', len(high), route.scale)],
                      [(low, high)])
            _, raw = read_raw_fields(target)
            lo_back = token_amount(raw[0][0].decode('ascii').strip(),
                                   route.scale)
            hi_back = token_amount(raw[0][1].decode('ascii').strip(),
                                   route.scale)
            self.assertEqual(lo_back, spec.min_amount)
            self.assertEqual(hi_back, spec.max_amount)

    def test_overflow_refused_by_writer(self):
        target = self.path('overflow.dbf')
        with self.assertRaises(DeliveryPlanError):
            write_dbf(target, [('N', 'N', 3, 0)], [('+9999',)])

    def test_deliverable_scenario_rereads_exact_amounts(self):
        wide0 = ColumnSpec('WIDE0', 'N', 5, 0)
        scale3 = ColumnSpec('SCALE3', 'N', 5, 3, require_point=True)
        code = ColumnSpec('CODE001', 'C', 3)
        route = RouteSpec('R1', 3, 8, 10, 4)
        source_fields = [
            ('WIDE0', 'N', 6, 0), ('SCALE3', 'N', 6, 3),
            ('CODE001', 'C', 3, 0),
        ]
        source_rows = [
            ('+99999', '+9.999', '001'),
            (None, '+0.001', ''),
            ('+0', '+0.000', '000'),
        ]
        source = self.path('source.dbf')
        write_dbf(source, source_fields, source_rows)
        _, decoded = read_source_rows(source)

        fields = [
            ('WIDE0', 'N', 10, 3), ('SCALE3', 'N', 6, 3),
            ('CODE001', 'C', 3, 0),
        ]
        encoded_rows = []
        for row in decoded:
            encoded_rows.append((
                numeric_token(row['WIDE0'], wide0, route),
                numeric_token(row['SCALE3'], scale3, route),
                row['CODE001'],
            ))
        deliverable = self.path('route_R1.dbf')
        write_dbf(deliverable, fields, encoded_rows)

        _, back = read_source_rows(deliverable)
        self.assertEqual(back[0]['WIDE0'], Decimal('99999.000'))
        self.assertEqual(back[0]['SCALE3'], Decimal('9.999'))
        self.assertEqual(back[0]['CODE001'], '001')
        self.assertIsNone(back[1]['WIDE0'])
        self.assertEqual(back[1]['SCALE3'], Decimal('0.001'))
        self.assertEqual(back[1]['CODE001'], '')
        self.assertEqual(back[2]['WIDE0'], Decimal('0.000'))
        self.assertEqual(back[2]['CODE001'], '000')


if __name__ == '__main__':
    unittest.main()
