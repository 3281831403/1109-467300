#!/usr/bin/env python
"""Acceptance tests for the shared sampler palette tool."""

import itertools
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(HERE, "..", "..", "code")
sys.path.insert(0, CODE)

import png
import samplepalette as sp

SPEC = os.path.join(HERE, "sampler-spec.json")
BASE = HERE


def _brute_minimum(targets):
    """Independent minimum by exhaustive search over valid code sets."""
    groups = {}
    valid = {}
    for index, t in enumerate(targets):
        valid[index] = set(sp._valid_codes(t))
        groups.setdefault(t["alpha_code"], []).append(index)
    total = 0
    for indexes in groups.values():
        universe = sorted(set().union(*(valid[i] for i in indexes)))
        for pick in range(1, len(universe) + 1):
            if any(all(any(c in valid[i] for c in combo) for i in indexes)
                   for combo in itertools.combinations(universe, pick)):
                total += pick
                break
    return total


class TestSamplePalette(unittest.TestCase):
    def setUp(self):
        (self.spec, self.images, self.targets, self.plan, self.conflicts,
         self.conflict_summary, self.size,
         self.accounting) = sp.solve(SPEC, BASE)

    def test_minimum_is_exact(self):
        planned = sum(len(g["codes"]) for g in self.plan)
        self.assertEqual(planned, _brute_minimum(self.targets))

    def test_merges_are_accounted(self):
        buckets = self.accounting["buckets"]
        self.assertEqual(buckets["true_zero"], 1)
        self.assertEqual(buckets["over_range"], 1)
        self.assertEqual(buckets["default"], 1)

    def test_every_pixel_is_assigned(self):
        self.assertEqual(len(self.targets), 19)
        self.assertEqual(self.accounting["buckets"]["over_range"], 1)
        for t in self.targets:
            self.assertIn(t["code"], sp._valid_codes(t))

    def test_white_merge_dark_split(self):
        pairs = [c for c in self.conflicts
                 if c["merge_white"] and not c["merge_dark"]]
        self.assertTrue(pairs)
        cert = pairs[0]
        self.assertTrue(cert["merge_white"])
        self.assertFalse(cert["merge_dark"])
        white_overlap = (
            set(cert["per_background"]["white"]["valid_a"]) &
            set(cert["per_background"]["white"]["valid_b"]))
        self.assertIn(158, white_overlap)
        dark_overlap = (
            set(cert["per_background"]["dark"]["valid_a"]) &
            set(cert["per_background"]["dark"]["valid_b"]))
        self.assertFalse(dark_overlap)
        self.assertTrue(any(f["excess"] > 0
                            for f in cert["failures"]))

    def test_sbit_counts_are_not_preview_bytes(self):
        witness = sp.sbit_witness(self.images, self.spec)
        self.assertEqual(len(witness), 1)
        self.assertEqual(witness[0]["region"], "sbit10")
        self.assertEqual(witness[0]["read_values"],
                         [4096, 8192, 12288, 16384])
        self.assertEqual(witness[0]["asdirect_values"],
                         [64, 128, 192, 256])

    def test_accounting_separates_sources(self):
        buckets = self.accounting["buckets"]
        self.assertEqual(buckets["transparent"], 2)
        self.assertEqual(buckets["true_zero"], 1)
        self.assertEqual(buckets["over_range"], 1)
        self.assertEqual(buckets["default"], 1)

    def test_reopen_measures_both_backgrounds(self):
        out = tempfile.mkdtemp()
        try:
            report = sp.run(SPEC, out, BASE)
            self.assertTrue(report["verification"]["ok"])
            self.assertEqual(report["verification"]["palette_entries"],
                             report["palette_entries"])
            self.assertEqual(report["verification"]["checked_count"], 19)
            # Independent PyPNG reopen: one PLTE shared by all regions.
            reader = png.Reader(filename=os.path.join(out, "shared-palette.png"))
            w, h, rows, info = reader.read()
            self.assertEqual(info["planes"], 1)
            palette = info["palette"]
            self.assertEqual(len(palette), report["palette_entries"])
            rgba = list(png.Reader(
                filename=os.path.join(out, "shared-palette.png")).asRGBA8())
            self.assertEqual(rgba[3]["planes"], 4)
        finally:
            shutil.rmtree(out)

    def test_alpha_zero_never_carries_colour(self):
        transparent = [t for t in self.targets
                       if t["alpha_code"] == 0]
        self.assertTrue(transparent)
        for t in transparent:
            self.assertEqual(t["code"], 0)

    def test_pixels_jsonl(self):
        out = tempfile.mkdtemp()
        try:
            sp.run(SPEC, out, BASE)
            with open(os.path.join(out, "pixels.jsonl")) as f:
                lines = [json.loads(line) for line in f]
            self.assertEqual(len(lines), 19)
            self.assertTrue(all("palette_code" in line for line in lines))
            self.assertTrue(all("palette_index" in line for line in lines))
            self.assertTrue(all("bucket" in line for line in lines))
        finally:
            shutil.rmtree(out)


if __name__ == "__main__":
    unittest.main()
