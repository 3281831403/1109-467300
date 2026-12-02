# -*- coding: utf-8 -*-
"""
Tests for the confirmation-provenance inspection table.

These tests encode the submission convention from the task brief:

* container ``^{:checked true}`` is the default for entries below;
* entry-level metadata overrides; explicit ``:checked nil`` retracts the
  default (reading goes to re-inspection); a missing key keeps inheriting;
* equal readings stay separate records with distinct provenance;
* metadata on a leaf column stamps only that column;
* stacked metadata on one value is resolved nearest-first;
* judgments are invariant under compact/pretty re-serialization;
* a query returns the exact metadata site inherited or cleared;
* the legacy ``edn_format`` parse/dump metadata structure is untouched.
"""

from __future__ import absolute_import, division, print_function, unicode_literals

import csv
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from edn_format import (  # noqa: E402
    Keyword,
    MetadataValue,
    ImmutableDict,
    ImmutableList,
    loads,
    dumps,
    build_table,
    build_tables,
    build_default_table,
    resolve_path,
    locate_check,
    CONFIRMED,
    RECHECK,
    REJECTED,
    UNMARKED,
)
from edn_format.inspection import (  # noqa: E402
    main as inspection_main,
    default_fixture_path,
    format_path,
)

FIXTURE_PATH = default_fixture_path()
with open(FIXTURE_PATH, "r", encoding="utf-8") as _handle:
    FIXTURE_TEXT = _handle.read()


def pressure_rows(table):
    return [row for row in table.long_rows() if row["field"] == "pressure"]


class FixtureShapeTest(unittest.TestCase):
    def test_bundled_fixture_loads_three_original_observations(self):
        self.assertTrue(os.path.exists(FIXTURE_PATH))
        table = build_default_table()
        self.assertEqual(3, len(table))
        self.assertEqual(
            ["OBS-001", "OBS-002", "OBS-003"],
            [record.record_id for record in table.records],
        )
        self.assertEqual(["pressure", "temperature", "humidity"], table.fields)
        self.assertEqual(9, len(table.long_rows()))
        summary = table.summary()
        self.assertEqual(3, summary["records"])
        self.assertEqual(9, summary["readings"])
        self.assertEqual(
            {CONFIRMED: 7, RECHECK: 2, REJECTED: 0, UNMARKED: 0},
            summary["readings_by_verdict"],
        )
        self.assertEqual({RECHECK: 1, CONFIRMED: 2}, summary["records_by_status"])


class DuplicateValueProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.table = build_table(FIXTURE_TEXT)

    def test_equal_readings_remain_two_distinct_rows(self):
        rows = pressure_rows(self.table)
        equal = [row for row in rows if row["value"] == 101.3]
        self.assertEqual(2, len(equal))
        self.assertEqual(["OBS-001", "OBS-002"], [row["record_id"] for row in equal])
        self.assertEqual([1, 2], [row["row"] for row in equal])
        self.assertEqual("$[0].pressure", equal[0]["path"])
        self.assertEqual("$[1].pressure", equal[1]["path"])
        self.assertEqual("$[0]", equal[0]["record_path"])
        self.assertEqual("$[1]", equal[1]["record_path"])
        # A value-keyed table would collapse these two credentials into one.
        self.assertEqual(1, len({row["value"] for row in equal}))
        self.assertEqual(2, len({row["path"] for row in equal}))

    def test_first_equal_reading_uses_its_own_verified_mark(self):
        obs1_pressure = self.table.query(record_id="OBS-001", field="pressure")
        self.assertEqual(CONFIRMED, obs1_pressure.verdict)
        self.assertTrue(obs1_pressure.passed)
        self.assertEqual("own", obs1_pressure.origin)
        source = obs1_pressure.source
        self.assertIsNotNone(source)
        self.assertEqual((0, Keyword("pressure")), source.path)
        self.assertEqual("$[0].pressure", source.path_text)
        self.assertEqual(0, source.layer)
        self.assertEqual("cell", source.role)
        self.assertIs(True, source.declared)
        self.assertEqual(
            "calibration-2026-11",
            source.metadata[Keyword("verified-by")],
        )

    def test_second_equal_reading_inherits_container_default(self):
        obs2_pressure = self.table.query(record_id="OBS-002", field="pressure")
        self.assertEqual(CONFIRMED, obs2_pressure.verdict)
        self.assertEqual("container", obs2_pressure.origin)
        source = obs2_pressure.source
        self.assertEqual((), source.path)
        self.assertEqual("$", source.path_text)
        self.assertEqual("container", source.role)
        self.assertIs(True, source.declared)
        self.assertEqual(
            "batch-container",
            source.metadata[Keyword("default-source")],
        )
        # The two equal values point at different metadata locations.
        obs1 = self.table.query(record_id="OBS-001", field="pressure").source
        obs2 = source
        self.assertNotEqual(obs1.locator, obs2.locator)


class InheritanceAndRetractionTest(unittest.TestCase):
    def setUp(self):
        self.table = build_table(FIXTURE_TEXT)

    def test_explicit_nil_retracts_default_to_recheck(self):
        for field_name in ("temperature", "humidity"):
            resolution = self.table.query(record_id="OBS-001", field=field_name)
            self.assertEqual(RECHECK, resolution.verdict, field_name)
            self.assertTrue(resolution.needs_recheck)
            self.assertIsNone(resolution.checked)
            self.assertEqual("record", resolution.origin)
            source = resolution.source
            self.assertEqual((0,), source.path)
            self.assertEqual("$[0]", source.path_text)
            self.assertEqual("record", source.role)
            self.assertIsNone(source.declared)
            self.assertEqual(
                "container-default",
                source.metadata[Keyword("retracted")],
            )
            self.assertEqual("field", source.metadata[Keyword("site")])

        obs1 = self.table.records[0]
        self.assertEqual(RECHECK, obs1.status)

    def test_missing_checked_key_continues_inheritance(self):
        for field_name in ("pressure", "temperature", "humidity"):
            resolution = self.table.query(record_id="OBS-002", field=field_name)
            self.assertEqual(CONFIRMED, resolution.verdict, field_name)
            self.assertEqual("container", resolution.origin)
            self.assertEqual("$", resolution.source.path_text)

    def test_entry_metadata_without_checked_key_keeps_parent_default(self):
        edn_text = (
            '^{:checked true} '
            '[^{:source "field-note"} {:observation "A" :pressure 5}]'
        )
        table = build_table(edn_text)
        resolution = table.query(record_id="A", field="pressure")
        self.assertEqual(CONFIRMED, resolution.verdict)
        self.assertEqual("container", resolution.origin)
        self.assertEqual("$", resolution.source.path_text)
        declaring = [site for site in resolution.chain if site.declares_key]
        self.assertEqual(1, len(declaring))
        self.assertIs(True, declaring[0].declared)

    def test_container_level_nil_retracts_every_entry(self):
        edn_text = '^{:checked nil} [{:observation "A" :pressure 1} {:observation "B" :pressure 1}]'
        table = build_table(edn_text)
        for record_id in ("A", "B"):
            resolution = table.query(record_id=record_id, field="pressure")
            self.assertEqual(RECHECK, resolution.verdict)
            self.assertEqual("container", resolution.origin)
            self.assertEqual("$", resolution.source.path_text)
            self.assertIsNone(resolution.source.declared)
        self.assertEqual([RECHECK, RECHECK], [r.status for r in table.records])


class LeafScopeTest(unittest.TestCase):
    def setUp(self):
        self.table = build_table(FIXTURE_TEXT)

    def test_leaf_mark_stamps_only_its_own_column(self):
        pressure = self.table.query(record_id="OBS-001", field="pressure")
        temperature = self.table.query(record_id="OBS-001", field="temperature")
        humidity = self.table.query(record_id="OBS-001", field="humidity")

        self.assertEqual(CONFIRMED, pressure.verdict)
        self.assertEqual("$[0].pressure", pressure.source.path_text)
        self.assertEqual(RECHECK, temperature.verdict)
        self.assertEqual("$[0]", temperature.source.path_text)
        self.assertEqual(RECHECK, humidity.verdict)
        self.assertEqual("$[0]", humidity.source.path_text)

        # The verified pressure cell carries the leaf site; sibling columns
        # keep the entry-level retraction and must not be stamped by it.
        self.assertEqual(
            [site.path_text for site in pressure.chain if site.declares_key],
            ["$", "$[0]", "$[0].pressure"],
        )

    def test_leaf_metadata_does_not_spread_to_sibling_values(self):
        root = loads('^{:checked true} {:rec {:p ^{:checked true} 7 :q 8}}')
        leaf_p = resolve_path(root, (Keyword("rec"), Keyword("p")))
        sibling_q = resolve_path(root, (Keyword("rec"), Keyword("q")))
        self.assertEqual(CONFIRMED, leaf_p.verdict)
        self.assertEqual(
            (Keyword("rec"), Keyword("p")), leaf_p.source.path
        )
        self.assertEqual("cell", leaf_p.source.role)
        self.assertEqual(CONFIRMED, sibling_q.verdict)
        self.assertEqual((), sibling_q.source.path)
        self.assertEqual("container", sibling_q.source.role)


class StackedMetadataTest(unittest.TestCase):
    def setUp(self):
        self.table = build_table(FIXTURE_TEXT)

    def test_fixture_double_nesting_closest_declaration_wins(self):
        resolution = self.table.query(record_id="OBS-003", field="pressure")
        self.assertEqual(CONFIRMED, resolution.verdict)
        source = resolution.source
        self.assertEqual((2, Keyword("pressure")), source.path)
        self.assertEqual(0, source.layer)
        self.assertEqual("nearest", source.metadata[Keyword("layer")])

        cell_sites = [
            site for site in resolution.chain
            if site.path == (2, Keyword("pressure"))
        ]
        self.assertEqual([1, 0], [site.layer for site in cell_sites])
        outer, inner = sorted(cell_sites, key=lambda site: site.layer, reverse=True)
        self.assertEqual("outer", outer.metadata[Keyword("layer")])
        self.assertIsNone(outer.declared)
        self.assertEqual("nearest", inner.metadata[Keyword("layer")])
        self.assertIs(True, inner.declared)

        pressure_row = next(
            row for row in self.table.long_rows()
            if row["record_id"] == "OBS-003" and row["field"] == "pressure"
        )
        self.assertEqual(0, pressure_row["source_layer"])
        self.assertEqual(2, pressure_row["source_stack_size"])
        self.assertIn("最近L0（共2层）", self.table.to_markdown())

    def test_stacked_true_over_nil_inner_wins(self):
        resolution = resolve_path(loads("^{:checked nil} ^{:checked true} 42"), ())
        self.assertEqual(CONFIRMED, resolution.verdict)
        self.assertIs(True, resolution.checked)
        self.assertEqual(0, resolution.source.layer)
        self.assertEqual(ImmutableDict({Keyword("checked"): True}), resolution.source.metadata)
        self.assertEqual([1, 0], [site.layer for site in resolution.chain])

    def test_stacked_nil_over_true_inner_retracts(self):
        resolution = resolve_path(loads("^{:checked true} ^{:checked nil} 42"), ())
        self.assertEqual(RECHECK, resolution.verdict)
        self.assertIsNone(resolution.checked)
        self.assertEqual(0, resolution.source.layer)
        self.assertEqual(ImmutableDict({Keyword("checked"): None}), resolution.source.metadata)
        self.assertEqual(
            ImmutableDict({Keyword("checked"): True}),
            resolution.chain[0].metadata,
        )

    def test_explicit_false_is_rejected(self):
        resolution = resolve_path(loads("^{:checked false} 5"), ())
        self.assertEqual(REJECTED, resolution.verdict)
        self.assertIs(False, resolution.checked)


class FormatInvarianceTest(unittest.TestCase):
    def signature(self, table):
        return {
            (row["record_path"], row["field"]): (
                row["verdict"],
                row["source_location"],
                row["source_layer"],
                row["checked"],
                row["origin"],
            )
            for row in table.long_rows()
        }

    def test_compact_and_pretty_send_formats_judge_identically(self):
        original = build_table(FIXTURE_TEXT)
        parsed = loads(FIXTURE_TEXT)
        compact_text = dumps(parsed)
        pretty_text = dumps(parsed, indent=2)
        pretty4_text = dumps(parsed, indent=4)

        self.assertNotIn("\n", compact_text)
        self.assertIn("\n", pretty_text)
        self.assertIn("\n", pretty4_text)

        compact_table = build_table(compact_text)
        pretty_table = build_table(pretty_text)
        pretty4_table = build_table(pretty4_text)
        parsed_root_table = build_table(parsed)

        expected = self.signature(original)
        self.assertEqual(expected, self.signature(compact_table))
        self.assertEqual(expected, self.signature(pretty_table))
        self.assertEqual(expected, self.signature(pretty4_table))
        self.assertEqual(expected, self.signature(parsed_root_table))

        # The winning metadata identity is stable as well.
        for table in (compact_table, pretty_table, pretty4_table):
            pressure = table.query(record_id="OBS-001", field="pressure")
            self.assertEqual("$[0].pressure", pressure.source.path_text)
            self.assertEqual(
                "calibration-2026-11",
                pressure.source.metadata[Keyword("verified-by")],
            )
            temperature = table.query(record_id="OBS-001", field="temperature")
            self.assertEqual(RECHECK, temperature.verdict)
            self.assertEqual("$[0]", temperature.source.path_text)

    def test_whitespace_and_comments_do_not_affect_resolution(self):
        spaced = """
        ^{:checked true} ,,,
        [ ^{:checked nil}
          {:observation "X" :pressure 9
           ; a comment inside the record
           :temperature 1.0}
          {:observation "Y" :pressure 9} ]
        """
        table = build_table(spaced)
        x_pressure = table.query(record_id="X", field="pressure")
        y_pressure = table.query(record_id="Y", field="pressure")
        self.assertEqual(RECHECK, x_pressure.verdict)
        self.assertEqual("$[0]", x_pressure.source.path_text)
        self.assertEqual(CONFIRMED, y_pressure.verdict)
        self.assertEqual("$", y_pressure.source.path_text)


class QueryApiTest(unittest.TestCase):
    def setUp(self):
        self.table = build_table(FIXTURE_TEXT)

    def test_query_path_accepts_string_segments(self):
        resolution = self.table.query_path([0, "pressure"])
        self.assertEqual(CONFIRMED, resolution.verdict)
        self.assertEqual("$[0].pressure", resolution.path_text)

    def test_query_by_row_ordinal(self):
        resolution = self.table.query(row=2, field="humidity")
        self.assertEqual(CONFIRMED, resolution.verdict)
        self.assertEqual("$", resolution.source.path_text)
        reading = self.table.query_reading(row=2, field="pressure")
        self.assertEqual(101.3, reading.value)

    def test_module_level_locate_check(self):
        resolution = resolve_path(
            loads(FIXTURE_TEXT),
            (0, Keyword("temperature")),
        )
        self.assertEqual(RECHECK, resolution.verdict)
        self.assertEqual("$[0]", resolution.source.path_text)
        located = locate_check(FIXTURE_TEXT, (0, "humidity"))
        self.assertEqual(RECHECK, located.verdict)

    def test_query_unknown_record_or_column_raises(self):
        with self.assertRaises(KeyError):
            self.table.query(record_id="MISSING", field="pressure")
        with self.assertRaises(KeyError):
            self.table.query(record_id="OBS-001", field="does-not-exist")
        with self.assertRaises(ValueError):
            self.table.query(record_id="OBS-001")


class MultipleDocumentsTest(unittest.TestCase):
    def test_simultaneous_top_level_measurements_stay_separate(self):
        text = (
            '^{:checked true} [{:observation "A" :pressure 1}]\n'
            '^{:checked nil} [{:observation "B" :pressure 1}]'
        )
        tables = build_tables(text)
        self.assertEqual(2, len(tables))
        first, second = tables
        self.assertEqual(["A"], [r.record_id for r in first.records])
        self.assertEqual(["B"], [r.record_id for r in second.records])
        a = first.query(record_id="A", field="pressure")
        b = second.query(record_id="B", field="pressure")
        self.assertEqual(CONFIRMED, a.verdict)
        self.assertIs(True, a.checked)
        self.assertEqual(RECHECK, b.verdict)
        self.assertIsNone(b.checked)
        self.assertIsNone(b.source.declared)
        self.assertEqual("$", b.source.path_text)


class RenderingTest(unittest.TestCase):
    def setUp(self):
        self.table = build_table(FIXTURE_TEXT)

    def test_markdown_table_contains_provenance(self):
        markdown = self.table.to_markdown()
        for fragment in (
            "OBS-001",
            "OBS-002",
            "OBS-003",
            "101.3",
            "需复检",
            "$[0].pressure",
            "$[0]",
            "calibration-2026-11",
            "nearest",
        ):
            self.assertIn(fragment, markdown, fragment)
        data_lines = [
            line for line in markdown.splitlines()
            if line.startswith("| ") and "OBS-" in line
        ]
        self.assertEqual(9, len(data_lines))

    def test_wide_markdown_shows_value_verdict_source(self):
        wide = self.table.to_wide_markdown()
        self.assertIn("101.3 / 已确认通过 / $[0].pressure", wide)
        self.assertIn("21.5 / 需复检 / $[0]", wide)
        self.assertIn("101.3 / 已确认通过 / $", wide)

    def test_csv_is_parseable_with_nine_rows(self):
        csv_text = self.table.to_csv()
        reader = csv.DictReader(io.StringIO(csv_text))
        rows = list(reader)
        self.assertEqual(9, len(rows))
        obs1_temp = next(
            row for row in rows
            if row["record_id"] == "OBS-001" and row["field"] == "temperature"
        )
        self.assertEqual("recheck", obs1_temp["verdict"])
        self.assertEqual("nil", obs1_temp["checked"])
        self.assertEqual("$[0]", obs1_temp["source_location"])
        metadata = json.loads(obs1_temp["source_metadata"])
        self.assertIsNone(metadata["checked"])
        self.assertEqual("container-default", metadata["retracted"])

    def test_dict_payload_is_json_serializable(self):
        payload = self.table.to_dict()
        encoded = json.dumps(payload, ensure_ascii=False)
        decoded = json.loads(encoded)
        self.assertEqual(3, len(decoded["records"]))
        self.assertEqual(9, len(decoded["rows"]))
        verdicts = {row["verdict"] for row in decoded["rows"]}
        self.assertEqual({CONFIRMED, RECHECK}, verdicts)


class CliTest(unittest.TestCase):
    def test_cli_csv_on_bundled_fixture(self):
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = inspection_main(["--format", "csv"])
        self.assertEqual(0, exit_code)
        text = output.getvalue()
        self.assertIn("OBS-001", text)
        self.assertIn("recheck", text)
        self.assertIn("$[0].pressure", text)

    def test_cli_query_returns_provenance_json(self):
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = inspection_main(["--query", "OBS-002:pressure"])
        self.assertEqual(0, exit_code)
        payload = json.loads(output.getvalue())
        self.assertEqual(CONFIRMED, payload["verdict"])
        self.assertEqual("$", payload["source"]["location"])
        self.assertEqual("container", payload["source"]["role"])

    def test_cli_query_row_spec(self):
        output = io.StringIO()
        with redirect_stdout(output):
            inspection_main(["--query", "1:temperature"])
        payload = json.loads(output.getvalue())
        self.assertEqual(RECHECK, payload["verdict"])
        self.assertEqual("$[0]", payload["source"]["location"])

    def test_cli_on_explicit_fixture_path(self):
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = inspection_main([FIXTURE_PATH, "--format", "json"])
        self.assertEqual(0, exit_code)
        payload = json.loads(output.getvalue())
        self.assertEqual(FIXTURE_PATH, payload["source"])
        self.assertEqual(3, len(payload["records"]))
        self.assertEqual(9, len(payload["rows"]))


class LegacyCompatibilityTest(unittest.TestCase):
    def test_legacy_metadata_value_structure_preserved(self):
        obj = loads("^{:checked true} [1 2]")
        self.assertIsInstance(obj, MetadataValue)
        self.assertEqual(ImmutableDict({Keyword("checked"): True}), obj.metadata)
        self.assertEqual(ImmutableList([1, 2]), obj.value)
        self.assertEqual("^{:checked true} [1 2]", dumps(obj))

    def test_legacy_nested_metadata_still_round_trips(self):
        edn_text = "^{:meta ^{:inner true} {}} :foo"
        obj = loads(edn_text)
        self.assertIsInstance(obj, MetadataValue)
        self.assertIsInstance(obj.metadata[Keyword("meta")], MetadataValue)
        self.assertEqual(Keyword("foo"), obj.value)
        self.assertEqual(edn_text, dumps(obj))

    def test_path_formatting(self):
        self.assertEqual("$", format_path(()))
        self.assertEqual("$[0].pressure", format_path((0, Keyword("pressure"))))
        self.assertEqual('$["a b"]', format_path((Keyword("a b"),)))

    def test_build_table_rejects_non_record_shape(self):
        with self.assertRaises(ValueError):
            build_table("42")
        with self.assertRaises(ValueError):
            build_table("{:a 1}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
