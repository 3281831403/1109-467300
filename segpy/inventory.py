"""Local inventory reading for legacy SEG Y reels.

This module implements a conservative, catalogue-driven way of locating the
start of the trace data in reels whose binary reel header records
``num_extended_textual_headers == -1``.  Such reels use an
``((SEG: EndText))`` stanza to mark the end of a variable number of extended
textual header pages, but older material may:

* use a different character set on different pages;
* contain a complete ``((SEG: EndText))`` reference embedded in the middle of
  the reel (for example as the first line of a page which is not really the
  terminator), or merely mention the marker in running prose;
* be truncated before a genuine terminator is reached.

A page is therefore only a candidate terminator when the marker is
syntactically a stand-alone end-text line.  Even then the bytes immediately
following the candidate must independently satisfy a trace catalogue derived
solely from the binary reel header and the trace headers themselves.  The
seismic sample values are never read; only the text pages and trace headers
which are actually required are touched.

Reels which declare an explicit, non-negative number of extended textual
headers continue to use length-based semantics and are deliberately not
reinterpreted here.
"""

from collections import namedtuple

from segpy.datatypes import (DATA_SAMPLE_FORMAT_TO_SEG_Y_TYPE,
                             SEG_Y_TYPE_TO_CTYPE,
                             size_in_bytes)
from segpy.encoding import SUPPORTED_ENCODINGS, guess_encoding
from segpy.field_types import NNInt16
from segpy.header import SubFormatMeta
from segpy.packer import make_header_packer
from segpy.toolkit import (REEL_HEADER_NUM_BYTES,
                           TEXTUAL_HEADER_NUM_BYTES,
                           TRACE_HEADER_NUM_BYTES,
                           CARD_LENGTH,
                           END_TEXT_STANZA,
                           bytes_per_sample)
from segpy.trace_header import TraceHeaderRev1
from segpy.util import file_length, restored_position_seek


class TextHeaderInventoryError(Exception):
    """Base class for errors raised while inventorying textual headers."""


class TruncatedTextHeaderError(TextHeaderInventoryError, EOFError):
    """A full physical text-page record could not be read.

    This indicates that a candidate terminator may have been located earlier
    in the reel, but that the textual header section itself is truncated,
    which is distinct from a located body whose trace data is incomplete.
    """


class NoEndTextError(TextHeaderInventoryError):
    """No syntactically valid end-text terminator was located."""


class NoConfirmedBodyError(TextHeaderInventoryError):
    """An end-text marker was found, but no following body matches the catalogue."""


class AmbiguousBodyError(TextHeaderInventoryError):
    """More than one complete candidate explains the reel.

    The original candidates are available as the ``candidates`` attribute so
    they can be published separately rather than choosing the earliest.
    """

    def __init__(self, message, candidates):
        super().__init__(message)
        self.candidates = tuple(candidates)


# A per-page record of the encoding(s) approved for one physical text page.
PageSummary = namedtuple(
    'PageSummary',
    ['index', 'start_offset', 'num_bytes', 'complete', 'encodings',
     'end_text_encodings'])

# The independently verifiable layout of one trace record.
TraceSpec = namedtuple(
    'TraceSpec',
    ['trace_index', 'header_offset', 'num_samples', 'seg_y_type',
     'bytes_per_sample', 'trace_record_num_bytes', 'samples_offset',
     'samples_num_bytes'])

# The catalogue a receiving station can use to check any proposed body start.
TraceLayoutExpectation = namedtuple(
    'TraceLayoutExpectation',
    ['num_traces', 'trace_header_num_bytes', 'num_samples_max',
     'data_sample_format', 'seg_y_type', 'bytes_per_sample'])

# A candidate location for the first trace header.
TextHeaderCandidate = namedtuple(
    'TextHeaderCandidate',
    ['trace_start_offset', 'end_text_offset', 'end_text_page_index',
     'end_text_encoding', 'page_encodings', 'trace_specs', 'trace_layout',
     'complete', 'reason'])

# The full result of inventorying the textual header section.
TextHeaderInventory = namedtuple(
    'TextHeaderInventory',
    ['reel_header_num_bytes', 'declared_num_extended_textual_headers',
     'variable_length', 'file_length', 'pages', 'candidates', 'error'])


def _approve_encodings(raw_page):
    """Approve the character set(s) which legitimately decode a text page.

    Every supported encoding is first tested by actually decoding the page,
    since the frequency heuristic can be confidently wrong for sparse pages
    (for example an EBCDIC page consisting largely of spaces).  When the
    heuristic's verdict itself decodes cleanly it is preferred; otherwise every
    encoding which can decode the page is offered so that no historical
    character set is silently discarded.
    """
    decodable = []
    for encoding in SUPPORTED_ENCODINGS:
        try:
            raw_page.decode(encoding)
        except UnicodeDecodeError:
            continue
        decodable.append(encoding)

    guessed = guess_encoding(raw_page)
    if guessed in decodable:
        return (guessed,)
    return tuple(decodable)


def _is_end_text_line(line):
    """Return True only if the marker is a stand-alone end-text line.

    The marker must begin in the first column and be the sole content of the
    line (apart from card padding and line endings).  A marker embedded in
    running prose, or preceded by other text, is not a syntactic terminator.
    """
    return line.rstrip() == END_TEXT_STANZA


def _page_has_end_text(raw_page, encoding):
    """Decode a page and test its first card for a stand-alone marker."""
    lines = raw_page.decode(encoding)
    first_line = lines[:CARD_LENGTH]
    return _is_end_text_line(first_line)


def _make_trace_catalog_packer(trace_header_format, endian):
    class CatalogSubFormat(metaclass=SubFormatMeta,
                           parent_format=trace_header_format,
                           parent_field_names=('num_samples',)):
        pass

    return make_header_packer(CatalogSubFormat, endian)


def _read_num_samples(fh, header_offset, trace_packer):
    """Read only the trace-header fields needed for the length catalogue."""
    with restored_position_seek(fh, header_offset):
        data = fh.read(TRACE_HEADER_NUM_BYTES)
    if len(data) < TRACE_HEADER_NUM_BYTES:
        raise EOFError(
            "Only {} of {} trace-header bytes available at offset {}".format(
                len(data), TRACE_HEADER_NUM_BYTES, header_offset))
    try:
        trace_header = trace_packer.unpack(data)
    except ValueError as e:
        raise EOFError(
            "Trace header truncated or unreadable at offset {}".format(
                header_offset)) from e
    return int(trace_header.num_samples)


def _validate_body(fh, trace_start_offset, bps, seg_y_type,
                   data_sample_format, file_size, trace_packer):
    """Walk the complete physical records following a candidate start.

    Only trace headers are read.  Each header must be fully present, its
    sample count must fit the 16-bit non-negative trace-header field, and the
    declared sample block must be fully present in the file.  Walking stops at
    the first byte beyond the last complete record, which must coincide with
    the end of the file for a confirmed, complete body.

    Returns a tuple of ``(trace_specs, trace_layout, complete, reason)``.
    """
    specs = []
    offset = trace_start_offset
    trace_index = 0
    complete = False
    reason = ""

    while offset < file_size:
        if file_size - offset < TRACE_HEADER_NUM_BYTES:
            reason = ("trace {} header at offset {} is truncated: {} of {} "
                      "bytes available".format(
                          trace_index, offset,
                          file_size - offset, TRACE_HEADER_NUM_BYTES))
            break

        try:
            num_samples = _read_num_samples(fh, offset, trace_packer)
        except EOFError as e:
            reason = ("trace {} header at offset {} could not be unpacked "
                      "within the trace-header field limits: {}".format(
                          trace_index, offset, e))
            break
        if num_samples < 0 or num_samples > NNInt16.MAXIMUM:
            reason = ("trace {} at offset {} declares {} samples, outside the "
                      "{}-bit non-negative header field limit".format(
                          trace_index, offset, num_samples,
                          NNInt16.SIZE * 8))
            break

        samples_offset = offset + TRACE_HEADER_NUM_BYTES
        samples_num_bytes = num_samples * bps
        record_end = samples_offset + samples_num_bytes

        if record_end > file_size:
            reason = ("trace {} at offset {} declares {} samples ({} bytes) "
                      "but only {} sample bytes are present".format(
                          trace_index, offset, num_samples,
                          samples_num_bytes,
                          file_size - samples_offset))
            break

        specs.append(TraceSpec(
            trace_index=trace_index,
            header_offset=offset,
            num_samples=num_samples,
            seg_y_type=seg_y_type,
            bytes_per_sample=bps,
            trace_record_num_bytes=TRACE_HEADER_NUM_BYTES + samples_num_bytes,
            samples_offset=samples_offset,
            samples_num_bytes=samples_num_bytes))

        offset = record_end
        trace_index += 1
    else:
        complete = True
        reason = "all physical records read and file fully consumed"

    if specs:
        layout = TraceLayoutExpectation(
            num_traces=len(specs),
            trace_header_num_bytes=TRACE_HEADER_NUM_BYTES,
            num_samples_max=NNInt16.MAXIMUM,
            data_sample_format=data_sample_format,
            seg_y_type=seg_y_type,
            bytes_per_sample=bps)
    else:
        layout = None
        complete = False
        if not reason:
            reason = "no trace header could be read at offset {}".format(
                trace_start_offset)

    return specs, layout, complete, reason


def _read_full_page(fh, page_offset):
    """Read one 3200-byte physical text page, reporting any short read."""
    with restored_position_seek(fh, page_offset):
        raw = fh.read(TEXTUAL_HEADER_NUM_BYTES)
    return raw


def inventory_reel(fh,
                   binary_reel_header,
                   trace_header_format=TraceHeaderRev1,
                   endian='>',
                   progress=None):
    """Inventory the textual header section and every credible body start.

    The binary reel header is trusted only for the data sample format; the
    trace count and per-trace lengths are derived independently from the trace
    headers.  No seismic sample data is read.

    Args:
        fh: A seekable, binary file-like object positioned anywhere.

        binary_reel_header: The parsed binary reel header.

        trace_header_format: The class defining the trace header layout.

        endian: '>' for big-endian (the default), '<' for little-endian.

        progress: Optional unary callable receiving a number between zero and
            one.

    Returns:
        A TextHeaderInventory describing every physical text page, the
        encoding(s) approved for each, and every confirmed candidate body
        start.  If the textual section is truncated the inventory's ``error``
        attribute carries the exception rather than raising, so that a
        truncated explanation page can be distinguished from a located but
        truncated body.
    """
    progress_callback = progress if progress is not None else lambda p: None
    if not callable(progress_callback):
        raise TypeError("inventory_reel(): progress callback must be callable")

    declared = int(binary_reel_header.num_extended_textual_headers)
    variable_length = declared < 0
    size = file_length(fh)

    bps = bytes_per_sample(binary_reel_header)
    data_sample_format = binary_reel_header.data_sample_format
    seg_y_type = DATA_SAMPLE_FORMAT_TO_SEG_Y_TYPE[data_sample_format]
    # Sanity check that the catalogue's sample width is resolvable.
    size_in_bytes(SEG_Y_TYPE_TO_CTYPE[seg_y_type])

    trace_packer = _make_trace_catalog_packer(trace_header_format, endian)

    pages = []
    candidates = []
    pending_truncation = None

    page_offset = REEL_HEADER_NUM_BYTES
    page_index = 0

    while page_offset < size:
        progress_callback(min(0.99, page_offset / size))
        remaining = size - page_offset

        if remaining < TEXTUAL_HEADER_NUM_BYTES:
            # A short trailing region cannot be a complete physical text page.
            # It is recorded without being read, so that seismic sample bytes
            # are never pulled in under the guise of a text page. When an
            # end-text candidate already exists these bytes are candidate trace
            # data; otherwise they indicate a truncated explanation page.
            pages.append(PageSummary(
                index=page_index,
                start_offset=page_offset,
                num_bytes=remaining,
                complete=False,
                encodings=(),
                end_text_encodings=()))
            if not candidates:
                pending_truncation = TruncatedTextHeaderError(
                    "Extended textual header page {} at offset {} is "
                    "truncated: {} of {} bytes available".format(
                        page_index, page_offset, remaining,
                        TEXTUAL_HEADER_NUM_BYTES))
            break

        raw_page = _read_full_page(fh, page_offset)

        encodings = _approve_encodings(raw_page)
        end_text_encodings = tuple(
            encoding for encoding in encodings
            if _page_has_end_text(raw_page, encoding))

        pages.append(PageSummary(
            index=page_index,
            start_offset=page_offset,
            num_bytes=len(raw_page),
            complete=True,
            encodings=encodings,
            end_text_encodings=end_text_encodings))

        # A marker embedded in prose or at the wrong column is ignored here:
        # only an approved, stand-alone first-line marker is a candidate.
        if variable_length and end_text_encodings:
            trace_start = page_offset + TEXTUAL_HEADER_NUM_BYTES
            for marker_encoding in end_text_encodings:
                specs, layout, complete, reason = _validate_body(
                    fh, trace_start, bps, seg_y_type, data_sample_format,
                    size, trace_packer)
                candidates.append(TextHeaderCandidate(
                    trace_start_offset=trace_start,
                    end_text_offset=page_offset,
                    end_text_page_index=page_index,
                    end_text_encoding=marker_encoding,
                    page_encodings=encodings,
                    trace_specs=tuple(specs),
                    trace_layout=layout,
                    complete=complete,
                    reason=reason))

            # A terminator whose following physical records walk exactly to the
            # end of the file fixes the textual/body boundary: every later byte
            # is a trace record rather than a text page. Stopping here keeps the
            # scan header-only and avoids reading a large trace payload. Earlier
            # markers which failed validation simply do not terminate the scan.
            if any(candidate.complete for candidate in candidates
                   if candidate.end_text_page_index == page_index):
                break

        page_offset += TEXTUAL_HEADER_NUM_BYTES
        page_index += 1

    progress_callback(1)

    return TextHeaderInventory(
        reel_header_num_bytes=REEL_HEADER_NUM_BYTES,
        declared_num_extended_textual_headers=declared,
        variable_length=variable_length,
        file_length=size,
        pages=tuple(pages),
        candidates=tuple(candidates),
        error=pending_truncation)


def confirmed_from_inventory(inventory):
    """Return the verified candidates from an inventory or raise.

    Truncated text sections are reported distinctly from end-text markers
    whose following trace data does not match the catalogue.  A short trailing
    region is only a truncated explanation page when no terminator was reached;
    once a marker exists the same bytes are candidate trace data and any
    shortfall is a body mismatch.
    """
    confirmed = tuple(candidate for candidate in inventory.candidates
                      if candidate.complete)

    if confirmed:
        # A complete body accounts for every trailing byte, so any short final
        # region is trace data rather than a truncated text page.
        return confirmed

    if inventory.candidates:
        first = inventory.candidates[0]
        raise NoConfirmedBodyError(
            "End-text marker at offset {} does not precede a body matching "
            "the trace catalogue: {}".format(first.end_text_offset,
                                             first.reason))

    if inventory.error is not None:
        raise inventory.error

    raise NoEndTextError(
        "No stand-alone ((SEG: EndText)) marker was found in the "
        "extended textual headers")


def locate_trace_start(fh,
                       binary_reel_header,
                       trace_header_format=TraceHeaderRev1,
                       endian='>',
                       progress=None):
    """Locate credible trace-data starts for a variable-length textual section.

    Args:
        fh: A seekable, binary file-like object.

        binary_reel_header: The parsed binary reel header, whose extended
            textual header count must be negative.

        trace_header_format: The class defining the trace header layout.

        endian: '>' for big-endian (the default), '<' for little-endian.

        progress: Optional unary progress callback.

    Returns:
        A tuple of TextHeaderCandidate objects, each independently verified
        against the trace catalogue.  When more than one candidate fully
        explains the input every one is returned; the earliest is never
        silently preferred.

    Raises:
        ValueError: If the binary reel header declares an explicit,
            non-negative number of extended textual headers. Such reels use
            length-based semantics and must not be relocated by text content.
        TruncatedTextHeaderError: If the textual header section itself is
            truncated.
        NoEndTextError: If no syntactically valid end-text marker is present.
        NoConfirmedBodyError: If end-text markers exist but none is followed by
            physical records matching the catalogue.
    """
    declared = int(binary_reel_header.num_extended_textual_headers)
    if declared >= 0:
        raise ValueError(
            "Cannot locate trace start by end-text scanning for a reel which "
            "declares {} extended textual headers; use the declared length "
            "instead".format(declared))

    inventory = inventory_reel(
        fh, binary_reel_header, trace_header_format, endian, progress)
    return confirmed_from_inventory(inventory)


def decode_page(raw_page, encoding):
    """Decode one physical text page into forty 80-character Unicode cards."""
    lines = raw_page.decode(encoding)
    return tuple(lines[start:start + CARD_LENGTH]
                 for start in range(0, len(lines), CARD_LENGTH))


def read_extended_pages(fh, inventory, terminator_page_index):
    """Read the approved extended text pages recorded during an inventory.

    Only complete physical pages preceding the end-text terminator are text;
    anything at or after the terminator page is trace data and is never
    decoded as text.  Each text page is decoded using the encoding approved for
    that page, so reels whose pages use different character sets are handled
    correctly.

    Args:
        fh: A seekable, binary file-like object.

        inventory: A TextHeaderInventory produced by inventory_reel().

        terminator_page_index: The index of the confirmed end-text terminator
            page (for example TextHeaderCandidate.end_text_page_index).

    Returns:
        A tuple of tuples, each containing forty Unicode strings of
        CARD_LENGTH characters.
    """
    pages = []
    for summary in inventory.pages:
        if summary.index >= terminator_page_index:
            break
        if not summary.complete:
            raise TruncatedTextHeaderError(
                "Cannot decode truncated extended textual header page at "
                "offset {}".format(summary.start_offset))
        if not summary.encodings:
            raise TextHeaderInventoryError(
                "Extended textual header page at offset {} cannot be decoded "
                "with any supported character set".format(summary.start_offset))
        raw_page = _read_full_page(fh, summary.start_offset)
        encoding = summary.encodings[0]
        pages.append(decode_page(raw_page, encoding))
    return tuple(pages)


def select_trace_start(candidates):
    """Choose a single trace start from verified candidates.

    If exactly one distinct candidate fully explains the reel it is returned.
    When two or more distinct, complete candidates each explain a credible
    complete input, no arbitrary (e.g. earliest) choice is made and an
    AmbiguousBodyError is raised carrying every original candidate so the
    caller can publish them separately.
    """
    complete = tuple(candidate for candidate in candidates
                     if candidate.complete)
    distinct_starts = {candidate.trace_start_offset for candidate in complete}
    if len(distinct_starts) == 1:
        return complete[0]
    raise AmbiguousBodyError(
        "{} distinct candidate trace starts each explain a complete reel; "
        "refusing to select the earliest automatically".format(
            len(distinct_starts)),
        complete)

