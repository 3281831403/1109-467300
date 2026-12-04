#!/usr/bin/env python
# -*- coding: utf8 -*-

"""
End-to-end delivery planning work order.

Flow:
  1. A signed manifest describes the source N/C columns (byte width, scale,
     mandatory decimal point).
  2. A real DBF holding the current period is written and read back through
     agate-dbf so planning starts from genuine DBF field descriptors.
  3. DeliveryPlanner assigns colocation units to routes without rounding any
     value; paid routes are reused first and ties follow declaration order.
  4. Route deliverable DBFs are produced and read back through agate-dbf to
     prove every amount survives the round trip exactly, with missing items
     staying empty and true zeros staying zero.
  5. Domain boundaries reachable with the approved writing (not the values
     seen this week) are probed per column, including an unsatisfiable work
     order whose diagnosis names the shared constraint and column.
"""

import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import agate
import agatedbf  # noqa: F401 registers Table.from_dbf

from agatedbf.dispatch import (
    ColumnSpec,
    DeliveryPlanError,
    DeliveryPlanner,
    RouteSpec,
    greedy_fill_first,
    load_source_columns,
    numeric_requirements,
    numeric_token,
    read_raw_fields,
    read_source_rows,
    token_amount,
    write_dbf,
)

BUILD = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'build'))


def section(title):
    print('\n=== %s ===' % title)


def main():
    os.makedirs(BUILD, exist_ok=True)

    # --- Signed manifest -------------------------------------------------
    wide0 = ColumnSpec('WIDE0', 'N', 5, 0, require_point=False)
    scale3 = ColumnSpec('SCALE3', 'N', 5, 3, require_point=True)
    supplier_f = ColumnSpec('SUPPF', 'N', 6, 2, require_point=False)
    low_scale = ColumnSpec('LOWSC', 'N', 5, 0, require_point=False)
    group_a = ColumnSpec('GRPA', 'N', 5, 1, require_point=False)
    group_b = ColumnSpec('GRPB', 'N', 5, 1, require_point=False)
    code = ColumnSpec('CODE001', 'C', 3)
    columns = [wide0, scale3, supplier_f, low_scale,
               group_a, group_b, code]

    section('Approved numeric domains (full manifest domain, no rounding)')
    point_forced = ColumnSpec('POINTS', 'N', 6, 2, require_point=True)
    print('SUPPF N(6,2) dotless allowed : %s .. %s'
          % (supplier_f.min_amount, supplier_f.max_amount))
    print('POINTS N(6,2) point mandatory: %s .. %s'
          % (point_forced.min_amount, point_forced.max_amount))
    print('WIDE0 N(5,0)                 : %s .. %s'
          % (wide0.min_amount, wide0.max_amount))
    print('SCALE3 N(5,3) point mandatory: %s .. %s'
          % (scale3.min_amount, scale3.max_amount))

    # --- Routes ----------------------------------------------------------
    route1 = RouteSpec('R1', scale=3, precision=8, slot_width=10,
                       max_columns=5, cost=0, paid=True, declaration_order=1)
    route2 = RouteSpec('R2', scale=3, precision=7, slot_width=9,
                       max_columns=2, cost=0, paid=True, declaration_order=2)
    route3 = RouteSpec('R3', scale=3, precision=8, slot_width=10,
                       max_columns=8, cost=25, paid=False,
                       declaration_order=3)
    routes = [route1, route2, route3]

    section('Positive boundary footprint per route')
    for column in (wide0, scale3):
        for route in (route1, route2):
            digits, length = numeric_requirements(column, route)
            verdict = ('FITS' if digits <= route.precision
                       and length <= route.slot_width else 'REJECTED')
            print('%s on %s: %d digits, %d bytes vs precision %d / width '
                  '%d -> %s' % (column.name, route.name, digits, length,
                                route.precision, route.slot_width, verdict))
    dotted = numeric_token(Decimal('99999'), wide0, route1)
    print('99999 shipped at scale 3 as %r: %d bytes, precision 8 / width '
          '10 required' % (dotted, len(dotted)))
    scale3_token = numeric_token(scale3.max_amount, scale3, route1)
    print('SCALE3 boundary token %r: %d bytes (mandatory point)'
          % (scale3_token, len(scale3_token)))

    # --- Current period in a real DBF, read via agate-dbf ---------------
    source_fields = [
        ('WIDE0', 'N', 6, 0), ('SCALE3', 'N', 6, 3), ('SUPPF', 'N', 8, 2),
        ('LOWSC', 'N', 6, 0),
        ('GRPA', 'N', 7, 1), ('GRPB', 'N', 7, 1), ('CODE001', 'C', 3, 0),
    ]
    source_rows = [
        ('+99999', '+9.999', '+9999.99', '+12345', '+123.4', '+123.4', '001'),
        ('+1', '+0.001', '+0.01', '+1', '+0.1', None, ''),
        (None, None, None, None, None, None, None),
        ('-99999', '-9.999', '-9999.99', '-12345', '-123.4', '-123.4', '010'),
        ('+0', '+0.000', '+0.00', '+0', '+0.0', '+0.0', '000'),
    ]
    source_path = os.path.join(BUILD, 'source.dbf')
    write_dbf(source_path, source_fields, source_rows)
    table, descriptors = load_source_columns(source_path)
    _, decoded_rows = read_source_rows(source_path)
    section('Real DBF columns read through agate-dbf')
    for name, kind, length, dec in descriptors:
        print('%-8s type=%s width=%d scale=%d' % (name, kind, length, dec))
    print('current rows: %d; columns: %s'
          % (len(table.rows), ', '.join(table.column_names)))
    print('exact decode keeps C text: CODE001 row0=%r row1=%r (empty text '
          'is %r, never numeric 1)'
          % (decoded_rows[0]['CODE001'], decoded_rows[1]['CODE001'],
             decoded_rows[1]['CODE001']))

    def value_at(row_index, name):
        return decoded_rows[row_index][name]

    # --- Planning --------------------------------------------------------
    planner = DeliveryPlanner(
        columns, routes, colocation_groups=[('GRPA', 'GRPB')])
    assignment = planner.plan()
    greedy = greedy_fill_first(columns, routes, [('GRPA', 'GRPB')])
    section('Delivery plans')
    for route in routes:
        print('%-2s paid=%-5s cost=%-3s backtracking -> %-45s greedy -> %s'
              % (route.name, route.paid, route.cost,
                 assignment[route.name] or '(empty)',
                 greedy[route.name] or '(empty)'))
    greedy_routes = [name for name in greedy if greedy[name]]
    optimal_routes = [name for name in assignment if assignment[name]]
    print('greedy opens costly route: %s; exhaustive plan keeps paid-only: '
          '%s' % (greedy_routes, optimal_routes))
    assert 'R3' not in optimal_routes
    assert 'R3' in greedy_routes

    # --- Build route deliverables and read them back ---------------------
    section('Produce deliverable slots and verify by re-reading')
    spec_by_name = {column.name: column for column in columns}
    for route in routes:
        names = assignment[route.name]
        if not names:
            continue
        fields = []
        for name in names:
            spec = spec_by_name[name]
            if spec.kind == 'C':
                fields.append((name, 'C', spec.width, 0))
            else:
                longest = max(len(numeric_token(value_at(row, name), spec, route)
                                  or '')
                              for row in range(len(table.rows)))
                fields.append((name, 'N', max(longest, 1), route.scale))
        rows = []
        for row_index in range(len(table.rows)):
            encoded = []
            for name in names:
                spec = spec_by_name[name]
                value = value_at(row_index, name)
                if spec.kind == 'C':
                    encoded.append(None if value is None else value)
                else:
                    encoded.append(numeric_token(value, spec, route))
            rows.append(encoded)
        deliverable = os.path.join(BUILD, 'route_%s.dbf' % route.name)
        write_dbf(deliverable, fields, rows)

        reread = agate.Table.from_dbf(deliverable)
        raw_fields, raw_records = read_raw_fields(deliverable)
        print('\n%s -> %s' % (route.name, deliverable))
        print('  (agate-dbf infers its own column types; the authority for '
              'C text is the exact slot decode shown per row)')
        for field in raw_fields:
            print('  slot %-8s type=%s width=%d scale=%d' % field)
        for row_index, raw_row in enumerate(raw_records):
            for (name, kind, length, dec), raw in zip(raw_fields, raw_row):
                spec = spec_by_name[name]
                expected = value_at(row_index, name)
                if kind == 'C':
                    actual = raw.rstrip(b' \x00').decode('ascii')
                    assert actual == (expected or ''), (name, actual, expected)
                    print('  row%d %-8s text %r preserved'
                          % (row_index, name, actual))
                else:
                    token = raw.decode('ascii').strip()
                    actual = token_amount(token, route.scale) if token else None
                    assert (expected is None) == (actual is None), \
                        (name, 'missing/zero conflated')
                    if expected is not None:
                        assert actual == expected, (name, actual, expected)
                    print('  row%d %-8s token %-11r -> %s (source %s)'
                          % (row_index, name, token or '(empty)',
                             actual, expected))
        print('  agate-dbf reread: %s'
              % ', '.join('%s:%s' % (column.name,
                                     type(column.data_type).__name__)
                          for column in reread.columns))

    # --- Boundary probes with the approved writing -----------------------
    section('Boundary probes: full approved domain, not this week\'s values')
    for spec in columns:
        if spec.kind != 'N':
            continue
        probe_route = next(
            route for route in routes
            if planner.route_rejection(spec, route) is None)
        low = numeric_token(spec.min_amount, spec, probe_route)
        high = numeric_token(spec.max_amount, spec, probe_route)
        step = Decimal(1).scaleb(-spec.scale)
        beyond = numeric_token(spec.max_amount + step, spec, probe_route)
        assert len(beyond) > len(high), 'overflow must need another byte'
        probe_path = os.path.join(BUILD, 'probe_%s.dbf' % spec.name)
        write_dbf(probe_path,
                  [('LO', 'N', len(low), probe_route.scale),
                   ('HI', 'N', len(high), probe_route.scale)],
                  [(low, high)])
        _, probe_raw = read_raw_fields(probe_path)
        lo_back = token_amount(probe_raw[0][0].decode('ascii').strip(),
                               probe_route.scale)
        hi_back = token_amount(probe_raw[0][1].decode('ascii').strip(),
                               probe_route.scale)
        assert lo_back == spec.min_amount and hi_back == spec.max_amount
        print('%-7s native domain %s .. %s reread exactly on %s (route '
              'scale %d); next step %r needs %d bytes > field width %d'
              % (spec.name, spec.min_amount, spec.max_amount,
                 probe_route.name, probe_route.scale, beyond,
                 len(beyond), len(high)))

    # --- Unsatisfiable work order ----------------------------------------
    section('Unsatisfiable work order diagnosis')
    cramped = RouteSpec('R1', scale=0, precision=4, slot_width=6,
                        max_columns=1, cost=0, paid=True, declaration_order=1)
    big = ColumnSpec('BIG', 'N', 8, 0, require_point=False)
    memo = ColumnSpec('MEMO', 'C', 12)
    bad_planner = DeliveryPlanner(
        [big, memo], [cramped], colocation_groups=[('BIG', 'MEMO')])
    try:
        bad_planner.plan()
    except DeliveryPlanError as error:
        print(error)
    roomy = RouteSpec('RX', scale=0, precision=10, slot_width=12,
                      max_columns=2, cost=0, declaration_order=1)
    print('\nThe same columns are individually verifiable on a roomy route:')
    for spec in (big, memo):
        reason = bad_planner.route_rejection(spec, roomy)
        print('  %-5s alone on RX: %s'
              % (spec.name, reason if reason else 'fits'))


if __name__ == '__main__':
    main()
