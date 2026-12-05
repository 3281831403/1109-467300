# -*- coding: utf-8 -*-
"""Bidirectional review with plain EDN and the accompanying identity notes.

Forward direction: source EDN -> physical occurrences, each pinned to a
bracket span. Backward direction: every identity mentioned in a station report
must resolve through its occurrence numbers back to the exact bracket it was
read in. If any item is missing, the review names the occurrence and the
bracket it should have been found in, so nothing can disappear silently.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

from .edn_format_compat import Keyword, dumps
from .stations import strict_key


def _walk(node, visit):
    visit(node)
    if node["kind"] != "scalar":
        for child in node["record"][Keyword("collection/children")]:
            _walk(child, visit)


def collect_occurrences(view):
    """Map occurrence number -> its leaf record inside a materialized view."""
    found = {}

    def visit(node):
        if node["kind"] == "scalar":
            record = node["record"]
            found[record[Keyword("occ")]] = record

    _walk(view, visit)
    return found


def collect_identity_refs(view):
    """Every strict identity the report claims, with its occurrence numbers."""
    refs = []

    def visit(node):
        record = node["record"]
        if node["kind"] == "set":
            for member in record[Keyword("set/strict-members")]:
                refs.append({
                    Keyword("review/where"): "set",
                    Keyword("review/identity"): member[Keyword("member/identity")],
                    Keyword("review/occurrences"):
                        list(member[Keyword("member/occurrences")]),
                    Keyword("review/bracket"):
                        record[Keyword("collection/bracket")],
                })
        elif node["kind"] == "map":
            for group in record[Keyword("map/strict-pairs")]:
                refs.append({
                    Keyword("review/where"): "map-key",
                    Keyword("review/identity"):
                        group[Keyword("member/key-identity")],
                    Keyword("review/occurrences"):
                        list(group[Keyword("member/key-occurrences")]),
                    Keyword("review/bracket"):
                        record[Keyword("collection/bracket")],
                })

    _walk(view, visit)
    return refs


def review_view(view, inventory):
    """Check that every physical reading and every reported identity trace back.

    Two directions are checked:

    * every physical occurrence (including discarded ones) must have exactly
      one leaf in the materialized view;
    * every strict identity the report claims must match the effective
      identity of each occurrence it cites.
    """
    physical = {occ.occ_no: occ
                for occ in inventory.all_occurrences(include_discarded=True)}
    leaves = collect_occurrences(view)
    findings = []

    if set(physical) != set(leaves):
        for occ_no in sorted(set(physical) - set(leaves)):
            findings.append({
                Keyword("review/result"): Keyword("review/missing-occurrence"),
                Keyword("review/occ"): occ_no,
                Keyword("review/expected-bracket"):
                    physical[occ_no].bracket.to_edn()
                    if physical[occ_no].bracket else None,
            })
        for occ_no in sorted(set(leaves) - set(physical)):
            findings.append({
                Keyword("review/result"): Keyword("review/phantom-occurrence"),
                Keyword("review/occ"): occ_no,
            })

    for ref in collect_identity_refs(view):
        for occ_no in ref[Keyword("review/occurrences")]:
            leaf = leaves.get(occ_no)
            if leaf is None:
                findings.append({
                    Keyword("review/result"): Keyword("review/unlinked-occurrence"),
                    Keyword("review/occ"): occ_no,
                })
                continue
            if strict_key(leaf[Keyword("reading/effective")]) != \
                    strict_key(ref[Keyword("review/identity")]):
                findings.append({
                    Keyword("review/result"): Keyword("review/identity-mismatch"),
                    Keyword("review/occ"): occ_no,
                    Keyword("review/reported"):
                        ref[Keyword("review/identity")],
                    Keyword("review/found"):
                        leaf[Keyword("reading/effective")],
                })

    return {
        Keyword("review/ok"): not findings,
        Keyword("review/physical-count"): len(physical),
        Keyword("review/live-count"): len(inventory.all_occurrences()),
        Keyword("review/discarded-count"):
            len(physical) - len(inventory.all_occurrences()),
        Keyword("review/leaf-count"): len(leaves),
        Keyword("review/findings"): findings,
    }


def locate_bracket(inventory, occ_no):
    """Return the source bracket text an occurrence was physically read in."""
    for occ in inventory.all_occurrences(include_discarded=True):
        if occ.occ_no == occ_no:
            if occ.bracket is None:
                return None
            return {
                Keyword("locate/occ"): occ_no,
                Keyword("locate/line"): occ.line,
                Keyword("locate/column"): occ.column,
                Keyword("locate/offset"): [occ.start, occ.end],
                Keyword("locate/bracket"): occ.bracket.to_edn(),
                Keyword("locate/bracket-text"):
                    inventory.text[occ.bracket.start:occ.bracket.end],
            }
    return None


def _span_offsets(span):
    if hasattr(span, "start"):
        return span.start, span.end
    start, end = span[Keyword("bracket/offset")]
    return start, end


def rebuild_bracket_edn(inventory, span):
    """Cut the exact original bracket text out of the source EDN again."""
    start, end = _span_offsets(span)
    return inventory.text[start:end]


def roundtrip_review(view, inventory):
    """Re-dump every reported bracket and re-read it physically for comparison.

    The rebuilt text is plain EDN; the accompanying identity notes are what
    let the re-reading assign strict identities instead of Python-collapsed
    ones.
    """
    checks = []

    def visit(node):
        if node["kind"] == "scalar":
            return
        record = node["record"]
        span = record[Keyword("collection/bracket")]
        original = rebuild_bracket_edn(inventory, span)
        from .physical import read_inventory
        reread = read_inventory(original)
        span_start, span_end = _span_offsets(span)
        before = sorted(occ.occ_no for occ in
                        _bracket_occurrences(inventory, span_start, span_end))
        after = sorted(occ.occ_no for occ in
                       reread.all_occurrences(include_discarded=True))
        checks.append({
            Keyword("roundtrip/bracket"): span,
            Keyword("roundtrip/edn"): original,
            Keyword("roundtrip/same-physical-count"): len(before) == len(after),
        })

    _walk(view, visit)
    return {
        Keyword("roundtrip/ok"):
            all(item[Keyword("roundtrip/same-physical-count")] for item in checks),
        Keyword("roundtrip/checks"): checks,
    }


def _bracket_occurrences(inventory, span_start, span_end):
    """Every physical reading located inside the bracket's offset range.

    This counts nested readings too: an outer map owns all occurrences inside
    its span, not only those whose innermost bracket is the map itself.
    """
    for occ in inventory.all_occurrences(include_discarded=True):
        if span_start <= occ.start and occ.end <= span_end:
            yield occ


def dumps_report(report):
    """Serialize a report as plain EDN text."""
    return dumps(report, indent=2, keyword_keys=False, sort_sets=False)
