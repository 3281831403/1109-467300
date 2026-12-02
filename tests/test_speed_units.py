#!/usr/bin/env python
"""Tests for evidence-aware speed unit handling (GSB1109-PERSONAL-59384).

Builds an in-memory FIT file containing the exact report scenario:

* standard record ``speed`` = 2 m/s (scale 1000, raw 2000);
* developer field ``left_speed`` = 2 documented as already ``km/h``;
* developer array field ``sampled_speed`` = ``(0, invalid, 2)`` stored as m/s;
* a unit-less speed-like field ``mystery_speed`` with no source unit;
* a lookalike ``wheel_speed`` registered as ``rpm`` (another measurement).
"""

import os
import struct
import unittest

from fitparse import FitFile, StandardUnitsDataProcessor
from fitparse.processors import FitFileDataProcessor
from fitparse.records import Crc, BASE_TYPES
from fitparse.units import (
    MPS_TO_KMH_FACTOR,
    SPEED_CONVERTED,
    SPEED_ALREADY_KMH,
    SPEED_UNIT_UNVERIFIED,
    SPEED_OTHER_UNIT,
    SpeedUnitRegistry,
    normalize_speed_unit,
    speed_to_kmh,
)


def base_type(name):
    return next(bt for bt in BASE_TYPES.values() if bt.name == name)


class FitBuilder:
    """Minimal FIT stream builder supporting standard + developer fields."""

    def __init__(self):
        self.chunks = []
        self.local_defs = {}

    @staticmethod
    def _crc(data):
        return struct.pack('<H', Crc.calculate(data))

    def definition(self, local_num, global_num, fields, dev_fields=None):
        # fields: iterable of (def_num, base_type_name, size)
        header = 0x40 | (0x20 if dev_fields else 0) | local_num
        out = bytes([header, 0x00, 0x00])  # reserved + little-endian arch
        out += struct.pack('<HB', global_num, len(fields))
        for def_num, bt_name, size in fields:
            out += struct.pack('<3B', def_num, size, base_type(bt_name).identifier)
        if dev_fields:
            out += bytes([len(dev_fields)])
            for def_num, size, dev_data_index in dev_fields:
                out += struct.pack('<3B', def_num, size, dev_data_index)
        self.chunks.append(out)
        self.local_defs[local_num] = (fields, dev_fields or [])

    def data(self, local_num, values, dev_values=None):
        fields, dev_fields = self.local_defs[local_num]
        has_dev = bool(dev_fields)
        out = bytes([(0x20 if has_dev else 0) | local_num])

        for (def_num, bt_name, size), value in zip(fields, values):
            bt = base_type(bt_name)
            if isinstance(value, (tuple, list)):
                out += struct.pack('<' + str(len(value)) + bt.fmt, *value)
            elif bt_name == 'string':
                raw = value if isinstance(value, bytes) else value.encode('utf-8')
                if not raw.endswith(b'\x00'):
                    raw += b'\x00'
                out += raw
            else:
                out += struct.pack('<' + bt.fmt, value)

        for (def_num, size, dev_data_index), (bt_name, value) in zip(
                dev_fields, dev_values or []):
            bt = base_type(bt_name)
            if isinstance(value, (tuple, list)):
                out += struct.pack('<' + str(len(value)) + bt.fmt, *value)
            else:
                out += struct.pack('<' + bt.fmt, value)
        self.chunks.append(out)

    def build(self):
        body = b''.join(self.chunks)
        header = struct.pack('<2BHI4s', 14, 16, 152, len(body), b'.FIT')
        return header + self._crc(header) + body + self._crc(body)


def build_scenario_fit():
    builder = FitBuilder()

    # local 0: developer_data_id (global message 207)
    builder.definition(0, 207, [
        (1, 'byte', 16),       # application_id
        (3, 'uint8', 1),        # developer_data_index
    ])
    builder.data(0, [
        (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16),
        0,
    ])

    # local 1: field_description (global message 206), reused for each dev field
    def field_description(field_def_num, base_type_id, name, units=None):
        name_bytes = name.encode('utf-8') + b'\x00'
        fields = [
            (0, 'uint8', 1),          # developer_data_index
            (1, 'uint8', 1),          # field_definition_number
            (2, 'uint8', 1),          # fit_base_type_id (raw identifier)
            (3, 'string', len(name_bytes)),  # field_name
        ]
        values = [0, field_def_num, base_type_id, name_bytes]
        if units is not None:
            units_bytes = units.encode('utf-8') + b'\x00'
            fields.append((8, 'string', len(units_bytes)))  # units
            values.append(units_bytes)
        builder.definition(1, 206, fields)
        builder.data(1, values)

    field_description(10, 0x84, 'left_speed', 'km/h')
    field_description(11, 0x02, 'sampled_speed', 'm/s')
    field_description(12, 0x84, 'mystery_speed', None)
    field_description(13, 0x84, 'wheel_speed', 'rpm')

    # local 2: record (global message 20) with standard speed + dev fields
    builder.definition(2, 20, [
        (6, 'uint16', 2),          # record.speed: scale 1000, units m/s
    ], dev_fields=[
        (10, 2, 0),                # left_speed: uint16 scalar
        (11, 3, 0),                # sampled_speed: uint8[3]
        (12, 2, 0),                # mystery_speed: uint16 scalar
        (13, 2, 0),                # wheel_speed: uint16 scalar
    ])
    builder.data(2, [2000], dev_values=[
        ('uint16', 2),
        ('uint8', (0, 0xFF, 2)),   # 0xFF is the exact uint8 invalid/missing
        ('uint16', 5),
        ('uint16', 80),
    ])
    return builder.build()


def parse_scenario(processor=None, data=None):
    fit = FitFile(data if data is not None else build_scenario_fit(),
                  data_processor=processor or StandardUnitsDataProcessor())
    fit.parse()
    record = next(m for m in fit.messages if m.name == 'record')
    return fit, record


class SpeedUnitScenarioTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = build_scenario_fit()

    def test_standard_speed_converted_mps_to_kmh(self):
        _, record = parse_scenario(data=self.data)
        self.assertAlmostEqual(record.get_value('speed'), 2 * MPS_TO_KMH_FACTOR)
        speed = record.get('speed')
        self.assertEqual(speed.units, 'km/h')
        self.assertTrue(speed.unit_transformed)

    def test_archived_kmh_developer_field_passthrough(self):
        _, record = parse_scenario(data=self.data)
        left = record.get('left_speed')
        self.assertEqual(left.value, 2)
        self.assertEqual(left.units, 'km/h')
        self.assertFalse(left.unit_transformed)
        audit = left.unit_audit
        self.assertEqual(audit.status, SPEED_ALREADY_KMH)
        self.assertFalse(audit.transformed)
        self.assertIsNone(audit.factor)
        self.assertEqual(audit.source_units, 'km/h')
        self.assertEqual(audit.evidence, 'field_units')

    def test_mps_array_converted_with_missing_element_preserved(self):
        _, record = parse_scenario(data=self.data)
        sampled = record.get('sampled_speed')
        self.assertEqual(sampled.units, 'km/h')
        value = sampled.value
        self.assertEqual(len(value), 3)
        self.assertEqual(value[0], 0)
        self.assertIsNone(value[1])  # exact missing value is not zero
        self.assertAlmostEqual(value[2], 7.2)

        audit = sampled.unit_audit
        self.assertEqual(audit.status, SPEED_CONVERTED)
        self.assertTrue(audit.transformed)
        self.assertAlmostEqual(audit.factor, 3.6)
        self.assertEqual(audit.source_units, 'm/s')
        self.assertEqual(audit.element_indexes, (0, 1, 2))
        self.assertEqual(audit.missing_indexes, (1,))
        elements = audit.elements
        self.assertEqual([e.index for e in elements], [0, 1, 2])
        self.assertFalse(elements[0].missing)
        self.assertEqual(elements[0].source_value, 0)
        self.assertTrue(elements[1].missing)
        self.assertIsNone(elements[1].source_value)
        self.assertIsNone(elements[1].value)
        self.assertAlmostEqual(elements[2].source_value, 2)
        self.assertAlmostEqual(elements[2].value, 7.2)

    def test_unitless_speed_field_kept_with_unverified_status(self):
        _, record = parse_scenario(data=self.data)
        mystery = record.get('mystery_speed')
        self.assertEqual(mystery.value, 5)
        self.assertIsNone(mystery.units)  # no km/h label without evidence
        audit = mystery.unit_audit
        self.assertEqual(audit.status, SPEED_UNIT_UNVERIFIED)
        self.assertFalse(audit.transformed)
        self.assertIsNone(audit.source_units)
        self.assertIsNone(audit.target_units)
        self.assertIsNone(audit.evidence)

    def test_lookalike_registered_as_other_measurement_untouched(self):
        _, record = parse_scenario(data=self.data)
        wheel = record.get('wheel_speed')
        self.assertEqual(wheel.value, 80)
        self.assertEqual(wheel.units, 'rpm')
        audit = wheel.unit_audit
        self.assertEqual(audit.status, SPEED_OTHER_UNIT)
        self.assertFalse(audit.transformed)
        self.assertEqual(audit.source_units, 'rpm')
        self.assertEqual(audit.target_units, 'rpm')

    def test_processor_ledger_records_every_speed_field(self):
        processor = StandardUnitsDataProcessor()
        _, record = parse_scenario(processor=processor, data=self.data)

        audits_by_name = {a.field_name: a for a in processor.unit_audits}
        # The record's standard speed field also yields the enhanced_speed
        # component field, which is converted as well.
        for name in ('speed', 'enhanced_speed', 'left_speed',
                     'sampled_speed', 'mystery_speed', 'wheel_speed'):
            self.assertIn(name, audits_by_name)

        converted = processor.unit_audits_for(status=SPEED_CONVERTED)
        self.assertEqual(sorted(a.field_name for a in converted),
                         ['enhanced_speed', 'sampled_speed', 'speed'])

        self.assertEqual(
            [a.field_name for a in processor.unit_audits_for(field_name='sampled_speed')],
            ['sampled_speed'])
        self.assertEqual(
            processor.get_unit_audit('left_speed').status, SPEED_ALREADY_KMH)
        self.assertTrue(all(a.mesg_name == 'record' for a in processor.unit_audits))

        # The same audit is reachable from the FieldData and its dict form.
        self.assertIs(record.get('sampled_speed').unit_audit,
                      processor.get_unit_audit('sampled_speed'))
        as_dict = record.get('sampled_speed').as_dict()
        self.assertEqual(as_dict['unit_audit']['status'], SPEED_CONVERTED)
        self.assertEqual(as_dict['unit_audit']['missing_indexes'], [1])

    def test_as_dict_message_is_report_serializable(self):
        fit = FitFile(self.data, data_processor=StandardUnitsDataProcessor())
        message_dicts = list(fit.get_messages(name='record', as_dict=True))
        self.assertEqual(len(message_dicts), 1)
        fields = {f['name']: f for f in message_dicts[0]['fields']}
        self.assertEqual(fields['speed']['value'], 7.2)
        self.assertEqual(fields['left_speed']['value'], 2)
        self.assertEqual(fields['sampled_speed']['value'], (0.0, None, 7.2))
        self.assertEqual(fields['sampled_speed']['units'], 'km/h')


class SpeedUnitPolicyTestCase(unittest.TestCase):
    def test_declaration_registry_supplies_archived_kmh_evidence(self):
        # A unit-less field whose archival entry says km/h must pass through.
        processor = StandardUnitsDataProcessor(
            speed_units={'mystery_speed': 'km/h'})
        _, record = parse_scenario(processor=processor)
        mystery = record.get('mystery_speed')
        self.assertEqual(mystery.value, 5)
        self.assertEqual(mystery.units, 'km/h')
        audit = mystery.unit_audit
        self.assertEqual(audit.status, SPEED_ALREADY_KMH)
        self.assertEqual(audit.evidence, 'declaration')

    def test_declaration_registry_can_force_mps_conversion(self):
        registry = SpeedUnitRegistry(declared_units={'mystery_speed': 'm/s'})
        processor = StandardUnitsDataProcessor(speed_registry=registry)
        _, record = parse_scenario(processor=processor)
        mystery = record.get('mystery_speed')
        self.assertAlmostEqual(mystery.value, 5 * 3.6)
        self.assertEqual(mystery.units, 'km/h')
        self.assertEqual(mystery.unit_audit.status, SPEED_CONVERTED)
        self.assertEqual(mystery.unit_audit.evidence, 'declaration')

    def test_kmh_entry_is_idempotent_for_legacy_converted_values(self):
        self.assertEqual(speed_to_kmh(2, 'km/h'), 2)
        self.assertEqual(speed_to_kmh((0, None, 7.2), 'km/h'), (0, None, 7.2))
        # m/s entry still converts exactly once.
        self.assertAlmostEqual(speed_to_kmh(2, 'm/s'), 7.2)
        self.assertEqual(speed_to_kmh((0, None, 2), 'm/s'), (0.0, None, 7.2))
        with self.assertRaises(ValueError):
            speed_to_kmh(5, None)

    def test_unit_normalization_variants(self):
        self.assertEqual(normalize_speed_unit('m/s'), 'm/s')
        self.assertEqual(normalize_speed_unit('M/S'), 'm/s')
        self.assertEqual(normalize_speed_unit('KM/H'), 'km/h')
        self.assertEqual(normalize_speed_unit('kph'), 'km/h')
        self.assertIsNone(normalize_speed_unit(None))
        self.assertEqual(normalize_speed_unit('rpm'), 'rpm')

    def test_default_processor_does_not_change_standard_path(self):
        # The normal default processing (FitFileDataProcessor) keeps raw m/s.
        _, record = parse_scenario(processor=FitFileDataProcessor())
        self.assertEqual(record.get_value('speed'), 2.0)
        self.assertEqual(record.get_value('sampled_speed'), (0, None, 2))
        self.assertEqual(record.get('speed').units, 'm/s')
        self.assertIsNone(record.get('speed').unit_audit)

    def test_real_fixture_standard_speed_conversion(self):
        fixture = os.path.join(os.path.dirname(os.path.realpath(__file__)),
                               'files', 'DeveloperData.fit')
        fit = FitFile(fixture, data_processor=StandardUnitsDataProcessor())
        fit.parse()
        record = next(m for m in fit.messages if m.name == 'record')
        speed = record.get('speed')
        self.assertAlmostEqual(speed.value, 47.488 * 3.6)
        self.assertEqual(speed.units, 'km/h')
        self.assertEqual(speed.unit_audit.status, SPEED_CONVERTED)
        # The non-speed developer measurement is still registered untouched.
        doughnuts = record.get('doughnuts_earned')
        self.assertEqual(doughnuts.value, 1)
        self.assertEqual(doughnuts.units, 'doughnuts')
        self.assertIsNone(doughnuts.unit_audit)


if __name__ == '__main__':
    unittest.main()
