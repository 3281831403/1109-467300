"""End-to-end tests for manifest-driven grid window queries on a SegYReader."""
import io
from unittest.mock import patch

import pytest

from segpy.binary_reel_header import BinaryReelHeader
from segpy.datatypes import DataSampleFormat
from segpy.encoding import ASCII
from segpy.reader import create_reader
from segpy.survey_manifest import FORWARD, REVERSE, LineManifest
from segpy.trace_header import TraceHeaderRev1
from segpy.toolkit import (REEL_HEADER_NUM_BYTES, TRACE_HEADER_NUM_BYTES,
                           write_textual_reel_header,
                           write_binary_reel_header,
                           write_trace_header,
                           write_trace_samples,
                           make_header_packer)


BPS = 2
HEADER = TRACE_HEADER_NUM_BYTES


def build_reel(trace_specs):
    """Write a minimal SEG-Y reel.

    trace_specs is an ordered series of (inline, crossline, num_samples)
    tuples in real reel order.
    """
    buf = io.BytesIO()
    write_textual_reel_header(buf, ['Q' * 80 for _ in range(40)], ASCII)
    binary_header = BinaryReelHeader(data_sample_format=DataSampleFormat.INT16,
                                     num_extended_textual_headers=0)
    write_binary_reel_header(buf, binary_header, endian='>')
    base_offset = buf.tell()
    assert base_offset == REEL_HEADER_NUM_BYTES

    packer = make_header_packer(TraceHeaderRev1, endian='>')
    for sequence_num, (inline, crossline, num_samples) in enumerate(trace_specs, start=1):
        header = TraceHeaderRev1(file_sequence_num=sequence_num,
                                 ensemble_num=sequence_num,
                                 inline_number=inline,
                                 crossline_number=crossline,
                                 num_samples=num_samples)
        write_trace_header(buf, header, packer)
        write_trace_samples(buf,
                            [sequence_num * 10 + sample for sample in range(num_samples)],
                            'int16',
                            endian='>')
    return buf.getvalue(), base_offset


def worked_example_lines():
    line_10 = LineManifest(inline=10,
                           crossline_min=20,
                           crossline_max=22,
                           direction=FORWARD,
                           missed_ranges=((21, 21),),
                           sample_counts=((2, 1), (1, 1)))
    line_11 = LineManifest(inline=11,
                           crossline_min=20,
                           crossline_max=22,
                           direction=REVERSE,
                           sample_counts=((3, 1), (1, 1), (1, 1)))
    return line_10, line_11


@pytest.fixture
def worked_reader():
    data, base_offset = build_reel([
        (10, 20, 2),
        (10, 22, 1),
        (11, 22, 3),
        (11, 21, 1),
        (11, 20, 1),
    ])
    reader = create_reader(io.BytesIO(data), cache_directory=None, dimensionality=3)
    manifest = reader.survey_manifest(worked_example_lines())
    return reader, manifest, base_offset


class TestGridWindowAgainstRealReel:

    def test_header_offsets_match_worked_example(self, worked_reader):
        reader, manifest, base_offset = worked_reader
        assert reader.grid_trace(manifest, 10, 20).header_offset == base_offset
        assert reader.grid_trace(manifest, 10, 22).header_offset == base_offset + HEADER + 2 * BPS
        third = reader.grid_trace(manifest, 11, 22)
        assert third.header_offset == base_offset + 2 * HEADER + 3 * BPS

    def test_offset_at_previous_payload_tail_belongs_to_next_cell(self, worked_reader):
        reader, manifest, base_offset = worked_reader
        previous = reader.grid_trace(manifest, 10, 22)
        third = reader.grid_trace(manifest, 11, 22)
        assert previous.sample_end_offset == base_offset + 2 * HEADER + 3 * BPS
        assert third.header_offset == previous.sample_end_offset
        header = reader.trace_header(third.trace_index)
        assert (header.inline_number, header.crossline_number) == (11, 22)

    def test_windows_resolve_in_true_reel_order(self, worked_reader):
        reader, manifest, _ = worked_reader
        window_10 = reader.grid_window(manifest, 10, 21, 22)
        assert [(e.inline, e.crossline) for e in window_10.entries] == [(10, 22)]
        assert [(m.inline, m.crossline) for m in window_10.missed_cells] == [(10, 21)]

        window_11 = reader.grid_window(manifest, 11, 21, 22)
        assert [(e.inline, e.crossline) for e in window_11.entries] == [(11, 22), (11, 21)]
        assert [e.trace_index for e in window_11.entries] == [2, 3]
        assert window_11.missed_cells == ()

    def test_trace_indexes_address_the_correct_headers(self, worked_reader):
        reader, manifest, _ = worked_reader
        for inline, crossline, expected_index in [
                (10, 20, 0), (10, 22, 1),
                (11, 22, 2), (11, 21, 3), (11, 20, 4)]:
            entry = reader.grid_trace(manifest, inline, crossline)
            assert entry.trace_index == expected_index
            header = reader.trace_header(entry.trace_index)
            assert (header.inline_number, header.crossline_number) == (inline, crossline)
            assert reader.num_trace_samples(entry.trace_index) == entry.num_samples

    def test_payload_reads_through_existing_trace_index_interface(self, worked_reader):
        reader, manifest, _ = worked_reader
        entry = reader.grid_trace(manifest, 11, 22)
        assert list(reader.trace_samples(entry.trace_index)) == [30, 31, 32]

    def test_missed_cell_lookup_raises_keyerror(self, worked_reader):
        reader, manifest, _ = worked_reader
        with pytest.raises(KeyError):
            reader.grid_trace(manifest, 10, 21)

    def test_reverse_lookup_identifies_cell_at_real_trace_index(self, worked_reader):
        reader, manifest, base_offset = worked_reader
        entry = reader.grid_trace_at_index(manifest, 2)
        assert (entry.inline, entry.crossline) == (11, 22)
        assert entry.header_offset == base_offset + 2 * HEADER + 3 * BPS
        header = reader.trace_header(entry.trace_index)
        assert (header.inline_number, header.crossline_number) == (11, 22)

    def test_grid_window_does_not_open_payload_or_headers(self, worked_reader):
        reader, manifest, _ = worked_reader
        with patch('segpy.reader.read_binary_values') as read_values, \
                patch('segpy.reader.read_trace_header') as read_header:
            reader.grid_window(manifest, 10, 21, 22)
            reader.grid_trace(manifest, 11, 21)
            assert read_values.call_count == 0
            assert read_header.call_count == 0

    def test_explicit_base_offset_must_match_reel(self, worked_reader):
        reader, _, base_offset = worked_reader
        with pytest.raises(ValueError):
            reader.survey_manifest(worked_example_lines(),
                                   base_offset=base_offset + 1)


class TestSeparateManifestForChangedSegments:

    def test_second_reel_requires_its_own_manifest(self):
        data, base_offset = build_reel([(10, 20, 5)])
        reader = create_reader(io.BytesIO(data), cache_directory=None, dimensionality=3)

        own_line = LineManifest(inline=10,
                                crossline_min=20,
                                crossline_max=20,
                                direction=FORWARD,
                                sample_counts=((5, 1),))
        own_manifest = reader.survey_manifest((own_line,))
        entry = reader.grid_trace(own_manifest, 10, 20)
        assert entry.header_offset == base_offset
        assert entry.num_samples == 5
        assert list(reader.trace_samples(entry.trace_index)) == [10, 11, 12, 13, 14]

    def test_reusing_first_manifest_is_rejected(self):
        data, _ = build_reel([(10, 20, 5)])
        reader = create_reader(io.BytesIO(data), cache_directory=None, dimensionality=3)
        with pytest.raises(ValueError):
            reader.survey_manifest(worked_example_lines())
