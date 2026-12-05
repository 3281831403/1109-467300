"""Tests for the synthetic collection audit engine, fixture and reports.

The tests replay the deterministic five-record ODM chain and pin down the
three audit scenarios:

1. a YES-opened form signed at YES is currently hidden after a NO correction,
   while the as-entered value stays defensible;
2. a form that never existed in a signed-off visit stays unprovable even when
   a late row satisfies the opening condition;
3. a later visit reusing the same form and repeat keys stays a separate
   occurrence.
"""
import os
import tempfile
import unittest
from pathlib import Path

import odmlib.odm_1_3_2.model as ODM
from odmlib.odm_parser import ODMSchemaValidator

import audit.fixture as fixture
from audit.engine import (
    CollectionAuditor,
    DisplayStatus,
    evaluate_condition,
    load_odm,
)
from audit import report


class CollectionAuditTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp_dir.cleanup)
        cls.paths = fixture.build_study_files(cls.temp_dir.name)
        cls.roots = [load_odm(path) for path in cls.paths]
        cls.before_xml = {root.FileOID: root.to_xml_string() for root in cls.roots}
        cls.reconstruction = CollectionAuditor(cls.roots).audit()

    def _finding(self, event_repeat_key, form_oid, form_repeat_key=None, scope="Form", item_oid=None):
        for finding in self.reconstruction.findings:
            if (
                finding.study_event_repeat_key == event_repeat_key
                and finding.form_oid == form_oid
                and (finding.form_repeat_key or None) == form_repeat_key
                and finding.scope == scope
                and (finding.item_oid or None) == item_oid
            ):
                return finding
        self.fail(f"no finding for V{event_repeat_key} {form_oid} {scope} {item_oid}")

    # ------------------------------------------------------------- chain order
    def test_published_states_follow_prior_file_chain(self):
        oids = [state.file_oid for state in self.reconstruction.published_states]
        self.assertEqual(
            oids,
            [
                "ODM.AUDIT.F1",
                "ODM.AUDIT.F2",
                "ODM.AUDIT.F3",
                "ODM.AUDIT.F4",
                "ODM.AUDIT.F5",
            ],
        )
        self.assertEqual(self.reconstruction.published_states[0].file_type, "Snapshot")
        self.assertTrue(
            all(state.file_type == "Transactional" for state in self.reconstruction.published_states[1:])
        )
        priors = [state.prior_file_oid for state in self.reconstruction.published_states]
        self.assertEqual(priors, [None, "ODM.AUDIT.F1", "ODM.AUDIT.F2", "ODM.AUDIT.F3", "ODM.AUDIT.F4"])

    def test_generated_files_are_schema_valid(self):
        validator = ODMSchemaValidator(standard="odm", version="1.3.2")
        for path in self.paths:
            self.assertIsNone(validator.validate_file(str(path)))

    # --------------------------------------------------------- scenario 1: YES/NO
    def test_signed_yes_form_was_displayable_but_currently_hidden(self):
        finding = self._finding("1", fixture.FOLLOWUP_FORM, form_repeat_key="1")
        self.assertTrue(finding.form_ever_present)
        self.assertTrue(finding.form_currently_present)
        self.assertEqual(finding.as_entered_status, DisplayStatus.DISPLAYABLE)
        self.assertEqual(finding.current_status, DisplayStatus.HIDDEN)
        self.assertIn("IT.PREQUYN='YES'", finding.as_entered_controller_value)
        self.assertIn("IT.PREQUYN='NO'", finding.current_controller_value)
        # The as-entered judgment is anchored to the actual closing signature.
        self.assertEqual(finding.as_entered_evaluated_at, "2026-01-10T09:10:00")
        self.assertEqual(finding.as_entered_reference_file, "ODM.AUDIT.F1")

    def test_governed_field_keeps_as_entered_value_with_current_preview_hidden(self):
        finding = self._finding(
            "1", fixture.FOLLOWUP_FORM, form_repeat_key="1", scope="Item", item_oid=fixture.FUDESC_ITEM
        )
        self.assertEqual(finding.as_entered_status, DisplayStatus.DISPLAYABLE)
        self.assertEqual(finding.current_status, DisplayStatus.HIDDEN)
        details = " ".join(evidence.detail for evidence in finding.evidence)
        # The post-close backfill must be traceable as an Update action.
        self.assertIn("follow-up note backfilled after close", details)
        self.assertIn("Source document correction", details)

    def test_each_judgment_carries_definition_and_publication_evidence(self):
        finding = self._finding("1", fixture.FOLLOWUP_FORM, form_repeat_key="1")
        kinds = {evidence.kind for evidence in finding.evidence}
        self.assertIn("definition", kinds)
        self.assertIn("action", kinds)
        self.assertIn("publication", kinds)
        definition = next(evidence for evidence in finding.evidence if evidence.kind == "definition")
        self.assertEqual(definition.ref, fixture.CONDITION_OID)
        self.assertIn("IT.PREQUYN == 'NO'", definition.detail)
        publications = [e for e in finding.evidence if e.kind == "publication"]
        self.assertEqual(len(publications), 5)

    # -------------------------------------------- scenario 2: late row, signed abort
    def test_never_instantiated_form_is_unprovable_not_materialized(self):
        finding = self._finding("2", fixture.FOLLOWUP_FORM)
        self.assertFalse(finding.form_ever_present)
        self.assertFalse(finding.form_currently_present)
        self.assertEqual(finding.as_entered_status, DisplayStatus.UNPROVABLE)
        # The late YES row makes the current preview eligible, but history cannot change.
        self.assertEqual(finding.current_status, DisplayStatus.DISPLAYABLE)
        self.assertIsNone(finding.form_repeat_key)

    def test_unprovable_ledger_has_one_row_for_actual_visit_only(self):
        rows = self.reconstruction.unprovable_rows
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.study_event_repeat_key, "2")
        self.assertEqual(row.form_oid, fixture.FOLLOWUP_FORM)
        # Every published ODM record maps back to this actual occurrence.
        self.assertEqual(len(row.published_state_results), 5)
        statuses = [result["status"] for result in row.published_state_results]
        self.assertEqual(
            statuses,
            [
                DisplayStatus.UNPROVABLE.value,
                DisplayStatus.UNPROVABLE.value,
                DisplayStatus.UNPROVABLE.value,
                DisplayStatus.DISPLAYABLE.value,
                DisplayStatus.DISPLAYABLE.value,
            ],
        )

    def test_abort_signature_anchors_the_closed_visit(self):
        finding = self._finding("2", fixture.SCREEN_FORM)
        self.assertEqual(finding.as_entered_evaluated_at, "2026-02-01T10:10:00")
        details = " ".join(
            evidence.detail for evidence in finding.evidence if evidence.kind == "action"
        )
        self.assertIn(fixture.ABORT_SIGNATURE, details)

    # --------------------------------------- scenario 3: reused form/repeat keys
    def test_later_visit_with_same_keys_is_a_distinct_occurrence(self):
        visit_one = self._finding("1", fixture.FOLLOWUP_FORM, form_repeat_key="1")
        visit_three = self._finding("3", fixture.FOLLOWUP_FORM, form_repeat_key="1")
        self.assertNotEqual(visit_one.occurrence_key, visit_three.occurrence_key)
        self.assertEqual(visit_three.as_entered_status, DisplayStatus.DISPLAYABLE)
        self.assertEqual(visit_three.current_status, DisplayStatus.DISPLAYABLE)
        visit_three_item = self._finding(
            "3",
            fixture.FOLLOWUP_FORM,
            form_repeat_key="1",
            scope="Item",
            item_oid=fixture.FUDESC_ITEM,
        )
        details = " ".join(
            evidence.detail for evidence in visit_three_item.evidence if evidence.kind == "action"
        )
        self.assertIn("visit 3 own follow-up entry", details)
        self.assertNotIn("backfilled", details)

    def test_no_phantom_unprovable_rows_for_visits_with_real_forms(self):
        unprovable_visits = {
            row.study_event_repeat_key for row in self.reconstruction.unprovable_rows
        }
        self.assertEqual(unprovable_visits, {"2"})

    # ------------------------------------------------------------- read-only
    def test_audit_does_not_mutate_source_odm_objects(self):
        for root in self.roots:
            self.assertEqual(root.to_xml_string(), self.before_xml[root.FileOID])

    def test_no_anomalies_for_well_formed_chain(self):
        self.assertEqual(self.reconstruction.anomalies, [])

    # ---------------------------------------------------------------- reports
    def test_report_bundle_shape(self):
        findings = report.finding_rows(self.reconstruction)
        self.assertEqual(len(findings), len(self.reconstruction.findings))
        self.assertEqual(set(findings[0]), set(report.FINDING_COLUMNS))
        publications = report.unprovable_publication_rows(self.reconstruction)
        self.assertEqual(len(publications), 5)
        self.assertEqual(set(publications[0]), set(report.PUBLICATION_COLUMNS))
        states = report.published_state_rows(self.reconstruction)
        self.assertEqual(len(states), 5)

    def test_csv_bundle_and_markdown_written(self):
        out_dir = Path(self.temp_dir.name) / "ledgers"
        paths = report.write_csv_bundle(self.reconstruction, out_dir)
        self.assertEqual(len(paths), 4)
        self.assertTrue(all(path.exists() for path in paths))
        markdown = report.render_markdown(self.reconstruction)
        self.assertIn("双视角稽核明细", markdown)
        self.assertIn("无法证明是否显示过的表", markdown)
        self.assertIn("ODM.AUDIT.F4", markdown)


class ConditionEvaluatorTestCase(unittest.TestCase):
    def test_equality_and_inequality(self):
        self.assertTrue(evaluate_condition("IT.X == 'YES'", {"IT.X": "YES"}))
        self.assertFalse(evaluate_condition("IT.X == 'YES'", {"IT.X": "NO"}))
        self.assertTrue(evaluate_condition("IT.X != 'NO'", {"IT.X": "YES"}))

    def test_and_or(self):
        expression = "IT.A == 'YES' and IT.B != 'NO'"
        self.assertTrue(evaluate_condition(expression, {"IT.A": "YES", "IT.B": "YES"}))
        self.assertFalse(evaluate_condition(expression, {"IT.A": "YES", "IT.B": "NO"}))
        self.assertTrue(
            evaluate_condition("IT.A == 'YES' or IT.B == 'YES'", {"IT.A": "NO", "IT.B": "YES"})
        )

    def test_missing_value_and_unknown_dialect_are_unprovable(self):
        self.assertIsNone(evaluate_condition("IT.X == 'YES'", {}))
        self.assertIsNone(evaluate_condition("IT.X > 1", {"IT.X": "2"}))
        self.assertIsNone(
            evaluate_condition(
                "IT.A == 'YES' and IT.B == 'YES' or IT.C == 'NO'",
                {"IT.A": "YES", "IT.B": "YES", "IT.C": "NO"},
            )
        )


class TransactionSemanticsTestCase(unittest.TestCase):
    def _chain_with_remove(self):
        # Visit 1 follow-up form is inserted then removed in a later record.
        insert_item = fixture._item(fixture.PREQUYN_ITEM, "YES", "2026-01-10T09:00:00")
        screen = ODM.FormData(
            FormOID=fixture.SCREEN_FORM,
            ItemGroupData=[
                ODM.ItemGroupData(
                    ItemGroupOID=fixture.SCREEN_GROUP,
                    ItemGroupRepeatKey="1",
                    ItemData=[insert_item],
                )
            ],
        )
        followup = ODM.FormData(
            FormOID=fixture.FOLLOWUP_FORM,
            FormRepeatKey="1",
            ItemGroupData=[
                ODM.ItemGroupData(
                    ItemGroupOID=fixture.FOLLOWUP_GROUP,
                    ItemGroupRepeatKey="1",
                    ItemData=[
                        fixture._item(fixture.FUDESC_ITEM, "kept briefly", "2026-01-10T09:05:00")
                    ],
                )
            ],
        )
        first = fixture._root(
            "ODM.REMOVE.F1",
            "2026-01-10T12:00:00",
            "Snapshot",
            [
                fixture._clinical_data(
                    [
                        ODM.SubjectData(
                            SubjectKey=fixture.SUBJECT_KEY,
                            StudyEventData=[
                                ODM.StudyEventData(
                                    StudyEventOID=fixture.EVENT_OID,
                                    StudyEventRepeatKey="1",
                                    FormData=[screen, followup],
                                )
                            ],
                        )
                    ]
                )
            ],
            include_study=True,
        )
        removal = ODM.FormData(
            FormOID=fixture.FOLLOWUP_FORM, FormRepeatKey="1", TransactionType="Remove"
        )
        second = fixture._root(
            "ODM.REMOVE.F2",
            "2026-01-11T12:00:00",
            "Transactional",
            [
                fixture._clinical_data(
                    [
                        ODM.SubjectData(
                            SubjectKey=fixture.SUBJECT_KEY,
                            TransactionType="Update",
                            StudyEventData=[
                                ODM.StudyEventData(
                                    StudyEventOID=fixture.EVENT_OID,
                                    StudyEventRepeatKey="1",
                                    TransactionType="Update",
                                    FormData=[removal],
                                )
                            ],
                        )
                    ]
                )
            ],
            prior_file_oid="ODM.REMOVE.F1",
        )
        return first, second

    def test_removed_form_was_present_but_is_currently_gone(self):
        first, second = self._chain_with_remove()
        reconstruction = CollectionAuditor([first, second]).audit()
        finding = next(
            f
            for f in reconstruction.findings
            if f.study_event_repeat_key == "1"
            and f.form_oid == fixture.FOLLOWUP_FORM
            and f.form_repeat_key == "1"
        )
        self.assertTrue(finding.form_ever_present)
        self.assertFalse(finding.form_currently_present)
        # A removed real form is an auditable history, not an unprovable phantom.
        self.assertEqual(
            [row.study_event_repeat_key for row in reconstruction.unprovable_rows], []
        )


if __name__ == "__main__":
    unittest.main()
