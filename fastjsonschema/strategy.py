"""
Controlled pattern matching used by a validator compiled with a strategy.

A schema can ask for two kinds of regular-expression searches:

* ``patternProperties`` searches the *key* of an object to decide whether the
  property definition applies to it.
* ``pattern`` searches the *value* to accept or reject it.

When the caller compiles a validator with a matching ``strategy``, both go
through :func:`search_pattern`, which allows the strategy to accept the whole
search, reject it, or abort it.  Every attempt is charged against a
:class:`SearchBudget` that is created fresh for each external call of the
validator, so one batch can never consume another batch's allowance.

Without a strategy the generated validators keep their historical behaviour
and call ``REGEX_PATTERNS[...].search`` directly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .exceptions import JsonSchemaDefinitionException, JsonSchemaException

# Same rule the generated default code uses: an unescaped ``$`` must mean the
# absolute end of the string, not "end or before a trailing newline".
DOLLAR_FINDER = re.compile(r"(?<!\\)\$")


class JsonSchemaSearchError(JsonSchemaDefinitionException):
    """
    Base class for problems with a schema pattern under the selected strategy.

    It is a :any:`JsonSchemaDefinitionException` because it means the contract
    cannot be compiled with the requested strategy at all.
    """


class JsonSchemaUnsupportedPatternError(JsonSchemaSearchError):
    """
    The selected strategy cannot handle a pattern used by the schema.

    ``where`` is the JSON pointer of the offending rule, for example
    ``#/definitions/row/patternProperties/^metric_``.  ``pattern`` is the
    pattern text and ``rule`` is either ``pattern`` or ``patternProperties``.
    """

    def __init__(self, message: str, where: str | None = None,
                 pattern: str | None = None, rule: str | None = None) -> None:
        super().__init__(message)
        self.where = where
        self.pattern = pattern
        self.rule = rule


class JsonSchemaPatternAborted(JsonSchemaException):
    """
    A single pattern search was aborted by the strategy.

    Deliberately **not** a :any:`JsonSchemaValueException`: the broader
    validator traps value errors to implement ``anyOf``/``oneOf``/``not`` and
    friends, and an aborted search must not be mistaken for an ordinary
    non-match, nor be silently swallowed when another rule could accept the
    same value.  It carries the same location details as a value error so
    callers can report where matching stopped.
    """

    def __init__(self, message: str, value: Any = None, name: str | None = None,
                 definition: Any = None, rule: str | None = None,
                 pattern: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.value = value
        self.name = name
        self.definition = definition
        self.rule = rule
        self.pattern = pattern


class JsonSchemaSearchBudgetExceeded(JsonSchemaPatternAborted):
    """
    A search was about to start but the per-call allowance was already used up.

    Raised *before* the search runs, so a spent budget is never reported as a
    plain non-match (which would let a fallback rule accept the value).
    """


class SearchBudget:
    """
    Counts the pattern searches started during one external validator call.

    ``max_searches=None`` means unlimited.  Each call to :meth:`spend` is a
    search that has actually been started; checking and refusing a search that
    would exceed the limit does not itself consume anything.
    """

    __slots__ = ('max_searches', 'used')

    def __init__(self, max_searches: int | None = None) -> None:
        if max_searches is not None and max_searches < 0:
            raise ValueError('max_searches must not be negative')
        self.max_searches = max_searches
        self.used = 0

    @property
    def remaining(self) -> int | None:
        if self.max_searches is None:
            return None
        return self.max_searches - self.used

    def spend(self) -> None:
        """Charge one search; refuse before starting when the budget is spent."""
        if self.max_searches is not None and self.used >= self.max_searches:
            raise JsonSchemaSearchBudgetExceeded(
                'pattern search budget of {} searches is exhausted'.format(self.max_searches),
            )
        self.used += 1


def normalize_max_searches(max_searches: Any) -> int | None:
    if max_searches is None:
        return None
    if isinstance(max_searches, bool) or not isinstance(max_searches, int):
        raise TypeError('max_searches must be an integer or None')
    if max_searches < 0:
        raise ValueError('max_searches must not be negative')
    return max_searches


@dataclass(frozen=True)
class SearchResult:
    """Outcome of one search: whether it matched, and whether it was aborted."""

    matched: bool
    aborted: bool = False
    aborted_name: str | None = None
    aborted_rule: str | None = None
    aborted_pattern: str | None = None
    aborted_definition: Any = None
    aborted_message: str | None = None


class MatchingStrategy:
    """
    Base class for a controlled matching policy.

    Subclasses implement :meth:`supports` (checked while compiling, so an
    unsupported contract fails early with its rule location) and :meth:`match`
    (called for each charged search).  ``match`` returns ``True``/``False`` to
    accept or reject, or a :class:`SearchResult` to abort the whole search.
    """

    name = 'matching-strategy'

    def supports(self, pattern: str, rule: str) -> bool:
        return True

    def compile(self, pattern: str, rule: str) -> Any:
        return pattern

    def match(self, compiled: Any, text: str, definition: Any = None) -> bool | SearchResult:
        raise NotImplementedError


def _unsupported(strategy: MatchingStrategy, pattern: str, rule: str, where: str | None) -> JsonSchemaUnsupportedPatternError:
    location = ' at {}'.format(where) if where else ''
    return JsonSchemaUnsupportedPatternError(
        "strategy '{}' does not support {} {!r}{}".format(strategy.name, rule, pattern, location),
        where=where, pattern=pattern, rule=rule,
    )


class RegexMatchingStrategy(MatchingStrategy):
    """
    The default Python ``re`` policy, with a configurable search budget.

    This is the behaviour validators always had; selecting it explicitly only
    adds the budget and abort reporting.  Like the default generated code, an
    unescaped ``$`` is treated as the absolute end of the string (``\\Z``).
    """

    name = 're'

    def compile(self, pattern: str, rule: str) -> re.Pattern[str]:
        return re.compile(DOLLAR_FINDER.sub(r'\\Z', pattern))

    def match(self, compiled: re.Pattern[str], text: str, definition: Any = None) -> bool:
        return bool(compiled.search(text))


class LiteralMatchingStrategy(MatchingStrategy):
    """
    Treat every pattern as a literal string, never as a regular expression.

    Useful when the contract's patterns are really fixed column prefixes and
    the caller does not want any regex semantics (or their cost).
    """

    name = 'literal'

    def compile(self, pattern: str, rule: str) -> str:
        return pattern

    def match(self, compiled: str, text: str, definition: Any = None) -> bool:
        return text == compiled


class SafeRegexMatchingStrategy(RegexMatchingStrategy):
    """
    ``re`` matching restricted to a deliberately small, linear-time syntax.

    Patterns that use constructs outside the allow-list are rejected while
    compiling so a supplier contract cannot smuggle in catastrophic
    backtracking.  Any such pattern is reported with its rule location.
    """

    name = 'safe-regex'

    # Everything a pattern may be built from.  Alternation and lookarounds are
    # intentionally absent so matching stays linear and predictable.
    _ALLOWED = frozenset(
        'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'
        ' _-.:/@,;=#%&!?\'"~^`$|()[]{}*+?\\'
    )
    _DISALLOWED_SEQUENCES = ('(?=', '(?!', '(?<=', '(?<!', '(?P', '(?(', '(?>', '(?{')

    def supports(self, pattern: str, rule: str) -> bool:
        if any(sequence in pattern for sequence in self._DISALLOWED_SEQUENCES):
            return False
        if any(character not in self._ALLOWED for character in pattern):
            return False
        try:
            re.compile(DOLLAR_FINDER.sub(r'\\Z', pattern))
        except re.error:
            return False
        return True


def check_pattern_support(strategy: MatchingStrategy, pattern: str, rule: str,
                          where: str | None = None) -> None:
    """Raise :any:`JsonSchemaUnsupportedPatternError` when ``strategy`` cannot handle ``pattern``."""
    if not strategy.supports(pattern, rule):
        raise _unsupported(strategy, pattern, rule, where)


def search_pattern(
    strategy: MatchingStrategy,
    compiled: Any,
    text: str,
    *,
    name: str,
    rule: str,
    pattern: str,
    definition: Any,
    budget: SearchBudget | None,
) -> SearchResult:
    """
    Run one strategy-controlled search, charging it to ``budget`` first.

    Returns a :class:`SearchResult`.  A refused budget raises
    :any:`JsonSchemaSearchBudgetExceeded` before the strategy is asked, so the
    search truly never starts.  A strategy that aborts returns/raises an abort
    result that carries the location of this search.
    """
    if budget is not None:
        try:
            budget.spend()
        except JsonSchemaSearchBudgetExceeded as error:
            error.name = name
            error.rule = rule
            error.pattern = pattern
            error.definition = definition
            raise
    try:
        outcome = strategy.match(compiled, text, definition)
    except JsonSchemaPatternAborted as error:
        if error.name is None:
            error.name = name
        if error.rule is None:
            error.rule = rule
        if error.pattern is None:
            error.pattern = pattern
        raise
    if isinstance(outcome, SearchResult):
        if outcome.aborted:
            raise JsonSchemaPatternAborted(
                outcome.aborted_message or 'pattern search was aborted by strategy {!r}'.format(strategy.name),
                value=text,
                name=outcome.aborted_name or name,
                definition=outcome.aborted_definition if outcome.aborted_definition is not None else definition,
                rule=outcome.aborted_rule or rule,
                pattern=outcome.aborted_pattern if outcome.aborted_pattern is not None else pattern,
            )
        return outcome
    return SearchResult(matched=bool(outcome))


BUILTIN_STRATEGIES = {
    strategy.name: strategy
    for strategy in (RegexMatchingStrategy(), LiteralMatchingStrategy(), SafeRegexMatchingStrategy())
}


def get_strategy(strategy: str | MatchingStrategy | None) -> MatchingStrategy | None:
    """
    Normalize a user-supplied strategy.

    ``None`` keeps the historical matching behaviour.  A string selects one of
    the built-in strategies by name; a :class:`MatchingStrategy` instance is
    used as is.
    """
    if strategy is None:
        return None
    if isinstance(strategy, MatchingStrategy):
        return strategy
    if isinstance(strategy, str):
        try:
            return BUILTIN_STRATEGIES[strategy]
        except KeyError:
            raise ValueError(
                'unknown matching strategy {!r}; choose one of {}'.format(
                    strategy, ', '.join(sorted(BUILTIN_STRATEGIES)),
                ),
            ) from None
    raise TypeError('strategy must be a name, a MatchingStrategy or None')
