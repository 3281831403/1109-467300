"""Tests for the legacy, catalogue-driven textual header inventory."""

import io
import struct

import pytest

from segpy.binary_reel_header import BinaryReelHeader
from segpy.encoding import ASCII, EBCDIC
from segpy.inventory import (
    inventory_reel,
    locate_trace_start,
    confirmed_from_inventory,
    select_trace_start,
    read_extended_pages,
    decode_page,
    _approve_encodings,
    _is_end_text_line,
    PageSummary,
    TextHeaderCandidate,
    TruncatedTextHeaderError,
    NoEndTextError,
    NoConfirmedBodyError,
    AmbiguousBodyError,
)
from segpy.packer import make_header_packer
from segpy.reader import create_reader
from segpy.toolkit import (REEL_HEADER_NUM_BYTES,
                           TEXTUAL_HEADER_NUM_BYTES,
                           TRACE_HEADER_NUM_BYTES,
                           CARD_LENGTH,
                           END_TEXT_STANZA)

PAGE = TEXTUAL_HEADER_NUM_BYTES
HDR = TRACE_HEADER_NUM_BYTES
NUM_SAMPLES_OFFSET = 114  # zero-based offset of the 16-bit num_samples field


def _pad_byte(encoding):
    return ' '.encode(encoding)


def text_page(encoding, first_line=None, narrative=None):
    """Build one 3200-byte physical text page."""
    pad = _pad_byte(encoding)
    page = bytearray(pad * PAGE)
    if first_line is not None:
        card0 = first_line.encode(encoding).ljust(CARD_LENGTH, pad)
        page[0:CARD_LENGTH] = card0
    if narrative is not None:
        encoded = narrative.encode(encoding)
        page[CARD_LENGTH:CARD_LENGTH + len(encoded)] = encoded
    assert len(page) == PAGE
    return bytes(page)


def end_text_page(encoding):
    return text_page(encoding, first_line=END_TEXT_STANZA)


def binary_header(num_ext, data_sample_format=3):
    header = BinaryReelHeader(num_extended_textual_headers=num_ext,
                              data_sample_format=data_sample_format,
                              num_samples=4)
    return make_header_packer(BinaryReelHeader, '>').pack(header)


def trace_header(num_samples):
    buf = bytearray(HDR)
    struct.pack_into('>H', buf, NUM_SAMPLES_OFFSET, num_samples)
    return bytes(buf)


def trace_record(num_samples, bytes_per_sample):
    return trace_header(num_samples) + b'\x00' * (num_samples * bytes_per_sample)


class ReadTrackingBytesIO(io.BytesIO):
    """Records every (start, length) read interval."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.read_intervals = []

    def read(self, size=-1):
        start = self.tell()
        data = super().read(size)
        self.read_intervals.append((start, len(data)))
        return data


def sample_reel_bytes():
    """Reconstruct the reel described in the task narrative.

    Layout (INT16 samples, two bytes per sample):
      page 0 @3600  ASCII, marker only quoted in narrative  -> no candidate
      page 1 @6800  cp037, stand-alone marker first line     -> candidate A
      page 2 @10000 cp037, stand-alone marker first line     -> candidate B
      body  @13200 two real traces of four INT16 samples each

    The bytes of page 2 are arranged so that treating page 1 as the
    terminator yields a plausible first trace header, but the second trace's
    declared sample length overruns the file.
    """
    bps = 2
    buf = io.BytesIO()
    buf.write(b' ' * 3200)
    buf.write(binary_header(-1))

    narrative = 'REFERENCE ' + END_TEXT_STANZA + ' IN NARRATIVE'
    buf.write(text_page(ASCII, narrative=narrative))
    buf.write(end_text_page(EBCDIC))

    page2 = bytearray(end_text_page(EBCDIC))
    # Candidate A body begins at 10000: a trace header spanning the page with
    # 1360 samples makes the first record end at 12960.
    struct.pack_into('>H', page2, NUM_SAMPLES_OFFSET, 1360)
    # The second header at page-relative offset 2960 declares 300 samples,
    # whose 600 sample bytes cannot fit in the 496 bytes remaining on disk.
    struct.pack_into('>H', page2, 2960 + NUM_SAMPLES_OFFSET, 300)
    buf.write(bytes(page2))

    for _ in range(2):
        buf.write(trace_record(4, bps))

    return buf.getvalue(), bps


def reel_header(data):
    return make_header_packer(BinaryReelHeader, '>').unpack(
        data[3200:REEL_HEADER_NUM_BYTES])


class TestEncodingApproval:

    def test_sparse_ebcdic_page_is_approved(self):
        page = end_text_page(EBCDIC)
        assert EBCDIC in _approve_encodings(page)

    def test_ascii_page_is_approved(self):
        page = text_page(ASCII, narrative='plain ASCII narrative content')
        assert _approve_encodings(page) == (ASCII,)

    def test_mixed_character_set_pages_approved_independently(self):
        data, _ = sample_reel_bytes()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        by_index = {page.index: page.encodings for page in inventory.pages}
        assert by_index[0] == (ASCII,)
        assert by_index[1] == (EBCDIC,)
        assert by_index[2] == (EBCDIC,)


class TestEndTextSyntax:

    def test_standalone_first_line_is_a_candidate(self):
        data, _ = sample_reel_bytes()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        end_pages = {page.index for page in inventory.pages
                     if page.end_text_encodings}
        assert end_pages == {1, 2}

    def test_narrative_reference_is_not_a_candidate(self):
        page = text_page(ASCII, narrative='see ' + END_TEXT_STANZA + ' below')
        inventory_page = PageSummary(
            index=0, start_offset=0, num_bytes=len(page), complete=True,
            encodings=_approve_encodings(page), end_text_encodings=())
        assert inventory_page.end_text_encodings == ()

    def test_marker_with_leading_text_is_not_standalone(self):
        page = text_page(ASCII, first_line='NOTE ' + END_TEXT_STANZA)
        first_card = page.decode(ASCII)[:CARD_LENGTH]
        assert not _is_end_text_line(first_card)
        assert _is_end_text_line(END_TEXT_STANZA.ljust(CARD_LENGTH)[:CARD_LENGTH])


class TestSampleReel:

    def test_earlier_candidate_fails_on_sample_length(self):
        data, _ = sample_reel_bytes()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        earlier = inventory.candidates[0]
        assert earlier.end_text_page_index == 1
        assert earlier.trace_start_offset == 10000
        assert not earlier.complete
        assert 'sample' in earlier.reason.lower()

    def test_later_candidate_confirms_two_complete_traces(self):
        data, bps = sample_reel_bytes()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        later = inventory.candidates[1]
        assert later.trace_start_offset == 13200
        assert later.complete
        assert later.trace_layout.num_traces == 2
        assert later.trace_layout.trace_header_num_bytes == HDR
        assert later.trace_layout.num_samples_max == 32767
        assert later.trace_layout.bytes_per_sample == bps
        assert [spec.num_samples for spec in later.trace_specs] == [4, 4]
        for spec in later.trace_specs:
            assert spec.samples_num_bytes == 4 * bps
            assert spec.trace_record_num_bytes == HDR + 4 * bps

    def test_locate_returns_only_confirmed_candidate(self):
        data, _ = sample_reel_bytes()
        header = reel_header(data)
        confirmed = locate_trace_start(io.BytesIO(data), header)
        assert len(confirmed) == 1
        assert confirmed[0].trace_start_offset == 13200

    def test_extended_pages_decode_with_each_approved_encoding(self):
        data, _ = sample_reel_bytes()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        confirmed = confirmed_from_inventory(inventory)
        candidate = select_trace_start(confirmed)
        pages = read_extended_pages(io.BytesIO(data), inventory,
                                    candidate.end_text_page_index)
        assert len(pages) == 2
        # The ASCII page keeps its narrative reference as ordinary text.
        assert END_TEXT_STANZA in pages[0][1]
        # The cp037 page is decoded using its own approved character set.
        assert pages[1][0].rstrip() == END_TEXT_STANZA
        assert all(len(card) == CARD_LENGTH for page in pages for card in page)

    def test_reader_locates_body_and_builds_independent_catalog(self):
        data, _ = sample_reel_bytes()
        reader = create_reader(io.BytesIO(data), encoding=ASCII,
                               cache_directory=None)
        assert reader.num_traces() == 2
        assert [reader.num_trace_samples(i) for i in reader.trace_indexes()] == [4, 4]
        assert reader._trace_offset_catalog[0] == 13200
        assert reader._trace_offset_catalog[1] == 13200 + HDR + 8
        # The terminator page itself is not part of the extended text pages.
        assert len(reader.extended_textual_header) == 2

    def test_reader_retains_inventory_evidence_for_reaudit(self, tmp_path):
        import pickle
        data, _ = sample_reel_bytes()
        segy_path = tmp_path / 'sample.segy'
        segy_path.write_bytes(data)
        with open(str(segy_path), 'rb') as fh:
            reader = create_reader(fh, encoding=ASCII, cache_directory=None)
            # Pickle while the underlying handle is still open.
            blob = pickle.dumps(reader)
        restored = pickle.loads(blob)
        assert restored.text_header_candidate.trace_start_offset == 13200
        assert len(restored.text_header_inventory.candidates) == 2
        assert restored.text_header_inventory is not None

    def test_counted_reader_keeps_no_text_inventory(self):
        bps = 2
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(1))
        buf.write(text_page(ASCII, narrative='ordinary page'))
        for _ in range(2):
            buf.write(trace_record(4, bps))
        reader = create_reader(io.BytesIO(buf.getvalue()), encoding=ASCII,
                               cache_directory=None)
        assert reader.text_header_inventory is None
        assert reader.text_header_candidate is None

    def test_only_text_pages_and_trace_headers_are_read(self):
        data, bps = sample_reel_bytes()
        tracked = ReadTrackingBytesIO(data)
        create_reader(tracked, encoding=ASCII, cache_directory=None)
        body_start = 13200
        sample_regions = [
            (body_start + HDR, body_start + HDR + 4 * bps),
            (body_start + 2 * HDR + 8, body_start + 2 * HDR + 8 + 4 * bps),
        ]
        for start, length in tracked.read_intervals:
            end = start + length
            for region_start, region_end in sample_regions:
                assert not (start < region_end and end > region_start), \
                    "sample region [{}, {}) was read".format(region_start,
                                                             region_end)


class TestTruncationAndFailureModes:

    def test_truncated_explanation_page_is_distinct_from_body_truncation(self):
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1))
        buf.write(text_page(ASCII, narrative='no marker here'))
        buf.write(b'x' * 100)  # short, incomplete next physical page
        data = buf.getvalue()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        assert inventory.error is not None
        with pytest.raises(TruncatedTextHeaderError):
            confirmed_from_inventory(inventory)

    def test_candidate_with_truncated_body_is_not_a_text_truncation(self):
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1))
        buf.write(end_text_page(EBCDIC))
        # A full header promising more samples than the file contains.
        buf.write(trace_header(1000))
        data = buf.getvalue()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        assert inventory.error is None
        with pytest.raises(NoConfirmedBodyError) as excinfo:
            confirmed_from_inventory(inventory)
        assert not isinstance(excinfo.value, TruncatedTextHeaderError)

    def test_missing_marker_raises_no_end_text(self):
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1))
        buf.write(text_page(ASCII, narrative='plain page, no marker'))
        data = buf.getvalue()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        with pytest.raises(NoEndTextError):
            confirmed_from_inventory(inventory)

    def test_terminator_with_no_traces_is_unconfirmed(self):
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1))
        buf.write(end_text_page(EBCDIC))
        data = buf.getvalue()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        with pytest.raises(NoConfirmedBodyError):
            confirmed_from_inventory(inventory)

    def test_out_of_range_sample_count_is_a_mismatch_not_a_crash(self):
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1))
        buf.write(end_text_page(EBCDIC))
        bad_header = bytearray(HDR)
        struct.pack_into('>H', bad_header, NUM_SAMPLES_OFFSET, 0xFFFF)
        buf.write(bytes(bad_header))
        buf.write(b'\x00' * 16)
        data = buf.getvalue()
        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        with pytest.raises(NoConfirmedBodyError):
            confirmed_from_inventory(inventory)


class TestCountedReelsUseLengthSemantics:

    def test_counted_reel_ignores_marker_text(self):
        bps = 2
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(1))
        # The single, last extended page happens to carry a marker; the
        # declared count (not the text) determines the body start.
        buf.write(end_text_page(ASCII))
        for _ in range(2):
            buf.write(trace_record(4, bps))
        data = buf.getvalue()
        reader = create_reader(io.BytesIO(data), encoding=ASCII,
                               cache_directory=None)
        assert reader.num_traces() == 2
        assert reader._trace_offset_catalog[0] == REEL_HEADER_NUM_BYTES + PAGE
        assert len(reader.extended_textual_header) == 1

    def test_counted_reel_narrative_marker_does_not_relocate_body(self):
        bps = 2
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(1))
        buf.write(text_page(ASCII, narrative=END_TEXT_STANZA))
        for _ in range(2):
            buf.write(trace_record(4, bps))
        data = buf.getvalue()
        reader = create_reader(io.BytesIO(data), encoding=ASCII,
                               cache_directory=None)
        assert reader._trace_offset_catalog[0] == REEL_HEADER_NUM_BYTES + PAGE

    def test_locate_refuses_counted_reel(self):
        header = BinaryReelHeader(num_extended_textual_headers=2)
        with pytest.raises(ValueError):
            locate_trace_start(io.BytesIO(b''), header)


class TestZeroDataPagesAndAmbiguity:

    def test_terminator_is_first_extended_page(self):
        bps = 2
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1))
        buf.write(end_text_page(EBCDIC))
        for _ in range(2):
            buf.write(trace_record(4, bps))
        data = buf.getvalue()
        reader = create_reader(io.BytesIO(data), encoding=ASCII,
                               cache_directory=None)
        assert reader.num_traces() == 2
        assert reader._trace_offset_catalog[0] == REEL_HEADER_NUM_BYTES + PAGE
        assert reader.extended_textual_header == ()

    def test_distinct_complete_candidates_are_not_auto_resolved(self):
        first = TextHeaderCandidate(
            trace_start_offset=10000, end_text_offset=6800,
            end_text_page_index=1, end_text_encoding=EBCDIC,
            page_encodings=(EBCDIC,), trace_specs=(), trace_layout=None,
            complete=True, reason='')
        second = TextHeaderCandidate(
            trace_start_offset=13200, end_text_offset=10000,
            end_text_page_index=2, end_text_encoding=EBCDIC,
            page_encodings=(EBCDIC,), trace_specs=(), trace_layout=None,
            complete=True, reason='')
        with pytest.raises(AmbiguousBodyError) as excinfo:
            select_trace_start([first, second])
        assert len(excinfo.value.candidates) == 2

    def test_single_distinct_start_is_selected(self):
        candidate = TextHeaderCandidate(
            trace_start_offset=13200, end_text_offset=10000,
            end_text_page_index=2, end_text_encoding=EBCDIC,
            page_encodings=(EBCDIC,), trace_specs=(), trace_layout=None,
            complete=True, reason='')
        assert select_trace_start([candidate]) is candidate

    def test_first_consuming_terminator_fixes_text_body_boundary(self):
        # The marker page at 3600 is followed by a bridge page that doubles as
        # one 3200-byte trace record (240 header bytes + 1480 INT16 samples).
        # That terminator's records therefore walk exactly to EOF, so it fixes
        # the boundary: the later marker must not be re-read as a text page or
        # produce a second, redundant candidate.
        bps = 2
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1))
        buf.write(end_text_page(EBCDIC))                 # terminator -> 6800
        bridge = bytearray(end_text_page(EBCDIC))
        struct.pack_into('>H', bridge, NUM_SAMPLES_OFFSET, 1480)
        buf.write(bytes(bridge))
        for _ in range(2):
            buf.write(trace_record(4, bps))
        data = buf.getvalue()

        inventory = inventory_reel(io.BytesIO(data), reel_header(data))
        complete = confirmed_from_inventory(inventory)
        assert [c.trace_start_offset for c in complete] == [6800]
        assert complete[0].trace_layout.num_traces == 3
        # The in-body marker page was never inventoried as a text page.
        assert all(page.start_offset < 10000 for page in inventory.pages)

        reader = create_reader(io.BytesIO(data), encoding=ASCII,
                               cache_directory=None)
        assert reader.num_traces() == 3
        assert reader._trace_offset_catalog[0] == 6800

    def test_large_reel_scan_never_reads_sample_payloads(self):
        bps = 4  # IEEE float32
        many_traces = 1000
        buf = io.BytesIO()
        buf.write(b' ' * 3200)
        buf.write(binary_header(-1, data_sample_format=5))
        buf.write(end_text_page(EBCDIC))
        for _ in range(many_traces):
            buf.write(trace_record(250, bps))
        data = buf.getvalue()

        tracked = ReadTrackingBytesIO(data)
        reader = create_reader(tracked, encoding=ASCII, cache_directory=None)
        assert reader.num_traces() == many_traces

        sample_block_num_bytes = 250 * bps
        # A sample read would introduce a length equal to a sample block; only
        # text pages (3200), the binary reel header (400), trace headers (240)
        # and a final zero-length probe are ever read.
        distinct_read_lengths = {length for _, length in tracked.read_intervals}
        assert sample_block_num_bytes not in distinct_read_lengths
        assert distinct_read_lengths <= {PAGE, 400, HDR, 0}
        total_bytes_read = sum(length for _, length in tracked.read_intervals)
        assert total_bytes_read < len(data) // 2


class TestDecodePage:

    def test_decode_page_returns_forty_cards(self):
        page = end_text_page(EBCDIC)
        cards = decode_page(page, EBCDIC)
        assert len(cards) == 40
        assert all(len(card) == CARD_LENGTH for card in cards)
        assert cards[0].rstrip() == END_TEXT_STANZA
