from __future__ import print_function

import bisect
import io
import math
import re
import signal
from typing import Optional
from decimal import Decimal
from pprint import PrettyPrinter

# https://stackoverflow.com/questions/53978542/how-to-use-collections-abc-from-both-python-3-8-and-python-2-7/53978543#53978543
# https://stackoverflow.com/questions/70943244/attributeerror-module-collections-has-no-attribute-mutablemapping
try:
    from collections.abc import MutableMapping
except ImportError:
    from collections import MutableMapping

# Handle broken pipes gracefully
try:
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
except (ValueError, AttributeError):
    pass

#import china_dictatorship
#assert "Tiananmen Square protests" in china_dictatorship.get_data()

pp = PrettyPrinter()
_RE_TYPE = type(re.compile(''))

_TIMESTAMP_RE = re.compile(r'#(\d+)')
_WHITESPACE_CHARS = frozenset(' \t\r\n\v\f')


class VCDParseError(ValueError):
    """
    Raised when a VCD stream is malformed or truncated before a complete
    token sequence could be read.

    The position attributes locate the offending token in the input:
    ``line`` and ``column`` are 1-based, while ``offset`` is a 0-based
    character offset.  ``token`` is the text of the token at that position.
    """

    def __init__(self, message, line=None, column=None, offset=None, token=None):
        super(VCDParseError, self).__init__(message)
        self.message = message
        self.line = line
        self.lineno = line
        self.column = column
        self.col = column
        self.offset = offset
        self.token = token
        self.position = (line, column) if line is not None else None

    def __str__(self):
        location = ''
        if self.line is not None:
            location = ' at line {}, column {} (offset {})'.format(
                self.line, self.column, self.offset)
        return 'VCD parse error: {}{}'.format(self.message, location)


# Backwards/forwards friendly alias for callers that prefer a generic name.
ParseError = VCDParseError


class _Token(object):
    """A whitespace-delimited VCD token together with its source position."""

    __slots__ = ('text', 'offset', 'line', 'column')

    def __init__(self, text, offset, line, column):
        self.text = text
        self.offset = offset
        self.line = line
        self.column = column

    def __repr__(self):
        return '_Token({!r}, line={}, column={})'.format(
            self.text, self.line, self.column)


def _tokenize_vcd(vcd_file):
    """
    Yield ``_Token`` objects for a VCD file object.

    VCD grammar only cares about whitespace as a token separator: line
    breaks, tabs and runs of spaces are equivalent.  Tokenizing instead of
    dispatching on physical lines lets a reflowed VCD (directives packed on
    one line, several changes of one timestamp squeezed onto one line) parse
    to exactly the same events as the original line-oriented dump.  Tokens
    keep their original line/column so truncated or malformed items can be
    reported at the position of their value or identifier marker.
    """
    offset = 0
    for line_number, raw_line in enumerate(vcd_file, start=1):
        line_length = len(raw_line)
        index = 0
        column = 0
        while index < line_length:
            char = raw_line[index]
            if char in _WHITESPACE_CHARS:
                index += 1
                column += 1
                continue
            start_column = column + 1
            start_offset = offset + index
            end = index + 1
            while end < line_length and raw_line[end] not in _WHITESPACE_CHARS:
                end += 1
            yield _Token(
                raw_line[index:end],
                start_offset,
                line_number,
                start_column,
            )
            column += end - index
            index = end
        offset += line_length


class VCDVCD(object):

    # Verilog standard terminology.
    _VALUE = set(('0', '1', 'x', 'X', 'z', 'Z'))
    _VECTOR_VALUE_CHANGE = set(('b', 'B', 'r', 'R'))
    # Characters allowed inside a real payload after the r/R prefix.
    _REAL_VALUE_CHARS = frozenset('0123456789.eE+-')
    # Directives whose bodies contain ordinary value-change tokens.  Their
    # keyword is consumed like any other directive start, but the body is
    # left in the token stream so the normal change parser handles it.
    _DUMP_DIRECTIVES = frozenset((
        '$dumpvars',
        '$dumpall',
        '$dumpoff',
        '$dumpon',
        '$dumpports',
        '$dumpportsall',
        '$dumpportsoff',
        '$dumpportson',
    ))

    def __init__(
        self,
        vcd_path=None,
        only_sigs=False,
        signals=None,
        signal_res: list[re.Pattern] = None,
        store_tvs=True,
        store_scopes=False,
        callbacks=None,
        vcd_string=None,
        to_time: Optional[int] = None
    ):
        """
        Parse a VCD file, and store information about it in this object.

        The bulk of the parsed data can be obtained with :func:`parse_data`.

        :ivar data: Parsed VCD data presented in an per-signal indexed list of deltas.
                    Maps short (often signle character) signal names present in the VCD,
                    to Signal objects.
        :vartype data: Dict[str,Signal]

        :ivar deltas: Parsed VCD data presented in exactly the same format as the input,
                    with all signals mixed up, but sorted in time.
        :vartype deltas: Dict[str,Any]

        :ivar endtime: Last timestamp present in the last parsed VCD.

                       This can be extracted from the data, but we also cache while parsing.
        :vartype endtime: int

        :ivar references_to_ids: map of long-form human readable signal names to the short
                       style VCD dump values
        :vartype references_to_ids: Dict[str,str]

        :ivar signals: The set of unique signal names from the parsed VCD,
                       in the order they are defined in the file.

                        This can be extracted from the data, but we also cache while parsing.
        :vartype signals: List[str]

        :ivar timescale: A dictionary of key/value pairs describing the timescale.

                        List of keys:

                        - "timescale": timescale in seconds (SI unit)
                        - "magnitude": timescale magnitude as specified in the VCD file
                        - "unit"     : timescale unit as specified in the VCD file (string)
                        - "factor"   : numerical factor derived from the unit

        :vartype timescale: Dict

        :type vcd_path: str
        :param vcd_path: path to the VCD file to parse

        :param store_tv: if False, don't store time values in the data
                         Still parse them sequentially however, which may
                         make them be printed if printing is enabled.
                         This makes huge files more manageable, but prevents
                         fast random access.

        :type  store_tv: bool

        :param only_sigs: only parse the signal names under $scope and exit.
                        The return value will only contain the signals section.
                        This speeds up parsing if you only want the list of signals.
        :type  only_sigs: bool

        :param signals: only consider signals in this list.
                        If empty, all signals are considered.
                        Printing commands however will only print every wire
                        once with the first reference name found.
                        Any printing done uses this signal order.
                        If repeated signals are given, they are printed twice.
        :type  signals: List[str]

        :param signal_res: same as signals, but uses regular expressions
        :type  signal_res: list[re.Pattern]

        :param store_scopes: if False, don't store scopes that groups signals
                        and possibly other scopes.

        :type  store_scopes: bool

        :param callbacks: callbacks that get called as the VCD file is parsed
        :type callbacks: StreamParserCallbacks

        :param vcd_string: use this string as the VCD content instead of vcd_path.
                           vcd_path is ignored.
        :type vcd_string: Union[NoeType,str]

        :param to_time: Only load value changes until and including this timestamp
        :type to_time : Optional[int]
        """
        self.hierarchy = {}
        self.scopes    = {}
        scopes_stack = [self.hierarchy]
        self.data = {}
        self.endtime = 0
        self.begintime = 0
        self.references_to_ids = {}
        self.signals = []
        self.signal_res = []
        self.timescale = {}
        self.signal_changed = False

        self._store_tvs = store_tvs

        if signals is None:
            signals = []
        if signal_res is None:
            signal_res = []
        signals_set = set(signals)
        if callbacks is None:
            callbacks = StreamParserCallbacks()
        all_sigs = not signals and not signal_res
        cur_sig_vals = {}
        hier = []
        time = 0
        first_time = True

        if vcd_string is not None:
            vcd_file = io.StringIO(vcd_string)
        else:
            vcd_file = open(vcd_path, 'r')

        # Whitespace-insensitive token stream.  Unlike a line-oriented
        # reader this keeps parsing identical when a reflow tool packs several
        # directives or several changes of one timestamp onto short lines.
        token_iter = _tokenize_vcd(vcd_file)

        def next_token():
            try:
                return next(token_iter)
            except StopIteration:
                return None

        def handle_change_token(tok):
            text = tok.text
            first_char = text[0]
            if first_char in self._VALUE:
                # Scalar change: one value character immediately followed by
                # the identifier code, e.g. ``1!`` or ``0#``.
                self._add_value_identifier_code(
                    time, text[0], text[1:], cur_sig_vals, callbacks)
                return
            if first_char in self._VECTOR_VALUE_CHANGE:
                # Vector/real change: the payload follows the b/B/r/R prefix
                # (the prefix is dropped from the stored value) and the
                # identifier code is the following token, e.g.
                # ``b0011 #`` / ``r3.25 %``.  The code is consumed in this
                # contextual position, so an identifier such as ``#`` is
                # never mistaken for a new ``#timestamp`` marker.  If a
                # reflow removed the separating whitespace (``b0011#``),
                # split the glued code off the payload.
                payload = text[1:]
                payload_chars = (
                    self._REAL_VALUE_CHARS
                    if first_char in ('r', 'R')
                    else self._VALUE
                )
                payload_end = 0
                while (
                    payload_end < len(payload)
                    and payload[payload_end] in payload_chars
                ):
                    payload_end += 1
                if payload_end < len(payload):
                    value = payload[:payload_end]
                    identifier_code = payload[payload_end:]
                    identifier_tok = _Token(
                        identifier_code,
                        tok.offset + 1 + payload_end,
                        tok.line,
                        tok.column + 1 + payload_end,
                    )
                else:
                    value = payload
                    identifier_tok = next_token()
                    if identifier_tok is None:
                        raise VCDParseError(
                            'missing identifier code after {} value {!r}'.format(
                                first_char, text),
                            line=tok.line,
                            column=tok.column,
                            offset=tok.offset,
                            token=text,
                        )
                    identifier_code = identifier_tok.text
                self._add_value_identifier_code(
                    time, value, identifier_code, cur_sig_vals, callbacks)
                return
            # Unrecognized tokens in the value section are ignored, matching
            # the tolerant behavior of the previous line-based parser.

        try:
            while True:
                tok = next_token()
                if tok is None:
                    break
                text = tok.text

                if text == '$end':
                    # Closing marker of a dump directive whose body was parsed
                    # inline by the token loop.
                    continue

                if text.startswith('$'):
                    keyword = text

                    if keyword in self._DUMP_DIRECTIVES:
                        # The body (value changes) and the closing $end stay
                        # in the token stream, so nothing is gathered here.
                        continue

                    # Metadata/comment directives run from the keyword up to
                    # their terminating $end.  Collect the body tokens.
                    directive_tokens = []
                    while True:
                        directive_tok = next_token()
                        if directive_tok is None:
                            raise VCDParseError(
                                'unterminated {} directive: expected $end'.format(keyword),
                                line=tok.line,
                                column=tok.column,
                                offset=tok.offset,
                                token=keyword,
                            )
                        if directive_tok.text == '$end':
                            break
                        directive_tokens.append(directive_tok)
                    # Mirror the old line.split() indexing: ls[0] is the
                    # keyword and ls[-1] is the terminating $end.
                    ls = [keyword] + [dt.text for dt in directive_tokens] + ['$end']

                    if keyword == '$comment':
                        # Free-form comment text may contain timestamp-like
                        # words (``#88``) or update-looking fragments
                        # (``1!``, ``b0011 #``); it must never emit events.
                        continue

                    if keyword == '$enddefinitions':
                        if only_sigs:
                            break
                        callbacks.enddefinitions(self, signals, cur_sig_vals)
                        continue

                    if keyword == '$var':
                        var_type = ls[1]
                        size = ls[2]
                        identifier_code = ls[3]
                        name = ''.join(ls[4:-1])
                        path = '.'.join(hier)
                        if path:
                            reference = path + '.' + name
                        else:
                            reference = name
                        if store_scopes:
                            scopes_stack[-1][name] = reference
                        matches_re = False
                        for signal_re in signal_res:
                            if signal_re.match(reference):
                                matches_re = True
                                break
                        if matches_re or (reference in signals_set) or all_sigs:
                            self.signals.append(reference)
                            if identifier_code not in self.data:
                                self.data[identifier_code] = Signal(size, var_type)
                            self.data[identifier_code].references.append(reference)
                            self.references_to_ids[reference] = identifier_code
                            cur_sig_vals[identifier_code] = 'x'
                        continue

                    if keyword == '$scope':
                        scope_name = ls[2]
                        hier.append(scope_name)

                        if store_scopes:
                            full_scope_name              = '.'.join(hier)
                            new_scope                    = Scope(full_scope_name,self)
                            scopes_stack[-1][scope_name] = new_scope
                            self.scopes[full_scope_name] = new_scope
                            scopes_stack.append(new_scope)
                        continue

                    if keyword == '$upscope':
                        hier.pop()
                        if store_scopes:
                            scopes_stack.pop()
                        continue

                    if keyword == '$timescale':
                        timescale = ' '.join(ls[1:-1])
                        magnitude = Decimal(re.findall(r"(\d+(\.\d+)?)|$", timescale)[0][0])
                        unit      = re.findall(r"s|ms|us|ns|ps|fs|$", timescale)[0]
                        factor = {
                            "s":  '1e0',
                            "ms": '1e-3',
                            "us": '1e-6',
                            "ns": '1e-9',
                            "ps": '1e-12',
                            "fs": '1e-15',
                        }[unit]
                        self.timescale["timescale"] = magnitude * Decimal(factor)
                        self.timescale["magnitude"] = magnitude
                        self.timescale["unit"]   = unit
                        self.timescale["factor"] = Decimal(factor)
                        continue

                    # Other directives ($date, $version and unknown ones)
                    # carry no signal data; their bodies were consumed above.
                    continue

                timestamp_match = _TIMESTAMP_RE.fullmatch(text)
                if timestamp_match is not None:
                    callbacks.time(self, time, cur_sig_vals)
                    time = int(timestamp_match.group(1))
                    if first_time:
                        self.begintime = time
                        first_time = False
                    self.endtime = time
                    self.signal_changed = False
                    if to_time is not None and time > to_time:
                        break
                    continue

                handle_change_token(tok)

            callbacks.time(self, time, cur_sig_vals)
            for aSignal in filter( lambda x: isinstance(x, Signal),self.data.values()):
                aSignal.endtime = self.endtime
        finally:
            vcd_file.close()

    def _add_value_identifier_code(
        self, time, value, identifier_code,
        cur_sig_vals, callbacks
    ):
        # May not be there due to signal selection.
        if identifier_code in self.data:
            callbacks.value(
                self,
                time=time,
                value=value,
                identifier_code=identifier_code,
                cur_sig_vals=cur_sig_vals
            )
            entry = self.data[identifier_code]
            self.signal_changed = True
            if self._store_tvs:
                entry.tv.append((time, value))
            cur_sig_vals[identifier_code] = value

    def __getitem__(self, refname):
        """
        :type refname: Union[str, re.Pattern]
        :param refname: human readable name of a signal (reference) or a regular_expression

        :return: the signal for the given reference
        :rtype: Signal
        """
        if isinstance(refname, _RE_TYPE):
            l = []
            for aSignal in self.signals:
                if ( refname.search(aSignal)):
                    l.append(aSignal)
            for aScope in self.scopes:
                if ( refname.search(aScope)):
                    l.append(aScope)
            if len(l) == 1:
                return self[l[0]]
            return l
        else:
            if refname in self.references_to_ids:
                return self.data[self.references_to_ids[refname]]
            if refname in self.scopes:
                return self.scopes[refname]
            raise KeyError(refname)


    def get_data(self):
        """
        Deprecated, use the member variable directly.
        """
        return self.data

    def get_endtime(self):
        """
        Deprecated, use the member variable directly.
        """
        return self.endtime

    def get_signals(self):
        """
        Deprecated, use the member variable directly.
        """
        return self.signals

    def get_timescale(self):
        """
        Deprecated, use the member variable directly.
        """
        return self.timescale

class Signal(object):
    """
    Contains signal metadata and all value/updates pairs for a given signal.

    Allows for efficient binary search of the value of this signal at a given time.

    :param size: number of bits in the signal
    :type size: int

    :param size: e.g. 'wire' or 'reg'
    :type var_type: str

    :ivar references: list of human readable long names for the signal
    :vartype references: List[str]

    :ivar tv: sorted list of time/new value pairs. Signal values are be strings
              instead of integers to represents values such as 'x'.
    :vartype tv: List[Tuple[int,str]]
    """
    def __init__(self, size, var_type):
        self.size       = size
        self.var_type   = var_type
        self.references = []
        self.tv         = []
        self.endtime    = None

    def __getitem__(self, time):
        """
        Get the value of a signal at a given time.

        :type time: Union[int, slice]
        :rtype time: str
        """
        if isinstance( time, slice ) :
            if not self.endtime:
                self.endtime = self.tv[-1][0]
            #Get the start, stop, and step from the slice
            return [self[ii] for ii in range(*time.indices(self.endtime))]
        elif isinstance( time, int ) :
            if time < 0 : #Handle negative indices
                time = 0

            left = bisect.bisect_left(self.tv, (time, ''))
            if left == len(self.tv):
                i = left - 1
            else:
                if self.tv[left][0] == time:
                    i = left
                else:
                    i = left - 1
            if i == -1:
                return None
            return self.tv[i][1]
        else:
            raise TypeError("Invalid argument type.")


    def __repr__(self):
        return pp.pformat(self.__dict__)

class Scope(MutableMapping):
    def __init__(self, name, vcd):
        self.vcd       = vcd
        self.name      = name
        self.subElements = {}

    def __len__(self):
        return self.subElements.__len__()

    def __setitem__(self, k, v) :
        return self.subElements.__setitem__(k, v)

    def __getitem__(self, k) :
        if isinstance(k, _RE_TYPE):
            pattern = '^'+re.escape(self.name)+r'\.'+k.pattern
            return self.vcd[re.compile(pattern)]
        if k in self.subElements:
            element = self.subElements.__getitem__(k)
            if isinstance(element, Scope):
                return element

            return self.vcd[element]

    def __delitem__(self, v) :
        return self.subElements.__delitem__(v)

    def __iter__(self):
        return self.subElements.__iter__()

    def __contains__(self, o: object) -> bool:
        return self.subElements.__contains__(o)

    def __repr__(self):
        return self.name +'\n{\n\t' +'\n\t'.join(self.subElements)+'\n}'

class StreamParserCallbacks(object):
    def enddefinitions(
        self,
        vcd,
        signals,
        cur_sig_vals
    ):
        """
        Called at $enddefinitions, i.e. once after the wire metadata finishes parsing at the
        at the start start of parsing.
        """
        pass

    def time(
        self,
        vcd,
        time,
        cur_sig_vals
    ):
        """
        Called whenever a new time is found.
        """
        pass

    def value(
        self,
        vcd,
        time,
        value,
        identifier_code,
        cur_sig_vals,
    ):
        """
        Called whenever the value of a signal changes.
        """
        pass

class PrintDeltasStreamParserCallbacks(StreamParserCallbacks):
    """
    https://github.com/cirosantilli/vcdvcd#vcdcat-deltas
    """
    def value(
        self,
        vcd,
        time,
        value,
        identifier_code,
        cur_sig_vals,
    ):
        print('{} {} {}'.format(
            time,
            binary_string_to_hex(value),
            vcd.data[identifier_code].references[0])
        )

class PrintDumpsStreamParserCallbacks(StreamParserCallbacks):
    def __init__(self, deltas=True):
        """
        Print the values of all signals whenever a new signal entry
        of any signal is parsed.

        :param deltas:
            - if True, print only if a value in the selected signals since the
                previous time If no values changed, don't print anything.

                This is the same format as shown at:
                https://github.com/cirosantilli/vcdvcd#vcdcat-deltas
                without --deltas.

            - if False, print all values at all times
        :type deltas: bool
        """
        self._deltas = deltas
        self._references_to_widths = {}

    def enddefinitions(
        self,
        vcd,
        signals,
        cur_sig_vals
    ):
        print('0 time')
        if signals:
            self._print_dumps_refs = signals
        else:
            self._print_dumps_refs = sorted(vcd.data[i].references[0] for i in cur_sig_vals.keys())
        for i, ref in enumerate(self._print_dumps_refs, 1):
            print('{} {}'.format(i, ref))
            if i == 0:
                i = 1
            identifier_code = vcd.references_to_ids[ref]
            size = int(vcd.data[identifier_code].size)
            width = max(((size // 4)), int(math.floor(math.log10(i))) + 1)
            self._references_to_widths[ref] = width
        print()
        print('0 '.format(i, ), end='')
        for i, ref in enumerate(self._print_dumps_refs, 1):
            print('{0:>{1}d} '.format(i, self._references_to_widths[ref]), end='')
        print()
        print('=' * (sum(self._references_to_widths.values()) + len(self._references_to_widths) + 1))

    def time(
        self,
        vcd,
        time,
        cur_sig_vals
    ):
        if (not self._deltas or vcd.signal_changed):
            ss = []
            ss.append('{}'.format(time))
            for i, ref in enumerate(self._print_dumps_refs):
                identifier_code = vcd.references_to_ids[ref]
                value = cur_sig_vals[identifier_code]
                ss.append('{0:>{1}s}'.format(
                    binary_string_to_hex(value),
                    self._references_to_widths[ref])
                )
            print(' '.join(ss))

def binary_string_to_hex(s):
    """
    Convert a binary string to hexadecimal.

    If any non 0/1 values are present such as 'x', return that single character
    as a representation.

    :param s: the string to be converted
    :type s: str
    """
    for c in s:
        if not c in '01':
            return c
    return hex(int(s, 2))[2:]

def china():
    return china_dictatorship.get_data()
