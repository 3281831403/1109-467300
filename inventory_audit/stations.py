# -*- coding: utf-8 -*-
"""Station rule books and the materialization of physical inventories.

Two procurement stations read the same old bibliography:

* station ``jia`` (甲库) requires a strict reading where EDN ``true`` and the
  integer ``1`` stay two different members, even though Python equates them;
* station ``yi`` (乙库) keeps accepting the ordinary Python values produced by
  the bundled EDN reader, including every collapse that reader performs.

The rule book is pure data: an equivalence declaration only names a tag, the
station it belongs to, the bracket scope it may act on and the intake at which
it was declared. No rule mutates the reader's global tag table; the small
handler snapshot used for station ``yi``'s plain-Python reading is always
restored afterwards.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

from contextlib import contextmanager

from . import edn_format_compat as edn
from .edn_format_compat import Keyword
from .values import value_kind, RawTagged

JIA = "jia"
YI = "yi"


def identity_of(value, tag=None, inner=None):
    """EDN-safe strict identity record of one reading."""
    if tag is not None:
        return {
            Keyword("identity/kind"): "tagged",
            Keyword("identity/tag"): tag,
            Keyword("identity/inner"): identity_of(inner),
        }
    return {
        Keyword("identity/kind"): value_kind(value),
        Keyword("identity/value"): value,
    }


def strict_key(identity):
    """Hashable strict key; the kind prefix separates ``true`` from ``1``."""
    if identity[Keyword("identity/kind")] == "tagged":
        return ("tagged", identity[Keyword("identity/tag")],
                strict_key(identity[Keyword("identity/inner")]))
    return (identity[Keyword("identity/kind")],
            identity[Keyword("identity/value")])


def python_bucket_key(identity):
    """Key under Python equality; ``True`` and ``1`` land in one bucket."""
    if identity[Keyword("identity/kind")] == "tagged":
        return ("tagged", identity[Keyword("identity/tag")],
                python_bucket_key(identity[Keyword("identity/inner")]))
    return ("value", identity[Keyword("identity/value")])


class RuleBook(object):
    """Ordered collection of side-effect-free :class:`EquivalenceRule`."""

    def __init__(self, rules=()):
        self._rules = tuple(rules)

    def with_rule(self, rule):
        return RuleBook(self._rules + (rule,))

    def rules_for(self, station, intake):
        return tuple(r for r in self._rules
                     if r.station == station and r.intake <= intake)

    def tag_names(self):
        return tuple(sorted({r.tag_name for r in self._rules}))

    def resolve(self, station, tag_name, key_path, intake):
        """Replacement value of the in-scope rule, else ``None``."""
        for rule in self._rules:
            if (rule.station == station and rule.tag_name == tag_name
                    and rule.intake <= intake and rule.applies_to(key_path)):
                return rule.replacement
        return None

    def document_rule(self, station, tag_name, intake):
        """Replacement of a document-wide (empty-scope) rule, else ``None``."""
        for rule in self.rules_for(station, intake):
            if rule.tag_name == tag_name and not rule.scope:
                return rule.replacement
        return None

    def edn_rules(self):
        return [rule.to_edn() for rule in self._rules]


@contextmanager
def python_reader_handlers(rule_book, station, intake, tag_names):
    """Temporarily install plain-Python tag handlers, then restore the table.

    Station ``yi`` reads through the ordinary library reader. A tag with a
    station rule resolves to its declared plain value; a tag without one is
    kept as :class:`RawTagged` instead of being guessed at or dropped. The
    global serializer table is saved on entry and restored on exit, so the
    snapshot cannot leak into any other reading.
    """
    from edn_format import edn_parse

    saved = dict(edn_parse._serializers)
    try:
        for tag_name in tag_names:
            replacement = rule_book.document_rule(station, tag_name, intake)
            if replacement is None:
                edn_parse._serializers[tag_name] = (
                    lambda element, _tag=tag_name: RawTagged(_tag, element))
            else:
                edn_parse._serializers[tag_name] = (
                    lambda element, _value=replacement: _value)
        yield
    finally:
        edn_parse._serializers.clear()
        edn_parse._serializers.update(saved)


def plain_python_view(text, rule_book, station, intake, tag_names):
    """What the ordinary reader hands back at the given station."""
    with python_reader_handlers(rule_book, station, intake, tag_names):
        return edn.loads(text)


def _tagged_python_value(identity):
    if identity[Keyword("identity/kind")] != "tagged":
        return identity[Keyword("identity/value")]
    inner = identity[Keyword("identity/inner")]
    return RawTagged(identity[Keyword("identity/tag")],
                     inner[Keyword("identity/value")])


class Materializer(object):
    """Walks the physical tree and builds strict collection records.

    The output never uses ``frozenset``/``dict`` for member identity, so no
    physical occurrence can collapse while materializing. A separate
    ``python-projection`` field shows what the ordinary reader would leave.
    """

    def __init__(self, inventory, station, rule_book, intake):
        self.inventory = inventory
        self.station = station
        self.rule_book = rule_book
        self.intake = intake

    def build(self):
        return self._node(self.inventory.root, ())

    def _resolve_leaf(self, physical):
        if physical.tag is None:
            effective = identity_of(physical.value)
            source = Keyword("resolve/literal")
            raw = identity_of(physical.value)
        else:
            raw = identity_of(physical.value, tag=physical.tag)
            replacement = self.rule_book.resolve(
                self.station, physical.tag, physical.key_path, self.intake)
            if replacement is None:
                effective = raw
                source = Keyword("resolve/raw-tagged")
            else:
                effective = identity_of(replacement)
                source = Keyword("resolve/rule")
        return {
            Keyword("occ"): physical.occ_no,
            Keyword("reading/raw"): raw,
            Keyword("reading/effective"): effective,
            Keyword("reading/resolved-by"): source,
            Keyword("reading/path"): self._path_edn(physical.path),
            Keyword("reading/key-path"): list(physical.key_path),
            Keyword("reading/bracket"):
                physical.bracket.to_edn() if physical.bracket else None,
            Keyword("reading/discarded"): physical.discarded,
        }

    def _node(self, node, path):
        if node.is_leaf():
            return {"kind": "scalar", "record": self._resolve_leaf(node.physical)}

        child_records = [self._node(child, path + (step,))
                         for step, child in node.children]
        record = {
            Keyword("collection/kind"): Keyword("collection/" + node.kind),
            Keyword("collection/bracket"): node.bracket.to_edn(),
            Keyword("collection/path"): self._path_edn(path),
            Keyword("collection/tag"): node.tag,
            Keyword("collection/discarded"): node.discarded,
            Keyword("collection/children"): child_records,
        }
        if node.kind == "set":
            self._fill_set(record, node, child_records)
        elif node.kind == "map":
            self._fill_map(record, node, child_records)
        else:
            record[Keyword("collection/python-projection")] = [
                self._project(child) for child in child_records]
        return {"kind": node.kind, "record": record}

    def _live_scalar_children(self, node):
        return [(step, child) for step, child in node.children
                if child.is_leaf() and not child.discarded]

    def _fill_set(self, record, node, child_records):
        """Build set notes without embedding any leaf record twice.

        The full reading of each member lives once, in ``collection/children``;
        every other field points at it through its occurrence number.
        """
        entries = []
        groups = {}
        for _step, child in self._live_scalar_children(node):
            leaf = self._resolve_leaf(child.physical)
            entries.append(leaf[Keyword("occ")])
            groups.setdefault(strict_key(leaf[Keyword("reading/effective")]),
                              []).append(leaf)

        strict_members = []
        for leaves in groups.values():
            strict_members.append({
                Keyword("member/identity"):
                    self._copy_identity(
                        leaves[0][Keyword("reading/effective")]),
                Keyword("member/occurrences"):
                    [leaf[Keyword("occ")] for leaf in leaves],
                Keyword("member/multiplicity"): len(leaves),
            })

        record[Keyword("set/physical-readings")] = entries
        record[Keyword("set/strict-members")] = strict_members
        record[Keyword("set/collision-groups")] = \
            self._set_collision_groups(groups)
        record[Keyword("set/python-projection")] = \
            self._set_projection(groups)

    def _fill_map(self, record, node, child_records):
        """Build map notes keyed by occurrence numbers, no shared leaf dicts."""
        pairs = []
        groups = {}
        for index in range(0, len(node.children), 2):
            _key_step, key_node = node.children[index]
            value_step, value_node = node.children[index + 1]
            if key_node.discarded:
                # A discarded key carries no pair; its reading stays visible
                # through collection/children and the physical occurrence list.
                continue
            key_leaf = self._resolve_leaf(key_node.physical)
            pair = {
                Keyword("pair/key-occ"): key_leaf[Keyword("occ")],
                Keyword("pair/value-occ"):
                    value_node.physical.occ_no if value_node.is_leaf() else None,
                Keyword("pair/value-bracket"):
                    value_node.bracket.to_edn()
                    if not value_node.is_leaf() else None,
                Keyword("pair/structural-step"): self._path_edn([value_step]),
            }
            pairs.append(pair)
            groups.setdefault(
                strict_key(key_leaf[Keyword("reading/effective")]),
                []).append((key_leaf, pair))

        strict_pairs = [{
            Keyword("member/key-identity"):
                self._copy_identity(
                    group[0][0][Keyword("reading/effective")]),
            Keyword("member/key-occurrences"):
                [leaf[Keyword("occ")] for leaf, _pair in group],
            Keyword("member/pairs"): [pair for _leaf, pair in group],
            Keyword("member/multiplicity"): len(group),
        } for group in groups.values()]

        record[Keyword("map/physical-pairs")] = pairs
        record[Keyword("map/strict-pairs")] = strict_pairs
        record[Keyword("map/key-collision-groups")] = \
            self._map_collision_groups(groups)
        record[Keyword("map/python-projection")] = \
            self._map_projection(node, child_records)

    @staticmethod
    def _copy_identity(identity):
        """Fresh small dict so reports never share identity objects."""
        if identity[Keyword("identity/kind")] == "tagged":
            return {
                Keyword("identity/kind"): "tagged",
                Keyword("identity/tag"): identity[Keyword("identity/tag")],
                Keyword("identity/inner"):
                    Materializer._copy_identity(identity[Keyword("identity/inner")]),
            }
        return {
            Keyword("identity/kind"): identity[Keyword("identity/kind")],
            Keyword("identity/value"): identity[Keyword("identity/value")],
        }

    def _project(self, child):
        """Plain Python value of a materialized child node."""
        if child["kind"] == "scalar":
            return _tagged_python_value(
                child["record"][Keyword("reading/effective")])
        record = child["record"]
        if child["kind"] == "set":
            return record[Keyword("set/python-projection")]
        if child["kind"] == "map":
            return record[Keyword("map/python-projection")]
        return record[Keyword("collection/python-projection")]

    def _set_collision_groups(self, groups):
        buckets = {}
        for leaves in groups.values():
            identity = leaves[0][Keyword("reading/effective")]
            buckets.setdefault(python_bucket_key(identity), []).append(leaves)
        return [{
            Keyword("collision/identities"):
                [self._copy_identity(leaves[0][Keyword("reading/effective")])
                 for leaves in bucket_leaves],
            Keyword("collision/occurrences"):
                [leaf[Keyword("occ")]
                 for leaves in bucket_leaves for leaf in leaves],
        } for bucket_leaves in buckets.values()
            if len(bucket_leaves) > 1]

    def _map_collision_groups(self, groups):
        buckets = {}
        for group in groups.values():
            identity = group[0][0][Keyword("reading/effective")]
            buckets.setdefault(python_bucket_key(identity), []).append(group)
        return [{
            Keyword("collision/identities"):
                [self._copy_identity(
                    grp[0][0][Keyword("reading/effective")])
                 for grp in bucket_groups],
            Keyword("collision/key-occurrences"):
                [leaf[Keyword("occ")]
                 for grp in bucket_groups for leaf, _pair in grp],
        } for bucket_groups in buckets.values()
            if len(bucket_groups) > 1]

    @staticmethod
    def _set_projection(groups):
        surviving = []
        seen = set()
        for leaves in groups.values():
            identity = leaves[0][Keyword("reading/effective")]
            bucket = python_bucket_key(identity)
            if bucket not in seen:
                seen.add(bucket)
                surviving.append(_tagged_python_value(identity))
        return frozenset(surviving)

    def _map_projection(self, node, child_records):
        projection = {}
        for index in range(0, len(node.children), 2):
            key_node = node.children[index][1]
            if key_node.discarded:
                continue
            key_leaf = self._resolve_leaf(key_node.physical)
            projection[_tagged_python_value(
                key_leaf[Keyword("reading/effective")])] = \
                self._project(child_records[index + 1])
        return projection

    @staticmethod
    def _path_edn(path):
        from .values import path_to_edn
        return path_to_edn(path)


def materialize(inventory, station, rule_book, intake):
    """Strict material collection report of one station at one intake."""
    return Materializer(inventory, station, rule_book, intake).build()
