#!/usr/bin/env python

import csv
import io
from struct import pack

from fitparse import FitFile
from fitparse.antimeridian import (
    CONTACT, CROSSING, EAST, REVIEW, WEST,
    DEFAULT_MAX_GAP_S, INVALID_SINT32, MERIDIAN_RAW, SEMI,
    analyze_fit, analyze_records, event_as_dict, row_as_dict,
    semicircles_to_degrees, signed_longitude_turn, write_csv,
)
from fitparse.processors import StandardUnitsDataProcessor
from fitparse.records import BASE_TYPES, Crc

import unittest


SEMI_DEG = 180.0 / SEMI
T0 = 1_000_000_000
LAT = SEMI // 4  # 45 degrees north


def deg_to_raw(degrees):
    return int(round(degrees / 180.0 * SEMI))


def generate_record_messages(rows, local_mesg_num=1):
    """Build record (global mesg 20) messages with timestamp/lat/long."""
    base_types = {
        name: base_type for base_type in BASE_TYPES.values()
        for name in (base_type.name,)
    }
    field_defs = [
        (253, 'uint32'),   # timestamp
        (0, 'sint32'),     # position_lat
        (1, 'sint32'),     # position_long
    ]

    chunks = []
    chunks.append(pack('<B', 0x40 | local_mesg_num))
    chunks.append(pack('<xB', 0))
    chunks.append(pack('<HB', 20, len(field_defs)))
    for def_num, type_name in field_defs:
        base_type = base_types[type_name]
        chunks.append(pack('<3B', def_num, base_type.size, base_type.identifier))

    for values in rows:
        chunks.append(pack('B', local_mesg_num))
        for value, (_, type_name) in zip(values, field_defs):
            chunks.append(pack('<' + base_types[type_name].fmt, value))

    return b''.join(chunks)


def generate_fitfile(rows):
    file_id = []
    file_id.append(pack('<B', 0x40))
    file_id.append(pack('<xB', 0))
    file_id.append(pack('<HB', 0, 6))
    for def_num, type_name in [
        (3, 'uint32z'), (4, 'uint32'), (1, 'uint16'),
        (2, 'uint16'), (5, 'uint16'), (0, 'enum'),
    ]:
        base_type = next(bt for bt in BASE_TYPES.values() if bt.name == type_name)
        file_id.append(pack('<3B', def_num, base_type.size, base_type.identifier))
    file_id.append(pack('B', 0))
    file_id.append(pack('<IIHHHB', 558069241, T0, 1, 1036, 0xFFFF, 4))

    fit_data = b''.join(file_id) + generate_record_messages(rows)
    header = pack('<2BHI4s', 14, 16, 152, len(fit_data), b'.FIT')
    file_data = header + pack('<' + Crc.FMT, Crc.calculate(header)) + fit_data
    return file_data + pack('<' + Crc.FMT, Crc.calculate(file_data))


def make_rows(longitudes, start=T0, step=1, lat=LAT):
    """longitudes: raw int or None for a device missing-report."""
    rows = []
    for offset, long_raw in enumerate(longitudes):
        rows.append([
            start + offset * step,
            INVALID_SINT32 if lat is None else lat,
            INVALID_SINT32 if long_raw is None else long_raw,
        ])
    return rows


def report_for(longitudes, **kwargs):
    return analyze_fit(generate_fitfile(make_rows(longitudes)), **kwargs)


class GeometryHelperTestCase(unittest.TestCase):
    def test_signed_turn_wraps_on_raw_circle(self):
        east_plus = deg_to_raw(179.9)
        east_minus = deg_to_raw(-179.9)
        self.assertGreater(signed_longitude_turn(east_plus, east_minus), 0)
        self.assertLess(signed_longitude_turn(east_minus, east_plus), 0)

    def test_half_turn_is_negative_semi(self):
        self.assertEqual(
            signed_longitude_turn(100, 100 + SEMI), -SEMI)
        self.assertEqual(abs(signed_longitude_turn(100, 100 + SEMI)), SEMI)

    def test_meridian_degree_rendering(self):
        self.assertEqual(semicircles_to_degrees(MERIDIAN_RAW), -180.0)
        # +180 and -180 are the same physical meridian point.
        self.assertEqual(abs(semicircles_to_degrees(MERIDIAN_RAW)), 180.0)


class SimpleCrossingTestCase(unittest.TestCase):
    def test_east_crossing_from_plus_to_minus(self):
        report = report_for([deg_to_raw(179.9), deg_to_raw(-179.9)])
        self.assertEqual(len(report.segments), 1)
        self.assertEqual(len(report.crossings), 1)
        crossing = report.crossings[0]
        self.assertEqual(crossing.direction, EAST)
        self.assertEqual(crossing.entry_record_index, 0)
        self.assertEqual(crossing.exit_record_index, 1)
        self.assertEqual(crossing.meridian_record_indexes, [])
        self.assertAlmostEqual(crossing.entry_long_deg, 179.9, places=4)
        self.assertAlmostEqual(crossing.exit_long_deg, -179.9, places=4)

    def test_west_crossing_from_minus_to_plus(self):
        report = report_for([deg_to_raw(-179.9), deg_to_raw(179.9)])
        self.assertEqual(len(report.crossings), 1)
        self.assertEqual(report.crossings[0].direction, WEST)

    def test_sign_change_without_physical_crossing(self):
        report = report_for([deg_to_raw(179.9), deg_to_raw(179.8)])
        self.assertEqual(report.events, [])
        report = report_for([deg_to_raw(-179.9), deg_to_raw(-179.8)])
        self.assertEqual(report.events, [])


class MeridianPointTestCase(unittest.TestCase):
    def test_two_meridian_points_emit_one_crossing(self):
        longitudes = [
            deg_to_raw(179.9), MERIDIAN_RAW, MERIDIAN_RAW,
            deg_to_raw(-179.9),
        ]
        report = report_for(longitudes)

        self.assertEqual(len(report.crossings), 1)
        self.assertEqual(len(report.events), 1)
        crossing = report.crossings[0]
        self.assertEqual(crossing.direction, EAST)
        self.assertEqual(crossing.entry_record_index, 0)
        self.assertEqual(crossing.exit_record_index, 3)
        self.assertEqual(crossing.meridian_record_indexes, [1, 2])

        # Both decision sides remain queryable at their original records.
        entry_row = report.row(0)
        exit_row = report.row(3)
        self.assertEqual(entry_row.position_long_raw, deg_to_raw(179.9))
        self.assertEqual(exit_row.position_long_raw, deg_to_raw(-179.9))
        self.assertAlmostEqual(entry_row.position_long_deg, 179.9, places=4)
        self.assertAlmostEqual(exit_row.position_long_deg, -179.9, places=4)

        for index in (1, 2):
            meridian_row = report.row(index)
            self.assertEqual(meridian_row.position_long_raw, -(2 ** 31))
            self.assertEqual(meridian_row.position_long_deg, -180.0)
            self.assertTrue(meridian_row.on_meridian)

    def test_meridian_walk_then_return_same_side_is_contact(self):
        longitudes = [
            deg_to_raw(179.5), MERIDIAN_RAW, MERIDIAN_RAW,
            deg_to_raw(179.6),
        ]
        report = report_for(longitudes)
        self.assertEqual(report.crossings, [])
        self.assertEqual(len(report.contacts), 1)
        contact = report.contacts[0]
        self.assertEqual(contact.kind, CONTACT)
        self.assertEqual(contact.meridian_record_indexes, [1, 2])
        self.assertEqual(contact.anchor_record_index, 0)
        self.assertEqual(contact.exit_record_index, 3)
        self.assertFalse(contact.at_segment_edge)

    def test_segment_starting_on_meridian_is_edge_contact(self):
        report = report_for([MERIDIAN_RAW, deg_to_raw(-179.9)])
        self.assertEqual(report.crossings, [])
        self.assertEqual(len(report.contacts), 1)
        contact = report.contacts[0]
        self.assertTrue(contact.at_segment_edge)
        self.assertIsNone(contact.anchor_record_index)
        self.assertEqual(contact.meridian_record_indexes, [0])

    def test_segment_ending_on_meridian_keeps_anchor_contact(self):
        report = report_for([deg_to_raw(179.9), MERIDIAN_RAW, MERIDIAN_RAW])
        self.assertEqual(report.crossings, [])
        self.assertEqual(len(report.contacts), 1)
        contact = report.contacts[0]
        self.assertFalse(contact.at_segment_edge)
        self.assertEqual(contact.anchor_record_index, 0)
        self.assertIsNone(contact.exit_record_index)
        self.assertEqual(contact.meridian_record_indexes, [1, 2])

    def test_half_turn_with_meridian_evidence_gets_direction(self):
        # Antipodal anchor/exit (exactly half a circle apart) but with a real
        # recorded meridian point between them proving which arc was taken.
        anchor_raw = -100
        exit_raw = anchor_raw + SEMI
        self.assertLessEqual(exit_raw, 2 ** 31 - 1)
        report = report_for([anchor_raw, MERIDIAN_RAW, exit_raw])
        self.assertEqual(report.reviews, [])
        self.assertEqual(len(report.crossings), 1)
        crossing = report.crossings[0]
        self.assertEqual(crossing.direction, WEST)
        self.assertEqual(crossing.meridian_record_indexes, [1])


class BrokenSegmentTestCase(unittest.TestCase):
    def test_missing_longitude_breaks_segment_and_keeps_unknown_row(self):
        longitudes = [deg_to_raw(179.9), None, deg_to_raw(-179.9)]
        report = report_for(longitudes)

        self.assertEqual(len(report.segments), 2)
        self.assertEqual(len(report.rows), 3)
        self.assertEqual(report.unknown_record_indexes, [1])
        self.assertEqual(report.crossings, [])

        unknown_row = report.row(1)
        self.assertFalse(unknown_row.position_known)
        self.assertIsNone(unknown_row.position_long_raw)
        self.assertIsNone(unknown_row.position_long_deg)
        self.assertIsNone(unknown_row.segment_id)

    def test_missing_latitude_breaks_segment(self):
        rows = [
            [T0, LAT, deg_to_raw(179.9)],
            [T0 + 1, INVALID_SINT32, deg_to_raw(-179.9)],
            [T0 + 2, LAT, deg_to_raw(-179.8)],
        ]
        report = analyze_fit(generate_fitfile(rows))
        self.assertEqual(len(report.segments), 2)
        self.assertEqual(report.crossings, [])
        self.assertEqual(report.unknown_record_indexes, [1])

    def test_timestamp_gap_breaks_segment(self):
        rows = make_rows(
            [deg_to_raw(179.9), deg_to_raw(-179.9)], step=20)
        report = analyze_fit(
            generate_fitfile(rows), max_gap_s=DEFAULT_MAX_GAP_S)
        self.assertEqual(len(report.segments), 2)
        self.assertEqual(report.crossings, [])

    def test_gap_boundary_kept_inside_segment(self):
        rows = make_rows(
            [deg_to_raw(179.9), deg_to_raw(-179.9)],
            step=int(DEFAULT_MAX_GAP_S))
        report = analyze_fit(generate_fitfile(rows))
        self.assertEqual(len(report.segments), 1)
        self.assertEqual(len(report.crossings), 1)

    def test_gap_also_splits_antipodal_pair_without_review(self):
        rows = make_rows(
            [deg_to_raw(90.0), deg_to_raw(-90.0)], step=20)
        report = analyze_fit(
            generate_fitfile(rows), max_gap_s=DEFAULT_MAX_GAP_S)
        self.assertEqual(len(report.segments), 2)
        self.assertEqual(report.events, [])


class HalfTurnReviewTestCase(unittest.TestCase):
    def test_adjacent_antipodal_longitudes_flagged_review(self):
        anchor_raw = deg_to_raw(90.0)
        exit_raw = deg_to_raw(-90.0)
        self.assertEqual(
            abs(signed_longitude_turn(anchor_raw, exit_raw)), SEMI)

        report = report_for([anchor_raw, exit_raw])
        self.assertEqual(report.crossings, [])
        self.assertEqual(len(report.reviews), 1)
        review = report.reviews[0]
        self.assertEqual(review.kind, REVIEW)
        self.assertEqual(review.reason, "antipodal_longitude_half_turn")
        self.assertEqual(review.entry_record_index, 0)
        self.assertEqual(review.exit_record_index, 1)
        self.assertEqual(review.entry_long_raw, anchor_raw)
        self.assertEqual(review.exit_long_raw, exit_raw)


class TableIntegrityTestCase(unittest.TestCase):
    def test_one_row_per_original_record_no_interpolation(self):
        longitudes = [
            deg_to_raw(179.9), None, MERIDIAN_RAW,
            None, deg_to_raw(-179.9),
        ]
        report = report_for(longitudes)
        self.assertEqual(
            [row.record_index for row in report.rows], [0, 1, 2, 3, 4])
        # Unknown rows are retained, no extra interpolated sample points.
        self.assertEqual(report.unknown_record_indexes, [1, 3])
        self.assertEqual(len(report.rows), len(longitudes))

    def test_degrees_match_standard_units_processor(self):
        longitudes = [
            deg_to_raw(179.9), MERIDIAN_RAW, MERIDIAN_RAW,
            deg_to_raw(-179.9), None, deg_to_raw(45.25),
        ]
        fit_bytes = generate_fitfile(make_rows(longitudes))

        report = analyze_fit(fit_bytes)
        standard = FitFile(
            fit_bytes, data_processor=StandardUnitsDataProcessor())
        standard_records = list(standard.get_messages("record"))

        for row, message in zip(report.rows, standard_records):
            library_deg = message.get_value("position_long")
            self.assertEqual(
                row.position_long_deg, library_deg,
                msg="row %d degree mismatch" % row.record_index)
            self.assertEqual(
                row.position_long_raw,
                message.get_raw_value("position_long"))

    def test_csv_export_keeps_unknown_rows_and_lists_events(self):
        longitudes = [
            deg_to_raw(179.9), MERIDIAN_RAW, MERIDIAN_RAW,
            deg_to_raw(-179.9), None,
        ]
        report = report_for(longitudes)

        row_buffer = io.StringIO()
        event_buffer = io.StringIO()
        write_csv(report, row_buffer, event_buffer)

        row_lines = list(csv.DictReader(io.StringIO(row_buffer.getvalue())))
        self.assertEqual(len(row_lines), 5)
        self.assertEqual(row_lines[4]["position_known"], "False")
        self.assertEqual(row_lines[4]["position_long_raw"], "")
        self.assertEqual(row_lines[1]["position_long_raw"], str(MERIDIAN_RAW))

        event_lines = list(csv.DictReader(io.StringIO(event_buffer.getvalue())))
        self.assertEqual(len(event_lines), 1)
        self.assertEqual(event_lines[0]["kind"], CROSSING)
        self.assertEqual(event_lines[0]["direction"], EAST)
        self.assertEqual(event_lines[0]["meridian_record_indexes"], "1;2")

    def test_event_and_row_dicts_round_trip(self):
        report = report_for([deg_to_raw(-179.9), deg_to_raw(179.9)])
        row_dict = row_as_dict(report.row(0))
        self.assertEqual(row_dict["record_index"], 0)
        event_dict = event_as_dict(report.events[0])
        self.assertEqual(event_dict["kind"], CROSSING)
        self.assertEqual(event_dict["direction"], WEST)


class RecordIterableTestCase(unittest.TestCase):
    def test_analyze_records_accepts_message_iterable(self):
        fit_bytes = generate_fitfile(
            make_rows([deg_to_raw(179.9), deg_to_raw(-179.9)]))
        fit_file = FitFile(fit_bytes)
        fit_file.parse()
        report = analyze_records(fit_file.get_messages("record"))
        self.assertEqual(len(report.crossings), 1)


if __name__ == '__main__':
    unittest.main()
