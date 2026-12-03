#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Self-test for dtb_catalog_merge.

Generates two small board DTBs that reproduce every structural situation in
GSB1109-PERSONAL-59423's brief (the [7,8,8] cell-alignment trap, the 1-cell
clock provider vs 2-cell reset provider sharing number 7 across namespaces,
the zero-cell phandle-8 provider, the cooperatively-confirmed identical clock
provider with different internal clock numbers, a resolvable signed-number
collision, a both-pinned hard collision, a handover param-length mismatch and
a dangling local reference).  It then runs the merge in both input orders and
asserts the expected placement and reports.

Run:  ./.venv/bin/python catalog/selftest.py
"""

import json
import os
import sys
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from pyfdt.pyfdt import Fdt, FdtNode, FdtPropertyWords, FdtPropertyStrings  # noqa: E402
import dtb_catalog_merge as m  # noqa: E402

FIX = os.path.join(HERE, "selftest_fixtures")
OUT = os.path.join(HERE, "selftest_out")


def words(name, values):
    return FdtPropertyWords(name, list(values))


def strings(name, values):
    return FdtPropertyStrings(name, list(values))


def build_board_a(path):
    root = FdtNode("/")
    soc = FdtNode("soc")
    root.append(soc)

    def node(name, props):
        n = FdtNode(name)
        for p in props:
            n.append(p)
        soc.append(n)
        return n

    node("clock-provider@7", [
        words("phandle", [7]), words("#clock-cells", [1]),
        strings("compatible", ["acme,deck-clock-7"]),
        strings("clock-output-names", ["deck-clk7-out"]),
    ])
    node("clock-provider@8", [
        words("phandle", [8]), words("#clock-cells", [0]),
        strings("compatible", ["acme,deck-clock-zero"]),
    ])
    node("clk-shared-a@9", [
        words("phandle", [9]), words("#clock-cells", [1]),
        strings("compatible", ["acme,shared-clock"]),
        strings("clock-output-names", ["shared-a-output"]),
    ])
    node("pinned-clk@11", [
        words("phandle", [11]), words("#clock-cells", [1]),
        strings("compatible", ["acme,pinned-clock-11"]),
    ])
    node("pinned-hard-a@13", [
        words("phandle", [13]), words("#clock-cells", [1]),
        strings("compatible", ["acme,pinned-hard-a"]),
    ])
    node("bad-length-a@14", [
        words("phandle", [14]), words("#clock-cells", [1]),
        strings("compatible", ["acme,bad-length-a"]),
    ])

    node("deck-consumer", [
        words("clocks", [7, 8, 8]),
        words("business-id", [12345]),
        words("reg", [0x1000, 0x100]),
        strings("label", ["deck consumer"]),
    ])
    node("shared-user-a", [words("clocks", [9, 3])])
    node("pinned-user-a", [words("clocks", [11, 0])])
    node("hard-user-a", [words("clocks", [13, 1])])
    node("badlen-user-a", [words("clocks", [14, 5])])
    node("dangling-user", [words("clocks", [42])])

    fdt = Fdt()
    fdt.add_rootnode(root)
    with open(path, "wb") as handle:
        handle.write(fdt.to_dtb())


def build_board_b(path):
    root = FdtNode("/")
    soc = FdtNode("soc")
    root.append(soc)

    def node(name, props):
        n = FdtNode(name)
        for p in props:
            n.append(p)
        soc.append(n)
        return n

    node("reset-provider@7", [
        words("phandle", [7]), words("#reset-cells", [2]),
        strings("compatible", ["acme,board-b-reset-7"]),
    ])
    node("clk-shared-b@10", [
        words("phandle", [10]), words("#clock-cells", [1]),
        strings("compatible", ["acme,shared-clock"]),
        strings("clock-output-names", ["shared-b-different-internal-id"]),
    ])
    node("other-device@11", [
        words("phandle", [11]), words("#reset-cells", [1]),
        strings("compatible", ["acme,different-device-11"]),
    ])
    node("pinned-hard-b@13", [
        words("phandle", [13]), words("#reset-cells", [2]),
        strings("compatible", ["acme,pinned-hard-b"]),
    ])
    node("bad-length-b@14", [
        words("phandle", [14]), words("#clock-cells", [2]),
        strings("compatible", ["acme,bad-length-b"]),
    ])

    node("reset-user-b", [
        words("resets", [7, 0x100, 0x200]),
        words("reset-business", [777]),
    ])
    node("shared-user-b", [words("clocks", [10, 7])])
    node("reset-user-11b", [words("resets", [11, 9])])
    node("hard-user-b", [words("resets", [13, 1, 2])])
    node("badlen-user-b", [words("clocks", [14, 6, 7])])

    fdt = Fdt()
    fdt.add_rootnode(root)
    with open(path, "wb") as handle:
        handle.write(fdt.to_dtb())


HANDOVER = {
    "batch": "SELFTEST-GSB1109-59423",
    "board_order": ["A", "B"],
    "reference_properties": [
        {"board": "A", "path": "/soc/deck-consumer", "property": "clocks", "kind": "clock"},
        {"board": "A", "path": "/soc/shared-user-a", "property": "clocks", "kind": "clock"},
        {"board": "A", "path": "/soc/pinned-user-a", "property": "clocks", "kind": "clock"},
        {"board": "A", "path": "/soc/hard-user-a", "property": "clocks", "kind": "clock"},
        {"board": "A", "path": "/soc/badlen-user-a", "property": "clocks", "kind": "clock"},
        {"board": "A", "path": "/soc/dangling-user", "property": "clocks", "kind": "clock"},
        {"board": "B", "path": "/soc/reset-user-b", "property": "resets", "kind": "reset"},
        {"board": "B", "path": "/soc/shared-user-b", "property": "clocks", "kind": "clock"},
        {"board": "B", "path": "/soc/reset-user-11b", "property": "resets", "kind": "reset"},
        {"board": "B", "path": "/soc/hard-user-b", "property": "resets", "kind": "reset"},
        {"board": "B", "path": "/soc/badlen-user-b", "property": "clocks", "kind": "clock"},
    ],
    "same_device": [
        {"id": "shared-clock", "canonical_board": "A", "members": [
            {"board": "A", "path": "/soc/clk-shared-a@9"},
            {"board": "B", "path": "/soc/clk-shared-b@10"}]},
        {"id": "bad-length", "members": [
            {"board": "A", "path": "/soc/bad-length-a@14"},
            {"board": "B", "path": "/soc/bad-length-b@14"}]},
    ],
    "signed_phandles": [
        {"board": "A", "path": "/soc/clock-provider@7", "phandle": 7, "pinned": True},
        {"board": "A", "path": "/soc/clk-shared-a@9", "phandle": 9, "pinned": True},
        {"board": "A", "path": "/soc/pinned-clk@11", "phandle": 11, "pinned": True},
        {"board": "A", "path": "/soc/pinned-hard-a@13", "phandle": 13, "pinned": True},
        {"board": "B", "path": "/soc/pinned-hard-b@13", "phandle": 13, "pinned": True},
    ],
}


class Checker:
    def __init__(self):
        self.failures = []
        self.passes = 0

    def check(self, name, condition, detail=""):
        if condition:
            self.passes += 1
            print(f"  PASS  {name}")
        else:
            self.failures.append((name, detail))
            print(f"  FAIL  {name}  {detail}")

    def expect_eq(self, name, actual, expected):
        self.check(name, actual == expected, f"actual={actual!r} expected={expected!r}")


def prop_words(fdt, path, prop):
    node = fdt.get_rootnode()
    parts = [p for p in path.split("/") if p]
    for part in parts:
        nxt = None
        for item in node.subdata:
            if isinstance(item, FdtNode) and item.get_name() == part:
                nxt = item
                break
        assert nxt is not None, f"node {path} missing"
        node = nxt
    idx = node._find(prop)
    assert idx is not None, f"prop {prop} at {path} missing"
    p = node.subdata[idx]
    return list(p.words) if isinstance(p, FdtPropertyWords) else None


def main():
    if os.path.exists(FIX):
        shutil.rmtree(FIX)
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    os.makedirs(FIX)
    os.makedirs(OUT)
    a_path = os.path.join(FIX, "board_a_deck.dtb")
    b_path = os.path.join(FIX, "board_b_board.dtb")
    ho_path = os.path.join(FIX, "handover.selftest.json")
    build_board_a(a_path)
    build_board_b(b_path)
    with open(ho_path, "w", encoding="utf-8") as handle:
        json.dump(HANDOVER, handle, ensure_ascii=False, indent=2)

    boards_ab = {"A": m.load_board("A", a_path, "甲板"), "B": m.load_board("B", b_path, "乙板")}
    boards_ba = {"A": m.load_board("A", a_path, "甲板"), "B": m.load_board("B", b_path, "乙板")}
    handover = m.Handover.from_dict(HANDOVER)

    print("== merge order A,B ==")
    res_ab = m.run_merge(boards_ab, handover, order=("A", "B"))
    m.write_outputs(res_ab, os.path.join(OUT, "order-A-B"))
    print("== merge order B,A ==")
    res_ba = m.run_merge(boards_ba, handover, order=("B", "A"))
    m.write_outputs(res_ba, os.path.join(OUT, "order-B-A"))
    order_check = m.verify_orders(
        {"A": m.load_board("A", a_path), "B": m.load_board("B", b_path)},
        handover, OUT)

    chk = Checker()

    # ---- pyfdt reopenable ----
    from pyfdt.pyfdt import FdtBlobParse
    import io
    reopened = FdtBlobParse(io.BytesIO(res_ab.dtb)).to_fdt()
    chk.check("merged DTB reopens with pyfdt", reopened is not None and reopened.get_rootnode() is not None)
    chk.check("shared /soc container stays one node (no spurious soc__from_b)",
              _node_exists(reopened, "/soc") and not _node_exists(reopened, "/soc__from_b")
              and "soc__from_b" not in res_ab.dts)

    # ---- the [7,8,8] trap: boundaries must be [ph7+1arg] then [ph8+0arg] ----
    refs = {(r.consumer_path, r.property_name, r.ref_ordinal): r for r in res_ab.references}
    trap0 = refs[("/soc/deck-consumer", "clocks", 0)]
    trap1 = refs[("/soc/deck-consumer", "clocks", 1)]
    chk.expect_eq("trap first ref phandle cell", trap0.phandle_cell, 0)
    chk.expect_eq("trap first ref provider", trap0.provider_path, "/soc/clock-provider@7")
    chk.expect_eq("trap first ref ncells(clock)", trap0.ncells, 1)
    chk.expect_eq("trap first ref args (the parameter 8)", trap0.args, [8])
    chk.expect_eq("trap second ref phandle cell", trap1.phandle_cell, 2)
    chk.expect_eq("trap second ref phandle", trap1.phandle, 8)
    chk.expect_eq("trap second ref provider", trap1.provider_path, "/soc/clock-provider@8")
    chk.expect_eq("trap second ref ncells(clock)", trap1.ncells, 0)
    chk.expect_eq("trap second ref args", trap1.args, [])
    deck_clocks = prop_words(reopened, "/soc/deck-consumer", "clocks")
    chk.expect_eq("deck clocks words stay [7,8,8] (param 8 not rewritten)", deck_clocks, [7, 8, 8])

    # ---- business integers untouched ----
    chk.expect_eq("business-id preserved", prop_words(reopened, "/soc/deck-consumer", "business-id"), [12345])
    chk.expect_eq("reg cells preserved", prop_words(reopened, "/soc/deck-consumer", "reg"), [0x1000, 0x100])
    chk.expect_eq("B reset-business preserved", prop_words(reopened, "/soc/reset-user-b", "reset-business"), [777])

    # ---- cross-namespace number 7: A clock pinned keeps 7; B reset movable moves ----
    b_reset_ref = refs[("/soc/reset-user-b", "resets", 0)]
    chk.expect_eq("B resets scanned with 2 reset cells", b_reset_ref.ncells, 2)
    chk.expect_eq("B resets args", b_reset_ref.args, [0x100, 0x200])
    b_reset_entity = next(e for e in res_ab.entities if e.canonical.path == "/soc/reset-provider@7" and e.canonical.board == "B")
    chk.check("B reset@7 movable renumbered away from 7",
              b_reset_entity.final_phandle != 7 and b_reset_entity.assignment == "renumbered_movable",
              f"final={b_reset_entity.final_phandle} assign={b_reset_entity.assignment}")
    chk.expect_eq("B reset consumer relocated to new phandle",
                  prop_words(reopened, "/soc/reset-user-b", "resets"),
                  [b_reset_entity.final_phandle, 0x100, 0x200])
    a_clk7_entity = next(e for e in res_ab.entities if e.canonical.path == "/soc/clock-provider@7" and e.canonical.board == "A")
    chk.expect_eq("A clock@7 signed number kept", a_clk7_entity.final_phandle, 7)
    chk.expect_eq("A clock provider node phandle in DTB",
                  prop_words(reopened, "/soc/clock-provider@7", "phandle"), [7])
    chk.expect_eq("B reset provider node phandle renumbered in DTB",
                  prop_words(reopened, "/soc/reset-provider@7", "phandle"), [b_reset_entity.final_phandle])

    # ---- confirmed same-device clock providers dedup to one entity ----
    shared_entities = [e for e in res_ab.entities if e.group_id == "shared-clock"]
    chk.expect_eq("shared clock group yields exactly one entity", len(shared_entities), 1)
    shared = shared_entities[0]
    chk.expect_eq("shared entity has both original members",
                  sorted((m.board, m.path, m.local_phandle) for m in shared.members),
                  [("A", "/soc/clk-shared-a@9", 9), ("B", "/soc/clk-shared-b@10", 10)])
    chk.expect_eq("shared provider final path is the A original", shared.output_path, "/soc/clk-shared-a@9")
    chk.expect_eq("shared provider signed phandle 9 kept", shared.final_phandle, 9)
    chk.check("merged tree has only one shared provider node (A path)",
              reopened.get_rootnode() is not None and _node_exists(reopened, "/soc/clk-shared-a@9"))
    chk.check("merged tree has no B duplicate shared node", not _node_exists(reopened, "/soc/clk-shared-b@10"))
    chk.expect_eq("A shared consumer keeps internal clock id 3",
                  prop_words(reopened, "/soc/shared-user-a", "clocks"), [9, 3])
    chk.expect_eq("B shared consumer rewired 10 -> 9 but keeps internal id 7",
                  prop_words(reopened, "/soc/shared-user-b", "clocks"), [9, 7])
    b_shared_ref = refs[("/soc/shared-user-b", "clocks", 0)]
    chk.expect_eq("B shared ref target final path", b_shared_ref.provider_path, "/soc/clk-shared-b@10")
    chk.check("source table records both originals for the dedup provider",
              any(r.get("record_type") == "entity" and r.get("merge_group") == "shared-clock"
                  and "clk-shared-b@10" in r.get("source_members", "")
                  and "clk-shared-a@9" in r.get("source_members", "")
                  for r in res_ab.source_table))

    # ---- resolvable signed collision: A@11 pinned, B different device @11 movable ----
    b11_entity = next(e for e in res_ab.entities if e.canonical.path == "/soc/other-device@11" and e.canonical.board == "B")
    chk.check("B different-device@11 moved (movable side)",
              b11_entity.final_phandle != 11 and "renumbered" in b11_entity.assignment,
              str(b11_entity.final_phandle))
    chk.expect_eq("A pinned@11 keeps 11",
                  prop_words(reopened, "/soc/pinned-clk@11", "phandle"), [11])
    chk.expect_eq("B reset-user-11b rewritten",
                  prop_words(reopened, "/soc/reset-user-11b", "resets"), [b11_entity.final_phandle, 9])
    chk.check("resolvable collision recorded as warning/info conflict",
              any(c.code == "phandle_collision_movable_side_renumbered" and c.severity in ("warning", "info")
                  for c in res_ab.conflicts))

    # ---- hard conflict: both sides pinned to 13 ----
    hard = [c for c in res_ab.conflicts if c.code == "pinned_number_collision_both_fixed"]
    chk.expect_eq("both-pinned collision reported exactly once", len(hard), 1)
    chk.check("hard conflict is severity error", hard and hard[0].severity == "error")
    b13_entity = next(e for e in res_ab.entities if e.canonical.path == "/soc/pinned-hard-b@13" and e.canonical.board == "B")
    chk.check("losing pinned B@13 got a distinct fallback phandle",
              b13_entity.final_phandle != 13 and b13_entity.final_phandle is not None)
    chk.expect_eq("B hard consumer still relocates to the fallback phandle",
                 prop_words(reopened, "/soc/hard-user-b", "resets"),
                 [b13_entity.final_phandle, 1, 2])
    chk.expect_eq("A hard@13 keeps signed 13",
                  prop_words(reopened, "/soc/pinned-hard-a@13", "phandle"), [13])

    # ---- handover param-length mismatch -> real conflict + split, no synthesis ----
    mismatch = [c for c in res_ab.conflicts if c.code == "same_device_param_length_mismatch"]
    chk.expect_eq("param-length mismatch reported", len(mismatch), 1)
    chk.check("mismatch detail names clock lengths 1 vs 2",
              mismatch and mismatch[0].detail.get("kind") == "clock")
    chk.check("mismatched group split: both provider nodes survive",
              _node_exists(reopened, "/soc/bad-length-a@14") and _node_exists(reopened, "/soc/bad-length-b@14"))
    chk.expect_eq("A bad-length consumer unchanged (A entity keeps 14)",
                  prop_words(reopened, "/soc/badlen-user-a", "clocks"), [14, 5])
    b14_entity = next(e for e in res_ab.entities if e.canonical.path == "/soc/bad-length-b@14" and e.canonical.board == "B")
    chk.expect_eq("B bad-length consumer uses B local 2-cell boundary and moves to its phandle",
                  prop_words(reopened, "/soc/badlen-user-b", "clocks"),
                  [b14_entity.final_phandle, 6, 7])
    b14_ref = refs[("/soc/badlen-user-b", "clocks", 0)]
    chk.expect_eq("B bad-length ref ncells comes from B's own #clock-cells=2", b14_ref.ncells, 2)

    # ---- unresolved local reference reported with property + cell position ----
    unresolved = [r for r in res_ab.references if r.status == "unresolved"]
    chk.expect_eq("exactly one unresolved reference", len(unresolved), 1)
    u = unresolved[0]
    chk.expect_eq("unresolved property path", u.consumer_path, "/soc/dangling-user")
    chk.expect_eq("unresolved property name", u.property_name, "clocks")
    chk.expect_eq("unresolved phandle cell index", u.phandle_cell, 0)
    chk.expect_eq("unresolved phandle value", u.phandle, 42)
    chk.expect_eq("dangling words left untouched in DTB",
                  prop_words(reopened, "/soc/dangling-user", "clocks"), [42])
    chk.check("unresolved row present in source table",
              any(r.get("record_type") == "reference" and r.get("status") == "unresolved"
                  and r.get("consumer_path") == "/soc/dangling-user" for r in res_ab.source_table))

    # ---- dual order consistency ----
    chk.check("dual-order signature identical", order_check["consistent"],
              json.dumps(order_check, ensure_ascii=False)[:500])
    chk.check("dual-order tree canonical equal", order_check["tree_signature_equal"])
    chk.check("dual-order phandle map equal", order_check["phandle_map_equal"])
    # and the B,A run produces the same key output words
    reopened_ba = FdtBlobParse(io.BytesIO(res_ba.dtb)).to_fdt()
    chk.expect_eq("B,A order deck trap words",
                  prop_words(reopened_ba, "/soc/deck-consumer", "clocks"), [7, 8, 8])
    chk.expect_eq("B,A order B reset relocation",
                  prop_words(reopened_ba, "/soc/reset-user-b", "resets")[0],
                  b_reset_entity.final_phandle)

    # ---- artifacts on disk ----
    for name in ("merged.dtb", "merged.dts", "source-table.csv", "source-table.json",
                 "conflicts.json", "conflicts.md", "unresolved-references.json", "run-summary.json"):
        p = os.path.join(OUT, "order-A-B", name)
        chk.check(f"artifact {name} exists", os.path.isfile(p) and os.path.getsize(p) > 0, p)
    chk.check("order-check.json written", os.path.isfile(os.path.join(OUT, "order-check.json")))

    print(f"\n{chk.passes} passed, {len(chk.failures)} failed")
    if chk.failures:
        for name, detail in chk.failures:
            print("FAILED:", name, detail)
        sys.exit(1)
    print("SELFTEST OK")


def _node_exists(fdt, path):
    node = fdt.get_rootnode()
    for part in [p for p in path.split("/") if p]:
        found = None
        for item in node.subdata:
            if isinstance(item, FdtNode) and item.get_name() == part:
                found = item
                break
        if found is None:
            return False
        node = found
    return True


if __name__ == "__main__":
    main()
