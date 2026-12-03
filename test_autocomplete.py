# coding: utf-8
"""Tests for the pyuca paged collation-aware goods-name autocomplete index.

The scenarios mirror the task specification:

* ``c`` must reach names whose first collation unit is the contraction ``ch``
  defined by the designated sort table, not just names in the ``c`` segment;
* NFC and NFD saved forms of combining accents compare equal at primary level;
* ``ß`` expands to the same two primary weights as ``ss``;
* a name that needs one more real character (a decomposed combining sequence
  that the table merges into one unit) is still matched on primary weights;
* duplicate record numbers keep only the first actual name;
* results are ordered by the whole name's full sort key and record number,
  limited to ten;
* queries touch only the relevant pages and never full-key long names.
"""

from __future__ import unicode_literals

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from pyuca import Collator
from pyuca.autocomplete import (
    GoodsNameIndex,
    autocomplete_goods_names,
    primary_weights,
)
from pyuca.autocomplete import main as index_main


WORKSPACE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TABLE = os.path.join(WORKSPACE, "pyuca", "allkeys-9.0.0.txt")

ACUTE = chr(0x0301)
BREVE = chr(0x0306)
CYRILLIC_I = chr(0x0438)
NFD_CAFE = "cafe" + ACUTE
NFD_SHORT_I = CYRILLIC_I + BREVE

CH_CONTRACTION_LINE = "0063 0068 ; [.1C7B.0020.0002] # custom ch unit\n"

ROSTER = [
    ("R-c-cedar", "cedar"),
    ("R-c-coconut", "coconut"),
    ("R-ch-chips", "chips"),
    ("R-ch-chocolate", "chocolate"),
    ("R-d-dog", "dog"),
    ("A-plain", "cafe"),
    ("A-nfc", "café"),
    ("A-nfd", NFD_CAFE),
    ("S-ss", "ssmooth"),
    ("S-beta", "ßock"),
    ("Y-pre", "йogurt"),
    ("Y-nfd", NFD_SHORT_I + "ogurt"),
    ("D1", "first-dup-name"),
    ("D1", "second-dup-name"),
    ("Z-last", "zzz-goods"),
]

C_QUERY_ORDER = [
    "A-plain",
    "A-nfc",
    "A-nfd",
    "R-c-cedar",
    "R-c-coconut",
    "R-ch-chips",
    "R-ch-chocolate",
]


class TestPrimaryWeightSemantics(unittest.TestCase):

    def setUp(self):
        self.collator = Collator()

    def test_ss_and_sharp_s_share_two_primary_weights(self):
        self.assertEqual(
            primary_weights(self.collator, "ss"),
            (0x1E71, 0x1E71),
        )
        self.assertEqual(
            primary_weights(self.collator, "ß"),
            primary_weights(self.collator, "ss"),
        )

    def test_accent_forms_are_primary_equivalent(self):
        plain = primary_weights(self.collator, "cafe")
        nfc = primary_weights(self.collator, "café")
        nfd = primary_weights(self.collator, NFD_CAFE)
        self.assertEqual(plain, nfc)
        self.assertEqual(nfc, nfd)
        self.assertEqual(plain, (0x1C7A, 0x1C47, 0x1CE5, 0x1CAA))

    def test_precomposed_short_i_matches_decomposed_sequence(self):
        precomposed = primary_weights(self.collator, "й")
        decomposed = primary_weights(self.collator, NFD_SHORT_I)
        self.assertEqual(precomposed, decomposed)
        self.assertEqual(precomposed, (0x208D,))
        self.assertNotEqual(
            primary_weights(self.collator, CYRILLIC_I), (0x208D,)
        )


class CustomChTableTestBase(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="gsb-goods-index-")
        self.table_path = os.path.join(self.temp_dir, "ch-allkeys.txt")
        with open(DEFAULT_TABLE, "r", encoding="utf-8") as source:
            table_text = source.read()
        with open(self.table_path, "w", encoding="utf-8") as target:
            target.write(table_text)
            if not table_text.endswith("\n"):
                target.write("\n")
            target.write(CH_CONTRACTION_LINE)
        self.collator = Collator(filename=self.table_path)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def page_of(self, index, record_id):
        for page in index._source.pages:
            for record in page:
                if record.record_id == record_id:
                    return record.page
        raise KeyError(record_id)

    def build_index(self, page_size=4, **kwargs):
        return GoodsNameIndex.build(
            ROSTER,
            collator=self.collator,
            page_size=page_size,
            **kwargs,
        )


class TestContractionAndPrefix(CustomChTableTestBase):

    def test_c_query_includes_ch_names_and_reports_real_prefix(self):
        index = self.build_index(page_size=4)
        result = index.query("c")

        returned_ids = [item.record_id for item in result.items]
        self.assertEqual(returned_ids, C_QUERY_ORDER)

        by_id = {item.record_id: item for item in result.items}
        self.assertEqual(by_id["R-ch-chips"].prefix, "c")
        self.assertEqual(by_id["R-ch-chocolate"].prefix, "c")
        self.assertEqual(by_id["R-c-cedar"].prefix, "c")
        self.assertEqual(
            by_id["R-ch-chips"].primary_weights, (0x1C7A,)
        )
        self.assertEqual(
            by_id["R-ch-chocolate"].primary_weights, (0x1C7A,)
        )

        self.assertIn((0x1C7B,), result.target_primary_keys)

        ch_page = self.page_of(index, "R-ch-chips")
        c_page = self.page_of(index, "R-c-cedar")
        z_page = self.page_of(index, "Z-last")
        self.assertIn(ch_page, result.touched_pages)
        self.assertIn(c_page, result.touched_pages)
        self.assertNotIn(z_page, result.touched_pages)

    def test_ch_region_is_outside_c_sort_segment(self):
        c_key = self.collator.sort_key("c")
        ch_key = self.collator.sort_key("ch")
        self.assertNotEqual(c_key[0], ch_key[0])
        self.assertLess(c_key, ch_key)
        self.assertEqual(ch_key[0], 0x1C7B)

    def test_ss_query_matches_sharp_s_with_one_real_prefix(self):
        index = self.build_index(page_size=3)
        result = index.query("ss")

        by_id = {item.record_id: item for item in result.items}
        self.assertEqual(
            [item.record_id for item in result.items], ["S-ss", "S-beta"]
        )
        self.assertEqual(by_id["S-ss"].prefix, "ss")
        self.assertEqual(by_id["S-ss"].primary_weights, (0x1E71, 0x1E71))
        self.assertEqual(by_id["S-beta"].prefix, "ß")
        self.assertEqual(
            by_id["S-beta"].primary_weights, (0x1E71, 0x1E71)
        )

    def test_accent_forms_match_with_their_true_stored_prefix(self):
        index = self.build_index()
        result = index.query("café")

        by_id = {item.record_id: item for item in result.items}
        self.assertEqual(
            set(by_id), {"A-plain", "A-nfc", "A-nfd"}
        )
        self.assertEqual(by_id["A-plain"].prefix, "cafe")
        self.assertEqual(by_id["A-nfc"].prefix, "café")
        self.assertEqual(by_id["A-nfd"].prefix, "cafe")
        expected_weights = (0x1C7A, 0x1C47, 0x1CE5, 0x1CAA)
        for item in result.items:
            self.assertEqual(item.primary_weights, expected_weights)

    def test_decomposed_name_eats_one_more_real_character(self):
        index = self.build_index()
        result = index.query("й")

        by_id = {item.record_id: item for item in result.items}
        self.assertEqual(set(by_id), {"Y-pre", "Y-nfd"})
        self.assertEqual(by_id["Y-pre"].prefix, "й")
        self.assertEqual(by_id["Y-nfd"].prefix, NFD_SHORT_I)
        self.assertEqual(len(by_id["Y-nfd"].prefix), 2)
        self.assertEqual(
            by_id["Y-nfd"].primary_weights, (0x208D,)
        )


class TestOrderingDedupeAndLimit(unittest.TestCase):

    def test_top_ten_ordered_by_full_sort_key_and_record_id(self):
        roster = [
            ("ID%02d" % number, "widget-%02d" % number)
            for number in range(15)
        ]
        index = GoodsNameIndex.build(roster, page_size=5)
        result = index.query("widget-")

        self.assertEqual(result.total_matches, 15)
        self.assertEqual(len(result.items), 10)
        self.assertEqual(
            [item.record_id for item in result.items],
            ["ID%02d" % number for number in range(10)],
        )
        ordered_keys = [
            (item.sort_key, item.record_id) for item in result.items
        ]
        self.assertEqual(ordered_keys, sorted(ordered_keys))

        paged = index.query("widget-", limit=3, offset=5)
        self.assertEqual(
            [item.record_id for item in paged.items],
            ["ID05", "ID06", "ID07"],
        )

    def test_duplicate_record_id_keeps_first_actual_name(self):
        index = GoodsNameIndex.build(ROSTER, page_size=4)

        self.assertEqual(index.record_count, len(ROSTER) - 1)
        duplicates = [
            record
            for page in index._source.pages
            for record in page
            if record.record_id == "D1"
        ]
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(duplicates[0].name, "first-dup-name")

        result = index.query("f")
        d1_items = [
            item for item in result.items if item.record_id == "D1"
        ]
        self.assertEqual(len(d1_items), 1)
        self.assertEqual(d1_items[0].name, "first-dup-name")
        self.assertEqual(d1_items[0].prefix, "f")

    def test_result_carries_audit_fields(self):
        index = GoodsNameIndex.build(
            [("R1", "chai"), ("R2", "coffee")],
            collator=Collator(),
            page_size=2,
        )
        result = index.query("c", limit=10)
        self.assertTrue(result.query_primary_weights)
        for item in result.items:
            self.assertIsInstance(item.prefix, str)
            self.assertTrue(item.primary_weights)
            self.assertTrue(item.sort_key)
            self.assertGreaterEqual(item.page, 0)
            serialized = item.to_dict()
            self.assertIn("primary_weights", serialized)
            self.assertIn("prefix", serialized)
            self.assertEqual(result.to_dict()["query"], "c")


class TestDiskAndPaging(CustomChTableTestBase):

    def test_save_open_queries_only_touched_page_files(self):
        index = self.build_index(page_size=4)
        index_directory = os.path.join(self.temp_dir, "index")
        index.save(index_directory)

        manifest_path = os.path.join(index_directory, "manifest.json")
        with open(manifest_path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
        self.assertEqual(manifest["format"], "pyuca-goods-name-index/1")
        self.assertEqual(len(manifest["pages"]), 4)
        self.assertTrue(
            os.path.exists(
                os.path.join(
                    index_directory, "pages", "page-000000.jsonl"
                )
            )
        )

        disk_index = GoodsNameIndex.open(index_directory)
        result = disk_index.query("c")

        memory_result = index.query("c")
        self.assertEqual(
            [item.record_id for item in result.items],
            [item.record_id for item in memory_result.items],
        )
        self.assertEqual(result.touched_pages, memory_result.touched_pages)
        self.assertEqual(
            disk_index._source.loaded_pages, list(result.touched_pages)
        )

        z_page = self.page_of(index, "Z-last")
        self.assertNotIn(z_page, result.touched_pages)
        self.assertNotIn(z_page, disk_index._source.loaded_pages)

    def test_query_does_not_full_key_long_names(self):
        long_name = "a" + "z" * 100000
        index = GoodsNameIndex.build(
            [("LONG", long_name), ("SHORT", "mop")],
            page_size=2,
        )

        original_elements = index._collator.collation_elements
        observed_lengths = []

        def counting_elements(normalized_string):
            observed_lengths.append(len(normalized_string))
            return original_elements(normalized_string)

        index._collator.collation_elements = counting_elements
        result = index.query("a")

        self.assertEqual(
            [item.record_id for item in result.items], ["LONG"]
        )
        self.assertEqual(result.items[0].prefix, "a")
        self.assertTrue(observed_lengths)
        self.assertLess(max(observed_lengths), 32)
        self.assertNotIn(len(long_name), observed_lengths)


class TestFileAndCli(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="gsb-goods-cli-")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_chinese_header_csv_build_and_json_query(self):
        roster_path = os.path.join(self.temp_dir, "roster.csv")
        with open(
            roster_path, "w", encoding="utf-8-sig", newline=""
        ) as handle:
            handle.write("原记录号,货名\n")
            handle.write("G1,céléphant\n")
            handle.write("G2,chou\n")
            handle.write("G3,sservice\n")
            handle.write("G4,ßervice\n")

        index_dir = os.path.join(self.temp_dir, "idx")
        build_output = io.StringIO()
        with contextlib.redirect_stdout(build_output):
            build_rc = index_main(
                ["build", roster_path, index_dir, "--page-size", "2"]
            )
        self.assertEqual(build_rc, 0)
        self.assertIn("built 4 records", build_output.getvalue())

        query_output = io.StringIO()
        with contextlib.redirect_stdout(query_output):
            query_rc = index_main(
                ["query", index_dir, "c", "--limit", "10", "--json"]
            )
        self.assertEqual(query_rc, 0)
        payload = json.loads(query_output.getvalue())
        ids = [item["record_id"] for item in payload["items"]]
        self.assertIn("G1", ids)
        self.assertIn("G2", ids)
        self.assertTrue(payload["touched_pages"])

        ss_output = io.StringIO()
        with contextlib.redirect_stdout(ss_output):
            index_main(["query", index_dir, "ss", "--json"])
        ss_payload = json.loads(ss_output.getvalue())
        ss_ids = {item["record_id"] for item in ss_payload["items"]}
        self.assertEqual(ss_ids, {"G3", "G4"})

    def test_one_shot_entry_point(self):
        result = autocomplete_goods_names(
            [("1", "cafe"), ("2", "café"), ("3", "chai")],
            "c",
            collator=Collator(),
        )
        self.assertEqual(
            {item.record_id for item in result.items}, {"1", "2", "3"}
        )
        chai = next(
            item for item in result.items if item.record_id == "3"
        )
        self.assertEqual(chai.prefix, "c")


if __name__ == "__main__":
    unittest.main()
