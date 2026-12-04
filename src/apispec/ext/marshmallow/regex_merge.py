"""Combine several marshmallow ``Regexp`` validators into one device pattern.

The APISpec contract is consumed by an external device whose identifier field
accepts a *single* regular expression evaluated with whole-string (full-match)
semantics.  The legacy Marshmallow entry point instead runs every
:class:`marshmallow.validate.Regexp` validator separately, and each one uses
``re.Pattern.match``: the match starts at the head of the string, while a
pattern without a terminal end anchor may leave an unmatched suffix.

Marshmallow validators are conjunctive -- a value is accepted only when every
``Regexp`` passes -- so the contract pattern must recognise the intersection of
all the original match languages, not merely the first expression.

This module provides an exact, dependency-free merger for the flag-less
ASCII identifier subset handled by this work order (letters, digits and the
hyphen inside literal characters and character classes):

* a small recursive-descent parser for the device dialect (character classes,
  alternation, groups and ordinary quantifiers);
* Thompson NFA construction for each expression's *match* language, turning a
  non-end-anchored expression into an equivalent ``R.*`` full-string language;
* synchronous product intersection of the NFAs;
* state elimination back to a single regular expression rendered with the
  supported syntax.

Constructs outside the supported dialect (look-around, back-references,
shorthand/zero-width escapes, flags, negated classes and characters outside
the ASCII identifier charset) are reported as pending-review issues rather than
silently translated.  An empty intersection reports the mutually exclusive
constraints.
"""

import itertools
import re
from collections import deque

__all__ = [
    "UnsupportedPattern",
    "PatternMergeResult",
    "merge_patterns",
    "merge_regexp_validators",
    "pattern_length_bounds",
]

#: Characters explicitly covered by the work-order regexes.  The real orders
#: only carry ASCII letters, digits and hyphens; with this alphabet the
#: 80-byte limit is identical to an 80-character limit.
IDENTIFIER_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyz" "ABCDEFGHIJKLMNOPQRSTUVWXYZ" "0123456789-"
)

#: Matching flags that cannot be represented in the flag-less device pattern
#: dialect.  ``re.UNICODE`` is implicit for ``str`` patterns and is masked
#: out when inspecting a compiled pattern's ``flags``.
_BEHAVIOUR_FLAGS = (
    re.IGNORECASE
    | re.MULTILINE
    | re.DOTALL
    | re.VERBOSE
    | re.ASCII
    | re.LOCALE
)
_IMPLICIT_FLAGS = getattr(re, "UNICODE", 0)


#: Maximum intersection-automaton size fed to state elimination.  The work
#: order only covers short, flat identifier expressions (two or three
#: sequences with classes and ordinary quantifiers), whose products are a few
#: dozen states.  Beyond this budget the combination is reported as pending
#: review instead of risking exponential regex construction.
MAX_PRODUCT_STATES = 250


class UnsupportedPattern(ValueError):
    """Raised when an expression uses syntax outside the handled subset."""

    def __init__(self, pattern, reason, fragment=None):
        self.pattern = pattern
        self.reason = reason
        self.fragment = fragment
        detail = " ({!r})".format(fragment) if fragment else ""
        super().__init__(
            "Regexp {!r} uses unsupported syntax{}: {}".format(
                pattern, detail, reason
            )
        )


class PatternMergeResult:
    """Outcome of merging a set of regex validators.

    Attributes:
        pattern: A single device-safe full-string pattern, or ``None`` when
            no equivalent pattern could be produced (no supported expression
            or an unsatisfiable combination).
        merged_indexes: Indexes (into the input list) of the expressions that
            were incorporated into ``pattern``.
        issues: Dictionaries describing expressions that could not be
            translated, each with ``index``, ``pattern``, ``reason`` and
            optional ``fragment``.  These are the "pending review" list.
        conflicts: Dictionaries describing mutually exclusive constraints,
            each with ``indexes``, ``patterns`` and ``reason``.
        empty: ``True`` when the conjunction of the supported expressions has
            no satisfying string.
        length_conflict: A dictionary describing a clash between the merged
            pattern's possible lengths and the ``Length`` validator range, or
            ``None``.
    """

    def __init__(self):
        self.pattern = None
        self.merged_indexes = []
        self.issues = []
        self.conflicts = []
        self.empty = False
        self.length_conflict = None

    def to_dict(self):
        return {
            "pattern": self.pattern,
            "merged_indexes": list(self.merged_indexes),
            "issues": list(self.issues),
            "conflicts": list(self.conflicts),
            "empty": self.empty,
            "length_conflict": self.length_conflict,
        }


# ---------------------------------------------------------------------------
# Parsing of the supported regex subset
# ---------------------------------------------------------------------------


class _Parser:
    """Recursive-descent parser producing a small regex AST.

    AST node shapes (tag first):

    * ``("char", c)`` -- one literal character;
    * ``("class", (c, ...))`` -- positive character class as sorted chars;
    * ``("any",)`` -- the ``.`` wildcard;
    * ``("empty",)`` -- epsilon;
    * ``("seq", (node, ...))`` -- concatenation;
    * ``("alt", (node, ...))`` -- alternation;
    * ``("group", node)`` -- a parenthesised group (language-transparent);
    * ``("quant", node, lo, hi)`` -- repetition, ``hi is None`` means open.
    """

    def __init__(self, source):
        self.source = source
        self.pos = 0
        self.length = len(source)

    def peek(self, offset=0):
        index = self.pos + offset
        if index >= self.length:
            return None
        return self.source[index]

    def advance(self):
        char = self.source[self.pos]
        self.pos += 1
        return char

    def expect(self, char):
        if self.peek() != char:
            raise UnsupportedPattern(
                self.source,
                "expected {!r} at position {}".format(char, self.pos),
                self.peek(),
            )
        self.advance()

    def parse(self):
        node = self.parse_alt()
        if self.pos != self.length:
            raise UnsupportedPattern(
                self.source,
                "unexpected character at position {}".format(self.pos),
                self.peek(),
            )
        return node

    def parse_alt(self):
        branches = [self.parse_seq()]
        while self.peek() == "|":
            self.advance()
            branches.append(self.parse_seq())
        if len(branches) == 1:
            return branches[0]
        return ("alt", tuple(branches))

    def parse_seq(self):
        items = []
        while self.peek() is not None and self.peek() not in ")|":
            items.append(self.parse_quant())
        if not items:
            return ("empty",)
        if len(items) == 1:
            return items[0]
        return ("seq", tuple(items))

    def parse_quant(self):
        atom = self.parse_atom()
        char = self.peek()
        if char is not None and char in "*+?":
            self.advance()
            if char == "*":
                low, high = 0, None
            elif char == "+":
                low, high = 1, None
            else:
                low, high = 0, 1
            if self.peek() == "?":  # lazy modifier: same language
                self.advance()
            return ("quant", atom, low, high)
        if char == "{":
            match = re.match(r"\{(\d+)(?:,(\d*))?\}", self.source[self.pos:])
            if match:
                self.pos += len(match.group(0))
                low = int(match.group(1))
                raw_high = match.group(2)
                if raw_high is None:
                    high = low
                elif raw_high == "":
                    high = None
                else:
                    high = int(raw_high)
                if high is not None and high < low:
                    raise UnsupportedPattern(
                        self.source,
                        "invalid quantifier {{{},{}}}".format(low, high),
                        match.group(0),
                    )
                if self.peek() == "?":
                    self.advance()
                return ("quant", atom, low, high)
        return atom

    def parse_atom(self):
        char = self.peek()
        if char is None:
            raise UnsupportedPattern(self.source, "unexpected end of pattern")
        if char == "(":
            return self.parse_group()
        if char == "[":
            return self.parse_class()
        if char == ".":
            self.advance()
            return ("any",)
        if char in "^$":
            self.advance()
            return ("anchor_start" if char == "^" else "anchor_end",)
        if char == "\\":
            return self.parse_escape()
        if char in ")]}":
            raise UnsupportedPattern(
                self.source, "unmatched closing {!r}".format(char), char
            )
        self.advance()
        if char not in IDENTIFIER_CHARS:
            raise UnsupportedPattern(
                self.source,
                "literal {!r} is outside the ASCII letter/digit/hyphen "
                "charset".format(char),
                char,
            )
        return ("char", char)

    def parse_group(self):
        self.expect("(")
        if self.peek() == "?":
            self.advance()
            marker = self.peek()
            if marker == ":":
                self.advance()
                node = self.parse_alt()
                self.expect(")")
                return ("group", node)
            if marker in "=!":
                raise UnsupportedPattern(
                    self.source,
                    "look-around assertion is not supported by the device",
                    "(?" + marker,
                )
            if marker == "<":
                following = self.peek(1)
                if following in "=!":
                    raise UnsupportedPattern(
                        self.source,
                        "look-behind assertion is not supported by the device",
                        "(?<" + following,
                    )
                raise UnsupportedPattern(
                    self.source,
                    "named or other (?<...>) group is outside the handled "
                    "subset",
                    "(?<",
                )
            if marker == "P":
                raise UnsupportedPattern(
                    self.source,
                    "named group / back-reference syntax is not supported",
                    "(?P",
                )
            raise UnsupportedPattern(
                self.source,
                "inline flags or unsupported group syntax",
                "(?" + (marker or ""),
            )
        node = self.parse_alt()
        self.expect(")")
        return ("group", node)

    def parse_escape(self):
        self.advance()  # consume backslash
        if self.pos >= self.length:
            raise UnsupportedPattern(self.source, "trailing backslash")
        escaped = self.advance()
        if escaped == "A":
            return ("anchor_start",)
        if escaped == "Z":
            return ("anchor_end",)
        if escaped in "dDwWsSbB":
            raise UnsupportedPattern(
                self.source,
                "shorthand or zero-width escape \\{} is outside the "
                "declared subset".format(escaped),
                "\\" + escaped,
            )
        if escaped.isdigit() or escaped == "g":
            raise UnsupportedPattern(
                self.source,
                "back-reference or octal escape is not supported",
                "\\" + escaped,
            )
        if escaped == "-":
            return ("char", "-")
        raise UnsupportedPattern(
            self.source,
            "escape \\{} is outside the ASCII letter/digit/hyphen "
            "charset".format(escaped),
            "\\" + escaped,
        )

    def parse_class(self):
        self.expect("[")
        negated = False
        if self.peek() == "^":
            self.advance()
            negated = True
        chars = set()
        if self.peek() == "]":  # ] as the first class member is literal
            member = self.parse_class_char()
            chars.add(member)
        while self.peek() is not None and self.peek() != "]":
            low = self.parse_class_char()
            if (
                self.peek() == "-"
                and self.peek(1) is not None
                and self.peek(1) != "]"
            ):
                self.advance()  # consume range dash
                high = self.parse_class_char()
                if ord(high) < ord(low):
                    raise UnsupportedPattern(
                        self.source,
                        "character range {!r}-{!r} is reversed".format(low, high),
                        "{}-{}".format(low, high),
                    )
                for code in range(ord(low), ord(high) + 1):
                    char = chr(code)
                    if char not in IDENTIFIER_CHARS:
                        raise UnsupportedPattern(
                            self.source,
                            "character range {!r}-{!r} leaves the ASCII "
                            "letter/digit/hyphen charset".format(low, high),
                            "{}-{}".format(low, high),
                        )
                    chars.add(char)
            else:
                chars.add(low)
        self.expect("]")
        if negated:
            raise UnsupportedPattern(
                self.source,
                "negated character class is outside the handled subset",
                "[^...]",
            )
        return ("class", tuple(sorted(chars)))

    def parse_class_char(self):
        if self.peek() == "\\":
            self.advance()
            if self.pos >= self.length:
                raise UnsupportedPattern(self.source, "trailing backslash")
            escaped = self.advance()
            if escaped == "-":
                return "-"
            if escaped in "dDwWsSbB":
                raise UnsupportedPattern(
                    self.source,
                    "shorthand class escape \\{} is outside the declared "
                    "subset".format(escaped),
                    "\\" + escaped,
                )
            if escaped.isdigit() or escaped == "g":
                raise UnsupportedPattern(
                    self.source, "back-reference in class is not supported"
                )
            raise UnsupportedPattern(
                self.source,
                "class escape \\{} is outside the ASCII identifier "
                "charset".format(escaped),
                "\\" + escaped,
            )
        char = self.peek()
        self.advance()
        if char not in IDENTIFIER_CHARS:
            raise UnsupportedPattern(
                self.source,
                "class member {!r} is outside the ASCII letter/digit/hyphen "
                "charset".format(char),
                char,
            )
        return char


def _prepare_source(source):
    """Parse and normalise one flag-less source pattern.

    Returns ``(ast, end_anchored)``.  A leading start anchor is redundant for
    ``re.match`` and is dropped; a trailing end anchor is recorded so the
    expression is compiled as a full-string constraint.  Anchors in any other
    position are not handled and raise :class:`UnsupportedPattern`.
    """
    parser = _Parser(source)
    ast = parser.parse()

    if ast[0] == "seq":
        items = list(ast[1])
    elif ast[0] == "group" and ast[1][0] == "seq":
        items = list(ast[1][1])
    else:
        items = [ast]

    end_anchored = False
    if items and items[0][0] == "anchor_start":
        items.pop(0)
    if items and items[-1][0] == "anchor_end":
        items.pop()
        end_anchored = True

    for node in items:
        _assert_no_stray_anchors(node, source)

    if not items:
        cleaned = ("empty",)
    elif len(items) == 1:
        cleaned = items[0]
    else:
        cleaned = ("seq", tuple(items))
    return cleaned, end_anchored


def _assert_no_stray_anchors(node, source):
    tag = node[0]
    if tag in ("anchor_start", "anchor_end"):
        raise UnsupportedPattern(
            source,
            "anchors outside the pattern head/tail are not handled by the "
            "single-pattern merger",
        )
    if tag in ("seq", "alt"):
        for child in node[1]:
            _assert_no_stray_anchors(child, source)
    elif tag == "group":
        _assert_no_stray_anchors(node[1], source)
    elif tag == "quant":
        _assert_no_stray_anchors(node[1], source)
    # char/class/any/empty carry no child AST nodes.


# ---------------------------------------------------------------------------
# AST simplification and rendering in the device dialect
# ---------------------------------------------------------------------------


def _canon_key(node):
    return repr(node)


_ATOM_TAGS = ("char", "class", "any")


def _repeat_view(node):
    """Return ``(atom_node, low, high)`` for a repeatable atom.

    Bare atoms are repetitions with exactly one occurrence; quantifiers over
    atoms carry their bounds.  Returns ``None`` for non-fusable nodes.
    """
    if node[0] in _ATOM_TAGS:
        return node, 1, 1
    if node[0] == "quant" and node[1][0] in _ATOM_TAGS:
        return node[1], node[2], node[3]
    return None


def _fuse_sequence(items):
    """Fuse adjacent repetitions of the same atom into one quantifier."""
    fused = []
    for node in items:
        view = _repeat_view(node)
        if view is None:
            fused.append(node)
            continue
        atom, low, high = view
        if fused:
            previous = _repeat_view(fused[-1])
            if previous is not None and _canon_key(previous[0]) == _canon_key(atom):
                prev_atom, prev_low, prev_high = previous
                fused.pop()
                new_high = (
                    None
                    if prev_high is None or high is None
                    else prev_high + high
                )
                fused.append(("quant", atom, prev_low + low, new_high))
                continue
        fused.append(node)
    result = []
    for node in fused:
        view = _repeat_view(node)
        if view is not None and node[0] == "quant" and node[2] == 1 and node[3] == 1:
            result.append(node[1])
        else:
            result.append(node)
    return result


def _branch_items(branch):
    if branch[0] == "seq":
        return list(branch[1])
    return [branch]


def _wildcard_tail(items):
    """If ``items`` end with a repetition of the ``.`` atom, return
    ``(prefix_items, low, high)`` for that trailing wildcard run."""
    if not items:
        return None
    view = _repeat_view(items[-1])
    if view is None or view[0][0] != "any":
        return None
    _atom, low, high = view
    return items[:-1], low, high


def _collapse_wildcard_groups(branches):
    """Merge branches sharing a prefix and contiguous ``.``-repeat tails.

    State elimination can spell suffix choices as alternations such as
    ``P | P.*`` or ``P.{2} | P.{3,}``.  Branches are grouped by their common
    item prefix; when the wildcard count intervals (plus the exact prefix
    branch as count ``0``, if present) form one contiguous interval, the whole
    group is replaced by a single ``P.{low,high}`` branch.  Otherwise the
    alternation is left untouched.
    """
    item_lists = [_branch_items(branch) for branch in branches]
    # prefix item tuple -> {"anchor": index or None, "members": [(index, lo, hi)]}
    groups = {}
    for index, items in enumerate(item_lists):
        tail = _wildcard_tail(items)
        if tail is None:
            groups.setdefault(tuple(items), {"anchor": None, "members": []})
            groups[tuple(items)]["anchor"] = index
        else:
            prefix, low, high = tail
            groups.setdefault(tuple(prefix), {"anchor": None, "members": []})
            groups[tuple(prefix)]["members"].append((index, low, high))

    removed = set()
    replacements = {}  # branch index to replace with the merged node
    for prefix_key, group in groups.items():
        members = group["members"]
        anchor_index = group["anchor"]
        if not members:
            continue
        intervals = [(low, high) for _index, low, high in members]
        if anchor_index is not None:
            intervals.append((0, 0))
        intervals.sort(key=lambda interval: interval[0])
        merged_low = intervals[0][0]
        merged_high = intervals[0][1]
        contiguous = True
        for low, high in intervals[1:]:
            if merged_high is not None and low > merged_high + 1:
                contiguous = False
                break
            if high is None or merged_high is None:
                merged_high = None
            elif merged_high is not None:
                merged_high = max(merged_high, high)
        if not contiguous:
            continue
        prefix_items = list(prefix_key)
        merged_tail = ("quant", ("any",), merged_low, merged_high)
        replacement = ("seq", tuple(prefix_items + [merged_tail]))
        if anchor_index is not None:
            replacements[anchor_index] = simplify(replacement)
        else:
            # No exact-prefix anchor: replace the first member and drop rest.
            first_member = members[0][0]
            replacements[first_member] = simplify(replacement)
        for member_index, _low, _high in members:
            if member_index not in replacements:
                removed.add(member_index)

    if not removed and not replacements:
        return branches
    result = []
    for index, branch in enumerate(branches):
        if index in replacements:
            result.append(replacements[index])
        elif index in removed:
            continue
        else:
            result.append(branch)
    return result


def simplify(node):
    """Return a simplified, canonical copy of ``node``.

    Only semantics-preserving rewrites are used: flattening nested sequences
    and alternations, dropping epsilon nodes, de-duplicating identical
    branches, fusing adjacent repetitions of the same atom and collapsing
    contiguous ``P | P.*`` style suffix groups.
    """
    tag = node[0]
    if tag == "seq":
        items = []
        for child in node[1]:
            simplified = simplify(child)
            if simplified[0] == "empty":
                continue
            if simplified[0] == "seq":
                items.extend(simplified[1])
            else:
                items.append(simplified)
        items = _fuse_sequence(items)
        if not items:
            return ("empty",)
        if len(items) == 1:
            return items[0]
        return ("seq", tuple(items))
    if tag == "alt":
        branches = []
        for child in node[1]:
            simplified = simplify(child)
            if simplified[0] == "alt":
                branches.extend(simplified[1])
            else:
                branches.append(simplified)
        branches = _collapse_wildcard_groups(branches)
        seen = set()
        unique = []
        for branch in branches:
            key = _canon_key(branch)
            if key not in seen:
                seen.add(key)
                unique.append(branch)
        if not unique:
            return ("empty",)
        if len(unique) == 1:
            return unique[0]
        return ("alt", tuple(unique))
    if tag == "quant":
        child = simplify(node[1])
        if child[0] == "empty":
            return ("empty",)
        if child[0] in _ATOM_TAGS:
            low, high = node[2], node[3]
            if low == 1 and high == 1:
                return child
            return ("quant", child, low, high)
        return ("quant", child, node[2], node[3])
    if tag == "group":
        return simplify(node[1])
    return node


def _escape_literal(char):
    # A hyphen outside a character class is an ordinary literal in both
    # Python and the device dialect.
    if char.isalnum() or char == "-":
        return char
    return re.escape(char)


def _class_body(chars):
    ordered = sorted(chars)
    body = []
    if "-" in ordered:
        ordered = [c for c in ordered if c != "-"]
    run_start = None
    run_prev = None
    for char in ordered + [None]:
        if char is not None and run_start is not None and ord(char) == ord(run_prev) + 1:
            run_prev = char
            continue
        if run_start is not None:
            run_length = ord(run_prev) - ord(run_start) + 1
            if run_length >= 3:
                body.append("{}-{}".format(run_start, run_prev))
            elif run_length == 2:
                body.extend([run_start, run_prev])
            else:
                body.append(run_start)
        if char is not None:
            run_start = char
            run_prev = char
    if "-" in chars:
        body.append("-")  # trailing hyphen is a literal class member
    return "".join(body)


def _quant_suffix(low, high):
    if low == 0 and high == 1:
        return "?"
    if low == 0 and high is None:
        return "*"
    if low == 1 and high is None:
        return "+"
    if high is None:
        return "{{{},}}".format(low)
    if low == high:
        return "{{{}}}".format(low)
    return "{{{},{}}}".format(low, high)


def render(node, root=False):
    """Render an AST to a regex string using only device-supported syntax."""
    tag = node[0]
    if tag == "empty":
        return ""
    if tag == "char":
        return _escape_literal(node[1])
    if tag == "class":
        return "[" + _class_body(node[1]) + "]"
    if tag == "any":
        return "."
    if tag == "seq":
        return "".join(_render_sequence_child(child) for child in node[1])
    if tag == "alt":
        body = "|".join(render(branch) for branch in node[1])
        return body if root else "(?:" + body + ")"
    if tag == "group":
        return "(?:" + render(node[1]) + ")"
    if tag == "quant":
        child = node[1]
        if child[0] in ("char", "class", "any"):
            operand = render(child)
        else:
            operand = "(?:" + render(child) + ")"
        return operand + _quant_suffix(node[2], node[3])
    raise ValueError("cannot render AST node {!r}".format(node))


def _render_sequence_child(node):
    if node[0] == "alt":
        return render(node, root=False)
    return render(node)


def pattern_length_bounds(node):
    """Return ``(minimum_length, maximum_length)`` for an AST language.

    ``maximum_length`` is ``None`` when the language has no finite upper
    bound.
    """
    tag = node[0]
    if tag in ("char", "class", "any"):
        return 1, 1
    if tag == "empty":
        return 0, 0
    if tag == "seq":
        minimum = 0
        maximum = 0
        for child in node[1]:
            child_min, child_max = pattern_length_bounds(child)
            minimum += child_min
            if maximum is None or child_max is None:
                maximum = None
            else:
                maximum += child_max
        return minimum, maximum
    if tag == "alt":
        mins = []
        maxs = []
        for child in node[1]:
            child_min, child_max = pattern_length_bounds(child)
            mins.append(child_min)
            maxs.append(child_max)
        return min(mins), (None if any(m is None for m in maxs) else max(maxs))
    if tag == "group":
        return pattern_length_bounds(node[1])
    if tag == "quant":
        child_min, child_max = pattern_length_bounds(node[1])
        low, high = node[2], node[3]
        minimum = low * child_min
        if high is None or child_max is None:
            maximum = None
        else:
            maximum = high * child_max
        return minimum, maximum
    raise ValueError("cannot compute length bounds for {!r}".format(node))


# ---------------------------------------------------------------------------
# Thompson NFA, synchronous product intersection and state elimination
# ---------------------------------------------------------------------------


class _NFA:
    def __init__(self):
        self.edges = []  # (src_state, label, dst_state); label None == epsilon
        self.start = 0
        self.accept = 0
        self.state_count = 0


def _build_nfa(ast):
    nfa = _NFA()

    def new_state():
        state = nfa.state_count
        nfa.state_count += 1
        return state

    def add_epsilon(src, dst):
        nfa.edges.append((src, None, dst))

    def add_char(src, label, dst):
        nfa.edges.append((src, label, dst))

    def compile_node(node):
        tag = node[0]
        if tag == "char":
            start = new_state()
            accept = new_state()
            add_char(start, ("set", frozenset((node[1],))), accept)
            return start, accept
        if tag == "class":
            start = new_state()
            accept = new_state()
            add_char(start, ("set", frozenset(node[1])), accept)
            return start, accept
        if tag == "any":
            start = new_state()
            accept = new_state()
            add_char(start, ("any",), accept)
            return start, accept
        if tag == "empty":
            start = new_state()
            accept = new_state()
            add_epsilon(start, accept)
            return start, accept
        if tag == "seq":
            start, previous_accept = compile_node(node[1][0])
            for child in node[1][1:]:
                child_start, child_accept = compile_node(child)
                add_epsilon(previous_accept, child_start)
                previous_accept = child_accept
            return start, previous_accept
        if tag == "alt":
            start = new_state()
            accept = new_state()
            for branch in node[1]:
                branch_start, branch_accept = compile_node(branch)
                add_epsilon(start, branch_start)
                add_epsilon(branch_accept, accept)
            return start, accept
        if tag == "group":
            return compile_node(node[1])
        if tag == "quant":
            _, child, low, high = node
            start = new_state()
            accept = new_state()
            previous = start
            for _ in range(low):
                child_start, child_accept = compile_node(child)
                add_epsilon(previous, child_start)
                previous = child_accept
            if high is None:
                loop = new_state()
                add_epsilon(previous, loop)
                child_start, child_accept = compile_node(child)
                add_epsilon(loop, child_start)
                add_epsilon(child_accept, loop)
                add_epsilon(loop, accept)
            else:
                for _ in range(high - low):
                    child_start, child_accept = compile_node(child)
                    bypass = new_state()
                    add_epsilon(previous, child_start)
                    add_epsilon(previous, bypass)
                    add_epsilon(child_accept, bypass)
                    previous = bypass
                add_epsilon(previous, accept)
            return start, accept
        raise ValueError("cannot compile AST node {!r}".format(node))

    nfa.start, nfa.accept = compile_node(ast)
    return nfa


def _intersect_labels(labels):
    """Intersect symbolic char labels; return a label or ``None`` if empty."""
    result = None  # None means "any character" so far
    for label in labels:
        if label[0] == "any":
            continue
        chars = label[1]
        if result is None:
            result = frozenset(chars)
        else:
            result = result & chars
            if not result:
                return None
    if result is None:
        return ("any",)
    return ("set", result)


def _build_product(nfas):
    """Build the synchronous intersection automaton (NFA product)."""
    start_tuple = tuple(nfa.start for nfa in nfas)
    state_id = {start_tuple: 0}
    states = [start_tuple]
    edges = set()
    queue = deque([0])

    def intern(tuple_state):
        if tuple_state not in state_id:
            state_id[tuple_state] = len(states)
            states.append(tuple_state)
            queue.append(state_id[tuple_state])
        return state_id[tuple_state]

    while queue:
        source_id = queue.popleft()
        tuple_state = states[source_id]

        # Epsilon moves advance exactly one component.
        for index, nfa in enumerate(nfas):
            current = tuple_state[index]
            for src, label, dst in nfa.edges:
                if src != current or label is not None:
                    continue
                next_tuple = list(tuple_state)
                next_tuple[index] = dst
                next_tuple = tuple(next_tuple)
                edges.add((source_id, None, intern(next_tuple)))

        # Character moves advance every component on the same character;
        # combine the transition predicates by intersection.
        outgoing_char = []
        for index, nfa in enumerate(nfas):
            current = tuple_state[index]
            outgoing_char.append(
                [(label, dst) for src, label, dst in nfa.edges
                 if src == current and label is not None]
            )
        for combo in itertools.product(*outgoing_char):
            combined = _intersect_labels([item[0] for item in combo])
            if combined is None:
                continue
            next_tuple = list(tuple_state)
            for index, (_, dst) in enumerate(combo):
                next_tuple[index] = dst
            next_tuple = tuple(next_tuple)
            edges.add((source_id, combined, intern(next_tuple)))

    accept_pids = {
        state_id[tuple(nfa.accept for nfa in nfas)]
    } if tuple(nfa.accept for nfa in nfas) in state_id else set()

    super_start = len(states)
    super_accept = super_start + 1
    all_edges = list(edges) + [(super_start, None, 0)]
    for accept_pid in accept_pids:
        all_edges.append((accept_pid, None, super_accept))

    return {
        "edges": all_edges,
        "state_count": super_accept + 1,
        "protected": {super_start, super_accept},
        "super_start": super_start,
        "super_accept": super_accept,
        "accept_pids": accept_pids,
    }


def _label_to_ast(label):
    if label is None:
        return ("empty",)
    if label[0] == "any":
        return ("any",)
    chars = tuple(sorted(label[1]))
    if len(chars) == 1:
        return ("char", chars[0])
    return ("class", chars)


def _eliminate_to_regex(product):
    """Reduce the product automaton to one regex AST via state elimination."""
    labels = {}

    def add_edge(src, dst, ast_node):
        key = (src, dst)
        if key in labels:
            merged = simplify(("alt", (labels[key], ast_node)))
            labels[key] = merged
        else:
            labels[key] = simplify(ast_node)

    for src, label, dst in product["edges"]:
        add_edge(src, dst, _label_to_ast(label))

    protected = product["protected"]
    remaining = [
        state for state in range(product["state_count"]) if state not in protected
    ]

    while remaining:
        def degree(state):
            return sum(1 for key in labels if state in key)

        state = min(remaining, key=lambda candidate: (degree(candidate), candidate))
        incoming = {
            src: label
            for (src, dst), label in list(labels.items())
            if dst == state and src != state
        }
        outgoing = {
            dst: label
            for (src, dst), label in list(labels.items())
            if src == state and dst != state
        }
        loop = labels.get((state, state))

        for key in [key for key in labels if state in key]:
            del labels[key]

        loop_star = (
            simplify(("quant", loop, 0, None)) if loop is not None else None
        )
        for src, incoming_label in incoming.items():
            for dst, outgoing_label in outgoing.items():
                path = [incoming_label]
                if loop_star is not None:
                    path.append(loop_star)
                path.append(outgoing_label)
                add_edge(src, dst, ("seq", tuple(path)))

        remaining.remove(state)

    return labels.get(
        (product["super_start"], product["super_accept"])
    )


# ---------------------------------------------------------------------------
# Public merging API
# ---------------------------------------------------------------------------


def _describe_pattern(raw):
    """Return ``(source, flags, is_bytes)`` for a str, bytes or pattern."""
    if isinstance(raw, str):
        return raw, 0, False
    if isinstance(raw, bytes):
        return raw.decode("ascii", errors="replace"), 0, True
    pattern_type = getattr(re, "Pattern", type(re.compile("")))
    if isinstance(raw, pattern_type):
        source = raw.pattern
        if isinstance(source, bytes):
            return source.decode("ascii", errors="replace"), raw.flags, True
        return source, raw.flags, False
    raise UnsupportedPattern(repr(raw), "expected a str or compiled regex")


def merge_patterns(patterns):
    """Merge flag-less ASCII-identifier regexes into one device pattern.

    :param patterns: Iterable of regex source strings or compiled
        ``re.Pattern`` objects (as stored on
        :class:`marshmallow.validate.Regexp`).
    :rtype: PatternMergeResult
    """
    result = PatternMergeResult()
    prepared = []  # (original_index, encoded_ast, source)
    sources = []

    for index, raw in enumerate(patterns):
        try:
            source, flags, is_bytes = _describe_pattern(raw)
        except UnsupportedPattern as exc:
            result.issues.append(
                {"index": index, "pattern": str(raw), "reason": exc.reason}
            )
            sources.append(str(raw))
            continue
        sources.append(source)

        if is_bytes:
            result.issues.append(
                {
                    "index": index,
                    "pattern": source,
                    "reason": "byte-string regexes cannot be shipped as a "
                    "JSON string pattern",
                }
            )
            continue

        behaviour_flags = flags & _BEHAVIOUR_FLAGS & ~_IMPLICIT_FLAGS
        if behaviour_flags:
            result.issues.append(
                {
                    "index": index,
                    "pattern": source,
                    "reason": "regex uses matching flags (flags={}) that the "
                    "flag-less device contract cannot express".format(
                        behaviour_flags
                    ),
                }
            )
            continue

        try:
            ast, end_anchored = _prepare_source(source)
        except UnsupportedPattern as exc:
            result.issues.append(
                {
                    "index": index,
                    "pattern": source,
                    "reason": exc.reason,
                    "fragment": exc.fragment,
                }
            )
            continue

        if end_anchored:
            encoded = ast
        else:
            # re.match accepts a prefix match; allow any unmatched suffix by
            # encoding the expression as R followed by an optional wildcard.
            encoded = ("seq", (ast, ("quant", ("any",), 0, None)))
        prepared.append((index, encoded, source))

    if not prepared:
        return result

    nfas = [_build_nfa(ast) for _, ast, _ in prepared]
    product = _build_product(nfas)
    if product["state_count"] > MAX_PRODUCT_STATES:
        result.issues.append(
            {
                "index": None,
                "pattern": " & ".join(source for _, _, source in prepared),
                "reason": "the combined intersection automaton has {} states "
                "(budget {}); this combination is outside the handled "
                "short-identifier subset and is listed for manual review".format(
                    product["state_count"], MAX_PRODUCT_STATES
                ),
            }
        )
        return result

    root = _eliminate_to_regex(product)

    # No start-to-accept path at all: the conjunction has no satisfying
    # string and the constraints are mutually exclusive.
    if root is None:
        result.empty = True
        result.pattern = None
        result.conflicts = _find_conflicts(prepared, sources)
        return result

    root = simplify(root)
    # An epsilon root is the regex for the empty string only (``{""}``);
    # that is a valid (if degenerate) intersection, not a contradiction.
    merged = render(root, root=True)

    # The emitted pattern must itself compile and stay inside the supported
    # dialect (the parser is the same subset the device contract promises).
    try:
        re.compile(merged)
        _prepare_source(merged)
    except (re.error, UnsupportedPattern) as exc:  # pragma: no cover - defensive
        result.issues.append(
            {
                "index": None,
                "pattern": merged,
                "reason": "internal merger produced an unvalidated pattern: "
                "{}".format(exc),
            }
        )
        result.pattern = None
        return result

    result.pattern = merged
    result.merged_indexes = [index for index, _, _ in prepared]
    return result


def _intersection_nonempty(ast_left, ast_right):
    product = _build_product([_build_nfa(ast_left), _build_nfa(ast_right)])
    # All states discovered while building the product are reachable from the
    # start; an accepting tuple present in the product means a common string.
    return bool(product["accept_pids"])


def _find_conflicts(prepared, sources):
    conflicts = []
    for pos_left in range(len(prepared)):
        for pos_right in range(pos_left + 1, len(prepared)):
            index_left, ast_left, source_left = prepared[pos_left]
            index_right, ast_right, source_right = prepared[pos_right]
            if not _intersection_nonempty(ast_left, ast_right):
                conflicts.append(
                    {
                        "indexes": [index_left, index_right],
                        "patterns": [source_left, source_right],
                        "reason": "the two expressions cannot match the same "
                        "string under the original start-anchored entry",
                    }
                )
    if not conflicts and len(prepared) >= 2:
        conflicts.append(
            {
                "indexes": [index for index, _, _ in prepared],
                "patterns": [source for _, _, source in prepared],
                "reason": "the combined conjunction has no satisfying string "
                "(the constraints are jointly mutually exclusive)",
            }
        )
    elif len(prepared) >= 2:
        conflicts.append(
            {
                "indexes": [index for index, _, _ in prepared],
                "patterns": [source for _, _, source in prepared],
                "reason": "the full combination is unsatisfiable; the "
                "pairwise conflicts above identify the incompatible "
                "constraints",
            }
        )
    return conflicts


def merge_regexp_validators(regex_validators, length_validators=None):
    """Merge marshmallow ``Regexp`` validators for one field.

    :param regex_validators: Iterable of ``marshmallow.validate.Regexp``
        instances (or duck-typed objects exposing a compiled ``regex``).
    :param length_validators: Optional iterable of ``Length`` validators used
        to detect clashes between the merged pattern's length range and the
        field's length judgement.
    :rtype: PatternMergeResult
    """
    patterns = [validator.regex for validator in regex_validators]
    result = merge_patterns(patterns)

    if result.pattern is not None:
        try:
            ast, _ = _prepare_source(result.pattern)
            minimum, maximum = pattern_length_bounds(ast)
        except UnsupportedPattern:  # pragma: no cover - already validated
            minimum, maximum = 0, None
        length_clash = _length_clash(minimum, maximum, length_validators or [])
        if length_clash is not None:
            result.length_conflict = length_clash
    return result


def _effective_length_range(length_validators):
    equal_values = [
        validator.equal
        for validator in length_validators
        if getattr(validator, "equal", None) is not None
    ]
    if equal_values:
        value = equal_values[0]
        return value, value
    minimums = [
        validator.min
        for validator in length_validators
        if getattr(validator, "min", None) is not None
    ]
    maximums = [
        validator.max
        for validator in length_validators
        if getattr(validator, "max", None) is not None
    ]
    return (max(minimums) if minimums else 0, min(maximums) if maximums else None)


def _length_clash(pattern_min, pattern_max, length_validators):
    length_min, length_max = _effective_length_range(length_validators)
    overlap = pattern_min <= (length_max if length_max is not None else float("inf")) and (
        length_min <= (pattern_max if pattern_max is not None else float("inf"))
    )
    if overlap:
        return None
    return {
        "pattern_length": [pattern_min, pattern_max],
        "length_validator_range": [length_min, length_max],
        "reason": "the merged regex only accepts lengths {}..{} but the "
        "Length validator requires {}..{}".format(
            pattern_min,
            "infinity" if pattern_max is None else pattern_max,
            length_min,
            "infinity" if length_max is None else length_max,
        ),
    }
