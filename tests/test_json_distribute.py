#!/usr/bin/env python3
"""Executable specification for the gprof2dot JSON distribution port.

These tests pin the task's accounting contract on the bundled F/R scenario:

* cost 3 sample is a genuine F -> R direct call;
* cost 5 sample crosses two invisible frames between F and R and must be
  bridged by one placeholder, never collapsed into a fake direct F -> R;
* cost 2 sample ends at an invisible leaf; its cost must book to the leaf
  placeholder's self time, never to F;
* the first two samples give the canonical R node self time 8 while the
  direct F -> R edge stays 3;
* the two omission segments have different signed identities and therefore
  different placeholder nodes;
* recursion keeps two same-named R source frames as distinct output frames;
* every volume totals the source cost (all-unapproved samples are absorbed
  by the order's approved fully-hidden node);
* outgoing volumes never contain withheld original function keys and are
  readable by stock gprof2dot.
"""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import gprof2dot  # noqa: E402
import gprof2dot_json_distribute as dist  # noqa: E402

DIST = REPO_ROOT / "distribution"
SOURCE_PATH = DIST / "source" / "sampling-volume.json"
ALPHA_ORDER_PATH = DIST / "orders" / "order-alpha.json"
BETA_ORDER_PATH = DIST / "orders" / "order-beta.json"
ALPHA_VOLUME_PATH = DIST / "volumes" / "alpha.json"
BETA_VOLUME_PATH = DIST / "volumes" / "beta.json"

SOURCE_TOTAL = 20
CORE_R_SOURCE_ID = 1
F_SOURCE_ID = 0
REC_OUTER_R_SOURCE_ID = 5
REC_INNER_R_SOURCE_ID = 6


def load(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def parse_with_stock_gprof2dot(path):
    text = Path(path).read_text(encoding="utf-8")
    return gprof2dot.JsonParser(io.StringIO(text)).parse()


def node_self(profile, function_id):
    return profile.functions[function_id][gprof2dot.SAMPLES]


def edge_weight(profile, caller_id, callee_id):
    return profile.functions[caller_id].calls[callee_id][gprof2dot.SAMPLES2]


class ScenarioFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = load(SOURCE_PATH)
        cls.alpha_order = load(ALPHA_ORDER_PATH)
        cls.beta_order = load(BETA_ORDER_PATH)
        cls.alpha_volume = load(ALPHA_VOLUME_PATH)
        cls.beta_volume = load(BETA_VOLUME_PATH)
        cls.alpha_volume_fresh, cls.alpha_ledger = dist.distribute_volume(
            cls.source, cls.alpha_order)
        cls.beta_volume_fresh, cls.beta_ledger = dist.distribute_volume(
            cls.source, cls.beta_order)
        cls.alpha_profile = parse_with_stock_gprof2dot(ALPHA_VOLUME_PATH)
        cls.beta_profile = parse_with_stock_gprof2dot(BETA_VOLUME_PATH)
        cls.source_profile = parse_with_stock_gprof2dot(SOURCE_PATH)

    def test_source_contains_three_pinned_samples(self):
        chains = [event["callchain"] for event in self.source["events"]]
        costs = [event["cost"][0] for event in self.source["events"]]
        self.assertEqual(costs[:3], [3, 5, 2])
        # E1: callee-first [R, F] == F directly calls R.
        self.assertEqual(chains[0], [CORE_R_SOURCE_ID, F_SOURCE_ID])
        # E2: [R, middle.inner, middle.outer, F] == F -> 2 hidden -> R.
        self.assertEqual(chains[1], [1, 3, 2, 0])
        self.assertEqual(
            [self.source["functions"][i]["name"] for i in chains[1][1:3]],
            ["redacted.middle.inner", "redacted.middle.outer"])
        # E3: [hidden leaf, F] == F -> invisible leaf.
        self.assertEqual(chains[2], [4, F_SOURCE_ID])
        self.assertNotIn("R", self.source["functions"][4]["name"])

    def test_source_total_and_three_same_named_r_records(self):
        self.assertEqual(self.source_profile[gprof2dot.SAMPLES], SOURCE_TOTAL)
        r_ids = [i for i, f in enumerate(self.source["functions"]) if f["name"] == "R"]
        # One canonical handler + two depth-distinct recursion frames.
        self.assertEqual(r_ids, [1, 5, 6])
        # Recursion event uses both extra R records at two depths.
        self.assertEqual(self.source["events"][3]["callchain"],
                         [REC_INNER_R_SOURCE_ID, REC_OUTER_R_SOURCE_ID, F_SOURCE_ID])

    def test_shipped_volumes_are_schema_conformant_and_fresh(self):
        dist.validate_profile(self.alpha_volume, "alpha")
        dist.validate_profile(self.beta_volume, "beta")
        self.assertEqual(self.alpha_volume_fresh, self.alpha_volume)
        self.assertEqual(self.beta_volume_fresh, self.beta_volume)

    def test_alpha_r_self_is_eight_and_direct_edge_is_three(self):
        # Alpha output ids: visible source records first in source order:
        # F->0, core R->1, recursion outer R->2, recursion inner R->3.
        self.assertEqual(node_self(self.alpha_profile, 1), 8)
        self.assertEqual(edge_weight(self.alpha_profile, 0, 1), 3)
        # F itself is never the sampled leaf in any event.
        self.assertEqual(node_self(self.alpha_profile, 0), 0)

    def test_alpha_cost_five_is_bridged_not_direct(self):
        bridge = next(n for n in self.alpha_ledger["functions"]
                      if n["signature"] == "bridge:alpha.service.handler->alpha.service.entry")
        bridge_id = bridge["output_index"]
        self.assertEqual(bridge["published_name"],
                         "alpha.placeholder.hidden-middle-bridge")
        # The cost-5 chain must be [R, bridge, F], never [R, F].
        rewrite_e2 = self.alpha_ledger["event_rewrites"][1]["rewritten_callchain"]
        self.assertEqual(rewrite_e2, [1, bridge_id, 0])
        self.assertEqual(edge_weight(self.alpha_profile, 0, bridge_id), 5)
        self.assertEqual(edge_weight(self.alpha_profile, bridge_id, 1), 5)
        # No F -> core R edge carries the cost-5 sample (stays exactly 3).
        self.assertEqual(edge_weight(self.alpha_profile, 0, 1), 3)

    def test_alpha_cost_two_books_to_leaf_placeholder_not_f(self):
        leaf = next(n for n in self.alpha_ledger["functions"]
                    if n["signature"] == "leaf:alpha.service.entry")
        leaf_id = leaf["output_index"]
        rewrite_e3 = self.alpha_ledger["event_rewrites"][2]["rewritten_callchain"]
        self.assertEqual(rewrite_e3, [leaf_id, 0])
        self.assertEqual(node_self(self.alpha_profile, leaf_id), 2)
        self.assertEqual(edge_weight(self.alpha_profile, 0, leaf_id), 2)
        self.assertEqual(node_self(self.alpha_profile, 0), 0)

    def test_two_omission_segments_get_distinct_placeholder_nodes(self):
        identities = self.alpha_ledger["placeholder_identities"]
        signatures = {item["signature"] for item in identities}
        self.assertIn("bridge:alpha.service.handler->alpha.service.entry", signatures)
        self.assertIn("leaf:alpha.service.entry", signatures)
        bridge = next(i for i in identities if i["kind"] == dist.KIND_BRIDGE)
        leaf = next(i for i in identities if i["kind"] == dist.KIND_LEAF)
        self.assertNotEqual(bridge["node_index"], leaf["node_index"])
        self.assertNotEqual(bridge["published_name"], leaf["published_name"])
        self.assertFalse(bridge["reaches_leaf"])
        self.assertTrue(leaf["reaches_leaf"])
        self.assertEqual(bridge["adjacent_callee_service"], "alpha.service.handler")
        self.assertEqual(bridge["adjacent_caller_service"], "alpha.service.entry")

    def test_recursion_same_name_r_kept_as_two_frames(self):
        # Two distinct output nodes carry the same published R service name.
        handler_nodes = [fid for fid, fn in self.alpha_profile.functions.items()
                         if fn.name == "alpha.service.handler"]
        self.assertEqual(len(handler_nodes), 3)  # core + recursion outer + inner
        rec_edge = None
        for caller_id in (2,):
            rec_edge = edge_weight(self.alpha_profile, caller_id, 3)
        self.assertEqual(rec_edge, 4)
        self.assertEqual(node_self(self.alpha_profile, 3), 4)
        self.assertEqual(node_self(self.alpha_profile, 2), 0)
        # The recursion edge is between two distinct node ids with one label.
        self.assertIn(2, self.alpha_profile.functions)
        self.assertIn(3, self.alpha_profile.functions)
        self.assertEqual(self.alpha_profile.functions[2].name,
                         self.alpha_profile.functions[3].name)

    def test_all_hidden_sample_routed_to_approved_full_hidden_node(self):
        full = next(n for n in self.alpha_ledger["functions"]
                     if n["signature"] == "all-hidden")
        self.assertEqual(full["output_index"], 6)
        self.assertEqual(full["published_name"], "alpha.placeholder.fully-hidden")
        self.assertEqual(node_self(self.alpha_profile, 6), 6)
        # E5 collapses the whole [work, dispatch] chain to one node event.
        self.assertEqual(self.alpha_ledger["event_rewrites"][4]["rewritten_callchain"], [6])

    def test_totals_match_source_for_both_teams(self):
        for profile in (self.alpha_profile, self.beta_profile):
            self.assertEqual(profile[gprof2dot.SAMPLES], SOURCE_TOTAL)
        alpha_account = dist.account(self.alpha_volume)
        beta_account = dist.account(self.beta_volume)
        self.assertEqual(alpha_account["total"], SOURCE_TOTAL)
        self.assertEqual(beta_account["total"], SOURCE_TOTAL)
        # Cost is recorded once per event: sum of event costs equals total.
        self.assertEqual(sum(e["cost"][0] for e in self.alpha_volume["events"]), SOURCE_TOTAL)
        self.assertEqual(sum(e["cost"][0] for e in self.beta_volume["events"]), SOURCE_TOTAL)

    def test_beta_different_visibility_has_its_own_identities_and_ledger(self):
        # Beta approves only R; F is withheld and must not appear.
        beta_names = [f["name"] for f in self.beta_volume["functions"]]
        self.assertNotIn("F", beta_names)
        leaked = [s for s in dist.collect_strings(self.beta_volume)
                  if s in {"F", "redacted.middle.outer", "redacted.middle.inner",
                           "redacted.leaf.cache", "background.scrub.dispatch",
                           "background.scrub.work"}]
        self.assertEqual(leaked, [])
        # Core R still books the first two samples -> self 8.
        self.assertEqual(node_self(self.beta_profile, 0), 8)
        # E3 (cost 2) is fully hidden under beta plus E5 (cost 6) -> 8 on
        # the approved fully-hidden node.
        full_id = next(n["output_index"] for n in self.beta_ledger["functions"]
                       if n["signature"] == "all-hidden")
        self.assertEqual(node_self(self.beta_profile, full_id), 8)
        # The F-side opaque tail placeholder aggregates E1/E2 boundary weight 8.
        tail = next(n for n in self.beta_ledger["functions"]
                    if n["signature"] == "tail:beta.service.handler")
        self.assertEqual(edge_weight(self.beta_profile, tail["output_index"], 0), 8)
        # Beta still preserves the recursive same-name R pair.
        self.assertEqual(edge_weight(self.beta_profile, 1, 2), 4)
        beta_handler_nodes = [fid for fid, fn in self.beta_profile.functions.items()
                              if fn.name == "beta.service.handler"]
        self.assertEqual(len(beta_handler_nodes), 3)

    def test_alpha_volume_has_no_hidden_original_keys(self):
        hidden = {"redacted.middle.outer", "redacted.middle.inner",
                  "redacted.leaf.cache", "background.scrub.dispatch",
                  "background.scrub.work"}
        leaked = [s for s in dist.collect_strings(self.alpha_volume) if s in hidden]
        self.assertEqual(leaked, [])
        # Even approved originals are replaced by per-order service names.
        all_strings = list(dist.collect_strings(self.alpha_volume))
        self.assertNotIn("F", all_strings)
        self.assertNotIn("R", all_strings)

    def test_placeholder_identity_rule_is_order_scoped(self):
        # Same source bridge segment under two orders yields differently
        # named, order-scoped placeholder nodes in separate volumes.
        alpha_bridge = next(i for i in self.alpha_ledger["placeholder_identities"]
                            if i["kind"] == dist.KIND_BRIDGE)
        beta_tail = next(i for i in self.beta_ledger["placeholder_identities"]
                         if i["kind"] == dist.KIND_TAIL)
        self.assertIn("alpha.", alpha_bridge["published_name"])
        self.assertIn("beta.", beta_tail["published_name"])
        self.assertNotEqual(alpha_bridge["signature"], beta_tail["signature"])

    def test_cli_distribute_writes_readable_volume(self):
        with tempfile.TemporaryDirectory(dir=str(REPO_ROOT)) as tmp:
            out = Path(tmp) / "cli-alpha.json"
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "gprof2dot_json_distribute.py"),
                 "distribute", "--source", str(SOURCE_PATH),
                 "--order", str(ALPHA_ORDER_PATH), "--output", str(out)],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            reparsed = parse_with_stock_gprof2dot(out)
            self.assertEqual(reparsed[gprof2dot.SAMPLES], SOURCE_TOTAL)

    def test_reconcile_command_passes_end_to_end(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "gprof2dot_json_distribute.py"),
             "reconcile", "--root", str(DIST)],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = (DIST / "evidence" / "verification-report.txt").read_text(encoding="utf-8")
        self.assertIn("RESULT: ALL CHECKS PASSED", report)
        for dot_name in ("alpha.full.dot", "beta.full.dot", "source.full.dot",
                         "alpha.default.dot", "beta.default.dot"):
            self.assertTrue((DIST / "evidence" / dot_name).exists(), dot_name)
        recon = load(DIST / "archive" / "original-reconciliation.json")
        self.assertTrue(recon["cross_team_totals"]["all_match"])
        self.assertTrue(all(item["ok"] for item in recon["anchor_checks"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
