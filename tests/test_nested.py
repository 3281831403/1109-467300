"""
Tests for range-evidenced nested ZIP browsing (GSB1109-PERSONAL-59504).

The scenario builder in ``nested_fixture`` reproduces the prompt's
raw.zip / packed.zip cold-archive sample; ``nested_scenario`` runs the
full evidence narrative as 31 checks.  These tests lock the required
behavior and exercise the public API directly.  They use only the
standard library plus ``zipp`` so they run under ``python -m unittest``
as well as pytest.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import zipp
from zipp.nested import (
    AVAILABLE,
    DIRECTORY_ONLY,
    MODE_DEFLATED_IMAGE,
    MODE_SEALED_DEFLATED,
    MODE_WINDOWED_STORED,
    OUTER_PHYSICAL,
    ByteRange,
    InnerNotAvailable,
    NestedVolume,
    RangeGrant,
    RangeNotGranted,
    open_inner_path,
    survey_nested,
)

from .nested_fixture import (
    PACKED_ENTRY,
    PACKED_REPORT_INDEX,
    RAW_BIG_INDEX,
    RAW_ENTRY,
    RAW_REPORT_INDEX,
    build_scenario,
)
from .nested_scenario import collect_evidence


class ScenarioNarrativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.evidence = collect_evidence()

    def test_all_narrative_checks_pass(self) -> None:
        failed = [(c.cid, c.title, c.detail) for c in self.evidence.checks if not c.ok]
        self.assertEqual(
            failed, [], msg=json.dumps(failed, ensure_ascii=False, indent=2)
        )

    def test_narrative_covers_every_prompt_clause(self) -> None:
        ids = {c.cid for c in self.evidence.checks}
        for required in ('B1', 'B6', 'B8', 'B9', 'C3', 'C5', 'D0', 'D3', 'D4', 'E1'):
            self.assertIn(required, ids)


class RangeGrantTests(unittest.TestCase):
    def test_union_coverage_and_windows(self) -> None:
        grant = RangeGrant([
            ByteRange(10, 20, label='a'),
            ByteRange(30, 40, label='b'),
        ])
        self.assertTrue(grant.covers(10, 10))
        self.assertTrue(grant.covers(30, 5))
        self.assertFalse(grant.covers(15, 20))  # crosses the gap
        self.assertEqual([r.label for r in grant.windows_for(18, 15)], ['a', 'b'])
        with self.assertRaises(RangeNotGranted):
            grant.check(20, 1)

    def test_touching_ranges_merge_for_coverage(self) -> None:
        grant = RangeGrant([ByteRange(0, 10), ByteRange(10, 20)])
        self.assertTrue(grant.covers(0, 20))

    def test_invalid_range_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ByteRange(10, 5)


class RawWindowedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scenario = build_scenario()
        self.volume = NestedVolume(
            self.scenario.outer,
            self.scenario.grant_raw,
            outer_name=self.scenario.outer_name,
        )

    def tearDown(self) -> None:
        self.volume.close()

    def test_entry_parsed_from_local_header_window_only(self) -> None:
        entries = self.volume.outer_entries()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.name, RAW_ENTRY)
        self.assertEqual(entry.compress_type, zipfile.ZIP_STORED)
        self.assertEqual(entry.data_offset, self.scenario.raw_outer['data_offset'])
        self.assertEqual(entry.file_size, len(self.scenario.raw_inner))

    def test_inner_path_is_zipp_path_with_original_member_numbers(self) -> None:
        inner = self.volume.inner(RAW_ENTRY)
        self.assertEqual(inner.mode, MODE_WINDOWED_STORED)
        self.assertIsInstance(inner.path, zipp.Path)
        self.assertEqual(
            [m.name for m in inner.members],
            ['manifest.json', 'report.csv', 'bulk/warehouse-dump.bin'],
        )
        report = inner.member(RAW_REPORT_INDEX)
        self.assertEqual(report.name, 'report.csv')
        self.assertEqual(report.compress_type, zipfile.ZIP_DEFLATED)
        self.assertEqual(report.status, AVAILABLE)
        self.assertEqual(inner.member(RAW_BIG_INDEX).status, DIRECTORY_ONLY)
        self.assertEqual(inner.member(0).status, DIRECTORY_ONLY)

    def test_report_read_matches_and_uses_only_approved_window(self) -> None:
        inner = self.volume.inner(RAW_ENTRY)
        content = inner.read(RAW_REPORT_INDEX)
        self.assertEqual(content, self.scenario.report)
        evidence = inner.evidence(RAW_REPORT_INDEX, content)
        window = self.scenario.window('raw_report_member')
        self.assertEqual(
            [(r['start'], r['stop']) for r in evidence.physical_ranges],
            [(window.start, window.stop)],
        )
        for event in evidence.observed_reads:
            self.assertTrue(window.contains(event['offset'], event['size']))
        # The physical window spans the real inner header plus compressed
        # bytes only; decompressed content is larger.
        self.assertEqual(
            window.length,
            self.scenario.raw_report['local_header_length']
            + self.scenario.raw_report['compress_size'],
        )
        self.assertLess(self.scenario.raw_report['compress_size'], len(content))

    def test_unnamed_large_member_is_never_read(self) -> None:
        inner = self.volume.inner(RAW_ENTRY)
        self.assertEqual((inner.path / 'report.csv').read_bytes(), self.scenario.report)
        big_start, big_stop = self.scenario.raw_big['data_physical_span']
        touching = [
            event
            for event in self.volume.source.audit
            if event.offset < big_stop and event.offset + event.size > big_start
        ]
        self.assertEqual(touching, [])
        with self.assertRaises(RangeNotGranted):
            self.volume.source.read_at(big_start, 32, layer='test-probe')

    def test_granted_source_accepts_path_and_closes(self) -> None:
        with tempfile.TemporaryDirectory(prefix='zipp-nested-test-') as tmp:
            outer_path = Path(tmp) / 'outer.zip'
            outer_path.write_bytes(self.scenario.outer)
            with NestedVolume(outer_path, self.scenario.grant_raw) as volume:
                inner = volume.inner(RAW_ENTRY)
                self.assertEqual(inner.read('report.csv'), self.scenario.report)


class PackedProgressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scenario = build_scenario()

    def test_partial_grant_seals_deflated_entry(self) -> None:
        volume = NestedVolume(
            self.scenario.outer,
            self.scenario.grant_packed_partial,
            outer_name=self.scenario.outer_name,
        )
        try:
            entries = volume.outer_entries()
            self.assertEqual(
                [(e.index, e.name, e.compression_name) for e in entries],
                [(0, RAW_ENTRY, 'stored'), (1, PACKED_ENTRY, 'deflate')],
            )
            packed = volume.inner(PACKED_ENTRY)
            self.assertEqual(packed.mode, MODE_SEALED_DEFLATED)
            self.assertIsNone(packed.path)
            self.assertEqual(len(packed.granted_segments), 3)
            with self.assertRaises(InnerNotAvailable):
                packed.read(0)
            # The raw linear formula would guess the body start from the
            # inner report's logical offset 0; that span is not granted.
            guess = (
                self.scenario.packed_outer['data_offset']
                + self.scenario.packed_report['header_offset']
            )
            with self.assertRaises(RangeNotGranted):
                volume.source.read_at(guess, 40)
        finally:
            volume.close()

    def test_full_body_grant_decompresses_independent_inner(self) -> None:
        grant = self.scenario.grant_packed_partial.union(
            RangeGrant([self.scenario.window('packed_full_body')])
        )
        volume = NestedVolume(
            self.scenario.outer, grant, outer_name=self.scenario.outer_name
        )
        try:
            packed = volume.inner(PACKED_ENTRY)
            self.assertEqual(packed.mode, MODE_DEFLATED_IMAGE)
            self.assertIsInstance(packed.path, zipp.Path)
            self.assertEqual(packed.inner_bytes, self.scenario.packed_inner)
            self.assertEqual(
                [m.name for m in packed.members], ['report.csv', 'notes.txt']
            )
            self.assertEqual(packed.read(PACKED_REPORT_INDEX), self.scenario.report)
            evidence = packed.evidence(PACKED_REPORT_INDEX)
            self.assertEqual(evidence.logical_offsets['header_offset'], 0)
            body = self.scenario.window('packed_full_body')
            self.assertEqual(
                [(r['start'], r['stop'], r['kind']) for r in evidence.physical_ranges],
                [(body.start, body.stop, 'outer-entry-body')],
            )
            self.assertTrue(
                all(r['space'] == OUTER_PHYSICAL for r in evidence.physical_ranges)
            )
        finally:
            volume.close()

    def test_two_equal_reports_are_distinctly_recheckable(self) -> None:
        final = NestedVolume(
            self.scenario.outer,
            self.scenario.grant_final,
            outer_name=self.scenario.outer_name,
        )
        try:
            raw_member = final.inner(RAW_ENTRY).read_member(RAW_REPORT_INDEX)
            packed_member = final.inner(PACKED_ENTRY).read_member(PACKED_REPORT_INDEX)
            self.assertEqual(raw_member.data, packed_member.data)
            self.assertEqual(raw_member.evidence.sha256, packed_member.evidence.sha256)
            self.assertNotEqual(
                raw_member.evidence.identity, packed_member.evidence.identity
            )
            # A second, independent volume re-checks both from scratch.
            second = NestedVolume(
                self.scenario.outer,
                self.scenario.grant_final,
                outer_name=self.scenario.outer_name,
            )
            try:
                self.assertEqual(
                    second.inner(RAW_ENTRY).read_member(RAW_REPORT_INDEX).data,
                    self.scenario.report,
                )
                self.assertEqual(
                    second.inner(PACKED_ENTRY).read_member(PACKED_REPORT_INDEX).data,
                    self.scenario.report,
                )
            finally:
                second.close()
        finally:
            final.close()

    def test_survey_and_helper_entry_points(self) -> None:
        catalog = survey_nested(self.scenario.outer, self.scenario.grant_final)
        payload = json.dumps(catalog.as_dict(), ensure_ascii=False)
        self.assertIn(RAW_ENTRY, payload)
        self.assertIn(PACKED_ENTRY, payload)
        path = open_inner_path(self.scenario.outer, self.scenario.grant_raw, RAW_ENTRY)
        self.assertIsInstance(path, zipp.Path)
        self.assertEqual((path / 'report.csv').read_bytes(), self.scenario.report)
        with self.assertRaises(InnerNotAvailable):
            open_inner_path(
                self.scenario.outer, self.scenario.grant_packed_partial, PACKED_ENTRY
            )


class SingleLayerCompatibilityTests(unittest.TestCase):
    def test_plain_zipp_path_unchanged(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('dir/report.csv', b'plain single-layer')
        archive = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
        archive.filename = 'plain.zip'
        path = zipp.Path(archive)
        self.assertTrue((path / 'dir' / 'report.csv').exists())
        self.assertEqual(
            (path / 'dir' / 'report.csv').read_bytes(), b'plain single-layer'
        )
        self.assertEqual([p.at for p in path.iterdir()], ['dir/'])

    def test_exports_on_zipp_namespace(self) -> None:
        for name in (
            'NestedVolume',
            'RangeGrant',
            'ByteRange',
            'RangeNotGranted',
            'InnerNotAvailable',
            'InnerVolume',
            'VolumeCatalog',
            'survey_nested',
            'open_inner_path',
        ):
            self.assertTrue(hasattr(zipp, name), name)
            self.assertIn(name, zipp.__all__)


if __name__ == '__main__':
    unittest.main(verbosity=2)
