from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Collection, Union, TYPE_CHECKING, Generic, Iterator, Tuple, TypeVar

from .exceptions import ConfigurationError, GrammarError, LexError, UnexpectedInput, UnexpectedToken, assert_config
from .utils import get_regexp_width, Serialize, TextOrSlice, TextSlice, LarkInput
from .lexer import LexerThread, LineCounter, Token, _TextSlice_WithLineCount, BasicLexer, ContextualLexer, Lexer, LexerState
from .parsers import earley, xearley, cyk
from .parsers.lalr_parser import LALR_Parser, _Parser
from .parsers.lalr_parser_state import ParseConf, ParserState
from .parsers.lalr_interactive_parser import InteractiveParser
from .tree import Tree
from .common import LexerConf, ParserConf, _ParserArgType, _LexerArgType
from .record_recovery import (
    RecordRecovery, RecordParseResult, RecordSuccess, RecordFailure, RecoveryScanner,
    record_config_from_options, _make_matcher,
)

if TYPE_CHECKING:
    from .parsers.lalr_analysis import ParseTableBase


###{standalone

T = TypeVar('T')

@dataclass(frozen=True)
class ScanMatch(Generic[T]):
    """A non-overlapping match found by ``Lark.scan()``.

    Attributes:
        range: A (start, end) tuple of the indices in the input text.
        value: The parse result. A ``Tree`` by default, or whatever the
            ``transformer`` returns when one was supplied to Lark.
    """
    range: Tuple[int, int]
    value: T


def _wrap_lexer(lexer_class):
    future_interface = getattr(lexer_class, '__future_interface__', 0)
    if future_interface == 2:
        return lexer_class
    elif future_interface == 1:
        class CustomLexerWrapper1(Lexer):
            def __init__(self, lexer_conf):
                self.lexer = lexer_class(lexer_conf)
            def lex(self, lexer_state, parser_state):
                if isinstance(lexer_state.text, TextSlice) and not lexer_state.text.is_complete_text():
                    raise TypeError("Interface=1 Custom Lexer don't support TextSlice")
                lexer_state.text = lexer_state.text
                return self.lexer.lex(lexer_state, parser_state)
        return CustomLexerWrapper1
    elif future_interface == 0:
        class CustomLexerWrapper0(Lexer):
            def __init__(self, lexer_conf):
                self.lexer = lexer_class(lexer_conf)

            def lex(self, lexer_state, parser_state):
                if isinstance(lexer_state.text, TextSlice):
                    if not lexer_state.text.is_complete_text():
                        raise TypeError("Interface=0 Custom Lexer don't support TextSlice")
                    return self.lexer.lex(lexer_state.text.text)
                return self.lexer.lex(lexer_state.text)
        return CustomLexerWrapper0
    else:
        raise ValueError(f"Unknown __future_interface__ value {future_interface}, integer 0-2 expected")


def _deserialize_parsing_frontend(data, memo, lexer_conf, callbacks, options):
    parser_conf = ParserConf.deserialize(data['parser_conf'], memo)
    cls = (options and options._plugins.get('LALR_Parser')) or LALR_Parser
    parser = cls.deserialize(data['parser'], memo, callbacks, options.debug)
    parser_conf.callbacks = callbacks
    return ParsingFrontend(lexer_conf, parser_conf, options, parser=parser)


_parser_creators: 'Dict[str, Callable[[LexerConf, Any, Any], Any]]' = {}


class ParsingFrontend(Serialize):
    __serialize_fields__ = 'lexer_conf', 'parser_conf', 'parser'

    lexer_conf: LexerConf
    parser_conf: ParserConf
    options: Any

    def __init__(self, lexer_conf: LexerConf, parser_conf: ParserConf, options, parser=None):
        self.parser_conf = parser_conf
        self.lexer_conf = lexer_conf
        self.options = options

        # Set-up parser
        if parser:  # From cache
            self.parser = parser
        else:
            create_parser = _parser_creators.get(parser_conf.parser_type)
            assert create_parser is not None, "{} is not supported in standalone mode".format(
                    parser_conf.parser_type
                )
            self.parser = create_parser(lexer_conf, parser_conf, options)

        # Set-up lexer
        lexer_type = lexer_conf.lexer_type
        self.skip_lexer = False
        self._record_recovery = record_config_from_options(options) if options is not None else None
        if self._record_recovery is not None and lexer_conf.postlex is not None:
            raise ConfigurationError("record recovery does not support postlex")
        if lexer_type in ('dynamic', 'dynamic_complete'):
            assert lexer_conf.postlex is None
            self.skip_lexer = True
            if self._record_recovery is not None:
                raise ConfigurationError("record recovery requires lexer='basic' or lexer='contextual'")
            return

        if isinstance(lexer_type, type):
            assert issubclass(lexer_type, Lexer)
            self.lexer = _wrap_lexer(lexer_type)(lexer_conf)
        elif isinstance(lexer_type, str):
            create_lexer = {
                'basic': create_basic_lexer,
                'contextual': create_contextual_lexer,
            }[lexer_type]
            self.lexer = create_lexer(lexer_conf, self.parser, lexer_conf.postlex, options)
        else:
            raise TypeError("Bad value for lexer_type: {lexer_type}")

        if lexer_conf.postlex:
            self.lexer = PostLexConnector(self.lexer, lexer_conf.postlex)

    def _verify_start(self, start=None):
        if start is None:
            start_decls = self.parser_conf.start
            if len(start_decls) > 1:
                raise ConfigurationError("Lark initialized with more than 1 possible start rule. Must specify which start rule to parse", start_decls)
            start ,= start_decls
        elif start not in self.parser_conf.start:
            raise ConfigurationError("Unknown start rule %s. Must be one of %r" % (start, self.parser_conf.start))
        return start

    def _make_lexer_thread(self, text: Optional[LarkInput]) -> Union[LarkInput, LexerThread, None]:
        cls = (self.options and self.options._plugins.get('LexerThread')) or LexerThread
        if self.skip_lexer:
            return text
        if text is None:
            return cls(self.lexer, None)
        if isinstance(text, (str, bytes, TextSlice)):
            return cls.from_text(self.lexer, text)
        return cls.from_custom_input(self.lexer, text)

    def parse(self, text: Optional[LarkInput], start=None, on_error=None):
        if self.lexer_conf.lexer_type in ("dynamic", "dynamic_complete"):
            if isinstance(text, TextSlice) and not text.is_complete_text():
                raise TypeError(f"Lexer {self.lexer_conf.lexer_type} does not support text slices.")

        if self._record_recovery is not None:
            if on_error is not None:
                raise ConfigurationError("on_error cannot be combined with record recovery")
            return self.parse_records(text, start=start)

        chosen_start = self._verify_start(start)
        kw = {} if on_error is None else {'on_error': on_error}
        stream = self._make_lexer_thread(text)
        return self.parser.parse(stream, chosen_start, **kw)

    # ------------------------------------------------------------------
    # Record-level recovery
    # ------------------------------------------------------------------

    def _record_start_name(self, start=None) -> str:
        config = self._record_recovery
        assert config is not None
        if start is not None:
            name = start
        elif config.record_start is not None:
            name = config.record_start
        else:
            start_decls = self.parser_conf.start
            if len(start_decls) != 1:
                raise ConfigurationError(
                    "Record recovery needs an explicit record_start rule "
                    "(the grammar has multiple start rules: %r)" % (start_decls,))
            name = start_decls[0]
        if name not in self.parser_conf.start:
            raise ConfigurationError("Unknown record start rule %s. Must be one of %r"
                                     % (name, self.parser_conf.start))
        return name

    def _iter_basic_lexers(self):
        lexer = getattr(self, 'lexer', None)
        seen = set()

        def walk(obj):
            if obj is None or id(obj) in seen:
                return
            seen.add(id(obj))
            if isinstance(obj, ContextualLexer):
                yield obj.root_lexer
                for inner in obj.lexers.values():
                    yield inner
                return
            if hasattr(obj, 'lexers'):
                for inner in obj.lexers.values():
                    yield from walk(inner)
                root = getattr(obj, 'root_lexer', None)
                if root is not None:
                    yield from walk(root)
                return
            inner = getattr(obj, 'lexer', None)
            if inner is not None:
                yield from walk(inner)
                return
            if hasattr(obj, 'set_user_callbacks_enabled'):
                yield obj

        for basic in walk(lexer):
            yield basic

    def _set_user_callbacks_enabled(self, enabled: bool) -> None:
        for lexer in self._iter_basic_lexers():
            lexer.set_user_callbacks_enabled(enabled)

    def _record_matchers(self, config: RecordRecovery):
        terminals_by_name = self.lexer_conf.terminals_by_name
        re_module = self.lexer_conf.re_module
        flags = self.lexer_conf.g_regex_flags
        terminators = [_make_matcher(t, terminals_by_name, re_module, flags)
                       for t in config.terminators]
        nested = [(_make_matcher(a, terminals_by_name, re_module, flags),
                   _make_matcher(b, terminals_by_name, re_module, flags))
                  for a, b in config.nested]
        return terminators, nested

    @staticmethod
    def _error_position(error, text_len: int) -> Optional[int]:
        token = getattr(error, 'token', None)
        if token is not None:
            if token.type == '$END':
                return text_len
            pos = getattr(token, 'start_pos', None)
            if pos is not None:
                return pos
        pos = getattr(error, 'pos_in_stream', None)
        if pos is not None and pos >= 0:
            return pos
        return None

    @staticmethod
    def _error_expected(error):
        expected = getattr(error, 'expected', None)
        if expected is None:
            expected = getattr(error, 'allowed', None)
        return expected

    @staticmethod
    def _accepts_eof(interactive, last_token) -> bool:
        if '$END' not in interactive.choices():
            return False
        try:
            cursor = interactive.copy(deepcopy_values=False)
            cursor.feed_eof(last_token)
        except UnexpectedInput:
            return False
        return True

    def _is_terminator(self, token, terminators) -> bool:
        if not terminators:
            return True
        return any(t.matches_token(token) for t in terminators)

    def _root_basic_lexer(self):
        lexer = self.lexer
        root = getattr(lexer, 'root_lexer', None)
        return root if root is not None else lexer

    def _skip_ignored(self, batch_text: str, pos: int, limit: int) -> int:
        """Return the position of the next non-ignored token (or ``limit``).

        User callbacks are silenced: this lexes a token only to learn where the
        record begins; it must not trigger a callback for a token that will be
        lexed again (or not at all).
        """
        lexer = self._root_basic_lexer()
        state = LexerState(TextSlice(batch_text, pos, limit))
        self._set_user_callbacks_enabled(False)
        try:
            try:
                token = lexer.next_token(state)
            except EOFError:
                return limit
            except UnexpectedInput:
                return state.line_ctr.char_pos
            return token.start_pos if token.start_pos is not None else state.line_ctr.char_pos
        finally:
            self._set_user_callbacks_enabled(True)

    def _probe_record(self, text_slice: TextSlice, record_start: str, terminators, nested):
        """Parse one record without callbacks, returning (end, tokens, depth) or raising.

        Returns ``(end, record_start_pos)`` on success.  On a syntax error the
        exception is raised with ``_probe_depth``/``_probe_tokens`` attached.
        """
        stream = self._make_lexer_thread(text_slice)
        ip = self.parser.parse_interactive(stream, record_start)
        ip.parser_state.parse_conf.callbacks = {}

        tokens = []
        depth = 0
        token = None
        try:
            token_iter = ip.parser_state.lexer.lex(ip.parser_state)
            for token in token_iter:
                ip.feed_token(token)
                tokens.append(token)
                for opener, closer in nested:
                    if opener.matches_token(token):
                        depth += 1
                        break
                    if closer.matches_token(token):
                        depth = max(0, depth - 1)
                        break
                if self._accepts_eof(ip, token) and self._is_terminator(token, terminators):
                    return token.end_pos, tokens[0].start_pos, tokens, depth
        except UnexpectedInput as e:
            try:
                e._record_tokens = list(tokens)
                e._record_depth = depth
            except Exception:
                pass
            raise
        # No more tokens and no accepted state: the record is incomplete.
        last_end = tokens[-1].end_pos if tokens else text_slice.start
        eof = Token('$END', '', last_end, 0, 0)
        try:
            ip.feed_eof(tokens[-1] if tokens else None)
        except UnexpectedInput as error:
            # Rebuild the error so it points at the end of the input.
            incomplete = UnexpectedToken(eof, getattr(error, 'expected', set()),
                                         state=ip.parser_state)
            incomplete._record_tokens = list(tokens)
            incomplete._record_depth = depth
            raise incomplete from None
        raise UnexpectedToken(eof, set(), state=ip.parser_state)

    def parse_records(self, text: LarkInput, start=None) -> RecordParseResult:
        """Parse the input as a sequence of records, recovering at record boundaries."""
        config = self._record_recovery
        assert config is not None
        if self.skip_lexer:
            raise ConfigurationError("record recovery requires lexer='basic' or lexer='contextual'")

        record_start = self._record_start_name(start)
        text_slice = TextSlice.cast_from(text)
        batch_text = text_slice.text
        if not isinstance(batch_text, str):
            raise TypeError("record recovery currently requires str input")
        begin = text_slice.start
        limit = text_slice.end

        terminators, nested = self._record_matchers(config)

        successes = []
        failures = []
        values = []
        outcomes = []
        pos = begin

        while pos < limit:
            # Ignore-only text between records is not a record at all.
            next_pos = self._skip_ignored(batch_text, pos, limit)
            if next_pos >= limit:
                break
            pos = next_pos

            error = None
            try:
                self._set_user_callbacks_enabled(False)
                try:
                    end, record_start_pos, _tokens, _depth = self._probe_record(
                        TextSlice(batch_text, pos, limit), record_start, terminators, nested)
                finally:
                    self._set_user_callbacks_enabled(True)
            except UnexpectedInput as e:
                error = e

            if error is not None:
                failure, pos = self._make_failure(
                    error, batch_text, pos, limit, config, replay_end=None)
                failures.append(failure)
                outcomes.append(failure)
                if config.on_record_error is not None:
                    config.on_record_error(failure)
                continue

            # The probe succeeded: replay exactly this record with real callbacks.
            try:
                value = self.parser.parse(self._make_lexer_thread(TextSlice(batch_text, pos, end)),
                                          record_start)
            except UnexpectedInput as error:
                failure, pos = self._make_failure(
                    error, batch_text, pos, limit, config, replay_end=end, replay_tokens=_tokens)
                failures.append(failure)
                outcomes.append(failure)
                if config.on_record_error is not None:
                    config.on_record_error(failure)
                continue

            success = RecordSuccess(value, record_start_pos, end,
                                    batch_text[record_start_pos:end], batch_text=batch_text)
            successes.append(success)
            outcomes.append(success)
            values.append(value)
            pos = end if end > pos else pos + 1

        result = RecordParseResult(values, successes, failures)
        result.outcomes = outcomes
        return result

    def _make_failure(self, error, batch_text, pos, limit, config, replay_end=None,
                      replay_tokens=None):
        tokens = getattr(error, '_record_tokens', None)
        if tokens is None:
            tokens = replay_tokens or []
        depth = getattr(error, '_record_depth', None)
        if depth is None:
            depth = 0

        error_pos = self._error_position(error, limit)
        if error_pos is None:
            error_pos = tokens[-1].end_pos if tokens else pos
        error_pos = max(pos, min(error_pos, limit))
        record_start_pos = tokens[0].start_pos if tokens else pos
        if record_start_pos is None:
            record_start_pos = pos

        scanner = RecoveryScanner(
            batch_text, depth, config.terminators, config.nested, config.atomic,
            self.lexer_conf.terminals_by_name, self.lexer_conf.re_module,
            self.lexer_conf.g_regex_flags,
            allowed_at_error=self._error_expected(error),
            ignored=self.lexer_conf.ignore,
        )
        if getattr(getattr(error, 'token', None), 'type', None) == '$END':
            end, incomplete = limit, True
        else:
            end, incomplete = scanner.find_end(error_pos)
            if end <= error_pos:
                end = replay_end if replay_end is not None else min(error_pos + 1, limit)

        failure = RecordFailure(batch_text[record_start_pos:end], record_start_pos, end,
                                error, incomplete=incomplete, batch_text=batch_text)
        return failure, (end if end > pos else pos + 1)

    def parse_interactive(self, text: Optional[TextOrSlice]=None, start=None):
        # TODO BREAK - Change text from Optional[str] to text: str = ''.
        #   Would break behavior of exhaust_lexer(), which currently raises TypeError, and after the change would just return []
        chosen_start = self._verify_start(start)
        if self.parser_conf.parser_type != 'lalr':
            raise ConfigurationError("parse_interactive() currently only works with parser='lalr' ")
        stream = self._make_lexer_thread(text)
        return self.parser.parse_interactive(stream, chosen_start)

    def scan(self, text: TextOrSlice, start: Optional[str]=None) -> Iterator[ScanMatch]:
        """See ``Lark.scan``."""
        if self.parser_conf.parser_type != 'lalr':
            raise ConfigurationError("scan() requires parser='lalr'")
        if self.skip_lexer:
            raise ConfigurationError("scan() does not support lexer='dynamic'/'dynamic_complete'")
        if self.lexer_conf.postlex is not None:
            # postlex carries state across the stream (indent depth, paren nesting); mid-stream parses break it.
            raise ConfigurationError("scan() does not support postlex")
        if isinstance(self.lexer_conf.lexer_type, type):
            # A custom lexer class was supplied; scan() relies on the built-in lexers' search_start().
            raise ConfigurationError("scan() does not support custom lexers")
        chosen_start = self._verify_start(start)
        return self._scan(TextSlice.cast_from(text), chosen_start)

    def _scan(self, text_slice: TextSlice, chosen_start: str) -> Iterator[ScanMatch]:
        start_state = self.parser._parse_table.start_states[chosen_start]
        pos = text_slice.start
        # We count the lines here, to avoid re-counting them inside each new lexer state
        line_ctr = LineCounter.from_text_slice(text_slice)
        while True:
            # Search for a plausible start
            match_start = self.lexer.search_start(text_slice, start_state, pos)
            if match_start is None:
                return
            assert text_slice.start <= match_start <= text_slice.end

            # Parse without callbacks, to keep value-stack minimal and avoid expensive deepcopies.
            # Aim for the longest possible match, and save the tokens we lex for later replay.
            line_ctr.advance_to(text_slice.text, match_start)
            text_slice_wlc = _TextSlice_WithLineCount(
                text_slice.text, match_start, text_slice.end,
                line_ctr.line, line_ctr.line_start_pos)
            stunted_ip = self.parse_interactive(text_slice_wlc, start=chosen_start)
            stunted_ip.parser_state.parse_conf.callbacks = {}
            matched_tokens = []
            longest_match = 0  # number of tokens in the longest accepted prefix
            token_stream = stunted_ip.lexer_thread.lex(stunted_ip.parser_state)
            try:
                for token in token_stream:
                    stunted_ip.feed_token(token)
                    matched_tokens.append(token)
                    # Test if we reached a possible completed parse
                    if '$END' in stunted_ip.choices():
                        tmp_state = stunted_ip.parser_state.copy(deepcopy_values=False)
                        try:
                            tmp_state.feed_token(Token.new_borrow_pos('$END', '', token), is_end=True)
                        except UnexpectedInput:
                            continue
                        longest_match = len(matched_tokens)
                        # keep going and testing for candidates, until the parse ends or fails
            except UnexpectedInput:
                # Parse failed
                pass
            except ConfigurationError:
                # ConfigurationError subclasses ValueError, and must not be swallowed
                raise
            except ValueError:
                # A user lexer-callback raised an error
                pass

            if longest_match:
                # Match found! Replay tokens with real callbacks, and yield the result
                matched = matched_tokens[:longest_match]
                replay_ip = self.parse_interactive(start=chosen_start)
                for t in matched:
                    if t.start_pos is None or t.end_pos is None:
                        raise LexError(
                            f"Lexer callback for {t.type!r} did not preserve token positions; "
                            f"scan() requires source positions on every token (use Token.update() in callbacks).")
                    replay_ip.feed_token(t)
                res = replay_ip.feed_eof(matched[-1])
                # Range comes from the matched tokens, not match_start (the lexer may skip leading ignores).
                yield ScanMatch((matched[0].start_pos, matched[-1].end_pos), res)
                # Resume from end of match (no overlaps)
                pos = matched[-1].end_pos
            else:
                # No match found. Scan again from next character
                pos = match_start + 1


def _validate_frontend_args(parser, lexer) -> None:
    assert_config(parser, ('lalr', 'earley', 'cyk'))
    if not isinstance(lexer, type):     # not custom lexer?
        expected = {
            'lalr': ('basic', 'contextual'),
            'earley': ('basic', 'dynamic', 'dynamic_complete'),
            'cyk': ('basic', ),
         }[parser]
        assert_config(lexer, expected, 'Parser %r does not support lexer %%r, expected one of %%s' % parser)


def _get_lexer_callbacks(transformer, terminals):
    result = {}
    for terminal in terminals:
        callback = getattr(transformer, terminal.name, None)
        if callback is not None:
            result[terminal.name] = callback
    return result

class PostLexConnector:
    def __init__(self, lexer, postlexer):
        self.lexer = lexer
        self.postlexer = postlexer

    def lex(self, lexer_state, parser_state):
        i = self.lexer.lex(lexer_state, parser_state)
        return self.postlexer.process(i)



def create_basic_lexer(lexer_conf, parser, postlex, options) -> BasicLexer:
    cls = (options and options._plugins.get('BasicLexer')) or BasicLexer
    return cls(lexer_conf)

def create_contextual_lexer(lexer_conf: LexerConf, parser, postlex, options) -> ContextualLexer:
    cls = (options and options._plugins.get('ContextualLexer')) or ContextualLexer
    parse_table: ParseTableBase[int] = parser._parse_table
    states: Dict[int, Collection[str]] = {idx:list(t.keys()) for idx, t in parse_table.states.items()}
    always_accept: Collection[str] = postlex.always_accept if postlex else ()
    return cls(lexer_conf, states, always_accept=always_accept)

def create_lalr_parser(lexer_conf: LexerConf, parser_conf: ParserConf, options=None) -> LALR_Parser:
    debug = options.debug if options else False
    strict = options.strict if options else False
    cls = (options and options._plugins.get('LALR_Parser')) or LALR_Parser
    return cls(parser_conf, debug=debug, strict=strict)

_parser_creators['lalr'] = create_lalr_parser

###}

class EarleyRegexpMatcher:
    def __init__(self, lexer_conf):
        self.regexps = {}
        for t in lexer_conf.terminals:
            regexp = t.pattern.to_regexp()
            try:
                width = get_regexp_width(regexp)[0]
            except ValueError:
                raise GrammarError("Bad regexp in token %s: %s" % (t.name, regexp))
            else:
                if width == 0:
                    raise GrammarError("Dynamic Earley doesn't allow zero-width regexps", t)
            if lexer_conf.use_bytes:
                regexp = regexp.encode('utf-8')

            self.regexps[t.name] = lexer_conf.re_module.compile(regexp, lexer_conf.g_regex_flags)

    def match(self, term, text, index=0):
        return self.regexps[term.name].match(text, index)


def create_earley_parser__dynamic(lexer_conf: LexerConf, parser_conf: ParserConf, **kw):
    if lexer_conf.callbacks:
        raise GrammarError("Earley's dynamic lexer doesn't support lexer_callbacks.")

    earley_matcher = EarleyRegexpMatcher(lexer_conf)
    return xearley.Parser(lexer_conf, parser_conf, earley_matcher.match, **kw)

def _match_earley_basic(term, token):
    return term.name == token.type

def create_earley_parser__basic(lexer_conf: LexerConf, parser_conf: ParserConf, **kw):
    return earley.Parser(lexer_conf, parser_conf, _match_earley_basic, **kw)

def create_earley_parser(lexer_conf: LexerConf, parser_conf: ParserConf, options) -> earley.Parser:
    resolve_ambiguity = options.ambiguity == 'resolve'
    debug = options.debug if options else False
    tree_class = options.tree_class or Tree if options.ambiguity != 'forest' else None

    extra = {}
    if lexer_conf.lexer_type == 'dynamic':
        f = create_earley_parser__dynamic
    elif lexer_conf.lexer_type == 'dynamic_complete':
        extra['complete_lex'] = True
        f = create_earley_parser__dynamic
    else:
        f = create_earley_parser__basic

    return f(lexer_conf, parser_conf, resolve_ambiguity=resolve_ambiguity,
             debug=debug, tree_class=tree_class, ordered_sets=options.ordered_sets, **extra)



class CYK_FrontEnd:
    def __init__(self, lexer_conf, parser_conf, options=None):
        self.parser = cyk.Parser(parser_conf.rules)

        self.callbacks = parser_conf.callbacks

    def parse(self, lexer_thread, start):
        tokens = list(lexer_thread.lex(None))
        tree = self.parser.parse(tokens, start)
        return self._transform(tree)

    def _transform(self, tree):
        subtrees = list(tree.iter_subtrees())
        for subtree in subtrees:
            subtree.children = [self._apply_callback(c) if isinstance(c, Tree) else c for c in subtree.children]

        return self._apply_callback(tree)

    def _apply_callback(self, tree):
        return self.callbacks[tree.rule](tree.children)


_parser_creators['earley'] = create_earley_parser
_parser_creators['cyk'] = CYK_FrontEnd


def _construct_parsing_frontend(
        parser_type: _ParserArgType,
        lexer_type: _LexerArgType,
        lexer_conf,
        parser_conf,
        options
):
    assert isinstance(lexer_conf, LexerConf)
    assert isinstance(parser_conf, ParserConf)
    parser_conf.parser_type = parser_type
    lexer_conf.lexer_type = lexer_type
    return ParsingFrontend(lexer_conf, parser_conf, options)
