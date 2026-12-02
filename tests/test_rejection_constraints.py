# SPDX-License-Identifier: MIT

"""Acceptance tests for verified rejection counter-examples (audit sheet).

These tests encode the GSB1109-PERSONAL-59369 scenario: two same-length
thermo groups are loaded from an audit sheet; group 1 carries the verified
rejection ``thermo east broken 0`` while group 2 is unconstrained. Training
rows keep the original similarity/ranking, but a template widening that would
cover a registered rejection is skipped and the next ranked candidate is
tried. The training report classifies every old candidate as not similar,
blocked by rejection evidence, or accepted (with/without new content).
"""

import json
import unittest
from os.path import dirname, join

from drain3 import RejectionSheet, TemplateMiner
from drain3.drain import Drain, LogCluster
from drain3.masking import MaskingInstruction
from drain3.memory_buffer_persistence import MemoryBufferPersistence
from drain3.template_miner_config import TemplateMinerConfig


FIXTURE_PATH = join(dirname(__file__), "fixtures", "thermo_audit_sheet.json")

STABLE_TEMPLATE = "thermo east stable 0"
OTHER_TEMPLATE = "thermo east other <*>"
BROKEN_EXAMPLE = "thermo east broken 0"
TRANSIENT_ROW = "thermo east transient 0"
STABLE_ONE_ROW = "thermo east stable 1"


def thermo_config(sim_th=0.75, **overrides):
    config = TemplateMinerConfig()
    config.drain_sim_th = sim_th
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


def make_audit_miner(sim_th=0.75, sheet=FIXTURE_PATH, persistence=None):
    return TemplateMiner(persistence, thermo_config(sim_th), audit_sheet=sheet)


def leaf_cluster_ids(miner):
    return miner.drain.root_node.key_to_child_node["4"].key_to_child_node["thermo"].cluster_ids


class RejectionAuditSheetTest(unittest.TestCase):

    def test_audit_sheet_loads_ready_state_and_evidence(self):
        miner = make_audit_miner()

        cluster_one = miner.drain.id_to_cluster[1]
        cluster_two = miner.drain.id_to_cluster[2]
        self.assertEqual(STABLE_TEMPLATE, cluster_one.get_template())
        self.assertEqual(OTHER_TEMPLATE, cluster_two.get_template())
        self.assertEqual(1, cluster_one.size)
        self.assertEqual(2, cluster_two.size)

        # Original candidate ordering in the shared prefix leaf is group 1 then group 2.
        self.assertEqual([1, 2], leaf_cluster_ids(miner))

        # Only group 1 is bound to the verified broken counter-example.
        self.assertEqual((BROKEN_EXAMPLE,), miner.get_rejection_examples(1))
        self.assertEqual((), miner.get_rejection_examples(2))

        audit_rows = {row["cluster_id"]: row for row in miner.audit_rejection_sheet()}
        self.assertTrue(audit_rows[1]["compliant"])
        self.assertEqual([], audit_rows[1]["covered_by_current_template"])
        self.assertTrue(audit_rows[2]["compliant"])

        # The fixture itself is a valid audit-sheet JSON document.
        with open(FIXTURE_PATH, encoding="utf-8") as handle:
            fixture = json.load(handle)
        self.assertEqual(BROKEN_EXAMPLE, fixture["clusters"][0]["rejection_examples"][0])

    def test_rejection_sheet_formats(self):
        sheet = RejectionSheet.from_dict({1: [BROKEN_EXAMPLE], "2": []})
        self.assertEqual((BROKEN_EXAMPLE,), sheet.examples_for(1))
        self.assertEqual((), sheet.examples_for(2))
        self.assertEqual(1, len(sheet))

        rich = RejectionSheet.from_dict({
            "clusters": [
                {"cluster_id": 1, "template": STABLE_TEMPLATE,
                 "rejection_examples": [BROKEN_EXAMPLE]},
            ]
        })
        self.assertEqual((BROKEN_EXAMPLE,), rich.examples_for(1))

        wrapped = RejectionSheet.from_dict({
            "rejection_examples": {1: [BROKEN_EXAMPLE]}
        })
        self.assertEqual((BROKEN_EXAMPLE,), wrapped.examples_for(1))

    def test_stable_one_only_widens_last_numeric_slot(self):
        miner = make_audit_miner()

        result, report = miner.add_log_message_with_report(STABLE_ONE_ROW)

        self.assertEqual("cluster_template_changed", result["change_type"])
        self.assertEqual(1, result["cluster_id"])
        self.assertEqual("thermo east stable <*>", result["template_mined"])

        cluster_one = miner.drain.id_to_cluster[1]
        cluster_two = miner.drain.id_to_cluster[2]
        self.assertEqual("thermo east stable <*>", cluster_one.get_template())
        self.assertEqual(2, cluster_one.size)
        # Group 2 is never touched by the group-1 update.
        self.assertEqual(OTHER_TEMPLATE, cluster_two.get_template())
        self.assertEqual(2, cluster_two.size)

        # No rejection evidence blocked this safe widening.
        self.assertEqual([], result["blocked_rejection_examples"])
        self.assertFalse(result["rejection_blocked"])
        accepted = report.candidate(1)
        self.assertEqual("accepted", accepted.decision)
        self.assertEqual("cluster_template_changed", accepted.change_type)
        self.assertTrue(accepted.to_dict()["learned_new_content"])
        dissimilar = report.candidate(2)
        self.assertEqual("not_similar", dissimilar.decision)

        # The widened group still does not absorb the verified broken line.
        self.assertIsNone(miner.match(BROKEN_EXAMPLE))
        self.assertFalse(miner.check_rejection(1, BROKEN_EXAMPLE)["covered_by_template"])

        # Training can continue on the widened group.
        follow_up = miner.add_log_message("thermo east stable 2")
        self.assertEqual("none", follow_up["change_type"])
        self.assertEqual(3, cluster_one.size)
        self.assertEqual((BROKEN_EXAMPLE,), miner.get_rejection_examples(1))

    def test_transient_widening_blocked_names_concrete_counterexample(self):
        miner = make_audit_miner()
        cluster_one = miner.drain.id_to_cluster[1]
        cluster_two = miner.drain.id_to_cluster[2]

        result, report = miner.add_log_message_with_report(TRANSIENT_ROW)

        # Group 1's widening would cover broken; group 2 is below the 0.75
        # threshold, so the row opens a new cluster as usual.
        self.assertEqual("cluster_created", result["change_type"])
        self.assertEqual(3, result["cluster_id"])
        self.assertEqual(3, result["cluster_count"])
        self.assertEqual("thermo east transient 0", result["template_mined"])

        first = report.candidate(1)
        self.assertEqual(1, first.rank)
        self.assertTrue(first.threshold_met)
        self.assertAlmostEqual(0.75, first.similarity, places=6)
        self.assertEqual("rejection_blocked", first.decision)
        self.assertEqual("thermo east <*> 0", first.proposed_template)
        self.assertEqual((BROKEN_EXAMPLE,), first.blocking_examples)

        second = report.candidate(2)
        self.assertEqual(2, second.rank)
        self.assertFalse(second.threshold_met)
        self.assertAlmostEqual(0.5, second.similarity, places=6)
        self.assertEqual("not_similar", second.decision)
        self.assertEqual((), second.blocking_examples)

        # The exact blocked counter-example is surfaced on the top-level report.
        self.assertEqual([BROKEN_EXAMPLE], result["blocked_rejection_examples"])
        self.assertTrue(result["rejection_blocked"])
        blocks = result["rejection_blocks"]
        self.assertEqual(1, len(blocks))
        self.assertEqual(1, blocks[0]["cluster_id"])
        self.assertEqual(BROKEN_EXAMPLE, blocks[0]["rejection_example"])
        self.assertEqual("thermo east <*> 0", blocks[0]["proposed_template"])

        # The trial selection must not move group 1's count, template or heat.
        self.assertEqual(STABLE_TEMPLATE, cluster_one.get_template())
        self.assertEqual(1, cluster_one.size)
        self.assertEqual(OTHER_TEMPLATE, cluster_two.get_template())
        self.assertEqual(2, cluster_two.size)
        new_cluster = miner.drain.id_to_cluster[3]
        self.assertEqual("thermo east transient 0", new_cluster.get_template())
        self.assertEqual(1, new_cluster.size)

        # Rejection evidence is constraints-only: not consumed, not counted,
        # and the rejected original never became a training message.
        self.assertEqual((BROKEN_EXAMPLE,), miner.get_rejection_examples(1))
        self.assertEqual(4, miner.drain.get_total_cluster_size())

        # The report is plain JSON-serializable data with the three categories.
        report_json = json.dumps(report.to_dict(), ensure_ascii=False)
        self.assertIn(BROKEN_EXAMPLE, report_json)
        labels = {c["cluster_id"]: c["decision_label"] for c in result["candidates"]}
        self.assertIn("被拒收证据拦下", labels[1])
        self.assertIn("不相似", labels[2])

    def test_second_candidate_reaching_threshold_counts_only_selected_group(self):
        miner = make_audit_miner(sim_th=0.75)

        result, report = miner.add_log_message_with_report("thermo east other 9")

        # C2 scores 3/4 on its literal prefix while C1 only scores 2/4, so the
        # second audit group is the ranked winner and reaches the threshold.
        self.assertEqual(2, result["cluster_id"])
        self.assertEqual("none", result["change_type"])
        self.assertEqual(3, result["cluster_size"])

        selected = report.candidate(2)
        self.assertEqual("accepted", selected.decision)
        self.assertTrue(selected.threshold_met)
        self.assertAlmostEqual(0.75, selected.similarity, places=6)
        self.assertEqual("none", selected.change_type)
        self.assertFalse(selected.to_dict()["learned_new_content"])

        old_first = report.candidate(1)
        self.assertEqual("not_similar", old_first.decision)
        self.assertAlmostEqual(0.5, old_first.similarity, places=6)

        cluster_one = miner.drain.id_to_cluster[1]
        cluster_two = miner.drain.id_to_cluster[2]
        self.assertEqual(OTHER_TEMPLATE, cluster_two.get_template())
        self.assertEqual(3, cluster_two.size)
        self.assertEqual(STABLE_TEMPLATE, cluster_one.get_template())
        self.assertEqual(1, cluster_one.size)

        # A later qualified row is counted only in the selected group.
        follow_up = miner.add_log_message("thermo east other 7")
        self.assertEqual(2, follow_up["cluster_id"])
        self.assertEqual(4, cluster_two.size)
        self.assertEqual(1, cluster_one.size)

    def test_fallback_accepts_second_candidate_when_it_meets_threshold(self):
        # Lower threshold: the transient row still ranks C1 first (0.75), C1 is
        # blocked by broken, and C2 now reaches 0.5 -> fallback trains into C2.
        miner = make_audit_miner(sim_th=0.5)

        result, report = miner.add_log_message_with_report(TRANSIENT_ROW)

        self.assertEqual(2, result["cluster_id"])
        self.assertEqual("cluster_template_changed", result["change_type"])
        self.assertEqual("thermo east <*> <*>", result["template_mined"])

        blocked = report.candidate(1)
        self.assertEqual("rejection_blocked", blocked.decision)
        self.assertEqual((BROKEN_EXAMPLE,), blocked.blocking_examples)

        accepted = report.candidate(2)
        self.assertEqual("accepted", accepted.decision)
        self.assertEqual("cluster_template_changed", accepted.change_type)
        self.assertTrue(accepted.to_dict()["learned_new_content"])
        self.assertEqual("thermo east <*> <*>", " ".join(accepted.template_after))

        cluster_one = miner.drain.id_to_cluster[1]
        cluster_two = miner.drain.id_to_cluster[2]
        self.assertEqual(STABLE_TEMPLATE, cluster_one.get_template())
        self.assertEqual(1, cluster_one.size)
        self.assertEqual("thermo east <*> <*>", cluster_two.get_template())
        self.assertEqual(3, cluster_two.size)

        # The subsequent qualified row is attributed to the selected group only.
        follow_up = miner.add_log_message("thermo east other 5")
        self.assertEqual(2, follow_up["cluster_id"])
        self.assertEqual("none", follow_up["change_type"])
        self.assertEqual(4, cluster_two.size)
        self.assertEqual(1, cluster_one.size)
        self.assertEqual([BROKEN_EXAMPLE], follow_up["blocked_rejection_examples"])

    def test_rejection_check_uses_configured_masking_and_delimiters(self):
        config = thermo_config(0.75)
        config.drain_extra_delimiters = ["_"]
        config.masking_instructions.append(MaskingInstruction(r"(\d+)", "NUM"))

        sheet = {
            "clusters": [
                {
                    "cluster_id": 1,
                    "template": "thermo east stable <NUM>",
                    "size": 1,
                    # Underscore separators and a different numeric value must
                    # still normalize to the same masked four-token evidence.
                    "rejection_examples": ["thermo_east_broken_9"],
                },
                {"cluster_id": 2, "template": OTHER_TEMPLATE, "size": 2,
                 "rejection_examples": []},
            ]
        }
        miner = TemplateMiner(None, config, audit_sheet=sheet)

        result, report = miner.add_log_message_with_report(TRANSIENT_ROW)
        blocked = report.candidate(1)
        self.assertEqual("rejection_blocked", blocked.decision)
        self.assertEqual(("thermo_east_broken_9",), blocked.blocking_examples)
        self.assertEqual("thermo east <*> <NUM>", blocked.proposed_template)
        self.assertEqual("cluster_created", result["change_type"])

        # Without the configured underscore delimiter the same raw evidence is
        # a single token and cannot cover the four-token proposal; this proves
        # the guard honors the configured splitting convention.
        plain_config = thermo_config(0.75)
        plain_config.masking_instructions.append(MaskingInstruction(r"(\d+)", "NUM"))
        plain_miner = TemplateMiner(None, plain_config, audit_sheet=sheet)
        plain_result = plain_miner.add_log_message(TRANSIENT_ROW)
        c1_report = next(c for c in plain_result["candidates"] if c["cluster_id"] == 1)
        self.assertEqual("accepted", c1_report["decision"])
        self.assertEqual("thermo east <*> <NUM>", c1_report["template_after"])

    def test_audit_sheet_survives_persistence_roundtrip(self):
        persistence = MemoryBufferPersistence()
        miner_one = make_audit_miner(persistence=persistence)
        # Snapshot the pristine loaded audit state (the transient scenario is
        # always evaluated from the original state, not after the stable row).
        miner_one.save_state("audit-sheet-loaded")

        miner_two = TemplateMiner(persistence, thermo_config(0.75))
        self.assertEqual((BROKEN_EXAMPLE,), miner_two.get_rejection_examples(1))
        self.assertEqual((), miner_two.get_rejection_examples(2))
        self.assertEqual(STABLE_TEMPLATE,
                         miner_two.drain.id_to_cluster[1].get_template())
        self.assertEqual(OTHER_TEMPLATE,
                         miner_two.drain.id_to_cluster[2].get_template())

        result = miner_two.add_log_message(TRANSIENT_ROW)
        self.assertEqual("cluster_created", result["change_type"])
        self.assertEqual([BROKEN_EXAMPLE], result["blocked_rejection_examples"])
        blocked = next(c for c in result["candidates"] if c["cluster_id"] == 1)
        self.assertEqual("rejection_blocked", blocked["decision"])

    def test_direct_drain_api_enforces_registry(self):
        model = Drain(sim_th=0.75, depth=4, rejection_examples={1: [BROKEN_EXAMPLE]})
        cluster_one = LogCluster(("thermo", "east", "stable", "0"), 1)
        cluster_two = LogCluster(("thermo", "east", "other", "<*>"), 2)
        model.id_to_cluster[1] = cluster_one
        model.id_to_cluster[2] = cluster_two
        model.clusters_counter = 2
        model.add_seq_to_prefix_tree(model.root_node, cluster_one)
        model.add_seq_to_prefix_tree(model.root_node, cluster_two)

        cluster, change_type = model.add_log_message(TRANSIENT_ROW)
        self.assertEqual("cluster_created", change_type)
        self.assertEqual(3, cluster.cluster_id)
        self.assertEqual(STABLE_TEMPLATE, cluster_one.get_template())
        self.assertEqual(1, cluster_one.size)
        self.assertEqual([BROKEN_EXAMPLE], model.rejection_examples[1])

        report = model.add_log_message_detailed(STABLE_ONE_ROW)
        self.assertEqual(1, report.selected_cluster_id)
        self.assertEqual("cluster_template_changed", report.change_type)
        self.assertEqual("thermo east stable <*>", cluster_one.get_template())

    def test_no_registry_keeps_legacy_behavior_and_report_inactive(self):
        miner = TemplateMiner(None, thermo_config(0.75))
        miner.add_log_message(STABLE_TEMPLATE)
        result, report = miner.add_log_message_with_report("thermo east stable 1")
        self.assertFalse(report.rejection_guard_active)
        self.assertEqual("cluster_template_changed", result["change_type"])
        self.assertEqual("thermo east stable <*>", result["template_mined"])
        self.assertEqual([], result["blocked_rejection_examples"])

    def test_config_and_alias_registration_paths(self):
        config = thermo_config(0.75)
        config.rejection_examples = {1: [BROKEN_EXAMPLE]}
        miner = TemplateMiner(None, config)
        cluster_one = LogCluster(("thermo", "east", "stable", "0"), 1)
        cluster_two = LogCluster(("thermo", "east", "other", "<*>"), 2)
        miner.drain.id_to_cluster[1] = cluster_one
        miner.drain.id_to_cluster[2] = cluster_two
        miner.drain.clusters_counter = 2
        miner.drain.add_seq_to_prefix_tree(miner.drain.root_node, cluster_one)
        miner.drain.add_seq_to_prefix_tree(miner.drain.root_node, cluster_two)

        # Evidence attached via config is live on the engine registry.
        self.assertEqual((BROKEN_EXAMPLE,), miner.drain.get_rejection_examples(1))

        # Alias registration appends and is visible through the property proxy.
        miner.register_rejection_examples(1, ["thermo east broken 9"])
        self.assertEqual(
            (BROKEN_EXAMPLE, "thermo east broken 9"), miner.get_rejection_examples(1))
        self.assertIn(1, miner.rejection_examples)

        result = miner.add_log_message(TRANSIENT_ROW)
        self.assertEqual("cluster_created", result["change_type"])
        # The proposal keeps the literal final token "0", so only the
        # matching verified original is reported as the blocking counter-example.
        self.assertEqual([BROKEN_EXAMPLE], result["blocked_rejection_examples"])

        # RejectionSheet object accepted as audit_sheet registers evidence only.
        sheet = RejectionSheet({2: []})
        miner_two = TemplateMiner(None, thermo_config(0.75), audit_sheet=sheet)
        self.assertEqual((), miner_two.get_rejection_examples(2))


if __name__ == "__main__":
    unittest.main()
