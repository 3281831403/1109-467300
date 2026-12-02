"""Regional Fortran namelist dialects.

Some test-bench control lists use a regional (``West District`` /
decimal-comma) notation rather than the traditional dot decimal mark and
comma item separator:

* the decimal mark is a comma, e.g. ``gain = 1,25`` denotes ``1.25``;
* entries and value lists are separated by semicolons, e.g.
  ``a = 1,25; b = 3;4``;
* the two halves of a complex value are separated by the same semicolon,
  e.g. ``response = (1,5;-2,5)`` denotes ``(1.5, -2.5)``;
* empty items are preserved through doubled separators, e.g.
  ``hold = 1,5;;3,75`` is ``[1.5, None, 3.75]``.

The dialect is always selected explicitly, from the handoff marker attached
to each table; f90nml never guesses the notation from the numeric values.

:func:`normalize_source` rewrites a regional namelist string into the
traditional dot/comma notation understood by the standard
:class:`f90nml.Parser` (and by a native Fortran reader).  The rewritten
text is the ordinary "dot version" which can be sent to the receiving
cabinet.

:copyright: Copyright 2014 Marshall Ward, see AUTHORS for details.
:license: Apache License, Version 2.0, see LICENSE for details.
"""
from __future__ import print_function

import re
import string

from f90nml.scanner import scan


class RegionalNamelistError(ValueError):
    """A regional namelist cannot be interpreted.

    The error carries the original table field and source position so that
    malformed entries can be reported back to the handoff table instead of
    being silently split into storable fragments.

    :ivar field: source spelling of the assignment (variable/field name)
    :ivar offset: character offset of the offending text in the input
    :ivar line: 1-based line number of the offending text
    :ivar column: 1-based column number of the offending text
    """

    def __init__(self, message, field=None, offset=None, line=None,
                 column=None):
        super(RegionalNamelistError, self).__init__(message)
        self.field = field
        self.offset = offset
        self.line = line
        self.column = column

    @property
    def position(self):
        """Return a human-readable location, or ``None`` if unknown."""
        if self.line is not None and self.column is not None:
            return 'line {0}, column {1}'.format(self.line, self.column)
        if self.offset is not None:
            return 'offset {0}'.format(self.offset)
        return None

    def __str__(self):
        header = 'f90nml: regional namelist error'
        if self.field is not None:
            header += " in field '{0}'".format(self.field)
        location = self.position
        if location is not None:
            header += ' at {0}'.format(location)
        return '{0}: {1}'.format(header,
                                 super(RegionalNamelistError, self).__str__())


# Common aliases for the same error type, so callers can import the name
# chosen by their own vocabulary.
WestNamelistError = RegionalNamelistError
RegionalParseError = RegionalNamelistError
NamelistDialectError = RegionalNamelistError
DialectError = RegionalNamelistError
RegionalError = RegionalNamelistError
WestError = RegionalNamelistError


class Dialect(object):
    """Lexical conventions of a namelist dialect.

    :param name: stable identifier used in diagnostics
    :param decimal_point: character used as the decimal mark in numbers
    :param separator: character separating entries, array values and the
        two halves of a complex value
    """

    def __init__(self, name, decimal_point='.', separator=','):
        self.name = name
        self.decimal_point = decimal_point
        self.separator = separator

    @property
    def decimal_comma(self):
        """True when commas act as decimal marks."""
        return self.decimal_point == ','

    @property
    def is_standard(self):
        """True for the traditional dot/comma Fortran notation."""
        return (self.decimal_point == '.' and self.separator == ',')

    def __repr__(self):
        return ('Dialect(name={0!r}, decimal_point={1!r}, '
                'separator={2!r})').format(
                    self.name, self.decimal_point, self.separator)


# Alias for the dialect configuration class.
RegionalDialect = Dialect

#: Traditional Fortran namelist notation: dot decimal mark, comma separators.
STANDARD_DIALECT = Dialect('standard', '.', ',')

#: West District / regional notation: comma decimal mark, semicolon entries.
WEST_DIALECT = Dialect('west', ',', ';')

# Preset aliases for the West District dialect.
EUROPEAN_DIALECT = WEST_DIALECT
DECIMAL_COMMA_DIALECT = WEST_DIALECT
REGIONAL_DIALECT = WEST_DIALECT


def _normalise_key(value):
    """Normalise a dialect name for alias lookup."""
    return re.sub(r'[\s_\-]+', '', str(value).strip().lower())


_DIALECT_ALIASES = {}
for _alias, _dialect in (
    ('standard', STANDARD_DIALECT),
    ('dot', STANDARD_DIALECT),
    ('dots', STANDARD_DIALECT),
    ('classic', STANDARD_DIALECT),
    ('traditional', STANDARD_DIALECT),
    ('legacy', STANDARD_DIALECT),
    ('old', STANDARD_DIALECT),
    ('native', STANDARD_DIALECT),
    ('us', STANDARD_DIALECT),
    ('en', STANDARD_DIALECT),
    ('enus', STANDARD_DIALECT),
    ('english', STANDARD_DIALECT),
    ('comma', STANDARD_DIALECT),
    ('west', WEST_DIALECT),
    ('westdistrict', WEST_DIALECT),
    ('westdistrictnotation', WEST_DIALECT),
    ('western', WEST_DIALECT),
    ('westeu', WEST_DIALECT),
    ('eu', WEST_DIALECT),
    ('europe', WEST_DIALECT),
    ('european', WEST_DIALECT),
    ('decimalcomma', WEST_DIALECT),
    ('commadecimal', WEST_DIALECT),
    ('regional', WEST_DIALECT),
    ('de', WEST_DIALECT),
    ('de-de', WEST_DIALECT),
    ('dede', WEST_DIALECT),
    ('german', WEST_DIALECT),
    ('fr', WEST_DIALECT),
    ('frfr', WEST_DIALECT),
    ('french', WEST_DIALECT),
    ('it', WEST_DIALECT),
    ('itit', WEST_DIALECT),
    ('italian', WEST_DIALECT),
    ('es', WEST_DIALECT),
    ('eses', WEST_DIALECT),
    ('spanish', WEST_DIALECT),
    ('pt', WEST_DIALECT),
    ('ptbr', WEST_DIALECT),
    ('portuguese', WEST_DIALECT),
):
    _DIALECT_ALIASES[_normalise_key(_alias)] = _dialect


def coerce_dialect(value):
    """Convert a dialect name, bool or :class:`Dialect` to a ``Dialect``.

    ``True`` selects the West District dialect and ``False`` the standard
    dot/comma dialect.  ``None`` selects the standard dialect.
    """
    if isinstance(value, Dialect):
        return value
    if value is None:
        return STANDARD_DIALECT
    if isinstance(value, bool):
        return WEST_DIALECT if value else STANDARD_DIALECT

    key = _normalise_key(value)
    try:
        return _DIALECT_ALIASES[key]
    except KeyError:
        raise ValueError(
            "f90nml: unknown namelist dialect {0!r}; expected a Dialect "
            "instance or one of 'standard'/'dot' or 'west'/"
            "'decimal-comma'.".format(value))


def resolve_dialect(dialect=None, decimal_comma=None, **options):
    """Resolve parser dialect configuration into a :class:`Dialect`.

    ``dialect`` may be a :class:`Dialect`, a dialect name (see
    :func:`coerce_dialect`), or a boolean.  ``decimal_comma`` is an explicit
    switch for the West District notation.  Additional keyword options
    (``region``, ``locale``, ``notation``, ``style``, ``regional``,
    ``handoff``) are interpreted as dialect names.  ``decimal_point`` and
    ``separator`` (or ``value_separator``/``item_separator``) override the
    lexical characters of the chosen dialect.
    """
    if isinstance(dialect, Dialect):
        chosen = dialect
    elif dialect is not None:
        # An explicit dialect name (or boolean) takes precedence over the
        # decimal_comma switch; callers which only set decimal_comma pass
        # dialect=None.
        chosen = coerce_dialect(dialect)
    elif decimal_comma is not None:
        if not isinstance(decimal_comma, bool):
            raise TypeError('decimal_comma must be a boolean value.')
        chosen = WEST_DIALECT if decimal_comma else STANDARD_DIALECT
    else:
        chosen = STANDARD_DIALECT
        for option in ('regional', 'region', 'locale', 'notation', 'style',
                       'convention', 'handoff'):
            if options.get(option) is not None:
                chosen = coerce_dialect(options[option])
                break

    decimal_point = options.get('decimal_point',
                                options.get('decimal_separator'))
    separator = options.get('separator',
                            options.get('value_separator',
                                        options.get('item_separator')))

    if decimal_point is not None or separator is not None:
        chosen = Dialect(
            chosen.name + '-custom',
            decimal_point if decimal_point is not None
            else chosen.decimal_point,
            separator if separator is not None else chosen.separator,
        )

    return chosen


# Lexical token classes used by the regional rewriter.  The scanner already
# keeps quoted strings and ``!``/``#`` comments as single lexemes, so their
# commas and semicolons are never rewritten.
_WHITESPACE_CHARS = set(string.whitespace)

# Numeric fragments produced by the scanner around a regional decimal
# comma, e.g. ``1``, ``25``, ``-2``, ``+.01``, ``1e3``.
_NUMERIC_FRAGMENT = re.compile(
    r'^[+-]?(?:\d+(?:[eEdD][+-]?\d+)?'
    r'|\d*\.\d+(?:[eEdD][+-]?\d+)?'
    r'|\d+\.)$'
)
_IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def _token_class(token):
    """Classify a scanner lexeme as whitespace, comment, string or token."""
    if not token:
        return 'other'
    first = token[0]
    if first in _WHITESPACE_CHARS:
        return 'whitespace'
    if first in ('!', '#'):
        return 'comment'
    if first in ("'", '"'):
        return 'string'
    return 'token'


def _is_ignorable(token):
    return _token_class(token) in ('whitespace', 'comment')


def _token_positions(tokens):
    """Return ``(offset, line, column)`` for the start of every token."""
    positions = []
    offset = 0
    line = 1
    column = 1
    for token in tokens:
        positions.append((offset, line, column))
        newlines = token.count('\n')
        if newlines:
            line += newlines
            column = len(token) - token.rfind('\n')
        else:
            column += len(token)
        offset += len(token)
    return positions


def _location(position):
    offset, line, column = position
    return {'offset': offset, 'line': line, 'column': column}


def _skip_ignorable(tokens, index):
    while index < len(tokens) and _is_ignorable(tokens[index]):
        index += 1
    return index


def _find_assignment_equals(tokens, text, positions):
    """Map each assignment ``=`` token index to its source-spelling LHS.

    The light-weight header scan understands simple names, indexed and
    derived-type left-hand sides (``v(1:3)%field``).  The group header
    ``&group`` is not followed by ``=`` and is therefore ignored.
    """
    headers = {}
    count = len(tokens)
    index = 0

    while index < count:
        token = tokens[index]
        if (_token_class(token) == 'token'
                and _IDENTIFIER.match(token)):
            name_start = index
            cursor = index + 1
            valid = True

            while True:
                cursor = _skip_ignorable(tokens, cursor)
                if cursor >= count:
                    valid = False
                    break

                current = tokens[cursor]

                if current == '(':
                    depth = 0
                    while cursor < count:
                        if tokens[cursor] == '(':
                            depth += 1
                        elif tokens[cursor] == ')':
                            depth -= 1
                            if depth == 0:
                                cursor += 1
                                break
                        cursor += 1
                    if depth != 0:
                        valid = False
                        break
                    continue

                if current == '%':
                    cursor = _skip_ignorable(tokens, cursor + 1)
                    if (cursor >= count
                            or _token_class(tokens[cursor]) != 'token'
                            or not _IDENTIFIER.match(tokens[cursor])):
                        valid = False
                        break
                    cursor += 1
                    continue

                if current == '=':
                    lhs_start = positions[name_start][0]
                    equals_start = positions[cursor][0]
                    headers[cursor] = text[lhs_start:equals_start].strip()
                    index = cursor + 1
                    break

                valid = False
                break

            if not valid:
                index = name_start + 1
            continue

        index += 1

    return headers


def _match_parentheses(tokens):
    """Map parenthesis token indices to their matching partner index."""
    matches = {}
    stack = []
    for index, token in enumerate(tokens):
        if token == '(':
            stack.append(index)
        elif token == ')' and stack:
            opener = stack.pop()
            matches[opener] = index
            matches[index] = opener
    return matches


def _previous_significant(tokens, index):
    """Return the index of the nearest preceding non-whitespace/comment."""
    cursor = index - 1
    while cursor >= 0 and _is_ignorable(tokens[cursor]):
        cursor -= 1
    return cursor


def _check_complex_half(tokens, indices, field, positions, side):
    """Validate one half of a regional complex literal."""
    if len(indices) == 1 and _NUMERIC_FRAGMENT.match(tokens[indices[0]]):
        return

    if (len(indices) == 3
            and tokens[indices[1]] == ','
            and _NUMERIC_FRAGMENT.match(tokens[indices[0]])
            and _NUMERIC_FRAGMENT.match(tokens[indices[2]])):
        return

    bad = indices[0] if indices else None
    location = _location(positions[bad]) if bad is not None else {}
    raise RegionalNamelistError(
        "The {0} half of the complex value for field '{1}' is not a "
        "valid regional number.".format(side, field),
        field=field, **location)


def _validate_complex(tokens, opener, closer, dialect, field, positions):
    """Check that a regional complex has both required halves."""
    divider = None
    for index in range(opener + 1, closer):
        if tokens[index] == dialect.separator:
            if divider is not None:
                raise RegionalNamelistError(
                    "Complex value for field '{0}' contains more than one "
                    "'{1}' half separator.".format(field, dialect.separator),
                    field=field, **_location(positions[opener]))
            divider = index

    if divider is None:
        raise RegionalNamelistError(
            "Complex value for field '{0}' is missing the required '{1}' "
            "separator between its real and imaginary halves.".format(
                field, dialect.separator),
            field=field, **_location(positions[closer]))

    left = [index for index in range(opener + 1, divider)
            if not _is_ignorable(tokens[index])]
    right = [index for index in range(divider + 1, closer)
             if not _is_ignorable(tokens[index])]

    if not left:
        raise RegionalNamelistError(
            "Complex value for field '{0}' has an empty real half before "
            "the '{1}' separator.".format(field, dialect.separator),
            field=field, **_location(positions[divider]))

    if not right:
        raise RegionalNamelistError(
            "Complex value for field '{0}' has an empty imaginary half "
            "after the '{1}' separator.".format(field, dialect.separator),
            field=field, **_location(positions[closer]))

    _check_complex_half(tokens, left, field, positions, 'real')
    _check_complex_half(tokens, right, field, positions, 'imaginary')


def normalize_source(text, dialect=WEST_DIALECT):
    """Rewrite a regional namelist string into traditional dot/comma form.

    String literals and comments are left untouched, so commas,
    semicolons and escaped apostrophes inside a character literal survive
    verbatim.

    :param text: original regional namelist text
    :param dialect: :class:`Dialect` (defaults to the West District dialect)
    :returns: the equivalent traditional dot/comma namelist text
    :raises RegionalNamelistError: if a decimal comma has no following
        digits or a complex value is missing a required half
    """
    if not isinstance(text, str):
        raise TypeError('normalize_source expects a string input.')

    dialect = coerce_dialect(dialect) if not isinstance(dialect, Dialect) \
        else dialect

    if dialect.is_standard:
        return text

    tokens = scan([text])
    positions = _token_positions(tokens)
    assignment_eqs = _find_assignment_equals(tokens, text, positions)
    parentheses = _match_parentheses(tokens)

    rewritten = []
    current_field = None

    for index, token in enumerate(tokens):
        if index in assignment_eqs:
            current_field = assignment_eqs[index]

        # Validate regional complex literals `(real;imag)` before rewriting.
        if token == '(' and index in parentheses:
            previous = _previous_significant(tokens, index)
            previous_token = tokens[previous] if previous >= 0 else None
            if previous_token in ('=', dialect.separator):
                _validate_complex(
                    tokens, index, parentheses[index], dialect,
                    current_field, positions)

        if token == ',':
            # In a regional dialect a standalone comma is the decimal mark.
            previous_token = tokens[index - 1] if index > 0 else None
            next_token = (tokens[index + 1]
                          if index + 1 < len(tokens) else None)

            if (previous_token is not None
                    and next_token is not None
                    and _NUMERIC_FRAGMENT.match(previous_token)
                    and _NUMERIC_FRAGMENT.match(next_token)):
                rewritten.append('.')
            else:
                raise RegionalNamelistError(
                    "The decimal comma ',' for field '{0}' is not embedded "
                    "in a number: it must join adjacent digit fragments "
                    "(e.g. 1,25).".format(current_field),
                    field=current_field, **_location(positions[index]))

        elif token == dialect.separator:
            # Entries, array items and complex halves all use commas in the
            # traditional notation.
            rewritten.append(',')

        else:
            rewritten.append(token)

    return ''.join(rewritten)


def reads_regional(nml_string, dialect=WEST_DIALECT):
    """Parse a regional namelist string and return a :class:`Namelist`.

    The dialect is selected explicitly (default: West District).  The
    returned Namelist uses native Python types (``float``, ``complex``,
    ``list`` with ``None`` gaps, ``str``).
    """
    from f90nml.parser import Parser

    parser = Parser(dialect=resolve_dialect(dialect))
    return parser.reads(nml_string)


def read_regional(nml_path, dialect=WEST_DIALECT):
    """Parse a regional namelist file and return a :class:`Namelist`."""
    from f90nml.parser import Parser

    parser = Parser(dialect=resolve_dialect(dialect))
    return parser.read(nml_path)


def west_to_dot(nml_string):
    """Convert a West District namelist string to dot/comma notation.

    This is the lexical "dot version" suitable for a native Fortran reader
    or the standard :func:`f90nml.reads` entry point.
    """
    return normalize_source(nml_string, WEST_DIALECT)


def to_dot_version(nml_string, dialect=WEST_DIALECT):
    """Alias for :func:`normalize_source` producing the dot version."""
    return normalize_source(nml_string, resolve_dialect(dialect))


# Descriptive aliases for the explicit regional read entry points.
read_west_namelist = read_regional
reads_west_namelist = reads_regional
