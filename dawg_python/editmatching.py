# -*- coding: utf-8 -*-
"""
Weighted edit-distance matching over a read-only DAWG.

:meth:`DAWG.similar_keys` only supports fixed single-character
substitutions.  This module goes further: it finds the dictionary
entries reachable from a query with the minimum total edit cost, where
the cost of inserting, deleting or replacing a *Unicode character* is
taken from an :class:`EditCostTable`.

The search runs in two phases, both keyed by DAWG node index so the
full key list is never enumerated:

1. a forward dynamic program computes the minimum cost of every
   ``(node, query_position)`` state and the best terminal cost;
2. a memoized backward trace follows only cheapest transitions and
   enumerates every distinct cheapest word.  Because words are the
   enumeration keys (not nodes), two words that converge on a shared
   minimized tail or terminal node are both reported.

An approved prefix can be frozen: the DP starts at the prefix node and
no edit is allowed to touch the prefix.
"""
from __future__ import absolute_import, unicode_literals

from collections import deque

from .compat import text_type, unichr


MATCH = "match"
INSERT = "insert"
DELETE = "delete"
REPLACE = "replace"

_KIND_RANK = {MATCH: 0, INSERT: 1, DELETE: 2, REPLACE: 3}


class EditOp(object):
    """
    A single edit operating on one Unicode character.

    ``old`` is the query character consumed by the operation (or
    ``None``); ``new`` is the dictionary character produced (or
    ``None``).  A match has equal ``old`` and ``new`` characters and
    zero cost.
    """
    __slots__ = ("kind", "old", "new", "cost")

    def __init__(self, kind, old, new, cost):
        self.kind = kind
        self.old = old
        self.new = new
        self.cost = cost

    @classmethod
    def match(cls, char):
        return cls(MATCH, char, char, 0)

    @classmethod
    def insert(cls, char, cost):
        return cls(INSERT, None, char, cost)

    @classmethod
    def delete(cls, char, cost):
        return cls(DELETE, char, None, cost)

    @classmethod
    def replace(cls, old, new, cost):
        return cls(REPLACE, old, new, cost)

    def _key(self):
        return (
            _KIND_RANK[self.kind],
            self.old if self.old is not None else "",
            self.new if self.new is not None else "",
            self.cost,
        )

    def __eq__(self, other):
        if not isinstance(other, EditOp):
            return NotImplemented
        return self._key() == other._key()

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __repr__(self):
        return "EditOp(%r, %r, %r, %r)" % (
            self.kind, self.old, self.new, self.cost)


class Match(object):
    """
    A dictionary word reached at the minimum total cost.

    ``ops`` is one stable, minimum-cost edit sequence for the word;
    there may be other equally cheap sequences, but a single evidence
    sequence is kept deterministically for each word.
    """
    __slots__ = ("word", "cost", "ops")

    def __init__(self, word, cost, ops):
        self.word = word
        self.cost = cost
        self.ops = ops

    def __eq__(self, other):
        if not isinstance(other, Match):
            return NotImplemented
        return (self.word, self.cost, self.ops) == (
            other.word, self.cost, other.ops)

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __repr__(self):
        return "Match(%r, %r, %r)" % (self.word, self.cost, self.ops)


class EditCostTable(object):
    """
    Per-character edit costs.

    Insert and delete costs are keyed by a single Unicode character;
    substitution costs are keyed by an ``(old, new)`` pair.  Costs may
    be integers or floats but must be non-negative.  A substitution
    without an explicit entry costs ``delete(old) + insert(new)``.
    """
    def __init__(self, insert=1, delete=1, substitute=None):
        self._default_insert = self._check_cost(insert)
        self._default_delete = self._check_cost(delete)
        self._default_substitute = (
            None if substitute is None else self._check_cost(substitute))
        self._insert = {}
        self._delete = {}
        self._substitute = {}

    @staticmethod
    def _check_char(char):
        if not isinstance(char, text_type) or len(char) != 1:
            raise ValueError(
                "Costs must be keyed by single-char unicode strings.")

    @staticmethod
    def _check_cost(cost):
        if cost < 0:
            raise ValueError("Edit costs must be non-negative.")
        return cost

    def set_insert_cost(self, char, cost):
        self._check_char(char)
        self._insert[char] = self._check_cost(cost)
        return self

    def set_delete_cost(self, char, cost):
        self._check_char(char)
        self._delete[char] = self._check_cost(cost)
        return self

    def set_substitute_cost(self, old, new, cost):
        self._check_char(old)
        self._check_char(new)
        self._substitute[(old, new)] = self._check_cost(cost)
        return self

    def insert_cost(self, char):
        return self._insert.get(char, self._default_insert)

    def delete_cost(self, char):
        return self._delete.get(char, self._default_delete)

    def substitute_cost(self, old, new):
        if old == new:
            return 0
        explicit = self._substitute.get((old, new))
        if explicit is not None:
            return explicit
        if self._default_substitute is not None:
            return self._default_substitute
        return self.delete_cost(old) + self.insert_cost(new)


def _is_lead_byte(label):
    return label < 0x80 or label >= 0xC0


def _utf8_sequence_length(lead):
    if lead < 0x80:
        return 1
    if lead < 0xE0:
        return 2
    if lead < 0xF0:
        return 3
    return 4


def _ops_key(ops):
    return [op._key() for op in ops]


class EditMatcher(object):
    """
    Weighted Levenshtein search walked over a DAWG.

    A state is ``(dawg_node, query_position)``.  Match and replace
    transitions consume one query character and one outgoing DAWG
    character, an insert consumes one DAWG character without touching
    the query, and a delete consumes one query character without moving
    in the DAWG.  Every transition moves strictly forward in the
    acyclic graph, so the search always terminates.
    """
    def __init__(self, dawg, query, costs, start_index,
                 max_edits=None, skip_labels=()):
        self.dawg = dawg
        self.dct = dawg.dct
        self.guide = getattr(dawg, "guide", None)
        self.terminal = dawg._has_value
        self.query = query
        self.costs = costs
        self.start_index = start_index
        self.max_edits = max_edits
        self._skip_labels = set(skip_labels)

    def _labels(self, node):
        if self.guide is not None and self.guide.size():
            label = self.guide.child(node)
            while label:
                if label not in self._skip_labels:
                    yield label
                child = self.dct.follow_char(label, node)
                label = self.guide.sibling(child)
        else:
            for label in range(256):
                if label in self._skip_labels:
                    continue
                if self.dct.follow_char(label, node) is not None:
                    yield label

    def _continuation_labels(self, node):
        if self.guide is not None and self.guide.size():
            label = self.guide.child(node)
            while label:
                if 0x80 <= label < 0xC0 and label not in self._skip_labels:
                    yield label
                child = self.dct.follow_char(label, node)
                label = self.guide.sibling(child)
        else:
            for label in range(0x80, 0xC0):
                if label in self._skip_labels:
                    continue
                if self.dct.follow_char(label, node) is not None:
                    yield label

    def _continuation_sequences(self, node, depth, raw):
        if depth == 0:
            yield bytes(raw), node
            return
        for label in self._continuation_labels(node):
            child = self.dct.follow_char(label, node)
            raw.append(label)
            for result in self._continuation_sequences(
                    child, depth - 1, raw):
                yield result
            raw.pop()

    def _char_edges(self, node):
        """
        Outgoing edges grouped back into Unicode characters.

        DAWG labels are UTF-8 bytes and a lead byte may fan out into
        several continuation sequences (e.g. Cyrillic ``D0 81`` and
        ``D0 95``); each complete sequence is one code point, never one
        byte.
        """
        for lead in self._labels(node):
            if not _is_lead_byte(lead):
                continue
            child = self.dct.follow_char(lead, node)
            remaining = _utf8_sequence_length(lead) - 1
            if remaining == 0:
                yield unichr(lead), child
                continue
            for raw, end in self._continuation_sequences(
                    child, remaining, bytearray([lead])):
                yield raw.decode("utf8"), end

    def _forward(self):
        """Minimum cost of every reachable state and best terminal cost."""
        query = self.query
        costs = self.costs
        size = len(query)
        start = (self.start_index, 0)

        best = {start: 0}
        queue = deque([start])
        best_terminal_cost = None

        while queue:
            node, pos = queue.popleft()
            cost = best[(node, pos)]

            if best_terminal_cost is not None and cost > best_terminal_cost:
                continue

            if pos == size and self.terminal(node):
                if best_terminal_cost is None or cost < best_terminal_cost:
                    best_terminal_cost = cost

            def relax(next_state, next_cost):
                if self.max_edits is not None and next_cost > self.max_edits:
                    return
                current = best.get(next_state)
                if current is None or next_cost < current:
                    best[next_state] = next_cost
                    queue.append(next_state)

            if pos < size:
                query_char = query[pos]
                relax((node, pos + 1),
                      cost + costs.delete_cost(query_char))

            for dict_char, child in self._char_edges(node):
                relax((child, pos),
                      cost + costs.insert_cost(dict_char))

                if pos < size:
                    query_char = query[pos]
                    if query_char == dict_char:
                        relax((child, pos + 1), cost)
                    else:
                        relax(
                            (child, pos + 1),
                            cost + costs.substitute_cost(
                                query_char, dict_char))

        return best, best_terminal_cost

    def _trace(self, best, terminal_cost):
        """
        All cheapest words with one stable op sequence each.

        Returns a ``{word: ops}`` dict.  Memoization is per state, but
        words are the dedup keys, so distinct words sharing a tail node
        are both kept and a word reachable by several op sequences gets
        a single deterministic evidence sequence.
        """
        query = self.query
        costs = self.costs
        size = len(query)
        memo = {}

        def keep(store, word, ops):
            previous = store.get(word)
            if previous is None or _ops_key(ops) < _ops_key(previous):
                store[word] = ops

        def completions(node, pos):
            state = (node, pos)
            if state in memo:
                return memo[state]

            store = {}
            state_cost = best[state]

            if (pos == size and self.terminal(node)
                    and state_cost == terminal_cost):
                store[""] = ()

            def extend(next_state, op, prefix_char=""):
                if best.get(next_state) != state_cost + op.cost:
                    return
                for suffix, suffix_ops in completions(*next_state):
                    keep(store, prefix_char + suffix, (op,) + suffix_ops)

            if pos < size:
                query_char = query[pos]
                delete_cost = costs.delete_cost(query_char)
                extend((node, pos + 1),
                       EditOp.delete(query_char, delete_cost))

            for dict_char, child in self._char_edges(node):
                extend((child, pos),
                       EditOp.insert(dict_char,
                                     costs.insert_cost(dict_char)),
                       dict_char)

                if pos < size:
                    query_char = query[pos]
                    if query_char == dict_char:
                        extend((child, pos + 1),
                               EditOp.match(dict_char), dict_char)
                    else:
                        sub_cost = costs.substitute_cost(
                            query_char, dict_char)
                        extend((child, pos + 1),
                               EditOp.replace(query_char, dict_char,
                                              sub_cost),
                               dict_char)

            memo[state] = list(store.items())
            return memo[state]

        return dict(completions(self.start_index, 0))

    def run(self):
        """Returns ``{word: (cost, ops)}`` for every cheapest word."""
        best, terminal_cost = self._forward()
        if terminal_cost is None:
            return {}
        words = self._trace(best, terminal_cost)
        return dict(
            (word, (terminal_cost, ops)) for word, ops in words.items())


def _run(dawg, query, costs, prefix, max_edits, skip_labels=()):
    if not query.startswith(prefix):
        return {}
    start_index = dawg.dct.follow_bytes(
        prefix.encode("utf8"), dawg.dct.ROOT)
    if start_index is None:
        return {}
    suffix = query[len(prefix):]
    matcher = EditMatcher(
        dawg, suffix, costs, start_index, max_edits, skip_labels)
    return matcher.run()


def best_matches(dawg, query, costs, prefix="", max_edits=None):
    """
    Minimum-cost dictionary matches for ``query``.

    Returns a list of :class:`Match`, one per distinct dictionary word
    reachable at the shared minimum cost, sorted by word.  Every edit
    works on Unicode code points; ``prefix`` is frozen and excluded
    from editing.
    """
    words = _run(dawg, query, costs, prefix, max_edits)
    matches = [
        Match(prefix + word, cost, ops)
        for word, (cost, ops) in words.items()
    ]
    matches.sort(key=lambda match: (match.word, match.cost))
    return matches


def best_match_items(dawg, query, costs, prefix="", max_edits=None):
    """
    Like :func:`best_matches` but attaches every payload stored for the
    matched word (archive numbers), using the DAWG payload separator.
    """
    separator = dawg._payload_separator
    words = _run(
        dawg, query, costs, prefix, max_edits,
        skip_labels=(ord(separator),))
    results = []
    for word, (cost, ops) in words.items():
        full_word = prefix + word
        terminal_node = dawg.dct.follow_bytes(
            full_word.encode("utf8"), dawg.dct.ROOT)
        payload_node = dawg.dct.follow_bytes(separator, terminal_node)
        payloads = dawg._value_for_index(payload_node) if payload_node else []
        results.append((Match(full_word, cost, ops), payloads))
    results.sort(key=lambda item: (item[0].word, item[0].cost))
    return results
