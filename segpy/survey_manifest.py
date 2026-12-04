"""Approved survey manifests for re-surveyed SEG-Y files with missed cells.

A re-surveyed line is acquired by sweeping along each inline, alternating
sweep direction between lines. Cells which could not be re-measured are
simply absent from the reel -- no placeholder traces are written -- and
the traces which remain may have different numbers of samples in
different segments. Indexing the reel from cell numbers alone, as if the
traces were evenly spaced, therefore picks up the wrong physical trace.

A :class:`SurveyManifest` is built from the approved per-line manifest.
For every inline it records:

* the crossline window which was nominally surveyed;
* the sweep direction in which the reel traces were written;
* the contiguous crossline ranges which were missed and have no trace;
* the number of samples in each segment of the traces which remain,
  with each segment repeated for however many consecutive traces it
  covers.

From that information the manifest maps a grid cell ``(inline,
crossline)`` to the trace in its real reel position, together with the
true header offset and sample byte range. Only the cells actually asked
for are resolved -- narrow windows and single-trace lookups do not
build a catalog of every cell in the survey, and the sample payload is
never opened by this module.
"""
from bisect import bisect_right
from collections import namedtuple, OrderedDict

from segpy.toolkit import TRACE_HEADER_NUM_BYTES

FORWARD = 'forward'
REVERSE = 'reverse'

_DIRECTION_STEPS = {FORWARD: 1, REVERSE: -1}


GridTraceEntry = namedtuple(
    'GridTraceEntry',
    ['inline', 'crossline', 'trace_index', 'header_offset',
     'sample_offset', 'sample_end_offset', 'num_samples'])
"""A located acquired trace within a grid window.

Attributes:
    inline: The inline number.
    crossline: The crossline number.
    trace_index: The zero-based index of the trace within the whole reel,
        in real reel order.
    header_offset: The byte offset at which the 240-byte trace header starts.
    sample_offset: The byte offset at which the trace samples start.
    sample_end_offset: The byte offset immediately beyond the last sample
        (exclusive), so ``sample_end_offset - sample_offset`` is the size of
        the payload in bytes.
    num_samples: The number of samples in this trace.
"""


MissedCell = namedtuple('MissedCell', ['inline', 'crossline', 'reason'])
"""A grid cell which has no trace on the reel."""


GridWindow = namedtuple('GridWindow',
                        ['inline', 'crossline_start', 'crossline_end',
                         'entries', 'missed_cells'])
"""The result of a grid-window query.

Attributes:
    inline: The inline number.
    crossline_start: The inclusive lower crossline bound of the window.
    crossline_end: The inclusive upper crossline bound of the window.
    entries: A tuple of :class:`GridTraceEntry` for the acquired cells,
        ordered by real reel (sweep) position, not by crossline number.
    missed_cells: A tuple of :class:`MissedCell` for cells inside the
        window which were not acquired. These carry no offsets and never
        cause the payload to be read.
"""


class LineManifest:
    """The approved manifest for a single inline.

    Args:
        inline: The inline number.
        crossline_min: The first (lowest) crossline in the surveyed window.
        crossline_max: The last (highest) crossline in the surveyed window,
            inclusive.
        direction: Either :data:`FORWARD` or :data:`REVERSE`, describing the
            sweep direction in which the reel traces were written.
        missed_ranges: An iterable of inclusive ``(lo, hi)`` crossline ranges
            which were not acquired. Ranges must lie inside the window and
            must not overlap. Defaults to no missed cells.
        sample_counts: An iterable of ``(num_samples, repeat)`` pairs giving
            the sample count of each segment of remaining traces, in real
            reel order. Each count applies to ``repeat`` consecutive traces.
            The total number of traces accounted for must equal the number
            of acquired cells in the window. Defaults to a single sample
            count of one sample per trace.

    Raises:
        ValueError: If any part of the manifest is inconsistent.
    """

    def __init__(self,
                 inline,
                 crossline_min,
                 crossline_max,
                 direction,
                 missed_ranges=(),
                 sample_counts=None):
        if direction not in _DIRECTION_STEPS:
            raise ValueError(
                "direction must be {} or {}, not {!r}".format(
                    FORWARD, REVERSE, direction))
        if crossline_min > crossline_max:
            raise ValueError(
                "crossline_min {} is greater than crossline_max {}".format(
                    crossline_min, crossline_max))

        self._inline = inline
        self._crossline_min = crossline_min
        self._crossline_max = crossline_max
        self._direction = direction

        missed = sorted((int(lo), int(hi)) for lo, hi in missed_ranges)
        previous_hi = crossline_min - 1
        missed_cells = set()
        for lo, hi in missed:
            if lo > hi:
                raise ValueError(
                    "missed range ({}, {}) is empty".format(lo, hi))
            if not (crossline_min <= lo and hi <= crossline_max):
                raise ValueError(
                    "missed range ({}, {}) lies outside crossline window "
                    "({}, {})".format(lo, hi, crossline_min, crossline_max))
            if lo <= previous_hi:
                raise ValueError(
                    "missed ranges overlap: ({}, {}) follows a range ending "
                    "at {}".format(lo, hi, previous_hi))
            previous_hi = hi
            missed_cells.update(range(lo, hi + 1))
        self._missed_ranges = tuple(missed)
        self._missed_cells = missed_cells

        if direction == FORWARD:
            acquired_cells = tuple(c for c in range(crossline_min, crossline_max + 1)
                                   if c not in missed_cells)
        else:
            acquired_cells = tuple(c for c in range(crossline_max, crossline_min - 1, -1)
                                   if c not in missed_cells)
        self._cells_in_reel_order = acquired_cells
        self._cell_ordinals = OrderedDict(
            (cell, ordinal) for ordinal, cell in enumerate(acquired_cells))

        segments = self._normalise_sample_counts(sample_counts, len(acquired_cells))
        self._segments = segments
        segment_trace_ends = []
        segment_sample_ends = []
        cumulative_traces = 0
        cumulative_samples = 0
        for count, repeat in segments:
            cumulative_traces += repeat
            cumulative_samples += count * repeat
            segment_trace_ends.append(cumulative_traces)
            segment_sample_ends.append(cumulative_samples)
        self._segment_trace_ends = tuple(segment_trace_ends)
        self._segment_sample_ends = tuple(segment_sample_ends)

    @staticmethod
    def _normalise_sample_counts(sample_counts, num_acquired):
        if sample_counts is None:
            sample_counts = ((1, num_acquired),) if num_acquired else ()
        segments = []
        total = 0
        for item in sample_counts:
            count, repeat = item
            if count < 0:
                raise ValueError("sample count {} cannot be negative".format(count))
            if repeat <= 0:
                raise ValueError("sample-count repeat {} must be positive".format(repeat))
            segments.append((int(count), int(repeat)))
            total += repeat
        if total != num_acquired:
            raise ValueError(
                "sample count segments account for {} traces but {} cells "
                "were acquired".format(total, num_acquired))
        return tuple(segments)

    @property
    def inline(self):
        return self._inline

    @property
    def crossline_min(self):
        return self._crossline_min

    @property
    def crossline_max(self):
        return self._crossline_max

    @property
    def direction(self):
        return self._direction

    @property
    def missed_ranges(self):
        """A tuple of inclusive ``(lo, hi)`` crossline ranges not acquired."""
        return self._missed_ranges

    def __len__(self):
        """The number of traces actually present on the reel for this line."""
        return len(self._cells_in_reel_order)

    def in_window(self, crossline):
        return self._crossline_min <= crossline <= self._crossline_max

    def is_acquired(self, crossline):
        """Return True if the cell was acquired and has a trace."""
        return crossline in self._cell_ordinals

    def is_missed(self, crossline):
        """Return True if the cell lies in the window but was not acquired."""
        return self.in_window(crossline) and crossline in self._missed_cells

    def trace_ordinal(self, crossline):
        """The zero-based reel-order ordinal of the trace for a crossline.

        Raises:
            KeyError: If the cell is outside the window or was not acquired.
        """
        try:
            return self._cell_ordinals[crossline]
        except KeyError:
            if self.is_missed(crossline):
                raise KeyError(
                    "cell ({}, {}) was not acquired".format(self._inline, crossline))
            raise KeyError(
                "crossline {} is outside the window ({}, {}) of inline {}".format(
                    crossline, self._crossline_min, self._crossline_max, self._inline))

    def cell_at_ordinal(self, ordinal):
        """The crossline whose trace occupies the given reel-order ordinal.

        Raises:
            IndexError: If no trace has that ordinal.
        """
        if not (0 <= ordinal < len(self)):
            raise IndexError(
                "ordinal {} out of range 0 to {} for inline {}".format(
                    ordinal, len(self) - 1, self._inline))
        return self._cells_in_reel_order[ordinal]

    def sample_count_at_ordinal(self, ordinal):
        """The number of samples of the trace at a reel-order ordinal."""
        if not (0 <= ordinal < len(self)):
            raise IndexError(
                "ordinal {} out of range 0 to {} for inline {}".format(
                    ordinal, len(self) - 1, self._inline))
        segment_index = bisect_right(self._segment_trace_ends, ordinal)
        return self._segments[segment_index][0]

    def samples_before_ordinal(self, ordinal):
        """Total number of samples in this line preceding a given ordinal."""
        if not (0 <= ordinal <= len(self)):
            raise IndexError(
                "ordinal {} out of range 0 to {} for inline {}".format(
                    ordinal, len(self), self._inline))
        if ordinal == len(self):
            return self._segment_sample_ends[-1] if self._segment_sample_ends else 0
        segment_index = bisect_right(self._segment_trace_ends, ordinal)
        segment_start = (self._segment_trace_ends[segment_index - 1]
                         if segment_index else 0)
        samples_before_segment = (self._segment_sample_ends[segment_index - 1]
                                  if segment_index else 0)
        within_segment = ordinal - segment_start
        return samples_before_segment + within_segment * self._segments[segment_index][0]

    def window_ordinals(self, crossline_start, crossline_end):
        """Resolve an inclusive crossline window against this line.

        Returns:
            A 2-tuple of ``(acquired, missed)`` where ``acquired`` is a tuple
            of ``(crossline, ordinal)`` pairs sorted by real reel ordinal, and
            ``missed`` is a tuple of crosslines which fall inside the window
            but were not acquired.

        Raises:
            ValueError: If the bounds are reversed or lie outside the line's
                crossline window.
        """
        if crossline_start > crossline_end:
            raise ValueError(
                "crossline_start {} is greater than crossline_end {}".format(
                    crossline_start, crossline_end))
        if not (self._crossline_min <= crossline_start and
                crossline_end <= self._crossline_max):
            raise ValueError(
                "window ({}, {}) lies outside crossline window ({}, {}) of "
                "inline {}".format(crossline_start, crossline_end,
                                   self._crossline_min, self._crossline_max,
                                   self._inline))
        acquired = []
        missed = []
        for crossline in range(crossline_start, crossline_end + 1):
            if crossline in self._cell_ordinals:
                acquired.append((crossline, self._cell_ordinals[crossline]))
            else:
                missed.append(crossline)
        acquired.sort(key=lambda pair: pair[1])
        return tuple(acquired), tuple(missed)


class SurveyManifest:
    """An approved manifest covering the inlines of a re-surveyed reel.

    Args:
        lines: An iterable of :class:`LineManifest` objects in real reel
            order (the order the lines appear on the tape).
        bytes_per_sample: The number of bytes occupied by each sample; this is
            uniform across this reel.
        base_offset: The byte offset of the first trace header. Defaults to
            zero.
        trace_header_num_bytes: The fixed trace header length in bytes.
            Defaults to the SEG-Y standard 240 bytes.

    Raises:
        ValueError: If inline numbers are repeated or ``bytes_per_sample`` is
            not positive.
    """

    def __init__(self,
                 lines,
                 bytes_per_sample,
                 base_offset=0,
                 trace_header_num_bytes=TRACE_HEADER_NUM_BYTES):
        if bytes_per_sample <= 0:
            raise ValueError(
                "bytes_per_sample {} must be positive".format(bytes_per_sample))
        if trace_header_num_bytes <= 0:
            raise ValueError(
                "trace_header_num_bytes {} must be positive".format(
                    trace_header_num_bytes))

        self._lines = OrderedDict()
        for line in lines:
            if line.inline in self._lines:
                raise ValueError(
                    "duplicate inline {} in manifest".format(line.inline))
            self._lines[line.inline] = line

        self._bytes_per_sample = int(bytes_per_sample)
        self._base_offset = int(base_offset)
        self._trace_header_num_bytes = int(trace_header_num_bytes)

        line_trace_starts = OrderedDict()
        line_sample_starts = OrderedDict()
        cumulative_traces = 0
        cumulative_samples = 0
        for inline, line in self._lines.items():
            line_trace_starts[inline] = cumulative_traces
            line_sample_starts[inline] = cumulative_samples
            cumulative_traces += len(line)
            cumulative_samples += line.samples_before_ordinal(len(line))
        self._line_trace_starts = line_trace_starts
        self._line_sample_starts = line_sample_starts
        self._line_trace_start_values = tuple(line_trace_starts.values())
        self._inline_numbers = tuple(self._lines.keys())
        self._num_traces = cumulative_traces

    @property
    def bytes_per_sample(self):
        return self._bytes_per_sample

    @property
    def base_offset(self):
        return self._base_offset

    @property
    def trace_header_num_bytes(self):
        return self._trace_header_num_bytes

    @property
    def num_traces(self):
        """Total number of traces accounted for by the manifest."""
        return self._num_traces

    def inlines(self):
        """An iterator over the inline numbers in real reel order."""
        return iter(self._lines)

    def line(self, inline):
        """The :class:`LineManifest` for an inline.

        Raises:
            KeyError: If the inline is not part of this manifest.
        """
        try:
            return self._lines[inline]
        except KeyError:
            raise KeyError("inline {} is not in the manifest".format(inline))

    def __contains__(self, inline):
        return inline in self._lines

    def is_acquired(self, inline, crossline):
        """Return True if the cell was acquired and has a trace."""
        return inline in self._lines and self._lines[inline].is_acquired(crossline)

    def is_missed(self, inline, crossline):
        """Return True if the cell belongs to a surveyed line but was missed."""
        return inline in self._lines and self._lines[inline].is_missed(crossline)

    def trace_index(self, inline, crossline):
        """The zero-based reel-wide trace index of an acquired cell.

        Raises:
            KeyError: If the inline is unknown or the cell was not acquired.
        """
        line = self.line(inline)
        return self._line_trace_starts[inline] + line.trace_ordinal(crossline)

    def entry_at_trace_index(self, trace_index):
        """Reverse-locate a reel-wide trace index back to a grid cell.

        This resolves a single trace against the per-line starts and sweep
        order without building a per-cell catalog for the whole survey.

        Args:
            trace_index: A zero-based trace index in real reel order.

        Returns:
            A :class:`GridTraceEntry` whose ``trace_index`` equals the
            argument.

        Raises:
            IndexError: If the trace index is outside the manifest.
        """
        if not (0 <= trace_index < self._num_traces):
            raise IndexError(
                "trace index {} out of range 0 to {}".format(
                    trace_index, self._num_traces - 1))
        line_position = bisect_right(self._line_trace_start_values, trace_index) - 1
        inline = self._inline_numbers[line_position]
        line = self._lines[inline]
        ordinal = trace_index - self._line_trace_start_values[line_position]
        crossline = line.cell_at_ordinal(ordinal)
        return self._make_entry(line, inline, crossline, ordinal)

    def entry(self, inline, crossline):
        """Locate a single acquired cell as a :class:`GridTraceEntry`.

        Raises:
            KeyError: If the inline is unknown or the cell was not acquired.
        """
        line = self.line(inline)
        ordinal = line.trace_ordinal(crossline)
        return self._make_entry(line, inline, crossline, ordinal)

    def window(self, inline, crossline_start, crossline_end):
        """Resolve an inclusive crossline window against one inline.

        Returns:
            A :class:`GridWindow`. Acquired entries are ordered by real reel
            position; missed cells are reported separately and carry no
            offsets. The sample payload is not opened.

        Raises:
            KeyError: If the inline is not in the manifest.
            ValueError: If the window bounds are reversed or outside the
                line's crossline window.
        """
        line = self.line(inline)
        acquired, missed = line.window_ordinals(crossline_start, crossline_end)
        entries = tuple(self._make_entry(line, inline, crossline, ordinal)
                        for crossline, ordinal in acquired)
        missed_cells = tuple(
            MissedCell(inline, crossline, 'not acquired') for crossline in missed)
        return GridWindow(inline, crossline_start, crossline_end,
                          entries, missed_cells)

    def line_report(self, inline):
        """A :class:`GridWindow` covering every cell of one inline."""
        line = self.line(inline)
        return self.window(inline, line.crossline_min, line.crossline_max)

    def _make_entry(self, line, inline, crossline, ordinal):
        global_trace_index = self._line_trace_starts[inline] + ordinal
        global_sample_index = (self._line_sample_starts[inline]
                               + line.samples_before_ordinal(ordinal))
        header_offset = (self._base_offset
                         + global_trace_index * self._trace_header_num_bytes
                         + global_sample_index * self._bytes_per_sample)
        sample_offset = header_offset + self._trace_header_num_bytes
        num_samples = line.sample_count_at_ordinal(ordinal)
        sample_end_offset = sample_offset + num_samples * self._bytes_per_sample
        return GridTraceEntry(inline, crossline, global_trace_index,
                              header_offset, sample_offset,
                              sample_end_offset, num_samples)
