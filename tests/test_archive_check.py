"""Tests for the receiver-side archive completeness checker.

Covers the GSB1109-PERSONAL-59411 specification scenarios:

* whitelisted and safe rule language (and/or, equality, explicit is_null);
* three-valued semantics: unread -> pending, explicit null -> false for
  equality and true only for is_null, empty string as a concrete value;
* the two-repeat minimal form (r1 complete/type-missing, r2 batch/status-empty)
  where a merged table cannot establish the conjunction;
* triple-keyed correction replacement with provenance of the actual original
  rows, and revision ordering that leaves confirmed r1 state untouched;
* visit/form/repeat scoping so a reused repeat number and condition OID in
  another visit cannot borrow inputs;
* XML vs JSON re-read equivalence for the same manual record;
* catalog role separation: ODM CollectionExceptionConditionOID true means
  exempt; explicit positive rules true mean required;
* acyclic dependency recomputation and the r1 pending -> exempt transition
  with downstream recompute;
* cycle catalog: cyclic rules + downstream rejected, independent attachment
  still verified;
* unsupported expression contexts are reported and arbitrary strings are
  never executed;
* CLI end-to-end.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import odmlib.odm_1_3_2.model as ODM

from odmlib.archive_check import (
    ArchiveCompletenessChecker,
    ReceiptLedger,
    RecordStore,
    TemplateModel,
    catalog_from_dict,
    load_catalog,
    load_manual_record,
    parse_rule_text,
    render_text,
)
from odmlib.archive_check.checker import (
    STATUS_NOT_REQUIRED,
    STATUS_PENDING,
    STATUS_REQUIRED,
    STATUS_REJECTED,
)
from odmlib.archive_check.rules import RuleParseError, expression_from_dict

FIX = Path(__file__).parent / "data" / "archive_check"
ROOT = Path(__file__).parent.parent


def load_store(specs):
    """specs: iterable of (filename, source_id); applied in order."""
    store = RecordStore()
    for filename, source_id in specs:
        store.apply_record(load_manual_record(str(FIX / filename), source_id=source_id))
    return store


def make_checker(store, catalog_name="catalog_main.json", receipts_name="receipts_main.json",
                 template_name="template_archive.xml", catalog=None, template=None,
                 receipts=None):
    cat = catalog or load_catalog(str(FIX / catalog_name))
    tpl = template or TemplateModel.load(str(FIX / template_name))
    if receipts is None and receipts_name:
        receipts = ReceiptLedger.load(str(FIX / receipts_name))
    elif receipts is None:
        receipts = ReceiptLedger()
    return ArchiveCompletenessChecker(cat, tpl, store, receipts)


def verdict(report, attachment_id):
    return report.verdicts[attachment_id]


def row_by_repeat(used_rows, repeat):
    for row in used_rows:
        if row["repeat_key"] == str(repeat):
            return row
    raise KeyError(f"repeat {repeat} not found in {[r['repeat_key'] for r in used_rows]}")


def check_map(row):
    return {check["field"]: check for check in row["field_checks"]}


class TestSafeRuleLanguage(unittest.TestCase):
    def test_structured_whitelist_accepts_only_operators(self):
        node = expression_from_dict(
            {"and": [{"eq": {"field": "STATUS", "value": "complete"}},
                     {"or": [{"eq": {"field": "TYPE", "value": "batch"}},
                             {"is_null": {"field": "NOTE"}}]}]}
        )
        self.assertEqual(
            node.to_dict(),
            {"and": [
                {"eq": {"field": "STATUS", "value": "complete"}},
                {"or": [{"eq": {"field": "TYPE", "value": "batch"}},
                        {"is_null": {"field": "NOTE"}}]},
            ]},
        )

    def test_unknown_operator_rejected(self):
        with self.assertRaises(RuleParseError):
            expression_from_dict({"regex": {"field": "STATUS", "pattern": ".*"}})
        with self.assertRaises(RuleParseError):
            expression_from_dict({"eq": {"field": "STATUS", "value": None}})

    def test_text_parser_supports_restricted_grammar(self):
        node = parse_rule_text("STATUS == 'complete' AND TYPE = batch")
        self.assertEqual(node.to_dict()["and"][0]["eq"]["value"], "complete")
        self.assertEqual(node.to_dict()["and"][1]["eq"]["value"], "batch")
        null_node = parse_rule_text("TYPE is null")
        self.assertIn("is_null", null_node.to_dict())

    def test_arbitrary_strings_never_parse_or_execute(self):
        payloads = [
            "__import__('os').system('echo pwned')",
            "STATUS == complete; import os; os.system('x')",
            "eval('1+1')",
            "STATUS > 3",
            "STATUS != 'complete'",
            "open('/etc/passwd').read()",
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(RuleParseError):
                    parse_rule_text(payload)

    def test_three_valued_cell_semantics(self):
        from odmlib.archive_check.rules import evaluate_node
        from odmlib.archive_check.tri import Cell, CellKind, Tri

        node = expression_from_dict({"and": [
            {"eq": {"field": "STATUS", "value": "complete"}},
            {"eq": {"field": "TYPE", "value": "batch"}},
        ]})
        resolver = lambda token: {"STATUS": "I.STATUS", "TYPE": "I.TYPE"}[token]

        # r1: STATUS known complete, TYPE never read -> unknown.
        cells_r1_absent = {"I.STATUS": Cell.from_value("complete")}
        tri, checks = evaluate_node(node, cells_r1_absent, resolver)
        self.assertIs(tri, Tri.UNKNOWN)
        cm = {c.field: c for c in checks}
        self.assertEqual(cm["TYPE"].state, CellKind.ABSENT.value)
        self.assertEqual(cm["TYPE"].result, Tri.UNKNOWN.value)

        # r2: TYPE batch, STATUS explicit empty string -> equality false.
        cells_r2_empty = {"I.TYPE": Cell.from_value("batch"), "I.STATUS": Cell.from_value("")}
        tri, _ = evaluate_node(node, cells_r2_empty, resolver)
        self.assertIs(tri, Tri.FALSE)

        # Explicit null: equality against concrete literal is false, not unknown.
        cells_null = {"I.STATUS": Cell.from_value("complete"), "I.TYPE": Cell.null()}
        tri, checks = evaluate_node(node, cells_null, resolver)
        self.assertIs(tri, Tri.FALSE)
        cm = {c.field: c for c in checks}
        self.assertEqual(cm["TYPE"].state, CellKind.NULL.value)
        self.assertEqual(cm["TYPE"].result, Tri.FALSE.value)

        # Explicit is_null matches only the explicit null cell.
        null_rule = expression_from_dict({"is_null": {"field": "TYPE"}})
        tri_null, _ = evaluate_node(null_rule, cells_null, resolver)
        self.assertIs(tri_null, Tri.TRUE)
        tri_empty, _ = evaluate_node(null_rule, {"I.TYPE": Cell.from_value("")}, resolver)
        self.assertIs(tri_empty, Tri.FALSE)
        tri_absent, _ = evaluate_node(null_rule, {}, resolver)
        self.assertIs(tri_absent, Tri.UNKNOWN)


class TestMinimalFormNarrative(unittest.TestCase):
    """The exact r1/r2 sequence from the task statement."""

    def setUp(self):
        self.store = load_store([
            ("records_min_v1.xml", "manual-v1"),
            ("records_visit2.xml", "manual-v2"),
        ])
        self.checker = make_checker(self.store)
        self.report = self.checker.check_all()

    def test_initial_state_is_pending_not_required(self):
        min_v1 = verdict(self.report, "ATT.MIN")
        self.assertEqual(min_v1["status"], STATUS_PENDING)
        self.assertEqual(min_v1["reason"], "positive_rule_pending")
        self.assertFalse(min_v1["missing"])

        trace = min_v1["traces"][0]
        self.assertEqual(trace["rule_oid"], "C.MIN.COMPLETE_BATCH")
        self.assertEqual(trace["status"], "unknown")
        r1 = row_by_repeat(trace["used_rows"], 1)
        r2 = row_by_repeat(trace["used_rows"], 2)
        self.assertEqual(r1["instance_result"], "unknown")
        self.assertEqual(r2["instance_result"], "false")

        r1_checks = check_map(r1)
        self.assertEqual(r1_checks["STATUS"]["state"], "value")
        self.assertEqual(r1_checks["STATUS"]["result"], "true")
        self.assertEqual(r1_checks["TYPE"]["state"], "absent")
        self.assertEqual(r1_checks["TYPE"]["result"], "unknown")

        r2_checks = check_map(r2)
        self.assertEqual(r2_checks["TYPE"]["state"], "value")
        self.assertEqual(r2_checks["TYPE"]["value"], "batch")
        self.assertEqual(r2_checks["TYPE"]["result"], "true")
        self.assertEqual(r2_checks["STATUS"]["state"], "value")
        self.assertEqual(r2_checks["STATUS"]["value"], "")
        self.assertEqual(r2_checks["STATUS"]["result"], "false")

        # The engine evaluates instances, never a merged column table: no row
        # ever has both values in the base record.
        for used in trace["used_rows"]:
            results = {c["field"]: c["result"] for c in used["field_checks"]}
            if used["repeat_key"] == "1":
                self.assertNotEqual(results.get("TYPE"), "true")
            if used["repeat_key"] == "2":
                self.assertNotEqual(results.get("STATUS"), "true")

        self.assertTrue(any(b["code"] == "field_input_pending"
                            and b["repeat_key"] == "1" and b["field"] == "TYPE"
                            for b in min_v1["blockers"]))

    def test_r1_type_supplement_confirms_required_with_original_rows(self):
        self.store.apply_record(load_manual_record(
            str(FIX / "rev_r1_type_batch.xml"), source_id="rev-r1-type-batch"))
        report = self.checker.check_all()
        min_v1 = verdict(report, "ATT.MIN")

        self.assertEqual(min_v1["status"], STATUS_REQUIRED)
        self.assertEqual(min_v1["reason"], "positive_rule_true")
        self.assertTrue(min_v1["missing"])
        self.assertEqual(min_v1["missing_item"]["location"],
                         "archive/VE.V1/F.MIN/min_repeat_form.pdf")
        self.assertEqual(report.summary["missing"], 1)

        trace = min_v1["traces"][0]
        self.assertEqual(trace["status"], "true")
        r1 = row_by_repeat(trace["used_rows"], 1)
        self.assertEqual(r1["instance_result"], "true")
        r1_checks = check_map(r1)
        self.assertEqual(r1_checks["TYPE"]["state"], "value")
        self.assertEqual(r1_checks["TYPE"]["value"], "batch")
        self.assertEqual(r1_checks["TYPE"]["result"], "true")

        # Actual original rows used, with per-source provenance.
        self.assertEqual(set(r1["sources"]), {"manual-v1", "rev-r1-type-batch"})
        original_sources = {row["source_id"]: row for row in r1["original_rows"]}
        self.assertEqual(original_sources["manual-v1"]["columns"], ["I.MIN.STATUS"])
        self.assertEqual(original_sources["manual-v1"]["values"],
                         {"I.MIN.STATUS": {"value": "complete", "is_null": None}})
        self.assertEqual(original_sources["rev-r1-type-batch"]["columns"], ["I.MIN.TYPE"])
        self.assertEqual(original_sources["rev-r1-type-batch"]["values"],
                         {"I.MIN.TYPE": {"value": "batch", "is_null": None}})

    def test_rev2_r2_status_correction_keeps_r1_confirmation(self):
        self.store.apply_record(load_manual_record(
            str(FIX / "rev_r1_type_batch.xml"), source_id="rev-r1-type-batch"))
        self.store.apply_record(load_manual_record(
            str(FIX / "rev_r2_status_complete.xml"), source_id="rev-r2-status"))
        report = self.checker.check_all()
        min_v1 = verdict(report, "ATT.MIN")
        self.assertEqual(min_v1["status"], STATUS_REQUIRED)

        # r1 merged cells and provenance are untouched by the r2-only patch.
        r1_merged = self.store.get_row("VE.V1", "F.MIN", "1")
        self.assertEqual(r1_merged.cells["I.MIN.STATUS"].value, "complete")
        self.assertEqual(r1_merged.cells["I.MIN.STATUS"].source_id, "manual-v1")
        self.assertEqual(r1_merged.cells["I.MIN.TYPE"].value, "batch")
        self.assertEqual(r1_merged.cells["I.MIN.TYPE"].source_id, "rev-r1-type-batch")

        trace = min_v1["traces"][0]
        r1 = row_by_repeat(trace["used_rows"], 1)
        r2 = row_by_repeat(trace["used_rows"], 2)
        self.assertEqual(r1["instance_result"], "true")
        self.assertEqual(r2["instance_result"], "true")
        r2_checks = check_map(r2)
        self.assertEqual(r2_checks["STATUS"]["value"], "complete")
        self.assertEqual(r2_checks["STATUS"]["result"], "true")
        self.assertEqual(r2_checks["TYPE"]["value"], "batch")
        self.assertEqual(set(r2["sources"]), {"manual-v1", "rev-r2-status"})
        original_sources = {row["source_id"]: row for row in r2["original_rows"]}
        self.assertIn("rev-r2-status", original_sources)
        self.assertEqual(original_sources["rev-r2-status"]["values"],
                         {"I.MIN.STATUS": {"value": "complete", "is_null": None}})
        # Unmentioned column TYPE keeps the base value.
        self.assertEqual(original_sources["manual-v1"]["values"]["I.MIN.TYPE"]["value"], "batch")

    def test_r1_type_null_makes_equality_false_and_is_null_rule_matches(self):
        store = load_store([
            ("records_min_v1.xml", "manual-v1"),
            ("records_visit2.xml", "manual-v2"),
            ("rev_r1_type_batch.xml", "rev-r1-type-batch"),
            ("rev_r1_type_null.xml", "rev-r1-type-null"),
        ])
        report = make_checker(store).check_all()

        r1_merged = store.get_row("VE.V1", "F.MIN", "1")
        self.assertEqual(r1_merged.cells["I.MIN.TYPE"].kind.value, "null")
        self.assertEqual(r1_merged.cells["I.MIN.TYPE"].source_id, "rev-r1-type-null")

        min_v1 = verdict(report, "ATT.MIN")
        trace = min_v1["traces"][0]
        r1 = row_by_repeat(trace["used_rows"], 1)
        type_check = check_map(r1)["TYPE"]
        self.assertEqual(type_check["state"], "null")
        self.assertEqual(type_check["result"], "false")
        # With r2 status still empty (no rev2 in this chain), the exists rule
        # is definitively false after the explicit null.
        self.assertEqual(trace["status"], "false")
        self.assertEqual(min_v1["status"], STATUS_NOT_REQUIRED)

        null_note = verdict(report, "ATT.NULLNOTE")
        self.assertEqual(null_note["status"], STATUS_REQUIRED)
        self.assertTrue(null_note["missing"])
        null_trace = null_note["traces"][0]
        self.assertEqual(null_trace["status"], "true")
        null_r1 = row_by_repeat(null_trace["used_rows"], 1)
        self.assertEqual(check_map(null_r1)["TYPE"]["result"], "true")

        # The downstream attachment's actual condition is recomputed: the
        # r1-conjunction exemption is now false, so the positive rule participates.
        follow = verdict(report, "ATT.FOLLOW")
        self.assertEqual(follow["status"], STATUS_REQUIRED)
        self.assertEqual(follow["reason"], "positive_rule_true")
        exc_trace = next(t for t in follow["traces"] if t["role"] == "exception")
        pos_trace = next(t for t in follow["traces"] if t["role"] == "positive")
        self.assertEqual(exc_trace["status"], "false")
        self.assertTrue(pos_trace["participates"])
        self.assertTrue(follow["received"])  # location is in receipts_main

    def test_other_visit_reuse_does_not_borrow_inputs(self):
        report = self.report  # base + visit2 already loaded in setUp
        v2 = verdict(report, "ATT.MIN.V2")
        self.assertEqual(v2["status"], STATUS_NOT_REQUIRED)
        self.assertEqual(v2["reason"], "positive_rule_false")
        trace = v2["traces"][0]
        self.assertEqual(trace["context"]["visit_oid"], "VE.V2")
        v2_rows = trace["used_rows"]
        self.assertEqual({r["repeat_key"] for r in v2_rows}, {"1", "2"})
        for row in v2_rows:
            self.assertEqual(row["visit_oid"], "VE.V2")
        v2_r1 = row_by_repeat(v2_rows, 1)
        self.assertEqual(check_map(v2_r1)["TYPE"]["value"], "paper")

        v1 = verdict(report, "ATT.MIN")
        for row in v1["traces"][0]["used_rows"]:
            self.assertEqual(row["visit_oid"], "VE.V1")
        # Same condition OID is shared by both bindings; contexts differ.
        self.assertEqual(v1["traces"][0]["rule_oid"], "C.MIN.COMPLETE_BATCH")
        self.assertEqual(v2["traces"][0]["rule_oid"], "C.MIN.COMPLETE_BATCH")

    def test_follow_exemption_transitions_pending_to_exempt_and_recomputes(self):
        # Base: exemption over r1 is unknown -> FOLLOW stays pending.
        follow0 = verdict(self.report, "ATT.FOLLOW")
        self.assertEqual(follow0["status"], STATUS_PENDING)
        self.assertEqual(follow0["reason"], "exception_pending_gate")
        exc0 = next(t for t in follow0["traces"] if t["role"] == "exception")
        self.assertEqual(exc0["status"], "unknown")
        pos0 = next(t for t in follow0["traces"] if t["role"] == "positive")
        self.assertEqual(pos0["status"], "true")
        self.assertTrue(pos0["participates"])

        # Supplement r1 TYPE=batch: the r1 conjunction becomes true -> exempt.
        self.store.apply_record(load_manual_record(
            str(FIX / "rev_r1_type_batch.xml"), source_id="rev-r1-type-batch"))
        report1 = self.checker.check_all()
        follow1 = verdict(report1, "ATT.FOLLOW")
        self.assertEqual(follow1["status"], STATUS_NOT_REQUIRED)
        self.assertEqual(follow1["reason"], "collection_exception_true")
        exc1 = next(t for t in follow1["traces"] if t["role"] == "exception")
        pos1 = next(t for t in follow1["traces"] if t["role"] == "positive")
        self.assertEqual(exc1["status"], "true")
        self.assertFalse(pos1["participates"])
        self.assertIn("不参与", pos1.get("participation_note", ""))
        # The exemption reads exactly r1 of F.MIN, not r2 or V2.
        self.assertEqual(exc1["context"]["form_oid"], "F.MIN")
        self.assertEqual(exc1["context"]["repeat_key"], "1")
        self.assertEqual(exc1["context"]["aggregate"], "row")
        self.assertEqual([r["repeat_key"] for r in exc1["used_rows"]], ["1"])


class TestXmlJsonEquivalence(unittest.TestCase):
    CHAINS = [
        [("records_min_v1", "manual-v1"), ("records_visit2", "manual-v2")],
        [("records_min_v1", "manual-v1"), ("records_visit2", "manual-v2"),
         ("rev_r1_type_batch", "rev-r1-type-batch")],
        [("records_min_v1", "manual-v1"), ("records_visit2", "manual-v2"),
         ("rev_r1_type_batch", "rev-r1-type-batch"),
         ("rev_r2_status_complete", "rev-r2-status")],
        [("records_min_v1", "manual-v1"), ("records_visit2", "manual-v2"),
         ("rev_r1_type_batch", "rev-r1-type-batch"),
         ("rev_r1_type_null", "rev-r1-type-null")],
    ]

    def _projection(self, report):
        projected = {}
        for aid, v in report.verdicts.items():
            projected[aid] = {
                "status": v["status"],
                "reason": v["reason"],
                "required_tri": v["required_tri"],
                "received": v["received"],
                "missing": v["missing"],
                "errors": [e["code"] for e in v["errors"]],
                "traces": [],
            }
            for t in v["traces"]:
                projected[aid]["traces"].append({
                    "role": t["role"],
                    "oid": t["rule_oid"],
                    "status": t["status"],
                    "context": t["context"],
                    "participates": t.get("participates"),
                    "blockers": sorted(b.get("code", "") for b in t["blockers"]),
                    "rows": [
                        {
                            "triple": (r["visit_oid"], r["form_oid"], r["repeat_key"]),
                            "result": r["instance_result"],
                            "checks": [(c["field"], c["state"], c["value"], c["result"])
                                       for c in r["field_checks"]],
                            "sources": r["sources"],
                        }
                        for r in t["used_rows"]
                    ],
                })
        return projected

    def test_xml_and_json_reread_give_same_results(self):
        template = TemplateModel.load(str(FIX / "template_archive.xml"))
        catalog = load_catalog(str(FIX / "catalog_main.json"))
        receipts = ReceiptLedger.load(str(FIX / "receipts_main.json"))
        for chain in self.CHAINS:
            with self.subTest(chain=[name for name, _ in chain]):
                xml_store = RecordStore()
                json_store = RecordStore()
                for stem, sid in chain:
                    xml_store.apply_record(load_manual_record(
                        str(FIX / f"{stem}.xml"), source_id=sid))
                    json_store.apply_record(load_manual_record(
                        str(FIX / f"{stem}.json"), source_id=sid))
                xml_report = ArchiveCompletenessChecker(catalog, template, xml_store, receipts).check_all()
                json_report = ArchiveCompletenessChecker(catalog, template, json_store, receipts).check_all()
                self.assertEqual(self._projection(xml_report), self._projection(json_report))
                self.assertEqual(xml_report.summary, json_report.summary)

    def test_template_json_loads_same_condition_library(self):
        tpl_xml = TemplateModel.load(str(FIX / "template_archive.xml"))
        tpl_json = TemplateModel.load(str(FIX / "template_archive.json"))
        self.assertEqual(set(tpl_xml.conditions), set(tpl_json.conditions))
        for oid, entry in tpl_xml.conditions.items():
            other = tpl_json.conditions[oid]
            self.assertEqual(entry.expression is None, other.expression is None)
            if entry.expression is not None:
                self.assertEqual(entry.expression.to_dict(), other.expression.to_dict())
        self.assertEqual(set(tpl_xml.exception_refs), set(tpl_json.exception_refs))


class TestRoleSeparation(unittest.TestCase):
    def test_same_condition_oid_means_exempt_as_exception_but_required_as_positive(self):
        store = load_store([
            ("records_min_v1.xml", "manual-v1"),
            ("rev_r1_type_batch.xml", "rev-r1-type-batch"),
        ])
        catalog = catalog_from_dict({
            "catalog_oid": "CAT.ROLE.SEPARATION",
            "bindings": [
                {
                    "attachment_id": "ATT.EXC.ONLY",
                    "location": "archive/role/exc-only.pdf",
                    "visit_oid": "VE.V1", "form_oid": "F.MIN",
                    "repeat_key": "1", "aggregate": "row",
                    "exception_condition_oid": "C.FOLLOW.EXC.R1",
                },
                {
                    "attachment_id": "ATT.POS.SAME",
                    "location": "archive/role/pos-same-oid.pdf",
                    "visit_oid": "VE.V1", "form_oid": "F.MIN",
                    "repeat_key": "1", "aggregate": "row",
                    "positive_rules": ["C.FOLLOW.EXC.R1"],
                },
            ],
        })
        report = make_checker(store, catalog=catalog, receipts=ReceiptLedger()).check_all()
        exc_only = verdict(report, "ATT.EXC.ONLY")
        pos_same = verdict(report, "ATT.POS.SAME")
        self.assertEqual(exc_only["status"], STATUS_NOT_REQUIRED)
        self.assertEqual(exc_only["reason"], "collection_exception_true")
        self.assertEqual(pos_same["status"], STATUS_REQUIRED)
        self.assertEqual(pos_same["reason"], "positive_rule_true")
        self.assertTrue(pos_same["missing"])
        # The exception reference is a registered CollectionExceptionConditionOID.
        template = TemplateModel.load(str(FIX / "template_archive.xml"))
        self.assertTrue(template.is_registered_exception("C.FOLLOW.EXC.R1"))


class TestCycleCatalog(unittest.TestCase):
    def setUp(self):
        self.store = load_store([("records_min_v1.xml", "manual-v1")])

    def test_cycle_and_downstream_rejected_independent_verified(self):
        catalog = load_catalog(str(FIX / "catalog_cycle.json"))
        report = make_checker(self.store, catalog=catalog).check_all()

        self.assertEqual(report.graph["cycles"], [["ATT.C1", "ATT.C2"]])
        self.assertEqual(set(report.graph["rejected_nodes"]),
                         {"ATT.C1", "ATT.C2", "ATT.DOWN"})

        c1 = verdict(report, "ATT.C1")
        c2 = verdict(report, "ATT.C2")
        down = verdict(report, "ATT.DOWN")
        indep = verdict(report, "ATT.INDEP")

        self.assertEqual(c1["status"], STATUS_REJECTED)
        self.assertEqual(c1["errors"][0]["code"], "dependency_cycle")
        self.assertEqual(c2["status"], STATUS_REJECTED)
        self.assertEqual(c2["errors"][0]["code"], "dependency_cycle")
        self.assertEqual(down["status"], STATUS_REJECTED)
        self.assertEqual(down["errors"][0]["code"], "dependency_in_cycle_downstream")

        # Independent attachment is evaluated normally and its receipt is on
        # the ledger (receipts_main contains archive/cycle/independent.pdf).
        self.assertEqual(indep["status"], STATUS_REQUIRED)
        self.assertEqual(indep["reason"], "positive_rule_true")
        self.assertTrue(indep["received"])
        self.assertFalse(indep["missing"])
        self.assertEqual(indep["traces"][0]["used_rows"][0]["repeat_key"], "1")

        rejected_ids = {item["attachment_id"] for item in report.rejected_items}
        self.assertEqual(rejected_ids, {"ATT.C1", "ATT.C2", "ATT.DOWN"})
        missing_ids = {item["attachment_id"] for item in report.missing_items}
        self.assertNotIn("ATT.INDEP", missing_ids)
        self.assertNotIn("ATT.C1", missing_ids)

    def test_xml_catalog_twin_has_same_cycle_analysis(self):
        catalog_json = load_catalog(str(FIX / "catalog_cycle.json"))
        catalog_xml = load_catalog(str(FIX / "catalog_cycle.xml"))
        from odmlib.archive_check.catalog import analyze_dependencies
        gj = analyze_dependencies(catalog_json)
        gx = analyze_dependencies(catalog_xml)
        self.assertEqual(gj.cycles, gx.cycles)
        self.assertEqual(gj.rejected_nodes, gx.rejected_nodes)
        report = make_checker(self.store, catalog=catalog_xml).check_all()
        self.assertEqual(verdict(report, "ATT.INDEP")["status"], STATUS_REQUIRED)
        self.assertEqual(verdict(report, "ATT.C1")["status"], STATUS_REJECTED)


class TestUnsupportedContext(unittest.TestCase):
    def test_unsupported_raw_expression_and_unregistered_field(self):
        store = load_store([("records_min_v1.xml", "manual-v1")])
        catalog = load_catalog(str(FIX / "catalog_unsupported.json"))
        report = make_checker(store, catalog=catalog, receipts=ReceiptLedger()).check_all()

        bad_raw = verdict(report, "ATT.BAD.RAW")
        self.assertEqual(bad_raw["status"], STATUS_REJECTED)
        self.assertEqual(bad_raw["errors"][0]["code"], "rule_expression_unsupported")
        self.assertIn("白名单", bad_raw["errors"][0]["message"])

        bad_field = verdict(report, "ATT.BAD.FIELD")
        self.assertEqual(bad_field["status"], STATUS_REJECTED)
        self.assertEqual(bad_field["errors"][0]["code"], "field_not_registered")

        ok = verdict(report, "ATT.INDEP.OK")
        self.assertNotEqual(ok["status"], STATUS_REJECTED)
        self.assertEqual(ok["status"], STATUS_PENDING)

    def test_malicious_expression_never_executes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            canary = tmp_path / "canary.marker"
            malicious = (
                f"__import__('pathlib').Path({str(canary)!r}).write_text('ran')"
            )
            root = ODM.ODM(
                FileOID="ODM.CANARY", FileType="Snapshot",
                CreationDateTime="2026-12-04T00:00:00", ODMVersion="1.3.2",
                Study=[ODM.Study(
                    OID="ST.CANARY",
                    MetaDataVersion=[ODM.MetaDataVersion(
                        OID="MDV.CANARY", Name="canary",
                        ConditionDef=[ODM.ConditionDef(
                            OID="C.CANARY", Name="canary-rule",
                            FormalExpression=[ODM.FormalExpression(
                                Context="Python 3.7", _content=malicious)],
                        )],
                    )],
                )],
            )
            tpl_path = tmp_path / "template_canary.xml"
            tpl_path.write_text(root.to_xml_string(xml_declaration=True), encoding="utf-8")

            # Loading the template parses expressions safely and must not run text.
            template = TemplateModel.load(str(tpl_path))
            self.assertFalse(canary.exists())
            entry = template.conditions["C.CANARY"]
            self.assertIsNone(entry.expression)
            self.assertIsNotNone(entry.unsupported_reason)

            catalog = catalog_from_dict({
                "catalog_oid": "CAT.CANARY",
                "bindings": [{
                    "attachment_id": "ATT.CANARY",
                    "location": "archive/canary.pdf",
                    "visit_oid": "VE.V1", "form_oid": "F.MIN",
                    "positive_rules": ["C.CANARY"],
                }],
            })
            store = RecordStore()
            report = ArchiveCompletenessChecker(catalog, template, store, ReceiptLedger()).check_all()
            self.assertEqual(verdict(report, "ATT.CANARY")["status"], STATUS_REJECTED)
            self.assertFalse(canary.exists())

    def test_xml_unsupported_catalog_loads(self):
        catalog = load_catalog(str(FIX / "catalog_unsupported.xml"))
        store = load_store([("records_min_v1.xml", "manual-v1")])
        report = make_checker(store, catalog=catalog, receipts=ReceiptLedger()).check_all()
        self.assertEqual(verdict(report, "ATT.BAD.RAW")["status"], STATUS_REJECTED)
        self.assertEqual(verdict(report, "ATT.BAD.FIELD")["status"], STATUS_REJECTED)


class TestReportAndCli(unittest.TestCase):
    def test_text_report_contains_per_visit_verdicts_and_rows(self):
        store = load_store([
            ("records_min_v1.xml", "manual-v1"),
            ("records_visit2.xml", "manual-v2"),
        ])
        report = make_checker(store).check_all()
        text = render_text(report)
        self.assertIn("试验档案交齐核查报告", text)
        self.assertIn("■ 访视 VE.V1", text)
        self.assertIn("■ 访视 VE.V2", text)
        self.assertIn("【只待输入】", text)
        self.assertIn("【确定不需】", text)
        self.assertIn("repeat=1", text)
        self.assertIn("manual-v1", text)
        self.assertIn("原始记录 manual-v1", text)

    def test_cli_json_output(self):
        from odmlib.archive_check.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            rc = main([
                "check",
                "--catalog", str(FIX / "catalog_main.json"),
                "--template", str(FIX / "template_archive.xml"),
                "--record", str(FIX / "records_min_v1.xml"),
                "--record", str(FIX / "records_visit2.xml"),
                "--receipts", str(FIX / "receipts_main.json"),
                "--format", "json",
                "--output", str(out),
            ])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["pending_input"], 3)
            self.assertEqual(data["summary"]["not_required"], 1)
            self.assertIn("missing_items", data)

    def test_demo_script_runs_end_to_end(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "archive_check_demo.py")],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr[-2000:])
        self.assertIn("阶段", proc.stdout)
        self.assertIn("ALL DEMO ASSERTIONS PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
