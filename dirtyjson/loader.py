"""Implementation of JSONDecoder
"""
from __future__ import absolute_import
import re
import sys
import struct
from .compat import fromhex, u, text_type, binary_type, PY2, unichr, ascii
from dirtyjson.attributed_containers import AttributedDict, AttributedList
from .error import Error


def _floatconstants():
    _BYTES = fromhex('7FF80000000000007FF0000000000000')
    # The struct module in Python 2.4 would get frexp() out of range here
    # when an endian is specified in the format string. Fixed in Python 2.5+
    if sys.byteorder != 'big':
        _BYTES = _BYTES[:8][::-1] + _BYTES[8:][::-1]
    nan, inf = struct.unpack('dd', _BYTES)
    return nan, inf, -inf

NaN, PosInf, NegInf = _floatconstants()

_CONSTANTS = {
    'null': None,
    'true': True,
    'false': False,
    '-Infinity': NegInf,
    'Infinity': PosInf,
    'NaN': NaN,
}

CONSTANT_RE = re.compile('(%s)' % '|'.join(_CONSTANTS))
NUMBER_RE = re.compile(r'(-?(?:0x[\da-fA-F]+|\d+))(\.\d+)?([eE][-+]?\d+)?')
EQUATION_RE = re.compile(r'[0-9.+\-]*[()[0-9+\-*/eEx&|]+')
STRINGCHUNK_DOUBLEQUOTE = re.compile(r'(.*?)(["\\\x00-\x1f])')
STRINGCHUNK_SINGLEQUOTE = re.compile(r"(.*?)(['\\\x00-\x1f])")
UNQUOTED_KEYNAME = re.compile(r"([\w_$]+[\w\d_$]*)")
# U+984D is the bare key that v2 unifies onto the plain name "limit".
VERSIONED_LIMIT_KEY = unichr(0x984D)
VERSIONED_LITERAL_KEY_RE = re.compile(
    r'[A-Za-z_' + VERSIONED_LIMIT_KEY + r'][A-Za-z0-9_' + VERSIONED_LIMIT_KEY + r']*')
VERSIONED_ESCAPED_KEY_RE = re.compile(
    r'(?:[A-Za-z_' + VERSIONED_LIMIT_KEY + r']|\\u[0-9a-fA-F]{4})'
    r'(?:[A-Za-z0-9_' + VERSIONED_LIMIT_KEY + r']|\\u[0-9a-fA-F]{4})*')
VERSIONED_KEY_ESCAPE_RE = re.compile(r'\\u([0-9a-fA-F]{4})')
WHITESPACE_STR = ' \t\n\r'
WHITESPACE = re.compile('[%s]*' % WHITESPACE_STR, re.VERBOSE | re.MULTILINE | re.DOTALL)

BACKSLASH = {
    '"': u('"'), '\'': u('\''), '\\': u('\u005c'), '/': u('/'),
    'b': u('\b'), 'f': u('\f'), 'n': u('\n'), 'r': u('\r'), 't': u('\t'),
}
DEFAULT_ENCODING = "utf-8"


class Position(object):
    def __init__(self, line, column):
        self.line = line
        self.column = column

    def __lt__(self, other):
        if self.line > other.line:
            return False
        return self.line < other.line or self.column < other.column


class KeyValuePosition(object):
    def __init__(self, key_position, value_position):
        self.key = key_position
        self.value = value_position


class DirtyJSONLoader(object):
    """JSON decoder that can handle muck in the file

    Performs the following translations in decoding by default:

    +---------------+-------------------+
    | JSON          | Python            |
    +===============+===================+
    | object        | AttributedDict    |
    +---------------+-------------------+
    | array         | list              |
    +---------------+-------------------+
    | string        | unicode           |
    +---------------+-------------------+
    | number (int)  | int, long         |
    +---------------+-------------------+
    | number (real) | float             |
    +---------------+-------------------+
    | true          | True              |
    +---------------+-------------------+
    | false         | False             |
    +---------------+-------------------+
    | null          | None              |
    +---------------+-------------------+

    It also understands ``NaN``, ``Infinity``, and ``-Infinity`` as
    their corresponding ``float`` values, which is outside the JSON spec.

    """

    def __init__(self, content, encoding=None, parse_float=None, parse_int=None,
                 parse_constant=None, versioned_keys=False):
        self.encoding = encoding or DEFAULT_ENCODING
        self.parse_float = parse_float or float
        self.parse_int = parse_int or int
        self.parse_constant = parse_constant or _CONSTANTS.__getitem__
        # State for the versioned-key validation and build passes.
        self.versioned_keys = versioned_keys
        self.memo = {}
        if not PY2 and isinstance(content, binary_type):
            self.content = content.decode()
        else:
            self.content = content
        if self.encoding != DEFAULT_ENCODING:
            fixed = self.content.encode(self.encoding, 'ignore').decode()
            if self.content != fixed:
                for index, character in enumerate(self.content):
                    if character != fixed[index]:
                        raise Error('Non-{} character {}'.format(self.encoding, ascii(character)), self.content, index)
        self.end = len(self.content)
        self.lineno = 1
        self.current_line_pos = 0
        self.pos = 0
        self.expecting = 'Expecting value'
        # State for the versioned-key validation and build passes.
        self._pass = 0
        self._obj_seq = 0
        self._enclosing = []
        self._current_version = 'v1'
        self._root_objects = []
        self._object_tree = {}
        self._object_entries = {}
        self._object_format_values = {}
        self._object_formats = {}
        self._object_versions = {}

    def _next_character(self):
        try:
            nextchar = self.content[self.pos]
            self.pos += 1
            return nextchar
        except IndexError:
            raise Error(self.expecting, self.content, self.pos)

    def _next_character_after_whitespace(self):
        try:
            nextchar = self.content[self.pos]
            if nextchar in WHITESPACE_STR:
                self._skip_whitespace()
                nextchar = self.content[self.pos]
            self.pos += 1
            return nextchar
        except IndexError:
            return ''

    def _skip_whitespace(self):
        while True:
            self._skip_forward_to(WHITESPACE.match(self.content, self.pos).end())
            if self.pos > self.end - 2:
                break
            two_chars = self.content[self.pos:self.pos + 2]
            if two_chars == '//' or two_chars == '/*':
                terminator = '\n' if two_chars == '//' else '*/'
                lf = self.content.index(terminator, self.pos)
                if lf >= 0:
                    self._skip_forward_to(lf + len(terminator))
                else:
                    self._skip_forward_to(self.end)
                    break
            else:
                break

    def _skip_forward_to(self, end):
        if end != self.pos:
            linefeeds = self.content.count('\n', self.pos, end)
            if linefeeds:
                self.lineno += linefeeds
                rpos = self.content.rfind('\n', self.pos, end)
                self.current_line_pos = rpos + 1
            self.pos = end

    def _current_position(self, offset=0):
        return Position(self.lineno, self.pos - self.current_line_pos + 1 + offset)

    # ------------------------------------------------------------------
    # Versioned key support
    # ------------------------------------------------------------------
    def _decode_bare_key_escapes(self, raw):
        """Mechanically replace ``\\uXXXX`` escapes in a bare key."""
        return VERSIONED_KEY_ESCAPE_RE.sub(
            lambda match: unichr(int(match.group(1), 16)), raw)

    def _is_valid_literal_key(self, text):
        """Check the decoded spelling against the first-character and
        remaining-character rules."""
        match = VERSIONED_LITERAL_KEY_RE.match(text)
        return match is not None and match.end() == len(text)

    def _compute_final_key(self, quoted, decoded, raw, version, key_start):
        """Apply the decoded-spelling grammar and the v2 limit-key rule."""
        if quoted:
            if version == 'v2' and decoded == VERSIONED_LIMIT_KEY:
                return 'limit'
            return decoded
        if version == 'v1':
            if '\\' in raw:
                raise Error('Escaped keys require v2', self.content, key_start)
            if not self._is_valid_literal_key(raw):
                raise Error('Invalid key', self.content, key_start)
            return raw
        decoded = self._decode_bare_key_escapes(raw)
        if not self._is_valid_literal_key(decoded):
            raise Error('Invalid key', self.content, key_start)
        if decoded == VERSIONED_LIMIT_KEY:
            return 'limit'
        return decoded

    def _record_key(self, nextchar):
        """Key reader shared by both passes: captures the original spelling
        without applying version-specific grammar (the version is resolved
        later). Returns ``(quoted, decoded, raw, key_pos, key_start)`` where
        ``decoded`` is ``None`` for bare keys and ``raw`` includes the
        surrounding quotes for quoted keys."""
        key_pos = self._current_position(-len(nextchar))
        if nextchar == '"' or nextchar == "'":
            key_start = self.pos - 1
            decoded = self.parse_string(nextchar)
            raw = self.content[key_start:self.pos]
            return True, decoded, raw, key_pos, key_start
        key_start = self.pos - 1
        chunk = VERSIONED_ESCAPED_KEY_RE.match(self.content, key_start)
        if chunk is None or chunk.end() == key_start:
            raise Error('Expecting property name', self.content, self.pos)
        raw = chunk.group(0)
        self.pos = chunk.end()
        return False, None, raw, key_pos, key_start

    def _mechanical_key(self, quoted, decoded, raw):
        """Decoded spelling used to recognise ``format`` before the object's
        version is resolved."""
        if quoted:
            return decoded
        return self._decode_bare_key_escapes(raw)

    def _resolve_versions(self):
        """Assign every recorded object its effective version, inheriting
        the nearest enclosing object's version through nested objects and
        arrays. Objects without an enclosing object default to ``v1``."""
        pending = [(root_id, 'v1') for root_id in self._root_objects]
        while pending:
            obj_id, inherited = pending.pop()
            version = self._object_formats.get(obj_id, inherited)
            self._object_versions[obj_id] = version
            for child in reversed(self._object_tree[obj_id]):
                pending.append((child, version))

    def _validate_objects(self):
        """Check format values, key grammar and key collisions once every
        object's effective version is known."""
        for obj_id in range(self._obj_seq):
            version = self._object_versions[obj_id]
            format_values = self._object_format_values[obj_id]
            seen = {}
            for index, entry in enumerate(self._object_entries[obj_id]):
                quoted, decoded, raw, key_pos, key_start = entry
                if self._mechanical_key(quoted, decoded, raw) == 'format':
                    raw_format, value_start = format_values[index]
                    if raw_format not in ('v1', 'v2'):
                        raise Error(
                            "format must be the string 'v1' or 'v2'",
                            self.content, value_start)
                    continue
                final = self._compute_final_key(quoted, decoded, raw,
                                                version, key_start)
                if final in seen:
                    previous_raw, previous_pos = seen[final]
                    raise Error(
                        "Duplicate key {!r}: entries {!r} (line {} column {}) "
                        "and {!r} (line {} column {})".format(
                            final, previous_raw,
                            previous_pos.line, previous_pos.column,
                            raw, key_pos.line, key_pos.column),
                        self.content, key_start)
                seen[final] = (raw, key_pos)

    def _reset_scan(self, snapshot):
        self.pos, self.lineno, self.current_line_pos = snapshot
        self.expecting = 'Expecting value'
        self.memo = {}
        self._obj_seq = 0
        self._enclosing = []
        self._current_version = 'v1'

    def scan(self):
        self.expecting = 'Expecting value'
        nextchar = self._next_character()

        if nextchar == '"' or nextchar == "'":
            return self.parse_string(nextchar)
        if nextchar == '{':
            return self.parse_object()
        if nextchar == '[':
            return self.parse_array()

        self.pos -= 1
        m = CONSTANT_RE.match(self.content, self.pos)
        if m:
            self.pos = m.end()
            return self.parse_constant(m.groups()[0])

        m = NUMBER_RE.match(self.content, self.pos)
        if m and (m.end() == len(self.content) or self.content[m.end()] not in '+-/*()'):
            integer, frac, exp = m.groups()
            if frac or exp:
                res = self.parse_float(integer + (frac or '') + (exp or ''))
            else:
                try:
                    res = self.parse_int(int(integer, 0))
                except ValueError:
                    if integer[0] == '0':
                        integer = '0o' + integer[1:]
                        res = self.parse_int(int(integer, 0))
                    else:
                        raise
            self.pos = m.end()
            return res
        m = EQUATION_RE.match(self.content, self.pos)
        if m:
            try:
                res = eval(m.string[m.pos:m.end()])
            except (SyntaxError, NameError):
                raise Error('Cannot evaluate expression', self.content, self.pos)
            self.pos = m.end()
            return res
        raise Error(self.expecting, self.content, self.pos)

    def parse_string(self, terminating_character,
                     _b=BACKSLASH, _join=u('').join,
                     _py2=PY2, _maxunicode=sys.maxunicode):
        """Scan the string for a JSON string. End is the index of the
        character in string after the quote that started the JSON string.
        Unescapes all valid JSON string escape sequences and raises ValueError
        on attempt to decode an invalid string.

        Returns a tuple of the decoded string and the index of the character in
        string after the end quote."""
        _m = STRINGCHUNK_DOUBLEQUOTE.match if terminating_character == '"' else STRINGCHUNK_SINGLEQUOTE.match
        chunks = []
        _append = chunks.append
        begin = self.pos - 1
        while 1:
            chunk = _m(self.content, self.pos)
            if chunk is None:
                raise Error(
                    "Unterminated string starting at", self.content, begin)
            self.pos = chunk.end()
            content, terminator = chunk.groups()
            # Content is contains zero or more unescaped string characters
            if content:
                if _py2 and not isinstance(content, text_type):
                    content = text_type(content, self.encoding)
                _append(content)
            # Terminator is the end of string, a literal control character,
            # or a backslash denoting that an escape sequence follows
            if terminator == terminating_character:
                break
            elif terminator != '\\':
                _append(terminator)
                continue
            try:
                esc = self.content[self.pos]
            except IndexError:
                raise Error(
                    "Unterminated string starting at", self.content, begin)
            # If not a unicode escape sequence, must be in the lookup table
            if esc != 'u':
                try:
                    char = _b[esc]
                except KeyError:
                    msg = "Invalid \\X escape sequence %r"
                    raise Error(msg, self.content, self.pos)
                self.pos += 1
            else:
                # Unicode escape sequence
                msg = "Invalid \\uXXXX escape sequence"
                esc = self.content[self.pos + 1:self.pos + 5]
                esc_x = esc[1:2]
                if len(esc) != 4 or esc_x == 'x' or esc_x == 'X':
                    raise Error(msg, self.content, self.pos - 1)
                try:
                    uni = int(esc, 16)
                except ValueError:
                    raise Error(msg, self.content, self.pos - 1)
                self.pos += 5
                # Check for surrogate pair on UCS-4 systems
                # Note that this will join high/low surrogate pairs
                # but will also pass unpaired surrogates through
                if _maxunicode > 65535 and uni & 0xfc00 == 0xd800 and self.content[self.pos:self.pos + 2] == '\\u':
                    esc2 = self.content[self.pos + 2:self.pos + 6]
                    esc_x = esc2[1:2]
                    if len(esc2) == 4 and not (esc_x == 'x' or esc_x == 'X'):
                        try:
                            uni2 = int(esc2, 16)
                        except ValueError:
                            raise Error(msg, self.content, self.pos)
                        if uni2 & 0xfc00 == 0xdc00:
                            uni = 0x10000 + (((uni - 0xd800) << 10) |
                                             (uni2 - 0xdc00))
                            self.pos += 6
                char = unichr(uni)
            # Append the unescaped character
            _append(char)
        return _join(chunks)

    def parse_object(self):
        if not self.versioned_keys:
            return self._parse_object_plain()

        obj_id = self._obj_seq
        self._obj_seq += 1
        if self._pass == 1:
            enclosing = self._enclosing[-1] if self._enclosing else None
            if enclosing is None:
                self._root_objects.append(obj_id)
            else:
                self._object_tree[enclosing].append(obj_id)
            self._object_tree[obj_id] = []
            self._object_entries[obj_id] = []
            self._object_format_values[obj_id] = {}
            self._enclosing.append(obj_id)
        else:
            previous_version = self._current_version
            self._current_version = self._object_versions[obj_id]

        obj = AttributedDict()
        nextchar = self._next_character_after_whitespace()
        while True:
            if nextchar == '}':
                break
            quoted, decoded, raw, key_pos, key_start = \
                self._record_key(nextchar)
            if self._pass == 2:
                final_key = self._compute_final_key(
                    quoted, decoded, raw, self._current_version, key_start)

            if self._next_character_after_whitespace() != ':':
                raise Error("Expecting ':' delimiter", self.content, self.pos)

            self._skip_whitespace()
            value_pos = self._current_position()

            if self._pass == 1:
                entry_index = len(self._object_entries[obj_id])
                self._object_entries[obj_id].append(
                    (quoted, decoded, raw, key_pos, key_start))
                if self._mechanical_key(quoted, decoded, raw) == 'format':
                    value_start = self.pos
                    raw_format = self._scan_possible_format_value()
                    self._object_format_values[obj_id][entry_index] = (
                        raw_format, value_start)
                    if raw_format in ('v1', 'v2'):
                        self._object_formats[obj_id] = raw_format
                else:
                    self._scan_value()
            else:
                if final_key == 'format':
                    self._scan_value()
                else:
                    key_value_pos = KeyValuePosition(key_pos, value_pos)
                    value = self.scan()
                    obj.add_with_attributes(final_key, value, key_value_pos)
                    obj.set_original_key(final_key, raw)

            nextchar = self._next_character_after_whitespace()
            if nextchar == '}':
                break
            elif nextchar != ',':
                raise Error("Expecting ',' delimiter or '}'",
                            self.content, self.pos - len(nextchar))
            nextchar = self._next_character_after_whitespace()

        if self._pass == 1:
            self._enclosing.pop()
        else:
            self._current_version = previous_version
        return obj

    def _parse_object_plain(self):
        # Backwards compatibility
        memo_get = self.memo.setdefault
        obj = AttributedDict()
        # Use a slice to prevent IndexError from being raised, the following
        # check will raise a more specific ValueError if the string is empty
        nextchar = self._next_character_after_whitespace()
        # Trivial empty object
        while True:
            if nextchar == '}':
                break
            key_pos = self._current_position(-len(nextchar))
            if nextchar == '"' or nextchar == "'":
                key = self.parse_string(nextchar)
            else:
                chunk = UNQUOTED_KEYNAME.match(self.content, self.pos - 1)
                if chunk is None:
                    raise Error(
                        "Expecting property name",
                        self.content, self.pos)
                self.pos = chunk.end()
                key = chunk.groups()[0]
            key = memo_get(key, key)

            # To skip some function call overhead we optimize the fast paths where
            # the JSON key separator is ": " or just ":".
            if self._next_character_after_whitespace() != ':':
                raise Error("Expecting ':' delimiter", self.content, self.pos)

            self._skip_whitespace()
            key_value_pos = KeyValuePosition(key_pos, self._current_position())
            value = self.scan()
            obj.add_with_attributes(key, value, key_value_pos)

            nextchar = self._next_character_after_whitespace()
            if nextchar == '}':
                break
            elif nextchar != ',':
                raise Error("Expecting ',' delimiter or '}'", self.content, self.pos - len(nextchar))

            nextchar = self._next_character_after_whitespace()

        return obj

    def _scan_possible_format_value(self):
        """Read the value of a ``format`` key during the structural pass.
        Quoted strings are decoded so the version can be recorded; any other
        value type is scanned structurally and reported as invalid later
        (which keeps this pass free of version-dependent errors)."""
        nextchar = self._next_character_after_whitespace()
        if nextchar in ('"', "'"):
            return self.parse_string(nextchar)
        self.pos -= 1
        self._scan_value()
        return None

    def _scan_value(self):
        """Skip over an arbitrary value (object, array or scalar) while
        validating its structure, invoking no user callbacks."""
        nextchar = self._next_character_after_whitespace()
        if nextchar == '"' or nextchar == "'":
            self.parse_string(nextchar)
            return
        if nextchar == '{':
            self.parse_object()
            return
        if nextchar == '[':
            self.parse_array()
            return
        self.pos -= 1
        m = CONSTANT_RE.match(self.content, self.pos)
        if m:
            self.pos = m.end()
            return
        m = NUMBER_RE.match(self.content, self.pos)
        if m and (m.end() == len(self.content) or self.content[m.end()] not in '+-/*()'):
            self.pos = m.end()
            return
        m = EQUATION_RE.match(self.content, self.pos)
        if m:
            self.pos = m.end()
            return
        raise Error(self.expecting, self.content, self.pos)

    def parse_array(self):
        values = AttributedList()
        nextchar = self._next_character_after_whitespace()
        # Look-ahead for trivial empty array
        if nextchar == ']':
            return values
        elif nextchar == '':
            raise Error("Expecting value or ']'", self.content, self.pos)
        while True:
            if nextchar == ']':
                break
            self.pos -= len(nextchar)
            value_pos = self._current_position()
            if self.versioned_keys and self._pass == 1:
                # Arrays are transparent: nested objects keep inheriting the
                # nearest enclosing object's version.
                self._scan_value()
            else:
                value = self.scan()
                values.append(value, value_pos)
            nextchar = self._next_character_after_whitespace()
            if nextchar == ']':
                break
            elif nextchar != ',':
                raise Error("Expecting ',' delimiter or ']'", self.content, self.pos - len(nextchar))

            nextchar = self._next_character_after_whitespace()

        return values

    def decode(self, search_for_first_object=False, start_index=0):
        """Return the Python representation of ``s`` (a ``str`` or ``unicode``
        instance containing a JSON document)
        """
        if start_index:
            self._skip_forward_to(start_index)

        if search_for_first_object:
            i = self.content.find('[', self.pos)
            o = self.content.find('{', self.pos)
            if i > o >= self.pos or i < 0:
                i = o
            if i >= self.pos:
                self._skip_forward_to(i)

        self._skip_whitespace()
        if not self.versioned_keys:
            return self.scan()

        snapshot = (self.pos, self.lineno, self.current_line_pos)
        user_float, user_int, user_constant = (
            self.parse_float, self.parse_int, self.parse_constant)
        self.parse_float = float
        self.parse_int = int
        self.parse_constant = _CONSTANTS.__getitem__

        # Pass 1: record the object tree, raw key spellings and format choices
        # using only structural scanning (no user callbacks).
        self._pass = 1
        self._scan_value()
        self._resolve_versions()
        self._validate_objects()

        # Pass 2: rebuild with user callbacks once the document is known good.
        self.parse_float, self.parse_int, self.parse_constant = (
            user_float, user_int, user_constant)
        self._reset_scan(snapshot)
        self._pass = 2
        return self.scan()
