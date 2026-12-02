#!/usr/bin/env python3
"""Re-runnable acceptance tests for the CFB receipt re-adjudication.

Run from the repository root:

    .venv/bin/python -m pytest audit/test_acceptance.py -v
"""

import json
import os
import struct
import sys
import warnings

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build_evidence as builder  # noqa: E402
import recheck  # noqa: E402
import compoundfiles as cf  # noqa: E402

EVIDENCE = builder.EVIDENCE
BASE = os.path.join(EVIDENCE, 'acceptance_sample.cfb')
FIRMWARE = os.path.join(EVIDENCE, 'acceptance_sample_firmware.cfb')


@pytest.fixture(scope='module', autouse=True)
def evidence_built():
    builder.main()
    assert os.path.exists(BASE)
    assert os.path.exists(FIRMWARE)


def open_image(path):
    with warnings.catch_warnings(record=True):
        warnings.simplefilter('always')
        return cf.CompoundFileReader(path)


def test_platter_layout_and_magic():
    with open(BASE, 'rb') as handle:
        data = handle.read()
    assert data[:8] == b'\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1'
    # header + 14 normal sectors
    assert len(data) == 512 + 14 * 512
    layout = json.load(open(os.path.join(EVIDENCE, 'layout.json')))
    big = layout['streams']['BigStream']
    assert big['fat_chain'] == list(range(3, 13))
    assert big['chain_bounds_min'] == 4608
    assert big['chain_bounds_max'] == 5120
    assert big['directory_size'] == 5000


def test_base_directory_length_in_bounds_is_trusted():
    doc = open_image(BASE)
    big = doc.root['BigStream']
    stream = doc.open(big)
    # 5000 is inside [4608, 5120], so the normal port does NOT clamp; the
    # directory cell is honoured even though the body is only 4450 bytes.
    assert type(stream).__name__ == 'CompoundFileNormalStream'
    assert stream._length == 5000
    assert list(stream._sectors) == list(range(3, 13))
    stream.close()
    doc.close()


def test_firmware_volume_capacity_forces_normal_512_fallback():
    doc = open_image(FIRMWARE)
    big = doc.root['BigStream']
    # One firmware generation wrote the volume capacity into the length cell.
    assert big.size == 512 + 14 * 512
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        stream = doc.open(big)
        assert stream._length == 10 * 512
        stream.close()
    assert any(
        issubclass(item.category, cf.CompoundFileDirSizeWarning)
        for item in caught)
    doc.close()


def test_mini_port_falls_back_to_64_byte_unit():
    doc = open_image(BASE)
    small = doc.root['SmallStream']
    assert small.size == 512  # overstated, but below the 4096 mini cutoff
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        stream = doc.open(small)
        assert type(stream).__name__ == 'CompoundFileMiniStream'
        # 3 mini sectors * 64 bytes; clamp lands on the 64-byte unit.
        assert stream._length == 3 * 64
        stream.close()
    assert any(
        issubclass(item.category, cf.CompoundFileDirSizeWarning)
        for item in caught)
    doc.close()


def test_legacy_receipt_is_distinct_from_body_and_chain():
    receipt_a = json.load(open(os.path.join(EVIDENCE, 'receipt_a.json')))
    receipt_b = json.load(open(os.path.join(EVIDENCE, 'receipt_b.json')))
    assert receipt_a['reported_length'] == 9 * 512 == 4608
    assert receipt_b['body_length'] == 4450
    assert 4450 < 4608 < 5120


def test_receipt_b_stamps_release_at_4450_only():
    report = recheck.observe(BASE)
    big = recheck.adjudicate_big(
        report['BigStream'],
        [json.load(open(os.path.join(EVIDENCE, 'receipt_a.json'))),
         json.load(open(os.path.join(EVIDENCE, 'receipt_b.json')))],
        json.load(open(os.path.join(EVIDENCE, 'layout.json')))['streams']['BigStream'])
    assert big['receipt_b_platter_match'] is True
    verdict = big['verdict']['with_receipt_b']
    assert verdict['release_cut'] == 4450
    assert verdict['stamped_range'] == [0, 4450]
    # Readable-but-unsigned space, never part of the stamped body.
    assert verdict['review_only_ranges'] == [[4450, 4608], [4608, 5000]]


def test_tail_only_yields_two_candidate_ends_and_holds():
    report = recheck.observe(BASE)
    layout = json.load(open(os.path.join(EVIDENCE, 'layout.json')))
    big = recheck.adjudicate_big(
        report['BigStream'],
        [json.load(open(os.path.join(EVIDENCE, 'receipt_a.json'))),
         json.load(open(os.path.join(EVIDENCE, 'receipt_b.json')))],
        layout['streams']['BigStream'])
    tail_only = big['verdict']['tail_only']
    assert tail_only['candidate_ends'] == [4450, 4608]
    assert tail_only['decision'] == 'AMBIGUOUS_HOLD'
    # The original directory cell must survive untouched.
    assert big['lengths']['directory_size']['value'] == 5000


def test_tail_locations_map_to_physical_platter_bytes():
    data = open(BASE, 'rb').read()
    report = recheck.observe(BASE)
    big = report['BigStream']
    marker = bytes.fromhex('5aa31c7e')
    for location in recheck.adjudicate_big(
            big,
            [json.load(open(os.path.join(EVIDENCE, 'receipt_a.json'))),
             json.load(open(os.path.join(EVIDENCE, 'receipt_b.json')))],
            json.load(open(os.path.join(EVIDENCE, 'layout.json')))
            ['streams']['BigStream'])['tail']['physical_locations']:
        off = location['file_offset']
        assert data[off:off + 4] == marker


def test_small_stream_held_without_directory_rewrite():
    report = recheck.observe(BASE)
    layout = json.load(open(os.path.join(EVIDENCE, 'layout.json')))
    small = recheck.adjudicate_small(
        report['SmallStream'], layout['streams']['SmallStream'])
    assert small['verdict']['decision'] == 'HOLD_REVIEW'
    assert small['verdict']['directory_rewritten'] is False
    assert small['lengths']['reader_effective_length']['value'] == 192


def test_full_report_written():
    report = recheck.main()
    assert os.path.exists(os.path.join(EVIDENCE, 'report.json'))
    cross = report['reader_port_cross_check']
    assert cross['big_normal_fallback_firmware'] == 5120
    assert cross['small_mini_fallback'] == 192
    assert cross['normal_port_allocation_unit'] == 512
    assert cross['mini_port_allocation_unit'] == 64
    # Header struct sanity: sector-size shifts.
    assert struct.unpack('<H', open(BASE, 'rb').read()[30:32])[0] == 9
    assert struct.unpack('<H', open(BASE, 'rb').read()[32:34])[0] == 6
