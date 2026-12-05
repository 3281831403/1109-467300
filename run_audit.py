# -*- coding: utf-8 -*-
"""Run the two-station physical inventory audit on the old bibliography.

The scenario, in order:

* intake 1: tag ``#stock/flag`` is declared equivalent to the literal ``1`` at
  station jia, and to code-table value ``:code/flag-007`` at station yi;
* the export manifest approves only the single-tag parent layer for the
  jia -> yi move;
* intake 2: one new equivalence declaration for ``#stock/mark`` is added,
  scoped to the ``stacks/intake-two`` layer only.

All reports are written as plain EDN; accompanying identity notes live inside
the same files under ``identity/*`` and ``reading/*`` keys.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os

from inventory_audit import (
    JIA, YI, EquivalenceRule, RuleBook, ExportItem, ExportManifest,
    read_inventory, materialize, plain_python_view, transfer_volume,
    review_view, roundtrip_review, locate_bracket, dumps_report,
)
from edn_format import Keyword

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
OUTPUT = os.path.join(FIXTURES, "output")

SOURCE = os.path.join(FIXTURES, "old_bibliography.edn")
TAG_FLAG = "stock/flag"
TAG_MARK = "stock/mark"

EXPORT_LAYER = ("biblio/stacks", "stacks/export-approved",
                "hold/single-tag-set")
INTAKE_TWO_LAYER = ("biblio/stacks", "stacks/intake-two")


def build_rule_books():
    jia_book_1 = RuleBook([
        EquivalenceRule(TAG_FLAG, JIA, 1, scope=(), intake=1),
    ])
    yi_book_1 = RuleBook([
        EquivalenceRule(TAG_FLAG, YI, Keyword("code/flag-007"),
                        scope=(), intake=1),
    ])

    jia_book_2 = jia_book_1.with_rule(
        EquivalenceRule(TAG_MARK, JIA, 1,
                        scope=INTAKE_TWO_LAYER, intake=2))
    yi_book_2 = yi_book_1.with_rule(
        EquivalenceRule(TAG_MARK, YI, Keyword("code/mark-042"),
                        scope=INTAKE_TWO_LAYER, intake=2))
    return jia_book_1, yi_book_1, jia_book_2, yi_book_2


def write_edn(name, report):
    path = os.path.join(OUTPUT, name)
    with open(path, "w") as handle:
        handle.write(dumps_report(report))
        handle.write("\n")
    return path


def main():
    os.makedirs(OUTPUT, exist_ok=True)
    with open(SOURCE) as handle:
        text = handle.read()
    inventory = read_inventory(text)

    jia_1, yi_1, jia_2, yi_2 = build_rule_books()
    manifest = ExportManifest([
        ExportItem(EXPORT_LAYER, intake=1,
                   note="only parent approved to emit a single tag"),
    ])

    written = []

    # Intake 1: the same physical bibliography, two station readings.
    jia_view_1 = materialize(inventory, JIA, jia_1, intake=1)
    yi_view_1 = materialize(inventory, YI, yi_1, intake=1)
    written.append(write_edn("intake1-jia-view.edn", jia_view_1))
    written.append(write_edn("intake1-yi-view.edn", yi_view_1))

    # Intake 2: views after the scoped declaration is added.
    jia_view_2 = materialize(inventory, JIA, jia_2, intake=2)
    yi_view_2 = materialize(inventory, YI, yi_2, intake=2)
    written.append(write_edn("intake2-jia-view.edn", jia_view_2))
    written.append(write_edn("intake2-yi-view.edn", yi_view_2))

    # Station yi's ordinary reader keeps producing plain Python values.
    # Document-wide rules reach its global tag handlers; layer-scoped rules
    # cannot, because the bundled reader hands a handler only the tagged
    # element and never its bracket path, so out-of-scope tags stay raw there.
    # The strict materialized views apply every scoped rule correctly.
    plain = {
        Keyword("plain/note"):
            "ordinary edn_format reader; global tag rules apply, layer-scoped "
            "rules are kept as raw tagged values because handlers receive no path",
        Keyword("plain/intake1-yi"):
            plain_python_view(text, yi_1, YI, 1, (TAG_FLAG, TAG_MARK)),
        Keyword("plain/intake2-yi"):
            plain_python_view(text, yi_2, YI, 2, (TAG_FLAG, TAG_MARK)),
    }
    written.append(write_edn("yi-plain-python-view.edn", plain))

    transfer = transfer_volume(
        inventory, jia_2, yi_2, manifest, intake=2,
        export_root=("biblio/stacks", "stacks/export-approved"))
    written.append(write_edn("jia-to-yi-transfer.edn", transfer.report()))

    reviews = {
        Keyword("review/jia-intake2"): review_view(jia_view_2, inventory),
        Keyword("review/yi-intake2"): review_view(yi_view_2, inventory),
        Keyword("review/roundtrip-jia"):
            roundtrip_review(jia_view_2, inventory),
        Keyword("review/rules-jia"): jia_2.edn_rules(),
        Keyword("review/rules-yi"): yi_2.edn_rules(),
        Keyword("review/manifest"): manifest.to_edn(),
        Keyword("review/locate-true-one"): [
            locate_bracket(inventory, 8),
            locate_bracket(inventory, 9),
        ],
    }
    written.append(write_edn("bidirectional-review.edn", reviews))

    for path in written:
        print(path)
    return written


if __name__ == "__main__":
    main()
