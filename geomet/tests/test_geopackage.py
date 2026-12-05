#  Copyright 2020 Tom Caruso & individual contributors
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
import struct
import unittest

from io import BytesIO

from geomet import wkb
from geomet import geopackage


def build_header(
        magic1=0x47,
        magic2=0x50,
        version=0x00,
        flags=0x01,
        srid=4326):
    return struct.pack("<BBBBI", magic1, magic2, version, flags, srid)


class TestGeoPackageLoads(unittest.TestCase):
    def test_loads_noenvelope_with_srid(self):
        gpkg = (
            # GPKG header
            # "magic"
            b'GP'
            # version
            b'\x00'
            # flags
            b'\x01'
            # SRID
            b'\xe6\x10\x00\x00'
            # WKB geom
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )
        expected = {
            'type': 'Point',
            'coordinates': [9.615277517659223, 38.55870291467437],
            'meta': {'srid': 4326},
            'crs': {'type': 'name', 'properties': {'name': 'EPSG4326'}}
        }

        self.assertEqual(expected, geopackage.loads(gpkg))

    def test_loads_2d_envelope_with_srid(self):
        gpkg = (
            b'GP'
            b'\x00'
            b'\x03'
            b'\xe6\x10\x00\x00'
            # Envelope
            b'\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
            # Envelope
            b'\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
            # WKB
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )
        expected = {
            'type': 'Point',
            'bbox': (
                9.615277517659223,
                38.55870291467437,
                9.615277517659223,
                38.55870291467437),
            'coordinates': [
                9.615277517659223,
                38.55870291467437],
            'meta': {
                'srid': 4326},
            'crs': {
                'type': 'name',
                'properties': {
                        'name': 'EPSG4326'}}}

        self.assertEqual(expected, geopackage.loads(gpkg))

    def test_loads_polygon_no_srid_mixed_endian(self):
        gpkg = (
            # Little-endian header & envelope
            b'GP\x00\x03\x00\x00\x00\x00'
            b'\x00\x00\x00\x00\x00\x004@'
            b'\x00\x00\x00\x00\x00@e@'
            b'\x00\x00\x00\x00\x00\x00'
            b'$@\x00\x00\x00\x00\x00\x80a@'
            # Big-endian WKB
            b'\x00\x00\x00\x00\x03\x00\x00'
            b'\x00\x01\x00\x00\x00\t@4\x00'
            b'\x00\x00\x00\x00\x00@4\x00'
            b'\x00\x00\x00\x00\x00@A\x00'
            b'\x00\x00\x00\x00\x00@_\x00'
            b'\x00\x00\x00\x00\x00@Q\x80'
            b'\x00\x00\x00\x00\x00@a\x80'
            b'\x00\x00\x00\x00\x00@`@\x00'
            b'\x00\x00\x00\x00@`@\x00\x00'
            b'\x00\x00\x00@Q\x80\x00\x00'
            b'\x00\x00\x00@Y\x00\x00\x00'
            b'\x00\x00\x00@[\x80\x00\x00'
            b'\x00\x00\x00@Q\x80\x00\x00'
            b'\x00\x00\x00@e@\x00\x00\x00'
            b'\x00\x00@4\x00\x00\x00\x00'
            b'\x00\x00@V\x80\x00\x00\x00'
            b'\x00\x00@$\x00\x00\x00\x00'
            b'\x00\x00@4\x00\x00\x00\x00'
            b'\x00\x00@4\x00\x00\x00\x00'
            b'\x00\x00'
        )

        expected = {
            'type': 'Polygon',
            'coordinates': [
                [
                    [20.0, 20.0],
                    [34.0, 124.0],
                    [70.0, 140.0],
                    [130.0, 130.0],
                    [70.0, 100.0],
                    [110.0, 70.0],
                    [170.0, 20.0],
                    [90.0, 10.0],
                    [20.0, 20.0]
                ]
            ],
            'bbox': (20.0, 170.0, 10.0, 140.0)
        }
        self.assertEqual(expected, geopackage.loads(gpkg))


class TestRoundTrip(unittest.TestCase):
    def test_without_envelope_with_srid_little_endian(self):
        gpkg = (
            # GPKG header
            # "magic"
            b'GP'
            # version
            b'\x00'
            # flags
            b'\x01'
            # SRID
            b'\xe6\x10\x00\x00'
            # WKB geom
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )
        expected = {
            'type': 'Point',
            'coordinates': [9.615277517659223, 38.55870291467437],
            'meta': {'srid': 4326},
            'crs': {'type': 'name', 'properties': {'name': 'EPSG4326'}}
        }

        result = geopackage.loads(gpkg)
        self.assertEqual(expected, result)
        self.assertEqual(gpkg, geopackage.dumps(result, big_endian=False))

    def test_with_envelope_and_srid_big_endian(self):
        expected_loads = {
            'coordinates': [1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326},
            'crs': {'type': 'name', 'properties': {'name': 'EPSG4326'}},
            'bbox': (1.0, 1.0, 1.0, 1.0)
        }

        expected_dumps = (
            b'GP\x00\x02\x00\x00\x10\xe6'
            b'?\xf0\x00\x00\x00\x00\x00\x00'
            b'?\xf0\x00\x00\x00\x00\x00\x00'
            b'?\xf0\x00\x00\x00\x00\x00\x00'
            b'?\xf0\x00\x00\x00\x00\x00\x00'
            b'\x00\x00\x00\x00\x01'
            b'?\xf0\x00\x00\x00\x00\x00\x00'
            b'?\xf0\x00\x00\x00\x00\x00\x00'
        )

        dumps_result = geopackage.dumps(expected_loads)
        self.assertEqual(expected_dumps, dumps_result)

        loads_result = geopackage.loads(dumps_result)
        self.assertEqual(expected_loads, loads_result)

    def test_polygon_no_srid_with_envelope_little_endian(self):
        expected_dumps = (
            b'GP\x00\x03\x00\x00\x00\x00'
            b'\x00\x00\x00\x00\x00\x004@'
            b'\x00\x00\x00\x00\x00@e@\x00'
            b'\x00\x00\x00\x00\x00$@\x00'
            b'\x00\x00\x00\x00\x80a@\x01'
            b'\x03\x00\x00\x00\x01\x00\x00'
            b'\x00\t\x00\x00\x00\x00\x00\x00'
            b'\x00\x00\x004@\x00\x00\x00\x00'
            b'\x00\x004@\x00\x00\x00\x00\x00'
            b'\x00A@\x00\x00\x00\x00\x00\x00'
            b'_@\x00\x00\x00\x00\x00\x80Q@\x00'
            b'\x00\x00\x00\x00\x80a@\x00\x00'
            b'\x00\x00\x00@`@\x00\x00\x00\x00'
            b'\x00@`@\x00\x00\x00\x00\x00\x80'
            b'Q@\x00\x00\x00\x00\x00\x00Y@\x00'
            b'\x00\x00\x00\x00\x80[@\x00\x00'
            b'\x00\x00\x00\x80Q@\x00\x00\x00'
            b'\x00\x00@e@\x00\x00\x00\x00\x00'
            b'\x004@\x00\x00\x00\x00\x00\x80'
            b'V@\x00\x00\x00\x00\x00\x00$@\x00'
            b'\x00\x00\x00\x00\x004@\x00\x00'
            b'\x00\x00\x00\x004@'
        )

        expected_loads = {
            'type': 'Polygon',
            'coordinates': [
                [
                    [20.0, 20.0],
                    [34.0, 124.0],
                    [70.0, 140.0],
                    [130.0, 130.0],
                    [70.0, 100.0],
                    [110.0, 70.0],
                    [170.0, 20.0],
                    [90.0, 10.0],
                    [20.0, 20.0]
                ]
            ],
            'bbox': (20.0, 170.0, 10.0, 140.0)
        }

        loads_result = geopackage.loads(expected_dumps)
        self.assertEqual(expected_loads, loads_result)

        dumps_result = geopackage.dumps(loads_result, big_endian=False)
        self.assertEqual(expected_dumps, dumps_result)


class TestLoadsInvalidGPB(unittest.TestCase):
    def test_no_magic(self):
        gpkg = (
            b''
            b'\x00'
            b'\x01'
            b'\xe6\x10\x00\x00'
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )

        with self.assertRaises(ValueError) as exc:
            geopackage.loads(gpkg)

        self.assertEqual(
            str(exc.exception),
            (
                "Could not read Geopackage geometry because of errors: "
                "Missing Geopackage header magic bytes"
            )
        )

    def test_wrong_version(self):
        gpkg = (
            b'GP'
            b'\x01'
            b'\x01'
            b'\xe6\x10\x00\x00'
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )

        with self.assertRaises(ValueError) as exc:
            geopackage.loads(gpkg)

        print(str(exc.exception))
        self.assertEqual(
            str(exc.exception),
            ("Could not read Geopackage geometry because of errors: "
             "Geopackage version must be 0")
        )

    def test_bad_envelope(self):
        gpkg = (
            b'GP'
            b'\x00'
            b'\x0b'
            b'\xe6\x10\x00\x00'
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )

        with self.assertRaises(ValueError) as exc:
            geopackage.loads(gpkg)

        print(str(exc.exception))
        self.assertEqual(
            str(exc.exception),
            ("Could not read Geopackage geometry because of errors: "
             "Envelope indicator must be between 0-4")
        )


class TestFileInteractions(unittest.TestCase):
    def test_load(self):
        gpkg = (
            b'GP'
            b'\x00'
            b'\x01'
            b'\xe6\x10\x00\x00'
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )

        expected = {
            'type': 'Point',
            'coordinates': [9.615277517659223, 38.55870291467437],
            'meta': {'srid': 4326},
            'crs': {'type': 'name', 'properties': {'name': 'EPSG4326'}}
        }

        fobj = BytesIO()
        fobj.write(gpkg)
        fobj.seek(0)

        self.assertEqual(expected, geopackage.load(fobj))

    def test_dump_little_endian(self):
        geojson = {
            'type': 'Point',
            'coordinates': [9.615277517659223, 38.55870291467437],
            'meta': {'srid': 4326},
            'crs': {'type': 'name', 'properties': {'name': 'EPSG4326'}}
        }

        expected = (
            b'GP'
            b'\x00'
            b'\x01'
            b'\xe6\x10\x00\x00'
            b'\x01\x01\x00\x00\x00\xf0\x9e\xa0\xa7\x05;#@hZ\xbd\x93\x83GC@'
        )

        fobj = BytesIO()
        geopackage.dump(geojson, fobj, big_endian=False)
        fobj.seek(0)

        self.assertEqual(expected, fobj.read())

    def test_dump_big_endian(self):
        geojson = {
            'type': 'Point',
            'coordinates': [9.615277517659223, 38.55870291467437],
            'meta': {'srid': 4326},
            'crs': {'type': 'name', 'properties': {'name': 'EPSG4326'}}
        }

        expected = (
            b'GP\x00\x00\x00\x00'
            b'\x10\xe6\x00\x00'
            b'\x00\x00\x01@#;\x05\xa7\xa0\x9e\xf0@CG\x83\x93\xbdZh')

        fobj = BytesIO()
        geopackage.dump(geojson, fobj)
        fobj.seek(0)

        self.assertEqual(expected, fobj.read())


class TestBuildFlags(unittest.TestCase):

    def check_build_and_parse_flags(self, empty, envelope, endian, expected):
        flags = geopackage._build_flags(empty, envelope, endian)

        self.assertEqual(expected, flags)

        _empty, _envelope, _endian = geopackage._parse_flags(flags)
        self.assertEqual(empty, _empty)
        self.assertEqual(envelope, _envelope)
        self.assertEqual(endian, _endian)

    def test_empty_no_envelope_little_endian(self):
        empty, envelope, endian, expected = 1, 0, 1, 0b00010001
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_empty_2d_envelope_little_endian(self):
        empty, envelope, endian, expected = 1, 1, 1, 0b00010011
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_empty_3d_envelope_little_endian(self):
        empty, envelope, endian, expected = 1, 2, 1, 0b00010101
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_empty_3m_envelope_little_endian(self):
        empty, envelope, endian, expected = 1, 3, 1, 0b00010111
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_empty_4d_envelope_little_endian(self):
        empty, envelope, endian, expected = 1, 4, 1, 0b00011001
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_no_envelope_big_endian(self):
        empty, envelope, endian, expected = 0, 0, 0, 0b00000000
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_no_envelope_little_endian(self):
        empty, envelope, endian, expected = 0, 0, 1, 0b00000001
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_2d_envelope_big_endian(self):
        empty, envelope, endian, expected = 0, 1, 0, 0b00000010
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_2d_envelope_little_endian(self):
        empty, envelope, endian, expected = 0, 1, 1, 0b00000011
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_3dz_envelope_big_endian(self):
        empty, envelope, endian, expected = 0, 2, 0, 0b00000100
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_3dz_envelope_little_endian(self):
        empty, envelope, endian, expected = 0, 2, 1, 0b00000101
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_3dm_envelope_big_endian(self):
        empty, envelope, endian, expected = 0, 3, 0, 0b00000110
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_3dm_envelope_little_endian(self):
        empty, envelope, endian, expected = 0, 3, 1, 0b00000111
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_4d_envelope_big_endian(self):
        empty, envelope, endian, expected = 0, 4, 0, 0b00001000
        self.check_build_and_parse_flags(empty, envelope, endian, expected)

    def test_not_empty_4d_envelope_little_endian(self):
        empty, envelope, endian, expected = 0, 4, 1, 0b00001001
        self.check_build_and_parse_flags(empty, envelope, endian, expected)


class TestHeaderIsLittleEndian(unittest.TestCase):
    def test_little_endian(self):
        header = build_header(flags=0x01)
        self.assertTrue(geopackage._header_is_little_endian(header))

    def test_big_endian(self):
        header = build_header(flags=0x00)
        self.assertFalse(geopackage._header_is_little_endian(header))


class TestIsValid(unittest.TestCase):

    def test_no_magic_g(self):
        header = build_header(magic1=0x00)
        self.assertFalse(geopackage.is_valid(header)[0])

    def test_no_magic_p(self):
        header = build_header(magic2=0x00)
        self.assertFalse(geopackage.is_valid(header)[0])

    def test_wrong_version(self):
        header = build_header(version=0x01)
        self.assertFalse(geopackage.is_valid(header)[0])

    def test_out_of_bounds_envelope(self):
        flags = geopackage._build_flags(0, 5, 1)
        header = build_header(flags=flags)
        self.assertFalse(geopackage.is_valid(header)[0])

    def test_check_is_valid_raises(self):
        header = build_header(magic1=0x58)
        with self.assertRaises(ValueError) as exc:
            geopackage._check_is_valid(header)

        self.assertEqual(
            str(exc.exception),
            "Could not read Geopackage geometry because of errors: "
            "Missing Geopackage header magic bytes"
        )

    def check_is_valid_not_raise(self):
        header = build_header()
        geopackage._check_is_valid(header)


class TestGetWKBOffset(unittest.TestCase):
    def test_no_envelope(self):
        indicator = 0
        expected = 8
        self.assertEqual(expected, geopackage._get_wkb_offset(indicator))

    def test_2d_envelope(self):
        indicator = 1
        expected = 40
        self.assertEqual(expected, geopackage._get_wkb_offset(indicator))

    def test_3dz_envelope(self):
        indicator = 2
        expected = 56
        self.assertEqual(expected, geopackage._get_wkb_offset(indicator))

    def test_3dm_envelope(self):
        indicator = 3
        expected = 56
        self.assertEqual(expected, geopackage._get_wkb_offset(indicator))

    def test_4d_envelope(self):
        indicator = 4
        expected = 72
        self.assertEqual(expected, geopackage._get_wkb_offset(indicator))


class TestBuildGeoPackageHeader(unittest.TestCase):
    def test_build_header_no_envelope_no_srid_little_endian(self):
        geom = {
            'coordinates': [1.0, 1.0],
            'type': 'Point'
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=True)

        expected = b'GP\x00\x01\x00\x00\x00\x00'

        self.assertEqual(expected, header)

    def test_build_header_no_envelope_no_srid_big_endian(self):
        geom = {
            'coordinates': [1.0, 1.0],
            'type': 'Point'
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=False)

        expected = b'GP\x00\x00\x00\x00\x00\x00'

        self.assertEqual(expected, header)

    def test_build_header_no_envelope_with_srid_little_endian(self):
        geom = {
            'coordinates': [1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326}
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=True)

        expected = b'GP\x00\x01\xe6\x10\x00\x00'

        self.assertEqual(expected, header)

    def test_build_header_no_envelope_with_srid_big_endian(self):
        geom = {
            'coordinates': [1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326}
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=False)

        expected = b'GP\x00\x00\x00\x00\x10\xe6'

        self.assertEqual(expected, header)

    def test_build_header_with_2d_envelope_with_srid_little_endian(self):
        geom = {
            'coordinates': [1.0, 1.0],
            'type': 'Point',
            'meta': {
                'srid': 4326
            },
            'bbox': (1.0, 1.0, 1.0, 1.0)
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=True)

        expected = (b'GP\x00\x03\xe6\x10\x00\x00'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?')

        self.assertEqual(expected, header)

    def test_build_header_with_2d_envelope_with_srid_big_endian(self):
        geom = {
            'coordinates': [1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326},
            'bbox': (1.0, 1.0, 1.0, 1.0)
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=False)

        expected = (b'GP\x00\x02\x00\x00\x10\xe6'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00')

        self.assertEqual(expected, header)

    def test_build_header_with_3d_envelope_with_srid_little_endian(self):
        geom = {
            'coordinates': [1.0, 1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326},
            'bbox': (1.0, 1.0, 1.0, 1.0, 1.0, 1.0)}
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=True)

        expected = (b'GP\x00\x05\xe6\x10\x00\x00'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?')

        self.assertEqual(expected, header)

    def test_build_header_with_3d_envelope_with_srid_big_endian(self):
        geom = {
            'coordinates': [1.0, 1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326},
            'bbox': (1.0, 1.0, 1.0, 1.0, 1.0, 1.0)
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=False)

        expected = (b'GP\x00\x04\x00\x00\x10\xe6'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00')

        self.assertEqual(expected, header)

    def test_build_header_with_4d_envelope_with_srid_little_endian(self):
        geom = {
            'coordinates': [1.0, 1.0, 1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326},
            'bbox': (1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0)
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=True)

        expected = (b'GP\x00\t\xe6\x10\x00\x00'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?'
                    b'\x00\x00\x00\x00\x00\x00\xf0?')

        self.assertEqual(expected, header)

    def test_build_header_with_4d_envelope_with_srid_big_endian(self):
        geom = {
            'coordinates': [1.0, 1.0, 1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326},
            'bbox': (1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0)
        }
        header = geopackage._build_geopackage_header(
            geom, is_little_endian=False)

        expected = (b'GP\x00\x08\x00\x00\x10\xe6'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00'
                    b'?\xf0\x00\x00\x00\x00\x00\x00')

        self.assertEqual(expected, header)

    def test_build_header_invalid_envelope(self):
        geom = {
            'coordinates': [1.0, 1.0],
            'type': 'Point',
            'meta': {'srid': 4326},
            'bbox': (1.0, 1.0, 1.0)
        }

        with self.assertRaises(ValueError) as exc:
            geopackage._build_geopackage_header(geom, is_little_endian=True)

            self.assertEqual(str(exc.exception),
                             "Bounding box must be of length 2*n where "
                             "n is the number of dimensions represented "
                             "in the contained geometries.")


class TestDecodeProvenance(unittest.TestCase):
    def _blob(self, geometry, header_srid=4326, bbox=None,
              envelope_indicator=None, wkb_srid=None):
        wkb_bytes = wkb.dumps(
            dict(geometry, meta={'srid': wkb_srid}) if wkb_srid else geometry,
            big_endian=False)
        flags = 0x01
        if bbox is not None:
            flags |= (envelope_indicator << 1)
        header = struct.pack('<BBBBI', 0x47, 0x50, 0, flags, header_srid)
        if bbox is not None:
            header += b''.join(struct.pack('<d', value) for value in bbox)
        return header + wkb_bytes

    def test_reports_both_srid_declarations(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [-122.0, 37.0]},
            header_srid=4326, wkb_srid=3857,
            bbox=(-130.0, -120.0, 30.0, 40.0),
            envelope_indicator=1)
        decoded = geopackage.decode(blob)

        self.assertEqual(decoded['gpkg_srid'], 4326)
        self.assertEqual(decoded['wkb_srid'], 3857)
        self.assertEqual(decoded['srid_source'], 'geopackage')
        self.assertEqual(decoded['observations']['wkb_srid'], 3857)
        self.assertTrue(decoded['observations']['wkb_srid_differs'])

    def test_legacy_loads_still_uses_header_srid(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [-122.0, 37.0]},
            header_srid=4326, wkb_srid=3857)
        loaded = geopackage.loads(blob)

        self.assertEqual(loaded['meta'], {'srid': 4326})
        self.assertEqual(
            geopackage.decode(blob)['wkb_srid'], 3857)

    def test_wkb_only_declaration_when_header_is_zero(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [1.0, 2.0]},
            header_srid=0, wkb_srid=3857)
        decoded = geopackage.decode(blob)

        self.assertEqual(decoded['gpkg_srid'], 0)
        self.assertEqual(decoded['wkb_srid'], 3857)
        self.assertEqual(decoded['srid_source'], 'wkb')

    def test_envelope_type_is_reported(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [1.0, 2.0]},
            bbox=(1.0, 1.0, 2.0, 2.0), envelope_indicator=1)
        self.assertEqual(geopackage.decode(blob)['envelope_type'], '2D')

        blob = self._blob(
            {'type': 'Point', 'coordinates': [1.0, 2.0, 3.0]},
            bbox=(1.0, 1.0, 2.0, 2.0, 3.0, 3.0),
            envelope_indicator=2)
        self.assertEqual(geopackage.decode(blob)['envelope_type'], '3D')


class TestCorrectionDetection(unittest.TestCase):
    def _blob(self, geometry, bbox=None, envelope_indicator=None,
              header_srid=4326, wkb_srid=None):
        wkb_bytes = wkb.dumps(
            dict(geometry, meta={'srid': wkb_srid}) if wkb_srid else geometry,
            big_endian=False)
        flags = 0x01
        if bbox is not None:
            flags |= (envelope_indicator << 1)
        header = struct.pack('<BBBBI', 0x47, 0x50, 0, flags, header_srid)
        if bbox is not None:
            header += b''.join(struct.pack('<d', value) for value in bbox)
        return header + wkb_bytes

    def test_flags_envelope_wider_than_vertices(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [-122.0, 37.0]},
            bbox=(-130.0, -120.0, 30.0, 40.0), envelope_indicator=1)
        decoded = geopackage.decode(blob)

        corrections = [
            c for c in decoded['corrections']
            if c['component'] == 'envelope']
        self.assertEqual(len(corrections), 1)
        self.assertIn('wider', corrections[0]['reason'])
        self.assertEqual(
            corrections[0]['corrected'], (-122.0, -122.0, 37.0, 37.0))

    def test_no_correction_when_envelope_matches(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [1.0, 2.0]},
            bbox=(1.0, 1.0, 2.0, 2.0), envelope_indicator=1)
        decoded = geopackage.decode(blob)

        envelope_corrections = [
            c for c in decoded['corrections']
            if c['component'] == 'envelope']
        self.assertEqual(envelope_corrections, [])

    def test_flags_2d_envelope_for_3d_geometry(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [1.0, 2.0, 3.0]},
            bbox=(1.0, 1.0, 2.0, 2.0), envelope_indicator=1)
        decoded = geopackage.decode(blob)

        corrections = decoded['corrections']
        self.assertEqual(len(corrections), 1)
        self.assertIn('does not report measured Z', corrections[0]['reason'])
        self.assertEqual(corrections[0]['corrected'],
                         (1.0, 1.0, 2.0, 2.0, 3.0, 3.0))

    def test_flags_conflicting_wkb_srid_as_crs_component(self):
        blob = self._blob(
            {'type': 'Point', 'coordinates': [1.0, 2.0]},
            header_srid=4326, wkb_srid=3857)
        decoded = geopackage.decode(blob)

        corrections = [
            c for c in decoded['corrections']
            if c['component'] == 'crs']
        self.assertEqual(len(corrections), 1)
        self.assertEqual(corrections[0]['declared_wkb_srid'], 3857)

    def test_mixed_vertex_dimensions_raise(self):
        geometry = {
            'type': 'LineString',
            'coordinates': [[1.0, 2.0], [3.0, 4.0, 5.0]],
        }
        with self.assertRaises(ValueError):
            geopackage._vertex_dims(geometry)

    def test_unobserved_z_never_becomes_zero(self):
        geometry = {'type': 'Point', 'coordinates': [1.0, 2.0]}
        self.assertIsNone(geopackage._measured_bounds_3d(geometry))
        self.assertIsNone(geopackage._measured_bounds_4d(geometry))


class TestApplyCorrection(unittest.TestCase):
    def _decode(self, geometry, bbox=None, envelope_indicator=None,
                header_srid=4326, wkb_srid=None):
        flags = 0x01
        if bbox is not None:
            flags |= (envelope_indicator << 1)
        header = struct.pack('<BBBBI', 0x47, 0x50, 0, flags, header_srid)
        if bbox is not None:
            header += b''.join(struct.pack('<d', value) for value in bbox)
        wkb_bytes = wkb.dumps(
            dict(geometry, meta={'srid': wkb_srid}) if wkb_srid else geometry,
            big_endian=False)
        return geopackage.decode(header + wkb_bytes)

    def test_envelope_only_leaves_crs_and_vertices(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [-122.0, 37.0]},
            bbox=(-130.0, -120.0, 30.0, 40.0),
            envelope_indicator=1, wkb_srid=3857)
        geometry, readback = geopackage.apply_correction(
            decoded, [{'component': 'envelope'}])

        self.assertEqual(geometry['bbox'], (-122.0, -122.0, 37.0, 37.0))
        self.assertEqual(geometry['meta'], {'srid': 4326})
        self.assertEqual(geometry['coordinates'], [-122.0, 37.0])
        self.assertEqual(readback['origin']['wkb_srid'], 3857)

    def test_crs_only_leaves_vertices_and_envelope(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [-122.0, 37.0]},
            bbox=(-130.0, -120.0, 30.0, 40.0), envelope_indicator=1)
        geometry, readback = geopackage.apply_correction(
            decoded, [{'component': 'crs', 'to': 3857}])

        self.assertEqual(geometry['meta'], {'srid': 3857})
        self.assertEqual(geometry['coordinates'], [-122.0, 37.0])
        self.assertEqual(geometry['bbox'], (-130.0, -120.0, 30.0, 40.0))
        self.assertIn('prior CRS', readback['warnings'][0])

    def test_geometry_only_does_not_touch_bbox(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [-122.0, 37.0]},
            bbox=(-130.0, -120.0, 30.0, 40.0), envelope_indicator=1)
        geometry, readback = geopackage.apply_correction(
            decoded, [{'component': 'geometry'}],
            conversion='EPSG:4326->EPSG:3857')

        self.assertEqual(geometry['coords'] if 'coords' in geometry
                         else geometry['coordinates'],
                         [-13580977.876779376, 4439106.787250583])
        self.assertEqual(geometry['bbox'], (-130.0, -120.0, 30.0, 40.0))
        self.assertIn('no longer matches', readback['warnings'][0])

    def test_rejected_correction_is_not_applied(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [1.0, 2.0]},
            bbox=(1.0, 1.0, 2.0, 2.0), envelope_indicator=1)
        geometry, readback = geopackage.apply_correction(
            decoded, [{'component': 'crs', 'to': 3857, 'applied': False}])
        self.assertEqual(geometry['meta'], {'srid': 4326})
        self.assertEqual(readback['applied'], [])

    def test_unknown_component_rejected(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [1.0, 2.0]})
        with self.assertRaises(ValueError):
            geopackage.build_correction(
                decoded, [{'component': 'meta'}])

    def test_component_permissions_are_field_scoped(self):
        plan = geopackage.build_correction(None, [
            {'component': 'geometry'},
            {'component': 'crs'},
            {'component': 'envelope'},
        ])
        self.assertEqual(plan[0]['fields'], ['coordinates', 'geometries'])
        self.assertEqual(plan[1]['fields'], ['crs', 'meta'])
        self.assertEqual(plan[2]['fields'], ['bbox'])
        self.assertNotIn('bbox', plan[0]['fields'])
        self.assertNotIn('crs', plan[0]['fields'])


class TestCorrectedRoundTrip(unittest.TestCase):
    def test_rebuilt_blob_reads_back_both_srids(self):
        geometry = {
            'type': 'Point',
            'coordinates': [-122.0, 37.0],
            'meta': {'srid': 3857},
            'crs': {'type': 'name', 'properties': {'name': 'EPSG3857'}},
            'bbox': (-122.0, -122.0, 37.0, 37.0),
            'correction': {
                'origin': {
                    'gpkg_srid': 4326, 'wkb_srid': 3857,
                    'bbox': (-130.0, -120.0, 30.0, 40.0),
                },
                'header_srid': 3857, 'applied': [], 'warnings': [],
            },
        }
        blob = geopackage.dumps_corrected(geometry, big_endian=False)
        decoded = geopackage.decode(blob)

        self.assertEqual(decoded['gpkg_srid'], 3857)
        self.assertEqual(decoded['wkb_srid'], 3857)
        self.assertEqual(decoded['bbox'], (-122.0, -122.0, 37.0, 37.0))
        self.assertEqual(
            geopackage.loads(blob)['coordinates'], [-122.0, 37.0])

    def test_rebuilt_blob_does_not_serialize_correction(self):
        geometry = {
            'type': 'Point', 'coordinates': [1.0, 2.0],
            'meta': {'srid': 4326},
            'correction': {'origin': {}, 'applied': [], 'warnings': []},
        }
        blob = geopackage.dumps_corrected(geometry, big_endian=False)
        self.assertEqual(geopackage.loads(blob)['meta'], {'srid': 4326})


class TestReindexPlanning(unittest.TestCase):
    def test_unchanged_crs_keeps_window_signed_off(self):
        plan = geopackage.plan_reindex(
            [{'label': 'a', 'bbox': [0, 0, 1, 1]}],
            source_crs='EPSG:4326', target_crs='EPSG:4326')

        self.assertEqual(plan['reindex'], [])
        self.assertEqual(len(plan['deferred']), 1)
        self.assertFalse(plan['crs_changed'])

    def test_crs_change_reindexes_every_window(self):
        plan = geopackage.plan_reindex(
            [{'label': 'a', 'bbox': [0, 0, 1, 1]},
             {'label': 'b', 'bbox': [5, 5, 6, 6]}],
            source_crs='EPSG:4326', target_crs='EPSG:3857')

        self.assertEqual(len(plan['reindex']), 2)
        self.assertEqual(plan['deferred'], [])
        self.assertTrue(plan['crs_changed'])

    def test_conversion_reindexes_even_same_crs(self):
        plan = geopackage.plan_reindex(
            [{'label': 'a', 'bbox': [0, 0, 1, 1]}],
            source_crs='EPSG:4326', target_crs='EPSG:4326',
            conversion='EPSG:4326->EPSG:3857')

        self.assertEqual(len(plan['reindex']), 1)
        self.assertIn('conversion', plan['reindex'][0]['reason'])

    def test_window_registered_in_other_crs_is_reindexed(self):
        plan = geopackage.plan_reindex(
            [{'label': 'a', 'bbox': [0, 0, 1, 1], 'crs': 'EPSG3857'},
             {'label': 'b', 'bbox': [0, 0, 1, 1]}],
            source_crs='EPSG:4326', target_crs='EPSG:4326')

        self.assertEqual([w['label'] for w in plan['reindex']], ['a'])
        self.assertEqual([w['label'] for w in plan['deferred']], ['b'])


class TestQuerySelection(unittest.TestCase):
    def _blob(self, coordinates, bbox, header_srid=4326):
        header = struct.pack(
            '<BBBBI', 0x47, 0x50, 0, 0b00000011, header_srid)
        header += b''.join(struct.pack('<d', value) for value in bbox)
        return header + wkb.dumps(
            {'type': 'Point', 'coordinates': coordinates},
            big_endian=False)

    def test_wide_envelope_candidate_is_rejected_by_vertices(self):
        # Envelope overlaps the window, but the actual vertex does not.
        wide = self._blob([50.0, 50.0], [-1.0, 1.0, -1.0, 1.0])
        inside = self._blob([0.2, 0.2], [0.1, 0.3, 0.1, 0.3])
        result = geopackage.select_and_query(
            [wide, inside], [-0.5, -0.5, 0.5, 0.5], 'EPSG:4326')

        self.assertEqual(result['candidates'], [0, 1])
        self.assertEqual(result['selected'], [1])
        self.assertEqual(result['delivered'], [1])
        self.assertEqual(result['mismatched'], [])

    def test_query_window_refuses_mixed_crs(self):
        geometry = {'type': 'Point', 'coordinates': [1.0, 2.0]}
        with self.assertRaises(ValueError):
            geopackage.query_window(
                geometry, [-1, -1, 3, 3],
                window_crs='EPSG:4326', geometry_crs='EPSG:3857')

    def test_accepted_and_delivered_are_the_same_set(self):
        blobs = [
            self._blob([0.2, 0.2], [0.1, 0.3, 0.1, 0.3]),
            self._blob([5.0, 5.0], [4.9, 5.1, 4.9, 5.1]),
        ]
        result = geopackage.select_and_query(
            blobs, [-1, -1, 1, 1], 'EPSG:4326')

        self.assertEqual(result['selected'], result['delivered'])
        for label in result['delivered']:
            reread = geopackage.decode(result['readbacks'][label])
            self.assertEqual(reread['gpkg_srid'], 4326)

    def test_blob_in_unapproved_crs_is_not_delivered(self):
        good = self._blob([0.2, 0.2], [0.1, 0.3, 0.1, 0.3], header_srid=4326)
        foreign = self._blob([0.2, 0.2], [0.1, 0.3, 0.1, 0.3],
                             header_srid=3857)
        result = geopackage.select_and_query(
            [good, foreign], [-1, -1, 1, 1], 'EPSG:4326',
            approved_srid=4326)

        self.assertEqual(result['selected'], [0])
        self.assertEqual(result['delivered'], [0])
        self.assertEqual(result['mismatched'], [1])


class TestApprovedCoordinates(unittest.TestCase):
    def _decode(self, geometry, header_srid=4326, wkb_srid=None,
                bbox=None, envelope_indicator=None):
        flags = 0x01
        if bbox is not None:
            flags |= (envelope_indicator << 1)
        header = struct.pack(
            '<BBBBI', 0x47, 0x50, 0, flags, header_srid)
        if bbox is not None:
            header += b''.join(
                struct.pack('<d', value) for value in bbox)
        wkb_bytes = wkb.dumps(
            dict(geometry, meta={'srid': wkb_srid})
            if wkb_srid else geometry, big_endian=False)
        return geopackage.decode(header + wkb_bytes)

    def test_approved_coordinates_replace_vertices_only(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [1.0, 2.0]},
            wkb_srid=3857,
            bbox=(-1.0, 1.0, 1.0, 3.0), envelope_indicator=1)
        geometry, readback = geopackage.apply_correction(
            decoded, [{'component': 'geometry',
                       'coordinates': [3.0, 4.0, 5.0]}])

        self.assertEqual(geometry['coordinates'], [3.0, 4.0, 5.0])
        self.assertEqual(geometry['meta'], {'srid': 4326})
        self.assertEqual(geometry['bbox'], (-1.0, 1.0, 1.0, 3.0))
        self.assertEqual(
            readback['applied'][0]['fields'], ['coordinates'])

    def test_conversion_preserves_observed_z(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [10.0, 20.0, 7.0]})
        geometry, _readback = geopackage.apply_correction(
            decoded, [{'component': 'geometry'}],
            conversion='EPSG:4326->EPSG:3857')

        self.assertEqual(len(geometry['coordinates']), 3)
        self.assertEqual(geometry['coordinates'][2], 7.0)

    def test_2d_conversion_does_not_invent_z(self):
        decoded = self._decode(
            {'type': 'Point', 'coordinates': [10.0, 20.0]})
        geometry, _readback = geopackage.apply_correction(
            decoded, [{'component': 'geometry'}],
            conversion='EPSG:4326->EPSG:3857')

        self.assertEqual(len(geometry['coordinates']), 2)


class TestApprovedConversionFetch(unittest.TestCase):
    def _blob(self, coordinates, bbox, header_srid=4326):
        header = struct.pack(
            '<BBBBI', 0x47, 0x50, 0, 0b00000011, header_srid)
        header += b''.join(struct.pack('<d', value) for value in bbox)
        return header + wkb.dumps(
            {'type': 'Point', 'coordinates': coordinates},
            big_endian=False)

    def test_converted_readback_is_consistent_3857(self):
        import math
        radius = 6378137.0
        mx = math.radians(-122.0) * radius
        my = radius * math.log(
            math.tan(math.pi / 4 + math.radians(37.0) / 2))
        window = [mx - 50000, my - 50000, mx + 50000, my + 50000]
        blob = self._blob(
            [-122.0, 37.0], [-130.0, -120.0, 30.0, 40.0])

        result = geopackage.select_and_query(
            [blob], window, window_crs='EPSG:3857',
            approved_srid=4326, conversion='EPSG:4326->EPSG:3857')

        self.assertEqual(result['selected'], result['delivered'])
        rebuilt = geopackage.decode(result['readbacks'][0])
        self.assertEqual(rebuilt['gpkg_srid'], 3857)
        self.assertEqual(
            rebuilt['bbox'],
            geopackage._converted_envelope(
                (-130.0, -120.0, 30.0, 40.0),
                'EPSG:4326->EPSG:3857'))

    def test_source_crs_window_is_not_compared_to_3857_values(self):
        # Window registered in 4326 must not silently match 3857 vertices.
        blob = self._blob([-122.0, 37.0], [-130.0, -120.0, 30.0, 40.0])
        result = geopackage.select_and_query(
            [blob], [-1.0, 1.0, -1.0, 1.0], 'EPSG:4326',
            approved_srid=4326)
        self.assertEqual(result['selected'], [])
