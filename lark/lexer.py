# Lexer Implementation

from abc import abstractmethod, ABC
import re
from typing import (
    TypeVar, Type, Dict, Iterator, Collection, Callable, Optional, FrozenSet, Any,
    AnyStr, ClassVar, TYPE_CHECKING, overload
)
from types import ModuleType
import warnings
try:
    import interegular
except ImportError:
    pass
if TYPE_CHECKING:
    from .common import LexerConf
    from .parsers.lalr_parser_state import ParserState

from .utils import classify, get_regexp_width, Serialize, logger, TextSlice, TextOrSlice
from .exceptions import UnexpectedCharacters, ConfigurationError, LexError, UnexpectedToken
from .grammar import TOKEN_DEFAULT_PRIORITY


###{standalone
from contextlib import suppress
from copy import copy
from dataclasses import dataclass
import unicodedata

try:  # For the standalone parser, we need to make sure that has_interegular is False to avoid NameErrors later on
    has_interegular = bool(interegular)
except NameError:
    has_interegular = False

class Pattern(Serialize, ABC):
    "An abstraction over regular expressions."

    value: str
    flags: Collection[str]
    raw: Optional[str]
    type: ClassVar[str]

    def __init__(self, value: str, flags: Collection[str] = (), raw: Optional[str] = None) -> None:
        self.value = value
        self.flags = frozenset(flags)
        self.raw = raw

    def __repr__(self):
        return repr(self.to_regexp())

    # Pattern Hashing assumes all subclasses have a different priority!
    def __hash__(self):
        return hash((type(self), self.value, self.flags))

    def __eq__(self, other):
        return type(self) == type(other) and self.value == other.value and self.flags == other.flags

    @abstractmethod
    def to_regexp(self) -> str:
        raise NotImplementedError()

    @property
    @abstractmethod
    def min_width(self) -> int:
        raise NotImplementedError()

    @property
    @abstractmethod
    def max_width(self) -> int:
        raise NotImplementedError()

    def _get_flags(self, value):
        # Sorted to remove the hash randomization in sets, that differs between processes
        for f in sorted(self.flags):
            value = ('(?%s:%s)' % (f, value))
        return value


class PatternStr(Pattern):
    __serialize_fields__ = 'value', 'flags', 'raw'

    type: ClassVar[str] = "str"

    def to_regexp(self) -> str:
        return self._get_flags(re.escape(self.value))

    @property
    def min_width(self) -> int:
        return len(self.value)

    @property
    def max_width(self) -> int:
        return len(self.value)


class PatternRE(Pattern):
    __serialize_fields__ = 'value', 'flags', 'raw', '_width'

    type: ClassVar[str] = "re"

    def to_regexp(self) -> str:
        return self._get_flags(self.value)

    _width = None
    def _get_width(self):
        if self._width is None:
            self._width = get_regexp_width(self.to_regexp())
        return self._width

    @property
    def min_width(self) -> int:
        return self._get_width()[0]

    @property
    def max_width(self) -> int:
        return self._get_width()[1]


_NORMALIZATION_FORMS = ('NFC', 'NFD', 'NFKC', 'NFKD')


def _coerce_normalization_form(value: Any) -> Any:
    if value is True:
        return 'NFKC'
    if isinstance(value, str):
        form = value.upper()
        if form in _NORMALIZATION_FORMS:
            return form
        raise ConfigurationError("Invalid Unicode normalization form %r. Expected one of %r, or a callable"
                                 % (value, _NORMALIZATION_FORMS))
    if callable(value):
        return value
    raise ConfigurationError("Invalid Unicode normalization %r. Expected a form name or a callable" % (value,))


def _normalize_text(form: Any, text: str) -> str:
    if callable(form):
        return form(text)
    return unicodedata.normalize(form, text)


def _parse_normalization_config(config: Any) -> Dict[str, Any]:
    """Turn the public ``normalize`` option into a mapping of terminal name to form."""
    if config is None or config is False:
        return {}
    result: Dict[str, Any] = {}
    if config is True:
        result['*'] = 'NFKC'
    elif isinstance(config, str):
        result['*'] = _coerce_normalization_form(config)
    elif isinstance(config, dict):
        for key, value in config.items():
            if isinstance(key, str) and key.upper() in _NORMALIZATION_FORMS:
                form = key.upper()
                if isinstance(value, str):
                    result[value] = form
                else:
                    for name in value:
                        result[name] = form
            else:
                result[key] = None if value is None or value is False else _coerce_normalization_form(value)
    elif isinstance(config, (list, tuple, set, frozenset)):
        for name in config:
            result[name] = 'NFKC'
    else:
        raise ConfigurationError("normalize must be a mapping, an iterable of terminal names, or a form name")
    return result


def _is_cluster_extender(char: str) -> bool:
    o = ord(char)
    if 0x1100 <= o <= 0x11FF or 0xA960 <= o <= 0xA97F or 0xD7B0 <= o <= 0xD7FF:
        return True
    if unicodedata.combining(char) != 0 or unicodedata.category(char) in ('Mn', 'Mc', 'Me'):
        return True
    # Halfwidth voiced marks (for example U+FF9E) are not combining themselves,
    # but decompose to a combining mark and must stay with their base character.
    decomposition = unicodedata.normalize('NFKD', char)
    return bool(decomposition) and (
        unicodedata.combining(decomposition[0]) != 0
        or unicodedata.category(decomposition[0]) in ('Mn', 'Mc', 'Me')
    )


def _normalization_clusters(text: str, start: int, end: int):
    """Yield ``(raw_start, raw_end, raw_cluster)`` without ever splitting a base
    character from its combining marks, or a Hangul syllable from its jamo parts."""
    i = start
    while i < end:
        j = i + 1
        while j < end and _is_cluster_extender(text[j]):
            j += 1
        yield i, j, text[i:j]
        i = j


class _NormalizedView:
    """A normalized copy of a raw text slice, together with an offset mapping.

    Matching happens in normalized coordinates, but tokens and errors are reported in
    raw coordinates. Normalization can expand (``㍿`` -> ``株式会社``), shrink (two
    Hangul jamo -> one syllable), or keep the length while reordering marks, so the
    mapping tracks cluster boundaries and, where possible, individual characters.
    """

    __slots__ = 'text', 'text_slice', 'norm_to_raw_start', 'norm_to_raw_end', 'raw_to_norm', 'raw_text', 'start', 'end'

    def __init__(self, raw_text, start: int, end: int, form: Any):
        self.raw_text = raw_text
        self.start = start
        self.end = end
        pieces = []
        raw_to_norm: Dict[int, int] = {}
        norm_len = 0
        for raw_start, raw_end, cluster in _normalization_clusters(raw_text, start, end):
            normalized = _normalize_text(form, cluster)
            pieces.append((raw_start, raw_end, normalized))
            raw_to_norm[raw_start] = norm_len
            if len(normalized) == raw_end - raw_start:
                for offset in range(1, raw_end - raw_start):
                    raw_to_norm[raw_start + offset] = norm_len + offset
            norm_len += len(normalized)
            raw_to_norm[raw_end] = norm_len

        self.text = ''.join(normalized for _s, _e, normalized in pieces)
        self.text_slice = TextSlice(self.text, 0, len(self.text))
        self.raw_to_norm = raw_to_norm
        self.norm_to_raw_start = [start] * (norm_len + 1)
        self.norm_to_raw_end = [start] * (norm_len + 1)
        norm_pos = 0
        for raw_start, raw_end, normalized in pieces:
            normalized_len = len(normalized)
            raw_len = raw_end - raw_start
            if normalized_len == raw_len:
                # Same width: map character by character. The last normalized character
                # of the cluster ends at the raw cluster end; other characters end at
                # their own position.
                for offset in range(normalized_len):
                    self.norm_to_raw_start[norm_pos + offset] = raw_start + offset
                    self.norm_to_raw_end[norm_pos + offset] = raw_start + offset + 1
            else:
                # Expansion or contraction: a raw cluster cannot be split, so any match
                # touching it covers the whole raw span.
                for offset in range(normalized_len):
                    self.norm_to_raw_start[norm_pos + offset] = raw_start
                    self.norm_to_raw_end[norm_pos + offset] = raw_end
            norm_pos += normalized_len
            self.norm_to_raw_start[norm_pos] = raw_end
            self.norm_to_raw_end[norm_pos] = raw_end

    def raw_end_for(self, normalized_end: int) -> int:
        if normalized_end <= 0:
            return self.start
        return self.norm_to_raw_end[normalized_end - 1]

    def raw_start_for(self, normalized_start: int) -> int:
        return self.norm_to_raw_start[normalized_start]

    def normalized_pos(self, raw_pos: int) -> Optional[int]:
        "Map a raw offset to a normalized offset, or None if it falls inside a cluster."
        return self.raw_to_norm.get(raw_pos)


class TerminalDef(Serialize):
    "A definition of a terminal"
    __serialize_fields__ = 'name', 'pattern', 'priority', 'normalize'
    __serialize_namespace__ = PatternStr, PatternRE

    name: str
    pattern: Pattern
    priority: int

    def __init__(self, name: str, pattern: Pattern, priority: int = TOKEN_DEFAULT_PRIORITY, normalize: Any = None) -> None:
        assert isinstance(pattern, Pattern), pattern
        self.name = name
        self.pattern = pattern
        self.priority = priority
        self.normalize = _coerce_normalization_form(normalize) if normalize is not None else None

    def normalized_pattern(self) -> Pattern:
        "Return the pattern to use when matching against normalized input."
        if self.normalize is None:
            return self.pattern
        if isinstance(self.pattern, PatternStr):
            return PatternStr(_normalize_text(self.normalize, self.pattern.value), self.pattern.flags, self.pattern.raw)
        return self.pattern

    def with_pattern(self, pattern: Pattern) -> 'TerminalDef':
        return TerminalDef(self.name, pattern, self.priority, self.normalize)

    def __repr__(self):
        return '%s(%r, %r)' % (type(self).__name__, self.name, self.pattern)

    def user_repr(self) -> str:
        if self.name.startswith('__'):  # We represent a generated terminal
            return self.pattern.raw or self.name
        else:
            return self.name

_T = TypeVar('_T', bound="Token")

class Token(str):
    """A string with meta-information, that is produced by the lexer.

    When parsing text, the resulting chunks of the input that haven't been discarded,
    will end up in the tree as Token instances. The Token class inherits from Python's ``str``,
    so normal string comparisons and operations will work as expected.

    Attributes:
        type: Name of the token (as specified in grammar)
        value: Value of the token (redundant, as ``token.value == token`` will always be true)
        start_pos: The index of the token in the text
        line: The line of the token in the text (starting with 1)
        column: The column of the token in the text (starting with 1)
        end_line: The line where the token ends
        end_column: The next column after the end of the token. For example,
            if the token is a single character with a column value of 4,
            end_column will be 5.
        end_pos: the index where the token ends (basically ``start_pos + len(token)``)
        raw: The exact input text matched for this token, before Unicode normalization.
            Equals the token's string value when no normalization applied. Use
            ``token.raw_value`` (or its alias ``token.raw_text``) to read it.
    """
    __slots__ = ('type', 'start_pos', 'value', 'line', 'column', 'end_line', 'end_column', 'end_pos', 'raw')

    __match_args__ = ('type', 'value')

    type: str
    start_pos: Optional[int]
    value: Any
    raw: Optional[str]
    line: Optional[int]
    column: Optional[int]
    end_line: Optional[int]
    end_column: Optional[int]
    end_pos: Optional[int]


    @overload
    def __new__(
            cls,
            type: str,
            value: Any,
            start_pos: Optional[int] = None,
            line: Optional[int] = None,
            column: Optional[int] = None,
            end_line: Optional[int] = None,
            end_column: Optional[int] = None,
            end_pos: Optional[int] = None,
            raw: Optional[str] = None
    ) -> 'Token':
        ...

    @overload
    def __new__(
            cls,
            type_: str,
            value: Any,
            start_pos: Optional[int] = None,
            line: Optional[int] = None,
            column: Optional[int] = None,
            end_line: Optional[int] = None,
            end_column: Optional[int] = None,
            end_pos: Optional[int] = None,
            raw: Optional[str] = None
    ) -> 'Token':        ...

    def __new__(cls, *args, **kwargs):
        if "type_" in kwargs:
            warnings.warn("`type_` is deprecated use `type` instead", DeprecationWarning)

            if "type" in kwargs:
                raise TypeError("Error: using both 'type' and the deprecated 'type_' as arguments.")
            kwargs["type"] = kwargs.pop("type_")

        return cls._future_new(*args, **kwargs)


    @classmethod
    def _future_new(cls, type, value, start_pos=None, line=None, column=None, end_line=None, end_column=None, end_pos=None, raw=None):
        inst = super(Token, cls).__new__(cls, value)

        inst.type = type
        inst.start_pos = start_pos
        inst.value = value
        inst.raw = raw
        inst.line = line
        inst.column = column
        inst.end_line = end_line
        inst.end_column = end_column
        inst.end_pos = end_pos
        return inst

    @overload
    def update(self, type: Optional[str] = None, value: Optional[Any] = None) -> 'Token':
        ...

    @overload
    def update(self, type_: Optional[str] = None, value: Optional[Any] = None) -> 'Token':
        ...

    def update(self, *args, **kwargs):
        if "type_" in kwargs:
            warnings.warn("`type_` is deprecated use `type` instead", DeprecationWarning)

            if "type" in kwargs:
                raise TypeError("Error: using both 'type' and the deprecated 'type_' as arguments.")
            kwargs["type"] = kwargs.pop("type_")

        return self._future_update(*args, **kwargs)

    def _future_update(self, type: Optional[str] = None, value: Optional[Any] = None) -> 'Token':
        new_token = Token.new_borrow_pos(
            type if type is not None else self.type,
            value if value is not None else self.value,
            self
        )
        new_token.raw = self.raw
        return new_token

    @classmethod
    def new_borrow_pos(cls: Type[_T], type_: str, value: Any, borrow_t: 'Token') -> _T:
        inst = cls(type_, value, borrow_t.start_pos, borrow_t.line, borrow_t.column, borrow_t.end_line, borrow_t.end_column, borrow_t.end_pos)
        inst.raw = borrow_t.raw
        return inst

    def __reduce__(self):
        return (self.__class__, (self.type, self.value, self.start_pos, self.line, self.column,
                                 self.end_line, self.end_column, self.end_pos, self.raw))

    def __repr__(self):
        return 'Token(%r, %r)' % (self.type, self.value)

    def __deepcopy__(self, memo):
        return Token(self.type, self.value, self.start_pos, self.line, self.column,
                     self.end_line, self.end_column, self.end_pos, self.raw)

    @property
    def raw_value(self) -> str:
        "The exact input text this token was matched from, before any normalization."
        return self.raw if self.raw is not None else str(self)

    @property
    def raw_text(self) -> str:
        "Alias of :attr:`raw_value`."
        return self.raw_value

    def __eq__(self, other):
        if isinstance(other, Token) and self.type != other.type:
            return False

        return str.__eq__(self, other)

    __hash__ = str.__hash__


@dataclass(frozen=True)
class _TextSlice_WithLineCount(TextSlice):
    """Internal: a TextSlice carrying the line/column state at its ``start``, so the lexer can
    resume position tracking without re-counting from offset 0.
    """
    line: int
    line_start_pos: int


class LineCounter:
    "A utility class for keeping track of line & column information"

    __slots__ = 'char_pos', 'line', 'column', 'line_start_pos', 'newline_char'

    def __init__(self, newline_char):
        self.newline_char = newline_char
        self.char_pos = 0
        self.line = 1
        self.column = 1
        self.line_start_pos = 0

    @classmethod
    def from_text_slice(cls, text_slice: TextSlice) -> 'LineCounter':
        """Build a counter positioned at ``text_slice.start``. Resumes from a snapshot when the
        slice carries one (``_TextSlice_WithLineCount``); otherwise counts the prefix once.
        """
        self = cls(b'\n' if isinstance(text_slice.text, bytes) else '\n')
        if isinstance(text_slice, _TextSlice_WithLineCount):
            self.char_pos = text_slice.start
            self.line = text_slice.line
            self.line_start_pos = text_slice.line_start_pos
            self.column = text_slice.start - text_slice.line_start_pos + 1
        elif text_slice.start > 0:
            self.advance_to(text_slice.text, text_slice.start)
        return self

    def __eq__(self, other):
        if not isinstance(other, LineCounter):
            return NotImplemented

        return self.char_pos == other.char_pos and self.newline_char == other.newline_char

    def feed(self, token: AnyStr, test_newline=True):
        """Consume a token and calculate the new line & column.

        As an optional optimization, set test_newline=False if token doesn't contain a newline.
        """
        if test_newline:
            newlines = token.count(self.newline_char)
            if newlines:
                self.line += newlines
                self.line_start_pos = self.char_pos + token.rindex(self.newline_char) + 1

        self.char_pos += len(token)
        self.column = self.char_pos - self.line_start_pos + 1

    def advance_to(self, text: AnyStr, pos: int):
        """Advance the counter to absolute offset ``pos`` within ``text``, counting the newlines
        """
        newlines = text.count(self.newline_char, self.char_pos, pos)
        if newlines:
            self.line += newlines
            self.line_start_pos = text.rindex(self.newline_char, self.char_pos, pos) + 1
        self.char_pos = pos
        self.column = self.char_pos - self.line_start_pos + 1


class UnlessCallback:
    def __init__(self, scanner: 'Scanner'):
        self.scanner = scanner

    def __call__(self, t: Token):
        res = self.scanner.fullmatch(t.value)
        if res is not None:
            t.type = res
        return t


class MixedUnlessCallback:
    """Retype a generic terminal as a keyword terminal.

    Unlike the classic ``UnlessCallback``, this also looks across normalization
    boundaries: a normalized generic can absorb a raw keyword, and a raw generic can
    absorb a normalized keyword.
    """

    def __init__(self, terminals, re_, g_regex_flags):
        self.matchers = []
        for terminal in terminals:
            pattern = terminal.normalized_pattern()
            self.matchers.append((terminal, terminal.normalize, re_.compile(pattern.to_regexp(), g_regex_flags)))

    def __call__(self, t: Token):
        for terminal, form, matcher in self.matchers:
            text = _normalize_text(form, t.raw_value) if form is not None else t.raw_value
            if matcher.fullmatch(text):
                return Token(terminal.name, text, t.start_pos, t.line, t.column,
                             t.end_line, t.end_column, t.end_pos, raw=t.raw_value)
        return t


class CallChain:
    def __init__(self, callback1, callback2, cond):
        self.callback1 = callback1
        self.callback2 = callback2
        self.cond = cond

    def __call__(self, t):
        t2 = self.callback1(t)
        return self.callback2(t) if self.cond(t2) else t2


def _get_match(re_, regexp, s, flags):
    m = re_.match(regexp, s, flags)
    if m:
        return m.group(0)

def _create_unless(terminals, g_regex_flags, re_, use_bytes):
    tokens_by_type = classify(terminals, lambda t: type(t.pattern))
    assert len(tokens_by_type) <= 2, tokens_by_type.keys()
    embedded_strs = set()
    callback = {}
    for retok in tokens_by_type.get(PatternRE, []):
        unless = []
        for strtok in tokens_by_type.get(PatternStr, []):
            if strtok.priority != retok.priority:
                continue
            s = strtok.pattern.value
            if s == _get_match(re_, retok.pattern.to_regexp(), s, g_regex_flags):
                unless.append(strtok)
                if strtok.pattern.flags <= retok.pattern.flags:
                    embedded_strs.add(strtok)
        if unless:
            callback[retok.name] = UnlessCallback(Scanner(unless, g_regex_flags, re_, use_bytes=use_bytes))

    new_terminals = [t for t in terminals if t not in embedded_strs]
    return new_terminals, callback


class Scanner:
    def __init__(self, terminals, g_regex_flags, re_, use_bytes, normalize=None):
        self.terminals = terminals
        self.g_regex_flags = g_regex_flags
        self.re_ = re_
        self.use_bytes = use_bytes
        self.normalize = normalize

        self.allowed_types = {t.name for t in self.terminals}

        if normalize is not None:
            terminals = [t.with_pattern(t.normalized_pattern()) for t in terminals]
        self._mres = self._build_mres(terminals, len(terminals))
        self.terminals = terminals

    def _build_mres(self, terminals, max_size):
        # Python sets an unreasonable group limit (currently 100) in its re module
        # Worse, the only way to know we reached it is by catching an AssertionError!
        # This function recursively tries less and less groups until it's successful.
        mres = []
        while terminals:
            pattern = u'|'.join(u'(?P<%s>%s)' % (t.name, t.pattern.to_regexp()) for t in terminals[:max_size])
            if self.use_bytes:
                pattern = pattern.encode('latin-1')
            try:
                mre = self.re_.compile(pattern, self.g_regex_flags)
            except AssertionError:  # Yes, this is what Python provides us.. :/
                return self._build_mres(terminals, max_size // 2)

            mres.append(mre)
            terminals = terminals[max_size:]
        return mres

    def match(self, text: TextSlice, pos):
        for mre in self._mres:
            m = mre.match(text.text, pos, text.end)
            if m:
                return m.group(0), m.lastgroup

    def match_normalized(self, view: _NormalizedView, pos: int):
        for mre in self._mres:
            m = mre.match(view.text, pos, len(view.text))
            if m:
                return view.text[m.start():m.end()], m.lastgroup, m.end()
        return None, None, None


    def fullmatch(self, text: str) -> Optional[str]:
        for mre in self._mres:
            m = mre.fullmatch(text)
            if m:
                return m.lastgroup
        return None

    def search(self, text: TextSlice, pos: int) -> Optional[int]:
        "Find the position of the earliest match, starting at pos"
        best = None
        for mre in self._mres:
            m = mre.search(text.text, pos, text.end)
            if m and (best is None or m.start() < best.start()):
                best = m
        return best.start() if best is not None else None

    def search_normalized(self, view: _NormalizedView, pos: int) -> Optional[int]:
        best = None
        for mre in self._mres:
            m = mre.search(view.text, pos, len(view.text))
            if m and (best is None or m.start() < best.start()):
                best = m
        return best.start() if best is not None else None

def _regexp_has_newline(r: str):
    r"""Expressions that may indicate newlines in a regexp:
        - newlines (\n)
        - escaped newline (\\n)
        - anything but ([^...])
        - any-char (.) when the flag (?s) exists
        - spaces (\s)
    """
    return '\n' in r or '\\n' in r or '\\s' in r or '[^' in r or ('(?s' in r and '.' in r)


class LexerState:
    """Represents the current state of the lexer as it scans the text
    (Lexer objects are only instantiated per grammar, not per text)
    """

    __slots__ = 'text', 'line_ctr', 'last_token', 'normalized_views'

    text: TextSlice
    line_ctr: LineCounter
    last_token: Optional[Token]

    def __init__(self, text: TextSlice, line_ctr: Optional[LineCounter] = None, last_token: Optional[Token]=None):
        if isinstance(text, TextSlice):
            if line_ctr is None:
                line_ctr = LineCounter.from_text_slice(text)

            if not (text.start <= line_ctr.char_pos <= text.end):
                raise ValueError("LineCounter.char_pos is out of bounds")

        self.text = text
        self.line_ctr = line_ctr
        self.last_token = last_token
        self.normalized_views: Dict[Any, _NormalizedView] = {}


    def __eq__(self, other):
        if not isinstance(other, LexerState):
            return NotImplemented

        return self.text == other.text and self.line_ctr == other.line_ctr and self.last_token == other.last_token

    def __copy__(self):
        new = type(self)(self.text, copy(self.line_ctr), self.last_token)
        new.normalized_views = dict(self.normalized_views)
        return new


class LexerThread:
    """A thread that ties a lexer instance and a lexer state, to be used by the parser
    """

    def __init__(self, lexer: 'Lexer', lexer_state: Optional[LexerState]):
        self.lexer = lexer
        self.state = lexer_state

    @classmethod
    def from_text(cls, lexer: 'Lexer', text_or_slice: TextOrSlice) -> 'LexerThread':
        text = TextSlice.cast_from(text_or_slice)
        return cls(lexer, LexerState(text))

    @classmethod
    def from_custom_input(cls, lexer: 'Lexer', text: Any) -> 'LexerThread':
        return cls(lexer, LexerState(text))

    def lex(self, parser_state):
        if self.state is None:
            raise TypeError("Cannot lex: No text assigned to lexer state")
        return self.lexer.lex(self.state, parser_state)

    def __copy__(self):
        return type(self)(self.lexer, copy(self.state))

    _Token = Token


_Callback = Callable[[Token], Token]

class Lexer(ABC):
    """Lexer interface

    Method Signatures:
        lex(self, lexer_state, parser_state) -> Iterator[Token]
    """
    @abstractmethod
    def lex(self, lexer_state: LexerState, parser_state: Any) -> Iterator[Token]:
        return NotImplemented

    def search_start(self, text: TextSlice, start_state: Any, pos: int) -> Optional[int]:
        raise ConfigurationError("scan() is not supported by %s; use the built-in 'basic' or 'contextual' lexer"
                                 % type(self).__name__)

    def make_lexer_state(self, text: str):
        "Deprecated"
        return LexerState(TextSlice.cast_from(text))


def _check_regex_collisions(terminal_to_regexp: Dict[TerminalDef, str], comparator, strict_mode, max_collisions_to_show=8):
    if not comparator:
        comparator = interegular.Comparator.from_regexes(terminal_to_regexp)

    # When in strict mode, we only ever try to provide one example, so taking
    # a long time for that should be fine
    max_time = 2 if strict_mode else 0.2

    # We don't want to show too many collisions.
    if comparator.count_marked_pairs() >= max_collisions_to_show:
        return
    for group in classify(terminal_to_regexp, lambda t: t.priority).values():
        for a, b in comparator.check(group, skip_marked=True):
            assert a.priority == b.priority
            # Mark this pair to not repeat warnings when multiple different BasicLexers see the same collision
            comparator.mark(a, b)

            # Notify the user
            message = f"Collision between Terminals {a.name} and {b.name}. "
            try:
                example = comparator.get_example_overlap(a, b, max_time).format_multiline()
            except ValueError:
                # Couldn't find an example within max_time steps.
                example = "No example could be found fast enough. However, the collision does still exists"
            if strict_mode:
                raise LexError(f"{message}\n{example}")
            logger.warning("%s The lexer will choose between them arbitrarily.\n%s", message, example)
            if comparator.count_marked_pairs() >= max_collisions_to_show:
                logger.warning("Found 8 regex collisions, will not check for more.")
                return


class AbstractBasicLexer(Lexer):
    terminals_by_name: Dict[str, TerminalDef]

    @abstractmethod
    def __init__(self, conf: 'LexerConf', comparator=None) -> None:
        ...

    @abstractmethod
    def next_token(self, lex_state: LexerState, parser_state: Any = None) -> Token:
        ...

    def lex(self, state: LexerState, parser_state: Any) -> Iterator[Token]:
        with suppress(EOFError):
            while True:
                yield self.next_token(state, parser_state)


class BasicLexer(AbstractBasicLexer):
    terminals: Collection[TerminalDef]
    ignore_types: FrozenSet[str]
    newline_types: FrozenSet[str]
    user_callbacks: Dict[str, _Callback]
    callback: Dict[str, _Callback]
    re: ModuleType

    def __init__(self, conf: 'LexerConf', comparator=None) -> None:
        terminals = list(conf.terminals)
        assert all(isinstance(t, TerminalDef) for t in terminals), terminals

        self.re = conf.re_module

        if not conf.skip_validation:
            # Sanitization
            terminal_to_regexp = {}
            for t in terminals:
                regexp = t.pattern.to_regexp()
                try:
                    self.re.compile(regexp, conf.g_regex_flags)
                except self.re.error:
                    raise LexError("Cannot compile token %s: %s" % (t.name, t.pattern))

                if t.pattern.min_width == 0:
                    raise LexError("Lexer does not allow zero-width terminals. (%s: %s)" % (t.name, t.pattern))
                if t.pattern.type == "re":
                    terminal_to_regexp[t] = regexp

            if not (set(conf.ignore) <= {t.name for t in terminals}):
                raise LexError("Ignore terminals are not defined: %s" % (set(conf.ignore) - {t.name for t in terminals}))

            if has_interegular:
                _check_regex_collisions(terminal_to_regexp, comparator, conf.strict)
            elif conf.strict:
                raise LexError("interegular must be installed for strict mode. Use `pip install 'lark[interegular]'`.")

        # Init
        self.newline_types = frozenset(t.name for t in terminals if _regexp_has_newline(t.pattern.to_regexp()))
        self.ignore_types = frozenset(conf.ignore)

        terminals.sort(key=self._sort_key)
        self.terminals = terminals
        self.raw_terminals = [t for t in terminals if t.normalize is None]
        self.normalized_terminals = [t for t in terminals if t.normalize is not None]
        self.normalized_forms = frozenset(t.normalize for t in self.normalized_terminals)
        self.normalized_allowed_types = frozenset(t.name for t in self.normalized_terminals)
        self.user_callbacks = conf.callbacks
        self.g_regex_flags = conf.g_regex_flags
        self.use_bytes = conf.use_bytes
        self.terminals_by_name = conf.terminals_by_name
        self._terminal_rank = {terminal.name: rank for rank, terminal in enumerate(terminals)}

        self._scanner: Optional[Scanner] = None
        self._search_scanner: Optional[Scanner] = None
        self._normalized_scanners: Dict[Any, Scanner] = {}

    @staticmethod
    def _sort_key(terminal: TerminalDef):
        return (-terminal.priority, -terminal.pattern.max_width, -len(terminal.pattern.value), terminal.name)

    def _build_scanner(self) -> Scanner:
        terminals, self.callback = _create_unless(self.raw_terminals, self.g_regex_flags, self.re, self.use_bytes)
        assert all(self.callback.values())
        if self.normalized_terminals:
            self.callback.update(self._mixed_unless_callbacks())
        self._chain_user_callbacks()

        return Scanner(terminals, self.g_regex_flags, self.re, self.use_bytes)

    def _mixed_unless_callbacks(self) -> Dict[str, _Callback]:
        "Keyword folding across raw and normalized lexical domains."
        result = {}
        keywords = [t for t in self.terminals if isinstance(t.pattern, PatternStr)]
        generics = [t for t in self.terminals if isinstance(t.pattern, PatternRE)]
        if keywords and generics:
            by_priority: Dict[int, list] = {}
            for keyword in keywords:
                by_priority.setdefault(keyword.priority, []).append(keyword)
            for generic in generics:
                candidates = by_priority.get(generic.priority)
                if candidates:
                    result[generic.name] = MixedUnlessCallback(candidates, self.re, self.g_regex_flags)
        return result

    def _chain_user_callbacks(self) -> None:
        for type_, f in self.user_callbacks.items():
            if type_ in self.callback:
                # Already a callback there, probably UnlessCallback.
                # Bind ``type_`` per iteration; otherwise every CallChain's
                # condition closes over the loop variable and checks the last
                # terminal's name, silently skipping the other callbacks.
                self.callback[type_] = CallChain(
                    self.callback[type_], f, lambda t, type_=type_: t.type == type_
                )
            else:
                self.callback[type_] = f

    @property
    def scanner(self) -> Scanner:
        if self._scanner is None:
            self._scanner = self._build_scanner()
        return self._scanner

    def _get_normalized_scanner(self, form) -> Scanner:
        scanner = self._normalized_scanners.get(form)
        if scanner is None:
            terminals = [t for t in self.normalized_terminals if t.normalize == form]
            terminals.sort(key=self._sort_key)
            scanner = Scanner(terminals, self.g_regex_flags, self.re, self.use_bytes, normalize=form)
            self._normalized_scanners[form] = scanner
        return scanner

    @property
    def search_scanner(self) -> Scanner:
        # Used by search_start(): a match can only begin with a non-ignored terminal, so we
        # search those directly. Searching all terminals and skipping ignores would jump past
        # a real start hiding inside an ignore's span (e.g. the "a" in an ignored "xxa").
        if self._search_scanner is None:
            terminals = [t for t in self.terminals if t.name not in self.ignore_types]
            self._search_scanner = Scanner(terminals, self.g_regex_flags, self.re, self.use_bytes)
        return self._search_scanner

    def match(self, text, pos):
        return self.scanner.match(text, pos)

    def _normalized_view(self, lex_state: LexerState, text: TextSlice, form) -> _NormalizedView:
        key = (id(text.text), text.start, text.end, form)
        view = lex_state.normalized_views.get(key)
        if view is None:
            view = _NormalizedView(text.text, text.start, text.end, form)
            lex_state.normalized_views[key] = view
        return view

    def _match_at(self, lex_state: LexerState, text: TextSlice, pos: int):
        candidates = []
        raw_match = self.match(text, pos)
        if raw_match is not None:
            raw_value, raw_type = raw_match
            candidates.append((raw_value, raw_type, pos + len(raw_value), raw_value, None, self._terminal_rank[raw_type]))

        for form in self.normalized_forms:
            view = self._normalized_view(lex_state, text, form)
            normalized_pos = view.normalized_pos(pos)
            if normalized_pos is None:
                continue
            normalized_value, type_, normalized_end = self._get_normalized_scanner(form).match_normalized(view, normalized_pos)
            if normalized_value is None:
                continue
            raw_end = view.raw_end_for(normalized_end)
            if raw_end <= pos:
                continue
            candidates.append((text.text[pos:raw_end], type_, raw_end, normalized_value, form, self._terminal_rank[type_]))

        if not candidates:
            return None
        # Lark's scanner alternation tries terminals in priority order, not longest-match.
        # Merge raw and normalized candidates the same way: the earliest acceptable
        # terminal in that order wins.
        return min(candidates, key=lambda candidate: candidate[5])

    def _emit_token(self, type_, raw_value, value, line_ctr: LineCounter) -> Token:
        token = Token(type_, value, line_ctr.char_pos, line_ctr.line, line_ctr.column, raw=raw_value)
        line_ctr.feed(raw_value, type_ in self.newline_types)
        token.end_line = line_ctr.line
        token.end_column = line_ctr.column
        token.end_pos = line_ctr.char_pos
        return token

    def next_token(self, lex_state: LexerState, parser_state: Any = None) -> Token:
        line_ctr = lex_state.line_ctr
        has_normalized = bool(self.normalized_terminals)
        while line_ctr.char_pos < lex_state.text.end:
            if has_normalized:
                res = self._match_at(lex_state, lex_state.text, line_ctr.char_pos)
                if res is not None:
                    raw_value, type_, _raw_end, normalized_value, form, _rank = res
                    value = normalized_value if form is not None else raw_value
                    ignored = type_ in self.ignore_types
                    t = None
                    if not ignored or type_ in self.callback:
                        t = self._emit_token(type_, raw_value, value, line_ctr)
                    else:
                        line_ctr.feed(raw_value, type_ in self.newline_types)
                    if t is not None:
                        if t.type in self.callback:
                            t = self.callback[t.type](t)
                        if not ignored:
                            if not isinstance(t, Token):
                                raise LexError("Callbacks must return a token (returned %r)" % t)
                            lex_state.last_token = t
                            return t
                    continue
            else:
                res = self.match(lex_state.text, line_ctr.char_pos)
                if res is not None:
                    value, type_ = res
                    ignored = type_ in self.ignore_types
                    t = None
                    if not ignored or type_ in self.callback:
                        t = Token(type_, value, line_ctr.char_pos, line_ctr.line, line_ctr.column)
                    line_ctr.feed(value, type_ in self.newline_types)
                    if t is not None:
                        t.end_line = line_ctr.line
                        t.end_column = line_ctr.column
                        t.end_pos = line_ctr.char_pos
                        if t.type in self.callback:
                            t = self.callback[t.type](t)
                        if not ignored:
                            if not isinstance(t, Token):
                                raise LexError("Callbacks must return a token (returned %r)" % t)
                            lex_state.last_token = t
                            return t
                    continue

            allowed = (self.scanner.allowed_types | self.normalized_allowed_types) - self.ignore_types
            if not allowed:
                allowed = {"<END-OF-FILE>"}
            raise UnexpectedCharacters(lex_state.text.text, line_ctr.char_pos, line_ctr.line, line_ctr.column,
                                       allowed=allowed, token_history=lex_state.last_token and [lex_state.last_token],
                                       state=parser_state, terminals_by_name=self.terminals_by_name)

        # EOF
        raise EOFError(self)

    def search_start(self, text: TextSlice, start_state: Any, pos: int) -> Optional[int]:
        best = self.search_scanner.search(text, pos)
        for form in self.normalized_forms:
            view = _NormalizedView(text.text, pos, text.end, form)
            match = self._get_normalized_scanner(form).search_normalized(view, 0)
            if match is None:
                continue
            raw_start = view.raw_start_for(match)
            # The match may begin inside a multi-character cluster (for example a
            # decomposed letter); that is still a legal start for the whole cluster.
            if best is None or raw_start < best:
                best = raw_start
        return best


class ContextualLexer(Lexer):
    lexers: Dict[int, AbstractBasicLexer]
    root_lexer: AbstractBasicLexer

    BasicLexer: Type[AbstractBasicLexer] = BasicLexer

    def __init__(self, conf: 'LexerConf', states: Dict[int, Collection[str]], always_accept: Collection[str]=()) -> None:
        terminals = list(conf.terminals)
        terminals_by_name = conf.terminals_by_name

        trad_conf = copy(conf)
        trad_conf.terminals = terminals

        if has_interegular and not conf.skip_validation:
            comparator = interegular.Comparator.from_regexes({t: t.pattern.to_regexp() for t in terminals})
        else:
            comparator = None
        lexer_by_tokens: Dict[FrozenSet[str], AbstractBasicLexer] = {}
        self.lexers = {}
        for state, accepts in states.items():
            key = frozenset(accepts)
            try:
                lexer = lexer_by_tokens[key]
            except KeyError:
                accepts = set(accepts) | set(conf.ignore) | set(always_accept)
                lexer_conf = copy(trad_conf)
                lexer_conf.terminals = [terminals_by_name[n] for n in accepts if n in terminals_by_name]
                lexer = self.BasicLexer(lexer_conf, comparator)
                lexer_by_tokens[key] = lexer

            self.lexers[state] = lexer

        assert trad_conf.terminals is terminals
        trad_conf.skip_validation = True  # We don't need to verify all terminals again
        self.root_lexer = self.BasicLexer(trad_conf, comparator)

    def lex(self, lexer_state: LexerState, parser_state: 'ParserState') -> Iterator[Token]:
        try:
            while True:
                lexer = self.lexers[parser_state.position]
                yield lexer.next_token(lexer_state, parser_state)
        except EOFError:
            pass
        except UnexpectedCharacters as e:
            # In the contextual lexer, UnexpectedCharacters can mean that the terminal is defined, but not in the current context.
            # This tests the input against the global context, to provide a nicer error.
            try:
                last_token = lexer_state.last_token  # Save last_token. Calling root_lexer.next_token will change this to the wrong token
                token = self.root_lexer.next_token(lexer_state, parser_state)
                raise UnexpectedToken(token, e.allowed, state=parser_state, token_history=[last_token], terminals_by_name=self.root_lexer.terminals_by_name)
            except UnexpectedCharacters:
                raise e  # Raise the original UnexpectedCharacters. The root lexer raises it with the wrong expected set.

    def search_start(self, text: TextSlice, start_state: Any, pos: int) -> Optional[int]:
        return self.lexers[start_state].search_start(text, start_state, pos)

###}
