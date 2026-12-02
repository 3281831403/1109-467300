# -*- coding: utf-8 -*-
from __future__ import absolute_import, division, print_function, unicode_literals

import datetime
import decimal
import fractions
import math
import re
import uuid

try:
    from collections.abc import Mapping as _Mapping
except ImportError:  # pragma: no cover - Python 2
    from collections import Mapping as _Mapping

import pyrfc3339

from .immutable_dict import ImmutableDict
from .immutable_list import ImmutableList
from .char import Char
from .edn_lex import Keyword, MetadataValue, Symbol
from .edn_parse import TaggedElement

from .compat import _PY3, long, basestring, unicode, unichr


DEFAULT_INPUT_ENCODING = 'utf-8'
DEFAULT_OUTPUT_ENCODING = 'utf-8'

# proper unicode escaping
# see http://stackoverflow.com/a/24519338
ESCAPE = re.compile(r'[\x00-\x1f\\"\b\f\n\r\t]', re.UNICODE)
ESCAPE_DCT = {
    '\\': '\\\\',
    '"': '\\"',
    '\b': '\\b',
    '\f': '\\f',
    '\n': '\\n',
    '\r': '\\r',
    '\t': '\\t',
}
SPECIAL_CHARS = {
    "\n": r"\newline",
    "\r": r"\return",
    " ": r"\space",
    "\t": r"\tab",
}

for __i in range(0x20):
    ESCAPE_DCT.setdefault(unichr(__i), '\\u{0:04x}'.format(__i))
del __i


def unicode_escape(string):
    """Return a edn representation of a Python string"""
    def replace(match):
        return ESCAPE_DCT[match.group(0)]
    return '"' + ESCAPE.sub(replace, string) + '"'


def dump_char(c):
    """Return an EDN representation of a Char."""
    # 33-126 = printable ASCII range, except space (code 32)
    if ord(c) in range(33, 127):
        return "\\{}".format(c)

    if c in SPECIAL_CHARS:
        return SPECIAL_CHARS[c]

    # [2:] to strip the '0x' prefix
    # str("0") because it must be an str and not a unicode in Python 2.
    return "\\u{}".format(hex(ord(c))[2:].upper().rjust(4, str("0")))


def indent_lines(lines, open_sym, close_sym, indent, indent_step):
    """
    Indents a data structure.

    ``lines`` is an array of strings composed of each element of the data
    structure. ``open_sym`` and ``close_sym`` are strings representing the
    opening and closing symbol of the data structure (i.e.: for a dict it
    would be '{' and '}', respectively). ``indent`` is an integer representing
    the number of spaces used to indent. ``indent_step`` is an integer
    representing the current level of indentation.
    """
    indent_prev = indent_step
    indent_step = indent_prev + indent
    # open symbol should not be indented
    result = [open_sym]

    indent_spaces = indent_step * ' '
    result += [indent_spaces + line for line in lines]

    # close symbol should be indented using the previous indentation level
    result += [indent_prev * ' ' + close_sym]

    return '\n'.join(result)


def seq(obj, **kwargs):
    return [udump(i, **kwargs) for i in obj]


def udump(obj,
          string_encoding=DEFAULT_INPUT_ENCODING,
          keyword_keys=False,
          sort_keys=False,
          sort_sets=False,
          indent=None,
          indent_step=0,
          namespace_shorthand=None):
    """
    Dumps a formatted representation of a Python object.

    ``string_encoding`` (defaults to 'utf-8') is the encoding to be used if the
    object are bytes instead of strings. ``keyword_keys`` when True (defaults
    to False) converts the keys from a dict from string to keywords.
    ``sort_keys`` when True (defaults to False) sort dict keys alphabetically.
    ``sort_sets`` when True (defaults to False) sort sets alphabetically.
    ``indent`` when set to a positive integer (defaults to None) represents
    the number of spaces used to indent the object. ``indent_step`` (defaults
    to 0) represents the current indentation level when ``indent`` is different
    from None. ``namespace_shorthand`` is an optional
    ``NamespaceShorthandTable`` authorizing selected maps to use the
    ``#:ns{...}`` shorthand; None (the default) writes every map with its
    full keys, preserving the historical output.
    """
    kwargs = {
        "string_encoding": string_encoding,
        "keyword_keys": keyword_keys,
        "sort_keys": sort_keys,
        "sort_sets": sort_sets,
        "indent": indent,
        "indent_step": indent_step + (indent or 0),
        "namespace_shorthand": namespace_shorthand,
    }

    if isinstance(obj, MetadataValue):
        # EDN metadata `^M V`. Both metadata and value serialize at the same
        # nesting depth as the MetadataValue itself (don't bump indent_step).
        same_level = dict(kwargs, indent_step=indent_step)
        meta_str = udump(obj.metadata, **same_level)
        value_str = udump(obj.value, **same_level)
        return '^{} {}'.format(meta_str, value_str)
    elif obj is None:
        return 'nil'
    elif isinstance(obj, bool):
        return 'true' if obj else 'false'
    elif isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        # EDN symbolic values; https://clojure.org/reference/reader#_symbolic_values
        # A bare `inf`/`nan` would read back as a Symbol, breaking round-tripping.
        if math.isnan(obj):
            return '##NaN'
        return '##Inf' if obj > 0 else '##-Inf'
    elif isinstance(obj, (int, long, float)):
        return unicode(obj)
    elif isinstance(obj, decimal.Decimal):
        return '{}M'.format(obj)
    elif isinstance(obj, (Keyword, Symbol)):
        return unicode(obj)
    elif isinstance(obj, Char):
        return dump_char(obj)
    # CAVEAT LECTOR! In Python 3 'basestring' is alised to 'str' above.
    # Furthermore, in Python 2 bytes is an instance of 'str'/'basestring' while
    # in Python 3 it is not.
    elif isinstance(obj, bytes):
        return unicode_escape(obj.decode(string_encoding))
    elif isinstance(obj, basestring):
        return unicode_escape(obj)
    elif isinstance(obj, tuple):
        lines = seq(obj, **kwargs)
        if indent is None:
            return '({})'.format(' '.join(lines))
        else:
            return indent_lines(lines, '(', ')', indent, indent_step)
    elif isinstance(obj, (list, ImmutableList)):
        lines = seq(obj, **kwargs)
        if indent is None:
            return '[{}]'.format(' '.join(lines))
        else:
            return indent_lines(lines, '[', ']', indent, indent_step)
    elif isinstance(obj, (set, frozenset)):
        if sort_sets:
            obj = sorted(obj)

        lines = seq(obj, **kwargs)
        if indent is None:
            return '#{{{}}}'.format(' '.join(lines))
        else:
            return indent_lines(lines, '#{', '}', indent, indent_step)
    elif isinstance(obj, (dict, ImmutableDict)):
        pairs = list(obj.items())

        if sort_keys:
            pairs = sorted(pairs, key=lambda p: str(p[0]))

        if keyword_keys:
            pairs = [(Keyword(k) if isinstance(k, (bytes, basestring)) else k, v)
                     for k, v in pairs]

        return _dump_map(obj, pairs, kwargs, indent, indent_step,
                         namespace_shorthand)
    elif isinstance(obj, fractions.Fraction):
        return '{}/{}'.format(obj.numerator, obj.denominator)
    elif isinstance(obj, datetime.datetime):
        return '#inst "{}"'.format(pyrfc3339.generate(obj, microseconds=True))
    elif isinstance(obj, datetime.date):
        return '#inst "{}"'.format(obj.isoformat())
    elif isinstance(obj, uuid.UUID):
        return '#uuid "{}"'.format(obj)
    elif isinstance(obj, TaggedElement):
        return unicode(obj)
    raise NotImplementedError(
        u"encountered object of type '{}' for which no known encoding is available: {}".format(
            type(obj), repr(obj)))


# ---------------------------------------------------------------------------
# Opt-in ``#:namespace{...}`` map-namespace shorthand
#
# The EDN reader already understands ``#:ns{...}``: unqualified Keyword
# keys inside the map are read with namespace ``ns``, explicitly qualified
# keys are left untouched, and ``:_/name`` escapes a key back to an
# unnamespaced Keyword. The writer side below only uses that notation for
# maps explicitly authorized by a ``NamespaceShorthandTable`` (the
# accompanying candidate table); every other map keeps full keys.
# ---------------------------------------------------------------------------

# Alternative keyword names accepted by ``dump``/``dumps`` for the table,
# so callers can wire the feature with the name their table uses.
SHORTHAND_TABLE_ARGUMENTS = (
    "namespace_shorthands",
    "namespace_map",
    "namespace_maps",
    "map_namespace",
    "shorthand",
    "shorthands",
    "shorthand_table",
    "shorthand_enabled",
    "namespace_table",
    "namespace_shorthand_enabled",
    "use_namespace_shorthand",
    "enable_namespace_shorthand",
    "candidate_table",
    "namespace_candidates",
    "namespace_aliases",
    "ns_shorthand",
    "abbreviation_table",
    "abbreviations",
    "compact_namespaces",
    "shorthand_table_spec",
    "candidates",
)


def utf8_byte_length(text):
    """Return the length of ``text`` measured as actual UTF-8 bytes."""
    if isinstance(text, bytes):
        return len(text)
    return len(unicode(text).encode("utf-8"))


def choose_shortest(candidates, full=None):
    """
    Pick the shortest finished rendering.

    ``candidates`` is an ordered iterable of candidate EDN texts in
    approval order. ``full`` is the complete (unabbreviated) spelling and
    is considered after every candidate as the safe baseline. Cost is the
    actual UTF-8 byte length of each text; on equal length the earliest
    approved candidate wins (a strict ``<`` scan keeps the first minimum).
    Return ``None`` when no text was supplied.
    """
    texts = list(candidates)
    if full is not None:
        texts.append(full)
    if not texts:
        return None

    best = texts[0]
    best_length = utf8_byte_length(best)
    for text in texts[1:]:
        length = utf8_byte_length(text)
        if length < best_length:
            best = text
            best_length = length
    return best


def _map_uses_namespace(obj, namespace):
    """True if a map has a direct Keyword key in ``namespace``."""
    try:
        keys = obj.keys()
    except AttributeError:
        return False
    for key in keys:
        if isinstance(key, Keyword) and key.namespace == namespace:
            return True
    return False


def _shorthand_key_literal(key, namespace):
    """
    Render one map key for a ``#:namespace{...}`` candidate.

    Return ``None`` for non-Keyword keys so the caller serializes them with
    the ordinary dumper (strings stay strings and Symbols stay Symbols).
    """
    if not isinstance(key, Keyword):
        return None

    name = key.name
    slash = name.find("/")
    if slash == -1:
        # An unnamespaced keyword would be assigned the tag namespace by the
        # reader. The ``_`` namespace escape reads it back unnamespaced, so
        # ``:id`` is written ``:_/id`` rather than becoming ``:stock/id``.
        return ":_/" + name

    key_namespace = name[:slash]
    local_name = name[slash + 1:]
    if key_namespace == namespace and "/" not in local_name:
        # :stock/id inside #:stock{...} -> :id
        return ":" + local_name

    # Explicitly qualified keys (e.g. :audit/id) are unaffected by the map
    # namespace tag; multi-segment locals cannot be shortened by the bare
    # suffix rule either, so keep the full spelling.
    return unicode(key)


def _wrap_map_lines(lines, indent, indent_step, open_symbol):
    if indent is None:
        return open_symbol + " ".join(lines) + "}"
    return indent_lines(lines, open_symbol, "}", indent, indent_step)


def _render_mechanical_shorthand(pairs, kwargs, indent, indent_step, namespace):
    """Render a map as ``#:namespace{...}`` with safe key shortening."""
    open_symbol = "#:" + namespace + "{"
    lines = []
    for key, value in pairs:
        key_text = _shorthand_key_literal(key, namespace)
        if key_text is None:
            key_text = udump(key, **kwargs)
        value_text = udump(value, **kwargs)
        lines.append(key_text + " " + value_text)
    return _wrap_map_lines(lines, indent, indent_step, open_symbol)


def _parse_edn_text(text):
    """Parse ``text`` with the library reader; return None on failure."""
    try:
        from .edn_parse import parse as _parse
        return _parse(text)
    except Exception:
        return None


def _candidate_matches_full(candidate_text, full_reparsed):
    """
    Safety gate: a shorthand candidate is usable only if reading it back
    yields the same value as reading the canonical full spelling. This
    guarantees every key and value survives with its original type and
    name (and keeps options such as ``keyword_keys`` consistent). A
    candidate that collapses, renames or retypes a key is rejected, so the
    caller preserves the full spelling instead.
    """
    if full_reparsed is None:
        return False
    candidate_reparsed = _parse_edn_text(candidate_text)
    if candidate_reparsed is None:
        return False
    try:
        return candidate_reparsed == full_reparsed
    except Exception:
        return False


class NamespaceShorthand(object):
    """
    One approved shorthand permission (a candidate entry in the table).

    ``namespace`` is the ``#:ns`` tag the candidate emits. When ``map`` is
    given the permission applies only to that exact map object (matched by
    identity, then by equality); otherwise it applies to every map that
    directly contains a Keyword in ``namespace``.

    ``candidates`` optionally holds additional approved alternatives in
    approval order: namespace strings, further ``NamespaceShorthand``
    policies, or pre-rendered candidate EDN map texts.
    """

    def __init__(self, namespace=None, map=None, candidates=None):
        self.namespace = namespace
        self.map = map
        self.candidates = list(candidates) if candidates else []

    def __repr__(self):
        return "NamespaceShorthand(namespace={!r}, map={!r})".format(
            self.namespace, self.map)


# Short alias for callers that prefer the "candidate" vocabulary.
ShorthandCandidate = NamespaceShorthand


class NamespaceShorthandTable(object):
    """
    The accompanying candidate/permission table for ``dumps``.

    Permissions are kept in approval order. A map is shortened only when at
    least one permission matches it; nested maps are resolved independently
    and never inherit an outer permission.

    With ``auto=True`` (also selected by passing ``True`` or ``"auto"`` as
    the table argument) every map is considered on its own: each namespace
    found on its direct Keyword keys becomes an approved candidate in first
    appearance order, and the shortest safe rendering wins. The default is
    explicit-table mode.
    """

    def __init__(self, permissions=None, auto=False):
        self.permissions = list(permissions) if permissions else []
        self.auto = auto

    def permit(self, namespace=None, map=None, candidates=None):
        permission = NamespaceShorthand(
            namespace=namespace, map=map, candidates=candidates)
        self.permissions.append(permission)
        return permission

    def auto_plan_for(self, key_pairs):
        """Build ordered namespace candidates from a map's effective keys."""
        namespaces = []
        for key, _value in key_pairs:
            if isinstance(key, Keyword) and key.namespace and \
                    key.namespace != "_" and \
                    key.namespace not in namespaces:
                namespaces.append(key.namespace)
        return [NamespaceShorthand(namespace=namespace)
                for namespace in namespaces]

    def plan_for(self, obj, key_pairs=None):
        """Return the ordered permissions applicable to map ``obj``.

        Pinned permissions match the map object by identity then equality.
        Namespace-scoped permissions match on the map's effective keys
        (``key_pairs`` after ``keyword_keys`` conversion when supplied).
        """
        matched = []
        effective_keys = [key for key, _value in key_pairs] \
            if key_pairs is not None else None
        for permission in self.permissions:
            if permission.map is not None:
                if permission.map is obj or permission.map == obj:
                    matched.append(permission)
            elif permission.namespace is not None:
                if effective_keys is not None:
                    uses_namespace = any(
                        isinstance(key, Keyword)
                        and key.namespace == permission.namespace
                        for key in effective_keys)
                else:
                    uses_namespace = _map_uses_namespace(
                        obj, permission.namespace)
                if uses_namespace:
                    matched.append(permission)
        return matched

    # Descriptive alias.
    match = plan_for

    def __repr__(self):
        return "NamespaceShorthandTable({!r})".format(self.permissions)


ShorthandTable = NamespaceShorthandTable


def _coerce_permission(item, map_obj=None, namespace=None):
    if isinstance(item, NamespaceShorthand):
        return item
    if isinstance(item, bytes):
        item = item.decode(DEFAULT_INPUT_ENCODING)
    if isinstance(item, basestring):
        return NamespaceShorthand(
            namespace=namespace or item, map=map_obj)
    if isinstance(item, (list, tuple)):
        return NamespaceShorthand(
            namespace=namespace, map=map_obj, candidates=list(item))
    if isinstance(item, _Mapping):
        return NamespaceShorthand(
            namespace=item.get("namespace", item.get("ns", namespace)),
            map=item.get("map", item.get("map_obj", map_obj)),
            candidates=item.get("candidates", item.get("candidate")),
        )
    if item is None:
        return NamespaceShorthand(namespace=namespace, map=map_obj)
    return NamespaceShorthand(namespace=namespace, map=map_obj,
                              candidates=[item])


def coerce_shorthand_table(spec, root=None):
    """
    Normalize the many accepted table shapes into a
    ``NamespaceShorthandTable``:

    * ``None`` disables shorthand (the default).
    * a ``NamespaceShorthandTable`` / ``NamespaceShorthand`` passes through.
    * a string names the approved ``#:ns`` for namespace-scoped matching.
    * a list/tuple is an ordered list of permission specs.
    * a mapping is either one permission spec (``namespace``/``map``/
      ``candidates``), a ``{"permissions": [...]}`` table, or a table keyed
      by namespace string or by the licensed map object itself.
    """
    if spec is None:
        return None
    if isinstance(spec, bool):
        return NamespaceShorthandTable(auto=spec)
    if isinstance(spec, NamespaceShorthandTable):
        return spec
    if isinstance(spec, NamespaceShorthand):
        return NamespaceShorthandTable([spec])
    if isinstance(spec, bytes):
        spec = spec.decode(DEFAULT_INPUT_ENCODING)
    if isinstance(spec, basestring):
        if spec == "auto":
            return NamespaceShorthandTable(auto=True)
        return NamespaceShorthandTable([NamespaceShorthand(namespace=spec)])
    if isinstance(spec, (list, tuple)):
        return NamespaceShorthandTable([
            _coerce_permission(item) for item in spec])
    if isinstance(spec, _Mapping):
        if "permissions" in spec:
            return coerce_shorthand_table(spec["permissions"], root=root)
        if any(key in spec for key in ("namespace", "ns", "map",
                                       "map_obj", "candidates", "candidate")):
            return NamespaceShorthandTable([_coerce_permission(spec)])

        permissions = []
        for key, value in spec.items():
            if isinstance(key, _Mapping):
                permissions.append(_coerce_permission(value, map_obj=key))
            elif isinstance(key, basestring):
                permissions.append(_coerce_permission(value, namespace=key))
            else:
                permissions.append(_coerce_permission(value, map_obj=key))
        return NamespaceShorthandTable(permissions)

    raise TypeError(
        "unsupported namespace_shorthand table: {!r}".format(spec))


def _extra_candidate_text(candidate, pairs, kwargs, indent, indent_step,
                          permission):
    if isinstance(candidate, basestring):
        # A caller-supplied finished candidate text; the round-trip gate
        # decides whether it may be used.
        return candidate
    if isinstance(candidate, NamespaceShorthand):
        namespace = candidate.namespace or permission.namespace
        if namespace:
            return _render_mechanical_shorthand(
                pairs, kwargs, indent, indent_step, namespace)
        return None
    if isinstance(candidate, _Mapping):
        coerced = _coerce_permission(candidate)
        namespace = coerced.namespace or permission.namespace
        if namespace:
            return _render_mechanical_shorthand(
                pairs, kwargs, indent, indent_step, namespace)
    return None


def _dump_map(obj, pairs, kwargs, indent, indent_step, table):
    """
    Serialize a map, choosing the shortest safe approved rendering.

    Maps without a matching table permission use the exact historical
    full-key rendering. For a licensed map every applicable candidate is
    rendered and round-trip validated; the full spelling is always retained
    as the baseline. The shortest UTF-8 byte text wins, with approval order
    breaking ties; an unsafe abbreviation ("loses a key") is discarded and
    the full spelling is preserved.
    """
    full_lines = [" ".join(seq(pair, **kwargs)) for pair in pairs]
    full_text = _wrap_map_lines(full_lines, indent, indent_step, "{")

    if table is not None and getattr(table, "auto", False):
        permissions = table.auto_plan_for(pairs)
    elif table is not None:
        permissions = table.plan_for(obj, pairs)
    else:
        permissions = []

    if not permissions:
        return full_text

    full_reparsed = _parse_edn_text(full_text)
    options = []
    approval_order = 0

    for permission in permissions:
        if permission.namespace:
            candidate_text = _render_mechanical_shorthand(
                pairs, kwargs, indent, indent_step, permission.namespace)
            if _candidate_matches_full(candidate_text, full_reparsed):
                options.append((approval_order, candidate_text))
                approval_order += 1

        for extra in permission.candidates:
            candidate_text = _extra_candidate_text(
                extra, pairs, kwargs, indent, indent_step, permission)
            if candidate_text is not None and \
                    _candidate_matches_full(candidate_text, full_reparsed):
                options.append((approval_order, candidate_text))
                approval_order += 1

    # The complete writing is the final, always-safe option.
    options.append((approval_order, full_text))
    return min(options, key=lambda option: (
        utf8_byte_length(option[1]), option[0]))[1]


def _extract_shorthand_argument(explicit, aliases):
    if explicit is not None:
        if aliases:
            raise TypeError(
                "dump() received the shorthand table both as "
                "namespace_shorthand and via an alias keyword")
        return explicit

    for key in SHORTHAND_TABLE_ARGUMENTS:
        if key in aliases:
            return aliases.pop(key)

    if aliases:
        unexpected = ", ".join(sorted(aliases))
        raise TypeError(
            "dump() got an unexpected keyword argument(s): {}".format(
                unexpected))
    return None


def dump(obj,
         string_encoding=DEFAULT_INPUT_ENCODING,
         output_encoding=DEFAULT_OUTPUT_ENCODING,
         keyword_keys=False,
         sort_keys=False,
         sort_sets=False,
         indent=None,
         namespace_shorthand=None,
         **shorthand_aliases):
    shorthand_spec = _extract_shorthand_argument(
        namespace_shorthand, shorthand_aliases)
    shorthand_table = coerce_shorthand_table(shorthand_spec, root=obj)

    outcome = udump(obj,
                    string_encoding=string_encoding,
                    keyword_keys=keyword_keys,
                    sort_keys=sort_keys,
                    sort_sets=sort_sets,
                    indent=indent,
                    namespace_shorthand=shorthand_table)
    if _PY3:
        return outcome
    return outcome.encode(output_encoding)


def dumps_with_shorthand(obj, table=None, **kwargs):
    """
    Convenience wrapper for ``dumps(obj, namespace_shorthand=table)``.
    """
    return dump(obj, namespace_shorthand=table, **kwargs)


# Name variants for callers that prefer the explicit "namespace" vocabulary.
dump_with_namespace_shorthand = dumps_with_shorthand
select_shortest_rendering = choose_shortest
