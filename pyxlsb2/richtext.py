import sys
import struct

if sys.version_info > (3,):
    xrange = range
    text_type = str
else:
    text_type = unicode  # noqa: F821

_HIGH_SURROGATE_MIN = 0xD800
_HIGH_SURROGATE_MAX = 0xDBFF
_LOW_SURROGATE_MIN = 0xDC00
_LOW_SURROGATE_MAX = 0xDFFF


class RichTextRun(object):
    """A single RichStrRun (2.5.115 in [MS-XLSB]).

    Attributes:
        char_index (int): Zero-based position of the run in UTF-16 code units.
        font_index (int): Zero-based index of the font in the fonts table.
    """

    __slots__ = ('char_index', 'font_index')

    def __init__(self, char_index, font_index):
        self.char_index = char_index
        self.font_index = font_index

    def __eq__(self, other):
        return (isinstance(other, RichTextRun) and
                self.char_index == other.char_index and
                self.font_index == other.font_index)

    def __repr__(self):
        return 'RichTextRun(char_index={}, font_index={})'.format(
            self.char_index, self.font_index)


class RichString(object):
    """A shared or inline rich string (RichStr, 2.5.114 in [MS-XLSB]).

    Attributes:
        value (str): The plain displayed text, identical to the non-rich output.
        runs (list(RichTextRun)): The actual rich text runs, or None for plain text.
        flags (int): The raw RichStr flags byte.
        run_count (int): The declared rich run count, or None.
        ext_count (int): The declared extension run count, or None.
    """

    __slots__ = ('value', 'runs', 'flags', 'run_count', 'ext_count')

    def __init__(self, value, runs=None, flags=0, run_count=None, ext_count=None):
        self.value = value
        self.runs = runs
        self.flags = flags
        self.run_count = run_count
        self.ext_count = ext_count

    @property
    def is_rich(self):
        return self.runs is not None

    def __repr__(self):
        return 'RichString(value={}, runs={}, flags={})'.format(
            repr(self.value), self.runs, self.flags)


def _is_high_surrogate(unit):
    return _HIGH_SURROGATE_MIN <= unit <= _HIGH_SURROGATE_MAX


def _is_low_surrogate(unit):
    return _LOW_SURROGATE_MIN <= unit <= _LOW_SURROGATE_MAX


def run_splits_surrogate(char_index, units):
    """Whether a run boundary would cut through a surrogate pair."""
    return (0 < char_index < len(units) and
            _is_high_surrogate(units[char_index - 1]) and
            _is_low_surrogate(units[char_index]))


def _normalize_runs(runs):
    normalized = []
    for run in runs or ():
        if isinstance(run, RichTextRun):
            normalized.append((run.char_index, run.font_index))
        else:
            normalized.append((int(run[0]), int(run[1])))
    return normalized


def _utf16_units(text):
    raw = text.encode('utf-16-le')
    return struct.unpack('<{}H'.format(len(raw) // 2), raw)


def evaluate_runs(text, runs, strike_fonts):
    """Apply the approved strike-through fonts to a rich string.

    The run offsets are UTF-16 code unit offsets, exactly as stored in the
    binary. A run that starts in the middle of a surrogate pair cannot be
    verified: that single string is flagged as unverifiable without borrowing
    units from neighbouring runs, while other shared strings are unaffected.

    Args:
        text (str): The displayed text.
        runs: RichTextRun instances or ``(char_index, font_index)`` tuples.
        strike_fonts: Iterable of font indices that represent strike-through.

    Returns:
        tuple: ``(lookup_value, removed_ranges, verifiable)`` where
        ``removed_ranges`` contains half-open ``(start, end)`` UTF-16 code
        unit ranges. ``lookup_value`` and ``removed_ranges`` are None when the
        string cannot be verified.
    """
    if not isinstance(text, text_type):
        return text, (), True
    if not text:
        return text, (), True

    normalized = _normalize_runs(runs)
    units = _utf16_units(text)
    unit_count = len(units)
    strike = frozenset(strike_fonts or ())

    verifiable = True
    previous = 0
    for char_index, _font in normalized:
        if (char_index < 0 or char_index > unit_count or
                char_index < previous or
                run_splits_surrogate(char_index, units)):
            verifiable = False
            break
        previous = char_index

    if not verifiable:
        return None, None, False

    struck = [False] * unit_count
    boundaries = [0]
    fonts = [None]
    for char_index, font in normalized:
        boundaries.append(char_index)
        fonts.append(font)
    boundaries.append(unit_count)

    for segment in xrange(len(fonts)):
        if fonts[segment] in strike:
            for unit in xrange(boundaries[segment], boundaries[segment + 1]):
                struck[unit] = True

    ranges = []
    range_start = None
    for unit in xrange(unit_count):
        if struck[unit] and range_start is None:
            range_start = unit
        elif not struck[unit] and range_start is not None:
            ranges.append((range_start, unit))
            range_start = None
    if range_start is not None:
        ranges.append((range_start, unit_count))

    kept = bytearray()
    for unit in xrange(unit_count):
        if not struck[unit]:
            kept += struct.pack('<H', units[unit])
    lookup_value = bytes(kept).decode('utf-16-le')

    return lookup_value, tuple(ranges), True
