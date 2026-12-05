# -*- coding: utf-8 -*-
"""Value identities and the side-effect-free tag rule table.

Python treats ``True == 1`` and ``hash(True) == hash(1)``, so a ``frozenset``
or a ``dict`` cannot hold EDN ``true`` and the integer ``1`` as two members.
The library's ordinary reader therefore collapses physical occurrences that
EDN itself keeps apart. Everything in this module is plain data and pure
functions: a tag rule only says which literal a tagged reading stands for at a
given station, and it never mutates any shared state.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

from .edn_format_compat import TaggedElement


def value_kind(value):
    """Return a coarse kind tag so ``bool`` and ``int`` never share a slot."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    import fractions
    if isinstance(value, fractions.Fraction):
        return "ratio"
    if value is None:
        return "nil"
    from .edn_format_compat import Keyword, Symbol, Char
    if isinstance(value, Keyword):
        return "keyword"
    if isinstance(value, Symbol):
        return "symbol"
    if isinstance(value, Char):
        return "char"
    if isinstance(value, str):
        return "string"
    return type(value).__name__


def literal_identity(value):
    """Identity of a bare literal.

    A two-element tuple ``(kind, value)``; the kind prefix is what keeps
    ``true`` and ``1`` apart even though Python equates them.
    """
    return value_kind(value), value


def tagged_identity(tag_name, value):
    """Identity of a reading still wearing its tag (no station rule applied)."""
    return "tagged", tag_name, literal_identity(value)


class PhysicalValue(object):
    """One physical scalar reading in the source EDN.

    ``path`` is the tuple of bracket steps enclosing the reading and
    ``bracket`` is the span of its innermost container, so any audit finding
    can point back to the exact bracket the reading was written in.
    """

    __slots__ = ("occ_no", "kind", "value", "tag", "start", "end",
                 "line", "column", "path", "key_path", "bracket", "discarded")

    def __init__(self, occ_no, value, start, end, line, column,
                 path, bracket, key_path=(), tag=None, discarded=False):
        self.occ_no = occ_no
        self.kind = value_kind(value)
        self.value = value
        self.tag = tag
        self.start = start
        self.end = end
        self.line = line
        self.column = column
        self.path = tuple(path)
        self.key_path = tuple(key_path)
        self.bracket = bracket
        self.discarded = discarded

    def raw_identity(self):
        if self.tag is not None:
            return tagged_identity(self.tag, self.value)
        return ("literal",) + literal_identity(self.value)

    def location(self):
        return {
            "occ": self.occ_no,
            "line": self.line,
            "column": self.column,
            "offset": [self.start, self.end],
            "path": path_to_edn(self.path),
            "key-path": list(self.key_path),
            "bracket": self.bracket.to_edn() if self.bracket else None,
        }

    def __repr__(self):
        head = "#{} ".format(self.tag) if self.tag else ""
        return "PhysicalValue({}{!r} @{}:{})".format(
            head, self.value, self.line, self.column)


class EquivalenceRule(object):
    """A pure, station-specific tag equivalence declaration.

    ``scope`` is a tuple of root-map keywords. The rule applies only to
    readings whose path starts with that prefix, so a declaration added at a
    later intake cannot leak into brackets that were not party to it.
    """

    __slots__ = ("tag_name", "station", "replacement", "scope", "intake")

    def __init__(self, tag_name, station, replacement, scope, intake=1):
        self.tag_name = tag_name
        self.station = station
        self.replacement = replacement
        self.scope = tuple(scope)
        self.intake = intake

    def applies_to(self, key_path):
        """Match against the tuple of ancestor map-key names (a key path).

        A rule acts on a reading when its scope keywords are a prefix of the
        reading's key path, so declarations cannot reach brackets outside the
        layer they were declared for. An empty scope means the whole document.
        """
        scope = tuple(_keyword_name(step) for step in self.scope)
        return tuple(key_path[:len(scope)]) == scope

    def to_edn(self):
        from .edn_format_compat import Keyword
        return {
            Keyword("rule/tag"): Keyword(self.tag_name),
            Keyword("rule/station"): Keyword(self.station),
            Keyword("rule/equivalence"): self.replacement,
            Keyword("rule/scope"): [Keyword(step) for step in self.scope],
            Keyword("rule/intake"): self.intake,
        }


def _keyword_name(step):
    name = str(step)
    return name[1:] if name.startswith(":") else name


def path_to_edn(path):
    """Make a bracket path printable as plain EDN data."""
    from .edn_format_compat import Keyword
    out = []
    for step in path:
        kind = step[0]
        if kind == "map-key":
            out.append(Keyword(step[1]))
        elif kind == "map-pair":
            out.append([Keyword("bracket/map-pair"), step[1],
                        Keyword("bracket/" + step[2])])
        else:
            out.append([Keyword("bracket/" + kind), step[1]])
    return out


class RawTagged(TaggedElement):
    """A tagged reading a station has no rule for; kept instead of guessed at."""

    def __init__(self, tag_name, value):
        self.tag_name = tag_name
        self.value = value

    def __str__(self):
        from .edn_format_compat import dumps
        return "#{} {}".format(self.tag_name, dumps(self.value))

    def __eq__(self, other):
        return isinstance(other, RawTagged) and \
            self.tag_name == other.tag_name and self.value == other.value

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash((self.tag_name, self.value))
