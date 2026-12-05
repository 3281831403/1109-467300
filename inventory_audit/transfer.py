# -*- coding: utf-8 -*-
"""Export manifests and the jia -> yi volume transfer.

A parent structure may leave station jia only when its layer appears on an
export manifest (准出单). The transfer never invents members:

* strict member groups that already have genuine duplicates at jia cannot
  follow to yi without an explicit basis, so they stay on jia's retained
  ledger;
* other original values of the same layer that are not on the manifest do not
  move either, and the volume-side ledger keeps only the identities needed to
  explain formally visible collisions (distinct strict identities Python would
  merge into one bucket);
* an equivalence declaration added at the second intake carries its own scope
  and therefore acts only on the layer named in that intake.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

from .edn_format_compat import Keyword
from .stations import (
    Materializer, python_bucket_key,
)


class ExportItem(object):
    """One approved parent layer on an export manifest."""

    __slots__ = ("key_path", "intake", "note")

    def __init__(self, key_path, intake, note=""):
        self.key_path = tuple(key_path)
        self.intake = intake
        self.note = note

    def covers(self, key_path):
        return tuple(key_path[:len(self.key_path)]) == self.key_path

    def to_edn(self):
        return {
            Keyword("manifest/layer"): [Keyword(name) for name in self.key_path],
            Keyword("manifest/intake"): self.intake,
            Keyword("manifest/note"): self.note,
        }


class ExportManifest(object):
    def __init__(self, items=()):
        self.items = tuple(items)

    def with_item(self, item):
        return ExportManifest(self.items + (item,))

    def covers(self, key_path):
        return any(item.covers(key_path) for item in self.items)

    def basis_intake(self, key_path):
        for item in self.items:
            if item.covers(key_path):
                return item.intake
        return None

    def to_edn(self):
        return [item.to_edn() for item in self.items]


def _iter_brackets(node_record):
    """Yield every container record below a materialized node."""
    if node_record["kind"] == "scalar":
        return
    record = node_record["record"]
    yield record
    for child in record[Keyword("collection/children")]:
        for item in _iter_brackets(child):
            yield item


def _strict_groups(record):
    if Keyword("set/strict-members") in record:
        return record[Keyword("set/strict-members")], "set"
    if Keyword("map/strict-pairs") in record:
        return record[Keyword("map/strict-pairs")], "map"
    return (), None


def _group_identity(group, kind):
    if kind == "map":
        return group[Keyword("member/key-identity")]
    return group[Keyword("member/identity")]


def _group_occurrences(group, kind):
    if kind == "set":
        return list(group[Keyword("member/occurrences")])
    return list(group[Keyword("member/key-occurrences")])


def _layer_key_path(record):
    """Nearest enclosing map-key chain of a bracket, from its first reading."""
    if record[Keyword("collection/kind")] == Keyword("collection/map"):
        for child in record[Keyword("collection/children")]:
            if child["kind"] == "scalar":
                return tuple(
                    child["record"][Keyword("reading/key-path")])
    for child in record[Keyword("collection/children")]:
        if child["kind"] == "scalar":
            return tuple(child["record"][Keyword("reading/key-path")])
    return ()


class TransferAudit(object):
    """Result of moving manifest-approved layers from jia to yi."""

    def __init__(self, manifest, jia_view, yi_view, intake, export_root=()):
        self.manifest = manifest
        self.jia_view = jia_view
        self.yi_view = yi_view
        self.intake = intake
        self.export_root = tuple(export_root)
        self.transferred = []
        self.retained_duplicates = []
        self.side_ledger = []
        self._run()

    def _run(self):
        jia_brackets = list(_iter_brackets(self.jia_view))
        yi_brackets = list(_iter_brackets(self.yi_view))
        for jia_record, yi_record in zip(jia_brackets, yi_brackets):
            layer_key_path = _layer_key_path(jia_record)
            if self.export_root and \
                    layer_key_path[:len(self.export_root)] != self.export_root:
                continue
            self._audit_bracket(jia_record, yi_record, layer_key_path)

    def _audit_bracket(self, jia_record, yi_record, layer_key_path):
        groups, kind = _strict_groups(jia_record)
        if not kind:
            return
        covered = self.manifest.covers(layer_key_path)
        moved = []

        for group in groups:
            identity = _group_identity(group, kind)
            multiplicity = group[Keyword("member/multiplicity")]
            if multiplicity > 1:
                self.retained_duplicates.append({
                    Keyword("transfer/layer"):
                        [Keyword(n) for n in layer_key_path],
                    Keyword("transfer/bracket"):
                        jia_record[Keyword("collection/bracket")],
                    Keyword("transfer/jia-identity"): identity,
                    Keyword("transfer/jia-multiplicity"): multiplicity,
                    Keyword("transfer/occurrences"):
                        _group_occurrences(group, kind),
                    Keyword("transfer/decision"):
                        Keyword("transfer/retained-at-jia"),
                    Keyword("transfer/reason"):
                        "on-manifest-true-duplicate-without-basis" if covered
                        else "not-on-manifest-true-duplicate",
                })
                continue
            if covered:
                moved.append({
                    Keyword("transfer/jia-identity"): identity,
                    Keyword("transfer/yi-identity"):
                        self._yi_identity(
                            yi_record,
                            _group_occurrences(group, kind), kind),
                    Keyword("transfer/occurrences"):
                        _group_occurrences(group, kind),
                    Keyword("transfer/decision"): Keyword("transfer/moved"),
                })

        if moved:
            self.transferred.append({
                Keyword("transfer/bracket"):
                    jia_record[Keyword("collection/bracket")],
                Keyword("transfer/layer"):
                    [Keyword(n) for n in layer_key_path],
                Keyword("transfer/manifest-intake"):
                    self.manifest.basis_intake(layer_key_path),
                Keyword("transfer/moved-members"): moved,
            })

        if not covered:
            self._build_side_ledger(jia_record, kind, groups, layer_key_path)

    def _yi_identity(self, yi_record, occurrences, kind):
        """Identity the same physical occurrence(s) carry under yi's rules."""
        wanted = set(occurrences)
        groups, _ = _strict_groups(yi_record)
        for group in groups:
            group_occs = set(_group_occurrences(group, kind))
            if group_occs & wanted:
                return _group_identity(group, kind)
        return Keyword("transfer/no-yi-counterpart")

    def _build_side_ledger(self, jia_record, kind, groups, layer_key_path):
        """Keep only non-exported identities needed for visible collisions."""
        buckets = {}
        for group in groups:
            identity = _group_identity(group, kind)
            buckets.setdefault(python_bucket_key(identity), []).append(identity)

        for bucket, identities in buckets.items():
            if len(identities) <= 1:
                continue
            for identity in identities:
                self.side_ledger.append({
                    Keyword("ledger/layer"):
                        [Keyword(n) for n in layer_key_path],
                    Keyword("ledger/bracket"):
                        jia_record[Keyword("collection/bracket")],
                    Keyword("ledger/identity"): identity,
                    Keyword("ledger/collision-bucket"): list(bucket),
                    Keyword("ledger/reason"):
                        "formally-visible-python-equality-collision",
                })

    def report(self):
        return {
            Keyword("transfer/intake"): self.intake,
            Keyword("transfer/export-root"):
                [Keyword(n) for n in self.export_root],
            Keyword("transfer/manifest"): self.manifest.to_edn(),
            Keyword("transfer/moved"): self.transferred,
            Keyword("transfer/retained-duplicates"): self.retained_duplicates,
            Keyword("transfer/side-ledger"): self.side_ledger,
        }


def transfer_volume(inventory, jia_book, yi_book, manifest, intake,
                    export_root=()):
    """Materialize both stations and audit the approved jia -> yi transfer."""
    jia_view = Materializer(inventory, "jia", jia_book, intake).build()
    yi_view = Materializer(inventory, "yi", yi_book, intake).build()
    return TransferAudit(manifest, jia_view, yi_view, intake, export_root)
