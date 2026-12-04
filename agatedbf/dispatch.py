#!/usr/bin/env python
# -*- coding: utf8 -*-

"""
Delivery planning on top of the DBF columns read by agate-dbf.

The legacy billing machine accepts, per delivery route, one fixed decimal
scale and one signed ASCII text slot.  Source columns are described by a
signed manifest: N columns carry their original byte width, scale and whether
the decimal point may be omitted; C columns stay plain text.  Numeric values
are never rounded, so every capacity decision is made against the full domain
approved by the manifest rather than the values observed in the current
period.
"""

import struct
from decimal import Decimal

import agate

from dbfread import DBF


class DeliveryPlanError(Exception):
    """Raised when no route assignment can satisfy the manifest."""


class ColumnSpec(object):
    """One source column as signed for in the manifest."""

    def __init__(self, name, kind, width, scale=0, require_point=False):
        if kind not in ('N', 'C'):
            raise ValueError('unsupported column kind: %r' % kind)
        if width <= 0:
            raise ValueError('width must be positive: %r' % name)
        if kind == 'N':
            if scale < 0 or scale > width:
                raise ValueError('invalid scale for %r' % name)
            if require_point and width - scale < 2:
                raise ValueError(
                    'mandatory decimal point does not fit in %r' % name)
        self.name = name
        self.kind = kind
        self.width = width
        self.scale = scale
        self.require_point = require_point

    def __repr__(self):
        return 'ColumnSpec(%r, %r, %d, %d, %r)' % (
            self.name, self.kind, self.width, self.scale, self.require_point)

    @property
    def max_amount(self):
        """Largest amount representable with the approved writing."""
        if self.kind == 'C':
            raise ValueError('text columns have no numeric domain')
        if self.require_point:
            integer_digits = self.width - self.scale - 1
            scaled_max = 10 ** (integer_digits + self.scale) - 1
        else:
            # A dotless writing keeps every byte for significant digits, so
            # e.g. N(6,2) really reaches 9999.99 rather than 999.99.
            scaled_max = 10 ** self.width - 1
        return Decimal(scaled_max).scaleb(-self.scale)

    @property
    def min_amount(self):
        return -self.max_amount


class RouteSpec(object):
    """One delivery route with its machine capacities."""

    def __init__(self, name, scale, precision, slot_width, max_columns,
                 cost=0, paid=False, declaration_order=0):
        self.name = name
        self.scale = scale
        self.precision = precision
        self.slot_width = slot_width
        self.max_columns = max_columns
        self.cost = Decimal(cost)
        self.paid = paid
        self.declaration_order = declaration_order

    def __repr__(self):
        return 'RouteSpec(%r, scale=%d, precision=%d, width=%d)' % (
            self.name, self.scale, self.precision, self.slot_width)


def numeric_requirements(column, route):
    """
    Return (digit_count, byte_length) for the positive domain boundary of an
    N column written on a route.  A scale-bearing route always emits the
    decimal point (e.g. +99999.000); a scale-0 route writes sign and digits
    only (e.g. +99999).
    """
    if column.kind != 'N':
        raise ValueError('%r is not numeric' % column.name)
    if route.scale < column.scale:
        raise ValueError(
            'route %r scale %d would round column %r of scale %d' % (
                route.name, route.scale, column.name, column.scale))
    pad = route.scale - column.scale
    if column.require_point:
        # One original byte is spent on the mandatory point.
        digits = column.width - 1 + pad
    else:
        # Dotless writing keeps every original byte significant; the scale
        # padding only adds trailing decimal digits.
        digits = column.width + pad
    length = 1 + digits + (1 if route.scale > 0 else 0)
    return digits, length


def numeric_token(value, column, route):
    """
    Encode an exact Decimal value as signed ASCII at the route scale.

    Routes with a positive scale always carry the decimal point; scale-0
    routes carry none.  The column's own point permission only governs its
    approved domain (see ColumnSpec.max_amount), never rounding here.
    """
    if value is None:
        return None
    if not isinstance(value, Decimal):
        value = Decimal(value)
    if route.scale < column.scale:
        raise DeliveryPlanError(
            'column %r cannot keep scale %d on route %r of scale %d' % (
                column.name, column.scale, route.name, route.scale))
    scaled = value.scaleb(route.scale)
    if scaled != scaled.to_integral_value():
        raise DeliveryPlanError(
            'value %s would be rounded for column %r on route %r' % (
                value, column.name, route.name))
    scaled = int(scaled)
    sign = '+' if scaled >= 0 else '-'
    body = str(abs(scaled))
    if route.scale == 0:
        return sign + body
    whole = body[:-route.scale] or '0'
    fraction = body[-route.scale:].rjust(route.scale, '0')
    return '%s%s.%s' % (sign, whole, fraction)


def token_amount(token, route_scale):
    """Decode a signed ASCII token back to its exact Decimal amount."""
    if token is None:
        return None
    token = token.strip()
    if not token:
        return None
    if '.' in token:
        return Decimal(token)
    return Decimal(token).scaleb(-route_scale)


class DeliveryPlanner(object):
    """
    Assign colocation units to routes by exhaustive backtracking.

    Routes carry at most one text column (the single text slot) and obey
    column-count, numeric precision and slot-width limits.  Paid routes have
    zero marginal cost; equal-cost plans are settled by declaration order.
    """

    def __init__(self, columns, routes, colocation_groups=None):
        self.columns = {column.name: column for column in columns}
        self.routes = list(routes)
        self.groups = self._build_groups(colocation_groups or [])
        self._rejection_cache = {}

    def _build_groups(self, colocation_groups):
        grouped = set()
        units = []
        for group in colocation_groups:
            members = tuple(self.columns[name] for name in group)
            for member in members:
                if member.name in grouped:
                    raise ValueError(
                        'column %r appears in two colocation groups'
                        % member.name)
                grouped.add(member.name)
            units.append(members)
        for column in self.columns.values():
            if column.name not in grouped:
                units.append((column,))
        return units

    def route_rejection(self, column, route):
        """Return a human-readable reason, or None when the column fits."""
        key = (column.name, route.name)
        if key in self._rejection_cache:
            return self._rejection_cache[key]
        reason = None
        if column.kind == 'C':
            if column.width > route.slot_width:
                reason = ('text width %d exceeds route slot width %d'
                          % (column.width, route.slot_width))
        else:
            if route.scale < column.scale:
                reason = ('route scale %d < column scale %d (no rounding)'
                          % (route.scale, column.scale))
            else:
                digits, length = numeric_requirements(column, route)
                if digits > route.precision or length > route.slot_width:
                    reason = (
                        'boundary needs %d digits / %d bytes, route offers '
                        'precision %d / width %d' % (
                            digits, length, route.precision,
                            route.slot_width))
        self._rejection_cache[key] = reason
        return reason

    def _can_place(self, unit, route, used_counts, used_text):
        if used_counts[route.name] + len(unit) > route.max_columns:
            return False
        text_members = [c for c in unit if c.kind == 'C']
        if len(text_members) > 1 or (
                text_members and used_text[route.name]):
            return False
        for column in unit:
            if self.route_rejection(column, route) is not None:
                return False
        return True

    def plan(self):
        """Return the cheapest feasible assignment: {route_name: [columns]}."""
        routes = sorted(
            self.routes,
            key=lambda r: (r.cost, r.declaration_order, r.name))
        used_counts = {r.name: 0 for r in routes}
        used_text = {r.name: False for r in routes}
        best = []
        self._search(0, routes, used_counts, used_text, [], best)
        if not best:
            raise DeliveryPlanError(self._diagnose(routes))
        assignment = {}
        for unit, route in best[0][2]:
            assignment.setdefault(route.name, []).extend(
                column.name for column in unit)
        for route in self.routes:
            assignment.setdefault(route.name, [])
        return assignment

    def _search(self, index, routes, counts, text_slot, chosen, best):
        if index == len(self.groups):
            used = {route for _, route in chosen}
            cost = sum((route.cost for route in used), Decimal(0))
            order = tuple(sorted(route.declaration_order for route in used))
            candidate = (cost, order, list(chosen))
            if not best or candidate[:2] < best[0][:2]:
                best[:] = [candidate]
            return
        unit = self.groups[index]
        for route in routes:
            if not self._can_place(unit, route, counts, text_slot):
                continue
            counts[route.name] += len(unit)
            if any(c.kind == 'C' for c in unit):
                text_slot[route.name] = True
            chosen.append((unit, route))
            self._search(index + 1, routes, counts, text_slot, chosen, best)
            chosen.pop()
            counts[route.name] -= len(unit)
            if any(c.kind == 'C' for c in unit):
                text_slot[route.name] = False

    def _diagnose(self, routes):
        text_columns = [c for c in self.columns.values() if c.kind == 'C']
        lines = ['no feasible delivery plan; shared constraints and the '
                 'columns that violate them:']
        if len(text_columns) > len(routes):
            lines.append('  shared: each route accepts exactly one text '
                         'slot; %d text columns compete for %d route(s)'
                         % (len(text_columns), len(routes)))
        for unit in self.groups:
            if len(unit) > 1:
                lines.append('  shared: colocation group (%s) must stay on '
                             'one route'
                             % ', '.join(column.name for column in unit))
        for unit in self.groups:
            header = ', '.join(column.name for column in unit)
            lines.append('  column(s) %s:' % header)
            for route in routes:
                reasons = []
                if counts_over_limit(unit, route):
                    reasons.append('unit of %d exceeds column capacity %d'
                                   % (len(unit), route.max_columns))
                text_members = [c for c in unit if c.kind == 'C']
                if len(text_members) > 1:
                    reasons.append('unit has %d text columns but the route '
                                   'has a single text slot'
                                   % len(text_members))
                for column in unit:
                    reason = self.route_rejection(column, route)
                    if reason is not None:
                        reasons.append('%s: %s' % (column.name, reason))
                if reasons:
                    lines.append('    route %s -> %s' % (
                        route.name, '; '.join(reasons)))
                else:
                    lines.append('    route %s -> fits alone (watch shared '
                                 'slot/capacity contention)' % route.name)
        return '\n'.join(lines)


def counts_over_limit(unit, route):
    return len(unit) > route.max_columns


def greedy_fill_first(columns, routes, colocation_groups=None):
    """
    Naive reference: fill routes in declaration order until the first unit
    no longer fits, then open the next route.  Used to demonstrate why the
    backtracking planner exists: it can push a colocation group onto a
    costly route that an exhaustive plan avoids.
    """
    planner = DeliveryPlanner(columns, routes, colocation_groups)
    counts = {route.name: 0 for route in routes}
    text_slot = {route.name: False for route in routes}
    assignment = {route.name: [] for route in routes}
    ordered = sorted(routes, key=lambda route: route.declaration_order)
    for unit in planner.groups:
        for route in ordered:
            if planner._can_place(unit, route, counts, text_slot):
                counts[route.name] += len(unit)
                if any(column.kind == 'C' for column in unit):
                    text_slot[route.name] = True
                assignment[route.name].extend(
                    column.name for column in unit)
                break
        else:
            raise DeliveryPlanError('greedy fill cannot place %s'
                                    % [column.name for column in unit])
    return assignment


# ---------------------------------------------------------------------------
# dBase III writing (no third-party writer is available in this environment)
# ---------------------------------------------------------------------------

def write_dbf(path, fields, rows):
    """
    Write a dBase III file.

    fields: (name, kind, length, decimal_count); rows: sequences whose items
    are already-encoded ASCII strings, or None for an empty slot.
    """
    record_count = len(rows)
    header_length = 32 + 32 * len(fields) + 1
    record_length = 1 + sum(field[2] for field in fields)
    header = bytearray()
    header.append(0x03)
    header += bytes([126, 12, 5])
    header += struct.pack('<L', record_count)
    header += struct.pack('<HH', header_length, record_length)
    header += b'\x00' * 20
    for name, kind, length, decimal_count in fields:
        if len(name) > 10:
            raise DeliveryPlanError(
                'DBF field names must be at most 10 bytes: %r' % name)
        if length > 255 or length <= 0:
            raise DeliveryPlanError(
                'field %r width %d is outside the 1..255 DBF range'
                % (name, length))
        descriptor = name.encode('ascii').ljust(11, b'\x00')
        descriptor += kind.encode('ascii')
        descriptor += b'\x00' * 4
        descriptor += bytes([length, decimal_count])
        descriptor += b'\x00' * 14
        header += descriptor
    header.append(0x0D)

    body = bytearray()
    for row in rows:
        body.append(0x20)
        for (name, kind, length, decimal_count), value in zip(fields, row):
            if value is None:
                body += b' ' * length
                continue
            data = value.encode('ascii')
            if len(data) > length:
                raise DeliveryPlanError(
                    'value %r overflows field %r (width %d)' % (
                        value, name, length))
            if kind == 'N':
                body += data.rjust(length, b' ')
            else:
                body += data.ljust(length, b' ')
    body.append(0x1A)
    with open(path, 'wb') as handle:
        handle.write(bytes(header) + bytes(body))


def read_raw_fields(path):
    """
    Read field descriptors and raw per-record slot bytes from a DBF file.
    Returns (fields, records) where fields are (name, kind, length, dec).
    """
    with open(path, 'rb') as handle:
        data = handle.read()
    header_length, record_length = struct.unpack('<HH', data[8:12])
    record_count = struct.unpack('<L', data[4:8])[0]
    fields = []
    offset = 32
    while data[offset] != 0x0D:
        chunk = data[offset:offset + 32]
        name = chunk[:11].rstrip(b'\x00').decode('ascii')
        kind = chunk[11:12].decode('ascii')
        length = chunk[16]
        decimal_count = chunk[17]
        fields.append((name, kind, length, decimal_count))
        offset += 32
    records = []
    start = header_length
    for index in range(record_count):
        record = data[start + index * record_length:
                      start + (index + 1) * record_length]
        cursor = 1
        raw_row = []
        for name, kind, length, decimal_count in fields:
            raw_row.append(record[cursor:cursor + length])
            cursor += length
        records.append(raw_row)
    return fields, records


def read_source_rows(path):
    """
    Decode every slot of a DBF without agate's numeric type inference, so C
    columns keep their exact text ('001' stays '001') and N columns become
    exact Decimals rather than floats.  Empty N slots are None; empty C
    slots are the empty string, which keeps missing items distinct from
    true zeros.
    """
    fields, raw_records = read_raw_fields(path)
    rows = []
    for raw_row in raw_records:
        row = {}
        for (name, kind, length, decimal_count), raw in zip(fields, raw_row):
            text = raw.decode('ascii')
            if kind == 'C':
                row[name] = text.rstrip(' \x00')
            else:
                token = text.strip()
                if not token:
                    row[name] = None
                elif '.' in token:
                    row[name] = Decimal(token)
                else:
                    row[name] = Decimal(token).scaleb(-decimal_count)
        rows.append(row)
    return fields, rows


def load_source_columns(path):
    """
    Read a real DBF through agate-dbf and return ColumnSpec-like metadata
    straight from the field descriptors, plus the agate table.
    """
    table = agate.Table.from_dbf(path)
    dbf = DBF(path, load=True)
    descriptors = []
    for field in dbf.fields:
        descriptors.append((
            field.name, field.type, field.length, field.decimal_count))
    return table, descriptors
