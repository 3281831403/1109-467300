"""Support for explicitly-enabled, record-level error recovery.

The public entry points live on :class:`lark.Lark`: when record recovery is
configured, the input is parsed one record at a time.  A record is first
parsed without user callbacks.  Only a completely valid record is parsed a
second time, this time with the real callbacks, so a failed record can never
partially run a rule transformer or a lexical callback.

The code in this module is deliberately independent of the parser frontend;
the frontend supplies the already-compiled terminals and does the actual
parsing.  The helpers here only describe a recovery configuration and scan
for a record boundary after the first syntax error.
"""

from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

###{standalone
import re

_RECORD_START_NAMES = (
    'record_start', 'record_start_rule', 'record_rule', 'record',
    'recovery_start', 'start_rule', 'rule',
)
_RECORD_TERMINATOR_NAMES = (
    'terminators', 'terminator', 'record_terminators', 'record_terminator',
    'record_end', 'record_ends', 'end_tokens', 'end_terminals', 'end', 'ends',
    'terminator_terminals',
)
_RECORD_NESTING_NAMES = (
    'nested', 'nesting', 'nested_pairs', 'nested_terminals', 'pairs', 'pair',
    'brackets', 'parentheses', 'record_nesting', 'record_nested',
    'nesting_pairs', 'open_close', 'delimiters', 'bracket_pairs',
)
_RECORD_ATOMIC_NAMES = (
    'atomic', 'atoms', 'atom', 'atomic_terminals', 'opaque', 'opaque_terminals',
    'whole', 'whole_terminals', 'record_atomic', 'record_atoms', 'record_whole',
    'verbatim', 'verbatim_terminals', 'protected', 'protected_terminals',
)
_RECORD_CALLBACK_NAMES = (
    'on_record_error', 'record_error', 'on_record_failure',
    'record_error_handler', 'on_failure', 'callback', 'error_callback',
)


def _as_list(value) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return [value]
    if isinstance(value, dict):
        return list(value.items())
    try:
        return list(value)
    except TypeError:
        return [value]


def _looks_like_pair(value) -> bool:
    if isinstance(value, dict):
        return len(value) == 1
    if isinstance(value, (tuple, list)) and len(value) == 2:
        first, second = value
        return not isinstance(first, (tuple, list, dict, set)) and \
               not isinstance(second, (tuple, list, dict, set))
    return False


def _normalize_nesting(value) -> Tuple[Tuple[Any, Any], ...]:
    """Accept a mapping, one pair, or an iterable of pairs."""
    if value is None:
        return ()
    if isinstance(value, dict):
        return tuple((k, v) for k, v in value.items())
    if _looks_like_pair(value):
        first, second = value
        return ((first, second),)
    pairs = []
    for item in value:
        if isinstance(item, dict):
            pairs.extend((k, v) for k, v in item.items())
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            pairs.append((item[0], item[1]))
        else:
            raise ValueError("A nested-terminal pair must contain exactly two items: %r" % (item,))
    return tuple(pairs)


class RecordRecovery:
    """Configuration for record-level recovery.

    Parameters:
        record_start: Name of the grammar rule that parses one complete record.
        terminators: Terminal names (or literal strings) that end a record.
        nested: Pairs of opening/closing terminals.  A terminator only ends a
            record at nesting depth zero.
        atomic: Terminals that are always consumed as one unit while looking
            for the end of a broken record (for example a block comment).
        on_record_error: Optional callback invoked with each ``RecordFailure``.
    """

    __slots__ = 'record_start', 'terminators', 'nested', 'atomic', 'on_record_error'

    def __init__(self, record_start: Optional[str] = None, terminators: Any = (),
                 nested: Any = (), atomic: Any = (), on_record_error: Optional[Callable] = None,
                 **kwargs) -> None:
        for name in _RECORD_START_NAMES:
            if name in kwargs:
                if record_start is None:
                    record_start = kwargs.pop(name)
                else:
                    kwargs.pop(name)
        for name in _RECORD_TERMINATOR_NAMES:
            if name in kwargs:
                if not terminators:
                    terminators = kwargs.pop(name)
                else:
                    kwargs.pop(name)
        for name in _RECORD_NESTING_NAMES:
            if name in kwargs:
                if not nested:
                    nested = kwargs.pop(name)
                else:
                    kwargs.pop(name)
        for name in _RECORD_ATOMIC_NAMES:
            if name in kwargs:
                if not atomic:
                    atomic = kwargs.pop(name)
                else:
                    kwargs.pop(name)
        for name in _RECORD_CALLBACK_NAMES:
            if name in kwargs:
                if on_record_error is None:
                    on_record_error = kwargs.pop(name)
                else:
                    kwargs.pop(name)
        if kwargs:
            raise TypeError("Unknown record recovery options: %s" % ', '.join(sorted(kwargs)))

        self.record_start = record_start
        self.terminators = tuple(_as_list(terminators))
        self.nested = _normalize_nesting(nested)
        self.atomic = tuple(_as_list(atomic))
        self.on_record_error = on_record_error

    def replace(self, **kwargs) -> 'RecordRecovery':
        values = {
            'record_start': self.record_start,
            'terminators': self.terminators,
            'nested': self.nested,
            'atomic': self.atomic,
            'on_record_error': self.on_record_error,
        }
        values.update(kwargs)
        return type(self)(**values)

    def __repr__(self) -> str:
        return ('RecordRecovery(record_start=%r, terminators=%r, nested=%r, atomic=%r)'
                % (self.record_start, self.terminators, self.nested, self.atomic))


# Friendly aliases for callers that prefer a longer name.
RecordRecoveryConfig = RecordRecovery
RecordRecoverySpec = RecordRecovery


class RecordSuccess:
    """A successfully parsed record."""

    __slots__ = 'value', 'start', 'end', 'text', 'batch_text'

    def __init__(self, value, start: int, end: int, text: str, batch_text: Optional[str] = None) -> None:
        self.value = value
        self.start = start
        self.end = end
        self.text = text
        self.batch_text = batch_text

    @property
    def start_pos(self) -> int:
        return self.start

    @property
    def end_pos(self) -> int:
        return self.end

    @property
    def span(self) -> Tuple[int, int]:
        return self.start, self.end

    @property
    def record(self):
        return self.value

    @property
    def source(self) -> str:
        return self.text

    @property
    def raw(self) -> str:
        return self.text

    def get_slice(self, batch_text: Optional[str] = None) -> str:
        """Return the original source slice for this record."""
        if batch_text is None:
            batch_text = self.batch_text
        if batch_text is None:
            return self.text
        return batch_text[self.start:self.end]

    def __repr__(self) -> str:
        return 'RecordSuccess(%r, %d, %d)' % (self.value, self.start, self.end)


class RecordFailure:
    """A record that could not be parsed.

    ``text`` is exactly ``batch_text[start:end]``.  ``error`` is the first
    syntax error encountered in the record (an ``UnexpectedInput`` instance).
    ``incomplete`` is true when the end of input was reached before a record
    terminator.
    """

    __slots__ = 'text', 'start', 'end', 'error', 'incomplete', 'batch_text'

    def __init__(self, text: str, start: int, end: int, error: BaseException,
                 incomplete: bool = False, batch_text: Optional[str] = None) -> None:
        self.text = text
        self.start = start
        self.end = end
        self.error = error
        self.incomplete = incomplete
        self.batch_text = batch_text

    @property
    def start_pos(self) -> int:
        return self.start

    @property
    def end_pos(self) -> int:
        return self.end

    @property
    def span(self) -> Tuple[int, int]:
        return self.start, self.end

    @property
    def record(self) -> str:
        return self.text

    @property
    def raw(self) -> str:
        return self.text

    @property
    def source(self) -> str:
        return self.text

    @property
    def exception(self) -> BaseException:
        return self.error

    @property
    def complete(self) -> bool:
        return not self.incomplete

    @property
    def first_error(self) -> BaseException:
        return self.error

    def get_context(self, text: Optional[str] = None, span: int = 40) -> str:
        """Return the error context, using the record text by default."""
        if text is None:
            text = self.text
        error = object.__getattribute__(self, 'error')
        get_context = getattr(error, 'get_context', None)
        if get_context is not None:
            try:
                return get_context(text, span)
            except Exception:
                pass
        return self.text

    def get_slice(self, batch_text: Optional[str] = None) -> str:
        """Return the original source slice for this record."""
        if batch_text is None:
            batch_text = self.batch_text
        if batch_text is None:
            return self.text
        return batch_text[self.start:self.end]

    def __getattr__(self, name: str):
        # make the first syntax error's attributes conveniently available,
        # without shadowing this class' own attributes (e.g. get_slice/text).
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        return getattr(self.error, name)

    def __repr__(self) -> str:
        kind = 'incomplete' if self.incomplete else 'error'
        return 'RecordFailure(%s, %d, %d, %r)' % (kind, self.start, self.end, self.error)


RecordError = RecordFailure
RecordRecoveryError = RecordFailure


class RecordParseResult(list):
    """List of successful record values, with the failures attached.

    Iterating or comparing the object gives the successful values in input
    order.  ``errors``/``failures`` hold the failed records, and ``successes``
    holds ``RecordSuccess`` wrappers with source positions.  ``outcomes`` is the
    interleaved sequence of ``RecordSuccess`` and ``RecordFailure`` objects, in
    input order.
    """

    def __init__(self, values: Iterable[Any], successes: Iterable[RecordSuccess],
                 failures: Iterable[RecordFailure]) -> None:
        super().__init__(values)
        self.values = list(self)
        self.results = self.values
        self.successes = list(successes)
        self.records = self.successes
        self.failures = list(failures)
        self.errors = self.failures
        self.outcomes: List[Any] = list(self.successes)

    def as_tuple(self):
        return self.values, self.failures


class _TerminalMatcher:
    __slots__ = 'name', 'value', 'regex', 'compiled', 'priority'

    def __init__(self, name: Optional[str], value: Any, regex: str, re_module, flags: int,
                 priority: int = 0) -> None:
        self.name = name
        self.value = value
        self.regex = regex
        self.compiled = re_module.compile(regex, flags)
        self.priority = priority

    def match(self, text: str, pos: int):
        return self.compiled.match(text, pos)

    def matches_token(self, token) -> bool:
        if self.name is not None and getattr(token, 'type', None) == self.name:
            return True
        if self.value is not None and getattr(token, 'value', token) == self.value:
            return True
        return False

    def __repr__(self) -> str:
        return '_TerminalMatcher(%r, %r)' % (self.name, self.value)


def _make_matcher(item, terminals_by_name, re_module, flags: int) -> _TerminalMatcher:
    if hasattr(item, 'pattern') and hasattr(item, 'name'):
        # A TerminalDef instance.
        return _TerminalMatcher(item.name, item.pattern.value, item.pattern.to_regexp(),
                                re_module, flags, item.priority)
    if isinstance(item, _TerminalMatcher):
        return item

    if not isinstance(item, (str, bytes)):
        raise TypeError("Expected a terminal name or literal, got %r" % (item,))

    terminal = terminals_by_name.get(item)
    if terminal is not None:
        value = terminal.pattern.value if type(terminal.pattern).__name__ == 'PatternStr' else None
        return _TerminalMatcher(terminal.name, value, terminal.pattern.to_regexp(),
                                re_module, flags, terminal.priority)

    # Not a terminal name: treat it as a literal spelling from the grammar.
    return _TerminalMatcher(None, item, re.escape(item), re_module, flags, 0)


class RecoveryScanner:
    """Find the end of a broken record.

    It is intentionally lexical: after the first syntax error the parser is no
    longer a reliable guide.  Atomic terminals are consumed whole, so their
    contents cannot affect nesting or terminators.
    """

    def __init__(self, text, depth: int, terminators, nested, atomic,
                 terminals_by_name, re_module, flags: int = 0,
                 allowed_at_error: Optional[Iterable[str]] = None,
                 ignored: Optional[Iterable[str]] = None) -> None:
        self.text = text
        self.depth = max(0, depth)
        self.terminators = [_make_matcher(t, terminals_by_name, re_module, flags) for t in terminators]
        self.nested = [(_make_matcher(a, terminals_by_name, re_module, flags),
                        _make_matcher(b, terminals_by_name, re_module, flags))
                       for a, b in nested]
        atomic = list(atomic) + [name for name in (ignored or ()) if name in terminals_by_name]
        self.atomic = []
        seen_atomic = set()
        for item in atomic:
            matcher = _make_matcher(item, terminals_by_name, re_module, flags)
            key = (matcher.name, matcher.value)
            if key not in seen_atomic:
                seen_atomic.add(key)
                self.atomic.append(matcher)
        self.allowed_at_error = set(allowed_at_error or ())
        self.ignored = set(ignored or ())

    def _atomic_match(self, pos: int):
        best = None
        best_end = -1
        for matcher in self.atomic:
            # An ignored terminal (a comment, for example) is always opaque.
            # A regular terminal is only opaque when it is legal for the state
            # where the syntax error occurred -- otherwise a BODY-like token
            # could swallow the rest of the batch (e.g. the '|' that starts a
            # broken load item must stay "bad text").
            if matcher.name is not None and matcher.name not in self.ignored \
                    and self.allowed_at_error and matcher.name not in self.allowed_at_error:
                continue
            m = matcher.match(self.text, pos)
            if m is not None and m.end() > pos and m.end() > best_end:
                best = matcher
                best_end = m.end()
        if best is None:
            return None
        return best, best_end

    def find_end(self, pos: int) -> Tuple[int, bool]:
        """Return ``(end, incomplete)``."""
        text = self.text
        length = len(text)
        while pos < length:
            atom = self._atomic_match(pos)
            if atom is not None:
                pos = atom[1]
                continue

            # Closing pairs first: at depth zero an unmatched ')' is merely
            # bad text, while at depth zero a terminator ends the record.
            matched = None
            matched_end = -1
            matched_kind = None
            for opener, closer in self.nested:
                m = closer.match(text, pos)
                if m is not None and m.end() > pos and m.end() > matched_end:
                    matched, matched_end, matched_kind = closer, m.end(), 'close'
                m = opener.match(text, pos)
                if m is not None and m.end() > pos and m.end() > matched_end:
                    matched, matched_end, matched_kind = opener, m.end(), 'open'

            for terminator in self.terminators:
                m = terminator.match(text, pos)
                if m is not None and m.end() > pos and m.end() > matched_end:
                    matched, matched_end, matched_kind = terminator, m.end(), 'term'

            if matched is None:
                pos += 1
                continue

            if matched_kind == 'term' and self.depth == 0:
                return matched_end, False
            if matched_kind == 'open':
                self.depth += 1
            elif matched_kind == 'close':
                self.depth = max(0, self.depth - 1)
            pos = matched_end

        return length, True


def normalize_record_options(value=None, **kwargs) -> RecordRecovery:
    """Build a ``RecordRecovery`` from a config object, mapping, or keywords."""
    base = value
    if base is None or base is True:
        config = RecordRecovery()
    elif base is False:
        config = RecordRecovery()
    elif isinstance(base, RecordRecovery):
        config = base
    elif isinstance(base, dict):
        config = RecordRecovery(**base)
    else:
        raise TypeError("record_recovery must be a RecordRecovery, a mapping, or a boolean")

    aliases = {
        'record_start': _RECORD_START_NAMES,
        'terminators': _RECORD_TERMINATOR_NAMES,
        'nested': _RECORD_NESTING_NAMES,
        'atomic': _RECORD_ATOMIC_NAMES,
        'on_record_error': _RECORD_CALLBACK_NAMES,
    }
    updates: Dict[str, Any] = {}
    for canonical, names in aliases.items():
        for name in names:
            if name in kwargs:
                updates[canonical] = kwargs.pop(name)
                break
    if 'start' in kwargs and 'record_start' not in updates:
        updates['record_start'] = kwargs.pop('start')
    if 'callback' in kwargs and 'on_record_error' not in updates:
        updates['on_record_error'] = kwargs.pop('callback')
    if kwargs:
        raise TypeError("Unknown record recovery options: %s" % ', '.join(sorted(kwargs)))
    if updates:
        config = config.replace(**updates)
    return config


def record_config_from_options(options) -> Optional[RecordRecovery]:
    """Read record recovery configuration from a ``LarkOptions`` object."""
    value = getattr(options, 'record_recovery', None)
    if value is None:
        value = getattr(options, 'recovery', None)
    if value is None:
        value = getattr(options, 'recover_records', None)

    kwargs: Dict[str, Any] = {}
    for attr, canonical in (
        ('record_start', 'record_start'),
        ('record_terminators', 'terminators'),
        ('record_nesting', 'nested'),
        ('record_atomic', 'atomic'),
        ('on_record_error', 'on_record_error'),
    ):
        attr_value = getattr(options, attr, None)
        if attr_value is not None:
            kwargs[canonical] = attr_value

    if value in (None, False) and not kwargs:
        return None
    config = normalize_record_options(value, **kwargs)
    return config

###}
