# -*- coding: utf-8 -*-
"""Physical inventory reader.

The ordinary EDN reader hands back ``frozenset``/``dict`` values and therefore
loses every distinction that Python's ``True == 1`` equality erases. This
reader keeps the *physical* layer instead: every scalar token becomes a
:class:`~inventory_audit.values.PhysicalValue` with its own occurrence number,
bracket span and path, and containers keep every occurrence in order. No set
or dict is built while reading, so no two physical readings can silently
collapse.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

from .edn_format_compat import lex, Keyword
from .values import PhysicalValue

CONTAINER_KINDS = {
    "VECTOR_START": ("vector", "[", "]"),
    "LIST_START": ("list", "(", ")"),
    "SET_START": ("set", "#{", "}"),
    "MAP_START": ("map", "{", "}"),
}


class BracketSpan(object):
    """Text span of one container bracket in the source EDN."""

    __slots__ = ("kind", "open_text", "close_text", "start", "end",
                 "open_line", "open_column")

    def __init__(self, kind, open_text, close_text, start, end,
                 open_line, open_column):
        self.kind = kind
        self.open_text = open_text
        self.close_text = close_text
        self.start = start
        self.end = end
        self.open_line = open_line
        self.open_column = open_column

    def to_edn(self):
        return {
            Keyword("bracket/kind"): Keyword("bracket/" + self.kind),
            Keyword("bracket/open"): self.open_text,
            Keyword("bracket/close"): self.close_text,
            Keyword("bracket/offset"): [self.start, self.end],
            Keyword("bracket/line"): self.open_line,
            Keyword("bracket/column"): self.open_column,
        }


class Node(object):
    """One node of the physical tree (a scalar leaf or a container)."""

    __slots__ = ("kind", "physical", "children", "bracket", "tag",
                 "discarded", "map_namespace", "metadata")

    def __init__(self, kind, physical=None, children=None, bracket=None,
                 tag=None, discarded=False, map_namespace=None, metadata=None):
        self.kind = kind
        self.physical = physical
        self.children = children or []
        self.bracket = bracket
        self.tag = tag
        self.discarded = discarded
        self.map_namespace = map_namespace
        self.metadata = metadata or []

    def is_leaf(self):
        return self.physical is not None


class PhysicalInventory(object):
    def __init__(self, text, root, occurrences):
        self.text = text
        self.root = root
        self.occurrences = occurrences

    def all_occurrences(self, include_discarded=False):
        if include_discarded:
            return list(self.occurrences)
        return [occ for occ in self.occurrences if not occ.discarded]

    def bracket_text(self, span):
        return self.text[span.start:span.end]


def _iter_tokens(text):
    lexer = lex(text)
    while True:
        token = lexer.token()
        if token is None:
            return
        # Right after PLY returns a token, the lexer position is the first
        # offset past that token's source text (whitespace is skipped on the
        # next call). This keeps tags ('#stock/flag') and keywords (':x')
        # bracketed at their true span instead of their stripped Python values.
        yield token, lexer.lexpos


class _Parser(object):
    def __init__(self, text):
        self.text = text
        self.tokens = list(_iter_tokens(text))
        self.pos = 0
        self.occ_counter = 0
        self.occurrences = []

    def _peek(self):
        if self.pos >= len(self.tokens):
            return None
        return self.tokens[self.pos][0]

    def _advance(self):
        token, end = self.tokens[self.pos]
        self.pos += 1
        return token, end

    def parse(self):
        nodes = []
        while self._peek() is not None:
            nodes.append(self._parse_node((), (), None, False))
        if len(nodes) == 1:
            return nodes[0]
        return Node("forms", children=nodes)

    def _parse_node(self, path, key_path, tag, discarded):
        token = self._peek()

        if token.type == "DISCARD_TAG":
            self._advance()
            return self._parse_node(path, key_path, None, True)

        if token.type == "CARET":
            self._advance()
            metadata = self._parse_node(
                path + (("metadata", 0),), key_path, None, discarded)
            value = self._parse_node(path, key_path, tag, discarded)
            value.metadata.append(metadata)
            return value

        if token.type == "MAP_NAMESPACE_TAG":
            self._advance()
            node = self._parse_node(path, key_path, tag, discarded)
            node.map_namespace = token.value
            return node

        if token.type == "TAG":
            self._advance()
            return self._parse_node(path, key_path, token.value, discarded)

        if token.type in CONTAINER_KINDS:
            return self._parse_container(path, key_path, tag, discarded)

        return self._parse_scalar(path, key_path, tag, discarded)

    def _parse_scalar(self, path, key_path, tag, discarded):
        token, end = self._advance()
        self.occ_counter += 1
        physical = PhysicalValue(
            occ_no=self.occ_counter,
            value=token.value,
            start=token.lexpos,
            end=end,
            line=token.lineno,
            column=self._column(token),
            path=path,
            bracket=None,
            key_path=key_path,
            tag=tag,
            discarded=discarded,
        )
        self.occurrences.append(physical)
        return Node("scalar", physical=physical, tag=tag, discarded=discarded)

    def _parse_container(self, path, key_path, tag, discarded):
        open_token, _open_end = self._advance()
        kind, open_text, close_text = CONTAINER_KINDS[open_token.type]
        span = BracketSpan(
            kind=kind,
            open_text=open_text,
            close_text=close_text,
            start=open_token.lexpos,
            end=-1,
            open_line=open_token.lineno,
            open_column=self._column(open_token),
        )
        children = []
        index = 0
        pair_slot = "key"
        while True:
            token = self._peek()
            if token is None:
                raise ValueError("unterminated {} bracket at offset {}".format(
                    kind, open_token.lexpos))
            if token.type == "MAP_OR_SET_END" or token.type in (
                    "VECTOR_END", "LIST_END"):
                _end_token, span.end = self._advance()
                break

            if kind == "map":
                step = ("map-pair", index, pair_slot)
                child = self._parse_node(
                    path + (step,),
                    key_path if pair_slot == "key"
                    else key_path + (self._map_key_name(children, index),),
                    None, discarded)
                children.append((step, child))
                if pair_slot == "key":
                    pair_slot = "value"
                else:
                    pair_slot = "key"
                    index += 1
            else:
                step = (kind + "-index", index)
                child = self._parse_node(
                    path + (step,), key_path, None, discarded)
                children.append((step, child))
                index += 1

        return Node(kind, children=children, bracket=span, tag=tag,
                    discarded=discarded)

    @staticmethod
    def _map_key_name(children, pair_index):
        key_step = ("map-pair", pair_index, "key")
        for step, child in children:
            if step == key_step and child.is_leaf():
                value = child.physical.value
                if isinstance(value, Keyword):
                    return value.name
                return str(value)
        return "pair-{}".format(pair_index)

    def _column(self, token):
        line_start = self.text.rfind("\n", 0, token.lexpos) + 1
        return token.lexpos - line_start + 1


def read_inventory(text):
    """Parse EDN text into a :class:`PhysicalInventory`."""
    parser = _Parser(text)
    root = parser.parse()
    _attach_brackets(root, None)
    return PhysicalInventory(text, root, parser.occurrences)


def _attach_brackets(node, span):
    if node.is_leaf():
        node.physical.bracket = span
        return
    current_span = node.bracket or span
    for _step, child in node.children:
        _attach_brackets(child, current_span)
    for meta in node.metadata:
        _attach_brackets(meta, span)
