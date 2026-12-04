"""Tests for the survey ``reading`` KML source reconciliation.

Run with the project virtualenv (or any Python 3.9+ with the workspace on
``sys.path``)::

    .venv/bin/python -m unittest discover -s tests -v

The end-to-end XML acceptance script ``verify_reading_merge.py`` is exercised
as one test so the same 120 ordinary-XML checks run under the unittest entry
point as well.
"""

import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import simplekml  # noqa: E402
from simplekml import Kml, Types  # noqa: E402
from simplekml.reading import (  # noqa: E402
    ColumnSpec,
    PublicContract,
    PolicySet,
    Ticket,
    convert_decimal,
    format_canonical,
    load_json,
    load_tickets,
    merge_reading_sources,
    read_source,
    read_sources,
    reconcile,
    build_merged_kml,
)

FIXTURES = ROOT / "fixtures"
SOURCES = FIXTURES / "sources"


class ConversionTests(unittest.TestCase):
    def test_tonnes_to_kilograms(self):
        self.assertEqual(convert_decimal("3.5", {"kind": "scale", "factor": "1000"}),
                         Decimal("3500.0"))
        self.assertEqual(format_canonical(Decimal("3500.0"), "float"), "3500.0")

    def test_integer_kilograms_remain_integral_for_int_declaration(self):
        self.assertEqual(format_canonical(Decimal("3500"), "int"), "3500")
        with self.assertRaises(ValueError):
            format_canonical(Decimal("3500.5"), "int")

    def test_fahrenheit_to_celsius_conflict_values(self):
        converted = [convert_decimal(v, {"kind": "fahrenheit_to_celsius"})
                     for v in ("50.0", "54.0", "57.0", "60.0")]
        self.assertAlmostEqual(float(converted[0]), 10.0, places=6)
        self.assertNotAlmostEqual(float(converted[1]), 12.5, places=2)
        self.assertNotAlmostEqual(float(converted[2]), 14.0, places=2)
        self.assertNotAlmostEqual(float(converted[3]), 15.5, places=2)


class SchemaWritingLayerTests(unittest.TestCase):
    def test_schema_url_normalization_avoids_double_hash(self):
        sd = simplekml.SchemaData("#reading_public")
        self.assertEqual(sd.schemaurl, "#reading_public")
        sd.schemaurl = "reading_private_yi"
        self.assertEqual(sd.schemaurl, "#reading_private_yi")
        self.assertEqual(sd._kml["schemaUrl"], "reading_private_yi")

    def test_extended_data_supports_public_and_private_blocks(self):
        kml = Kml()
        doc = kml.document
        public = doc.newschema(name="pub", id="pub_id")
        public.newsimplefield("load_kg", Types.float)
        private = doc.newschema(name="priv", id="priv_id")
        private.newsimplefield("load", Types.string)
        folder = doc.newfolder(name="F")
        track = folder.newgxtrack(name="T")
        track.newwhen(["2026-01-01T00:00:00Z"])
        track.newgxcoord([(1.0, 2.0, 3.0)])
        primary = track.extendeddata.schemadata
        primary.schemaurl = "pub_id"
        primary.newsimpledata("load_kg", "3500.0")
        extra = track.extendeddata.newschemadata("#priv_id")
        extra.newsimpledata("load", "3.5")
        xml = kml.kml(format=True)
        ET.fromstring(xml)  # well-formed
        self.assertIn('schemaUrl="#pub_id"', xml)
        self.assertIn('schemaUrl="#priv_id"', xml)
        self.assertEqual(xml.count("<SchemaData"), 2)
        self.assertIn("<SimpleData name=\"load\">3.5</SimpleData>", xml)

    def test_upstream_style_track_generation_still_works(self):
        kml = Kml(name="regression")
        schema = kml.newschema()
        schema.newgxsimplearrayfield("heartrate", Types.int)
        folder = kml.document.newfolder(name="Tracks")
        track = folder.newgxtrack(name="demo")
        track.newwhen(["2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"])
        track.newgxcoord([(-122.2, 37.3, 156.0), (-122.21, 37.31, 152.0)])
        track.extendeddata.schemadata.schemaurl = schema.id
        track.extendeddata.schemadata.newgxsimplearraydata("heartrate", [86, 103])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "regression.kml"
            kml.save(str(path))
            parsed = ET.parse(path)
            self.assertIsNotNone(parsed.getroot())


class FixturePipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = PublicContract.from_dict(load_json(FIXTURES / "contract.json"))
        cls.policies = PolicySet.load(FIXTURES / "policies.json")
        cls.tickets = load_tickets(FIXTURES / "tickets.json")
        cls.before = load_tickets(FIXTURES / "tickets_before_replacement.json")
        cls.files = sorted(SOURCES.glob("*.kml"))

    def test_each_source_uses_file_local_reading(self):
        for path in self.files:
            bundle = read_source(path)
            self.assertIn("reading", bundle.schemas, path.name)
            self.assertEqual(bundle.schemas["reading"].name, "reading")

    def test_load_three_way_reconciliation(self):
        outcome = merge_reading_sources(
            self.files, contract=self.contract, tickets=self.tickets, policies=self.policies)
        content = outcome.result.public_content()
        # 甲 3.5 t -> 3500 kg ; 丙 3500 kg -> same public column, numerically equal.
        jia = content["jia__JIA-PT-LOAD"]["load_kg"]["scalar"]
        bing = content["bing__BING-PT-LOAD"]["load_kg"]["scalar"]
        self.assertAlmostEqual(float(jia), 3500.0)
        self.assertAlmostEqual(float(bing), 3500.0)
        # 乙's grade text never reaches the public load column.
        yi_grade = content["yi__YI-PT-GRADE"]
        self.assertNotIn("load_kg", yi_grade)
        yi_short = content["yi__YI-TRK-SHORT"]
        self.assertNotIn("temp_c", yi_short)  # short array withheld
        self.assertEqual(yi_short["observer"]["scalar"], "乙-观测员08")
        yi_ok = content["yi__YI-TRK-OK"]["temp_c"]["array"]
        self.assertEqual([float(v) for v in yi_ok], [18.0, 18.6, 19.1, 19.8, 20.3])

    def test_conflict_withholds_and_replacement_fills(self):
        before = merge_reading_sources(
            self.files, contract=self.contract, tickets=self.before, policies=self.policies)
        ding_before = before.result.feature_result("ding__DING-TRK-CF").decisions["temp_c"]
        self.assertEqual(ding_before.status, "withheld")
        self.assertEqual(ding_before.reason, "conflicting_conversions")

        after = merge_reading_sources(
            self.files, contract=self.contract, tickets=self.tickets, policies=self.policies)
        ding_after = after.result.feature_result("ding__DING-TRK-CF").decisions["temp_c"]
        self.assertEqual(ding_after.status, "approved")
        self.assertEqual(ding_after.reason, "replacement_applied")
        self.assertEqual([float(v) for v in ding_after.array], [10.0, 12.5, 14.0, 15.5])

    def test_swapped_file_order_is_content_and_byte_identical(self):
        a = merge_reading_sources(
            self.files, contract=self.contract, tickets=self.tickets, policies=self.policies)
        b = merge_reading_sources(
            list(reversed(self.files)), contract=self.contract,
            tickets=self.tickets, policies=self.policies)
        self.assertEqual(a.result.public_content(), b.result.public_content())
        self.assertEqual(a.xml, b.xml)

    def test_reconcile_is_deterministic_across_bundle_order(self):
        bundles_a = read_sources(self.files, policies=self.policies)
        bundles_b = read_sources(list(reversed(self.files)), policies=self.policies)
        ra = reconcile(bundles_a, self.contract, self.tickets, self.policies)
        rb = reconcile(bundles_b, self.contract, self.tickets, self.policies)
        self.assertEqual([b.source_id for b in ra.bundles],
                         ["bing", "ding", "jia", "yi"])
        self.assertEqual([b.source_id for b in rb.bundles],
                         ["bing", "ding", "jia", "yi"])
        self.assertEqual(ra.public_content(), rb.public_content())

    def test_full_ordinary_xml_acceptance_verifier_passes(self):
        import verify_reading_merge as verifier
        failures = verifier.run_checks(verbose=False)
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main(verbosity=2)
