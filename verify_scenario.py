# -*- coding: utf-8 -*-
"""Assertion checks for every requirement stated in the audit scenario."""
from __future__ import absolute_import, division, print_function, unicode_literals

import collections.abc as collections_abc

from edn_format import Keyword as K
from inventory_audit import (
    JIA, YI, EquivalenceRule, RuleBook, ExportItem, ExportManifest,
    read_inventory, materialize, plain_python_view, transfer_volume,
    review_view, roundtrip_review, locate_bracket, identity_of,
)

TEXT = open("fixtures/old_bibliography.edn").read()
TAG_FLAG, TAG_MARK = "stock/flag", "stock/mark"
EXPORT_LAYER = ("biblio/stacks", "stacks/export-approved",
                "hold/single-tag-set")
INTAKE_TWO = ("biblio/stacks", "stacks/intake-two")

results = []


def check(name, condition, detail=""):
    results.append((name, bool(condition), detail))
    print(("PASS" if condition else "FAIL"), name, detail)


def find_set(view, layer_keyword):
    sets = []

    def walk(node):
        if node["kind"] == "set":
            sets.append(node["record"])
        if node["kind"] != "scalar":
            for child in node["record"][K("collection/children")]:
                walk(child)
    walk(view)
    target = layer_keyword.name
    for record in sets:
        paths = [c["record"].get(K("reading/key-path"))
                 for c in record[K("collection/children")]
                 if c["kind"] == "scalar"]
        if any(target in tuple(path) for path in paths):
            return record
    raise AssertionError("set not found: " + target)


def find_map(view, layer_keyword):
    maps = []

    def walk(node):
        if node["kind"] == "map":
            maps.append(node["record"])
        if node["kind"] != "scalar":
            for child in node["record"][K("collection/children")]:
                walk(child)
    walk(view)
    target = layer_keyword.name
    for record in maps:
        paths = [c["record"].get(K("reading/key-path"))
                 for c in record[K("collection/children")]
                 if c["kind"] == "scalar"]
        if any(target in tuple(path) for path in paths):
            return record
    raise AssertionError("map not found: " + target)


def main():
    inv = read_inventory(TEXT)
    check("physical count keeps every occurrence",
          len(inv.all_occurrences(True)) == 28,
          "28 incl 1 discarded")
    check("discarded occurrence still listed",
          any(o.discarded and o.value == 11 for o in
              inv.all_occurrences(True)))

    jia1 = RuleBook([EquivalenceRule(TAG_FLAG, JIA, 1, (), 1)])
    yi1 = RuleBook([EquivalenceRule(TAG_FLAG, YI, K("code/flag-007"), (), 1)])
    jia2 = jia1.with_rule(EquivalenceRule(TAG_MARK, JIA, 1, INTAKE_TWO, 2))
    yi2 = yi1.with_rule(
        EquivalenceRule(TAG_MARK, YI, K("code/mark-042"), INTAKE_TWO, 2))

    jia_view = materialize(inv, JIA, jia2, 2)
    yi_view = materialize(inv, YI, yi2, 2)

    # 1. true vs 1 stay distinct at strict jia.
    true_one = find_set(jia_view, K("hold/true-and-one-set"))
    members = true_one[K("set/strict-members")]
    kinds = sorted(m[K("member/identity")][K("identity/kind")] for m in members)
    check("jia keeps true and 1 as two strict members",
          kinds == ["bool", "int"], str(kinds))
    check("jia python projection collapses them to one value",
          len(true_one[K("set/python-projection")]) == 1,
          str(set(true_one[K("set/python-projection")])))
    check("jia collision group names both identities",
          len(true_one[K("set/collision-groups")]) == 1)

    # 2. tag equivalent to literal 1 at jia, code-table value at yi.
    flag_jia = find_set(jia_view, K("hold/single-tag-set"))
    flag_ids = [m[K("member/identity")] for m in
                flag_jia[K("set/strict-members")]]
    check("jia #stock/flag resolves to integer 1",
          any(i[K("identity/kind")] == "int" and
              i[K("identity/value")] == 1 for i in flag_ids),
          str(flag_ids))
    flag_yi = find_set(yi_view, K("hold/single-tag-set"))
    yi_ids = [m[K("member/identity")] for m in
              flag_yi[K("set/strict-members")]]
    check("yi #stock/flag resolves to code value",
          any(i[K("identity/kind")] == "keyword" and
              i[K("identity/value")] == K("code/flag-007")
              for i in yi_ids), str(yi_ids))

    # 3. bool key and int key each sit back in their own map slot.
    keyed = find_map(jia_view, K("hold/bool-int-keyed-map"))
    key_kinds = sorted(
        g[K("member/key-identity")][K("identity/kind")]
        for g in keyed[K("map/strict-pairs")])
    check("map keeps separate bool and int key pairs",
          key_kinds == ["bool", "int"], str(key_kinds))
    proj = keyed[K("map/python-projection")]
    check("python projection keeps one surviving key", len(proj) == 1,
          str(proj))
    check("surviving python value is the int-slot value",
          proj.get(True) == "int-slot", str(proj))
    check("map key collision group lists bool and int",
          len(keyed[K("map/key-collision-groups")]) == 1)

    # 4. genuine duplicates are recorded with multiplicity 2.
    dup = find_set(jia_view, K("hold/genuine-duplicate-set"))
    mults = [m[K("member/multiplicity")]
             for m in dup[K("set/strict-members")]]
    check("genuine duplicate set keeps multiplicity 2", mults == [2],
          str(mults))

    # 5. second intake rule is layer-scoped only.
    late = find_set(jia_view, K("hold/late-tag-set"))
    late_ids = [m[K("member/identity")] for m in
                late[K("set/strict-members")]]
    check("intake-two rule applies inside its layer",
          any(i[K("identity/kind")] == "int" and
              i[K("identity/value")] == 1 for i in late_ids),
          str(late_ids))
    outside = find_set(jia_view, K("hold/mark-outside-scope"))
    outside_ids = [m[K("member/identity")] for m in
                   outside[K("set/strict-members")]]
    check("intake-two rule does not leak to another layer",
          any(i[K("identity/kind")] == "tagged" and
              i[K("identity/tag")] == TAG_MARK for i in outside_ids),
          str(outside_ids))
    intake1_view = materialize(inv, JIA, jia1, 1)
    late_at_1 = find_set(intake1_view, K("hold/late-tag-set"))
    raw_at_1 = [m[K("member/identity")] for m in
                late_at_1[K("set/strict-members")]]
    check("rule absent at intake 1 stays raw tagged",
          any(i[K("identity/kind")] == "tagged" for i in raw_at_1),
          str(raw_at_1))

    # 6. yi still accepts ordinary Python values.
    plain = plain_python_view(TEXT, yi2, YI, 2, (TAG_FLAG, TAG_MARK))
    check("yi plain view is an ordinary EDN mapping",
          isinstance(plain, collections_abc.Mapping), type(plain).__name__)
    check("yi plain view collapses true/1 set to one member",
          len(plain[K("biblio/stacks")][K("stacks/export-approved")]
              [K("hold/true-and-one-set")]) == 1)

    # 7. transfer: only the approved parent moves; duplicates retained.
    manifest = ExportManifest([ExportItem(EXPORT_LAYER, 1, "single tag")])
    audit = transfer_volume(
        inv, jia2, yi2, manifest, 2,
        export_root=("biblio/stacks", "stacks/export-approved"))
    report = audit.report()
    moved_layers = [m[K("transfer/layer")] for m in report[K("transfer/moved")]]
    check("only the approved single-tag layer is moved",
          len(report[K("transfer/moved")]) == 1 and
          moved_layers[0] == [K(n) for n in EXPORT_LAYER],
          str(moved_layers))
    moved_members = report[K("transfer/moved")][0][K("transfer/moved-members")]
    check("moved tag lands on yi code-table value",
          moved_members[0][K("transfer/yi-identity")] ==
          identity_of(K("code/flag-007")),
          str(moved_members[0][K("transfer/yi-identity")]))
    retained = report[K("transfer/retained-duplicates")]
    check("true duplicate group stays at jia",
          any(r[K("transfer/jia-multiplicity")] == 2 for r in retained),
          str([(r[K("transfer/reason")], r[K("transfer/jia-multiplicity")])
               for r in retained]))
    ledger = report[K("transfer/side-ledger")]
    ledger_layers = {tuple(r[K("ledger/layer")]) for r in ledger}
    check("side ledger keeps true/1 collision identities only",
          any(K("hold/true-and-one-set") in layer for layer in ledger_layers)
          and all(K("hold/unlisted-values-set") not in layer
                  for layer in ledger_layers),
          str([tuple(map(str, layer)) for layer in ledger_layers]))
    check("side ledger does not carry non-colliding values 9 and 10",
          all(r[K("ledger/identity")][K("identity/value")] in (True, 1)
              for r in ledger))

    # 8. bidirectional review closes with no findings.
    for name, view in (("jia", jia_view), ("yi", yi_view)):
        review = review_view(view, inv)
        check(name + " review ok", review[K("review/ok")],
              str(review[K("review/findings")]))
    rt = roundtrip_review(jia_view, inv)
    check("plain EDN bracket roundtrip keeps physical counts",
          rt[K("roundtrip/ok")], str(len(rt[K("roundtrip/checks")])))

    # 9. a missing item can be traced back to its original bracket.
    located = locate_bracket(inv, 8)
    check("occurrence 8 traces back to the true/1 bracket text",
          located is not None and "true 1" in located[K("locate/bracket-text")],
          located[K("locate/bracket-text")] if located else "None")

    failed = [name for name, ok, _ in results if not ok]
    print("\n%d/%d checks passed" %
          (len(results) - len(failed), len(results)))
    if failed:
        raise SystemExit("failed: " + ", ".join(failed))


if __name__ == "__main__":
    main()
