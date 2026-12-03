"""
Factory handover quoting convention for formatted RES character fields.

The factory handover rule is the Fortran character-literal escaping rule:
a real single quote (apostrophe) inside a string is represented by two
consecutive single quotes. Thus the old well name ``O'BRIEN`` is written
as ``'O''BRIEN'`` and a value ending in a real apostrophe, ``A'``, is
written as ``'A'''`` (opening quote, ``A``, the doubled apostrophe and
the closing quote, i.e. three consecutive quotes at the end).

Fields are separated by whitespace. Every other character, including
trailing business spaces, is carried verbatim.
"""

from __future__ import annotations

QUOTE = "'"
ESCAPED_QUOTE = "''"


def escape_quotes(value: str) -> str:
    """
    Doubles every real apostrophe in ``value``.

    >>> escape_quotes("O'BRIEN")
    "O''BRIEN"
    >>> escape_quotes("A'")
    "A''"
    >>> escape_quotes("B ")
    'B '
    """
    return value.replace(QUOTE, ESCAPED_QUOTE)


def quote_field(value: str) -> str:
    """
    Wraps ``value`` in single quotes, escaping embedded apostrophes.

    The returned text uses the factory convention and is directly
    re-readable by :func:`resfo.handover.parse_handover_text` and by the
    quote aware formatted reader.

    >>> quote_field("O'BRIEN")
    "'O''BRIEN'"
    >>> quote_field("")
    "''"
    >>> quote_field("A'")
    "'A'''"
    >>> quote_field("B ")
    "'B '"
    """
    return QUOTE + escape_quotes(value) + QUOTE
