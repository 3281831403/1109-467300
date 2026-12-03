"""
Verification suite for the GSB1109-PERSONAL-59434 ordered acceptance engine.

Every business rule from the hand-off narrative is exercised against BOTH the
ordinary XBRL fixture (``tests/data/acceptance/xbrl/report-ordinary.xml``)
and the inline XBRL fixture (``tests/data/acceptance/ixbrl/report-inline.html``):

* two accounts share one original context; only the first gets Port=X default;
* explicit default values stay in the original record with ``explicit`` source;
* shadowed ``t:Bay`` QName typedMember resolves to the isolated Bay and fires
  the linked prohibition; the sibling-namespace plain text ``t:Bay`` does not;
* QName / decimal / literal-text typed sub-domains are the only supported ones;
* a correction revokes two sub-table permissions and grants a third while
  preserving fact order and original occurrence identity (no period-new facts);
* the second account's old receipt stays queryable and the original contexts
  are never rewritten;
* the written report artifact can be re-read per fact with actual sub-tables,
  adopted row, active prohibition and missing dimension.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from xbrl.acceptance.extractor import extract_ixbrl_file, extract_xbrl_file, extract_xbrl_text
from xbrl.acceptance.handoff import catalog_from_dict, load_handoff
from xbrl.acceptance.engine import evaluate_document
from xbrl.acceptance.ledger import SubmissionLedger
from xbrl.acceptance.runner import DEFAULT_FIXTURE_DIR, build_report, fact_views, load_report, main, write_artifacts

FIXTURE_DIR = Path(__file__).parent / "data" / "acceptance"
ORDINARY_XML = FIXTURE_DIR / "xbrl" / "report-ordinary.xml"
INLINE_HTML = FIXTURE_DIR / "ixbrl" / "report-inline.html"

EX_NS = "http://gsb1109.example/2026/report"
PORT_NS = "http://gsb1109.example/2026/dim/port"
ORG_NS = "http://gsb1109.example/2026/dim/org"
BAY_NS = "http://gsb1109.example/2026/dim/bay"
ISO_NS = "http://gsb1109.example/2026/isolated-bay"
SIB_NS = "http://gsb1109.example/2026/sibling-text"

ISO_BAY_CLAKK = f"{{{ISO_NS}}}Bay"
SIB_TEXT_CLAKK = f"{{{SIB_NS}}}TextNote"


@pytest.fixture(scope="module")
def catalog_v1():
    return load_handoff(FIXTURE_DIR / "handoff-v1.json")


@pytest.fixture(scope="module")
def catalog_v2():
    return load_handoff(FIXTURE_DIR / "handoff-v2-corrected.json")


@pytest.fixture(scope="module")
def ordinary_doc():
    return extract_xbrl_file(ORDINARY_XML, source_id="gsb59434-xbrl")


@pytest.fixture(scope="module")
def inline_doc():
    return extract_ixbrl_file(INLINE_HTML, source_id="gsb59434-ixbrl")


@pytest.fixture(scope="module")
def bundle():
    return build_report(FIXTURE_DIR)


def _view_by_ordinal(result, ordinal: int):
    for view in result.views:
        if view.fact.ordinal == ordinal:
            return view
    raise KeyError(ordinal)


# ---------------------------------------------------------------------------
# Extraction and dual-format parity
# ---------------------------------------------------------------------------


class TestExtractionParity:
    def test_fixture_files_exist(self):
        assert FIXTURE_DIR.is_dir()
        assert ORDINARY_XML.is_file()
        assert INLINE_HTML.is_file()
        assert load_handoff(FIXTURE_DIR / "handoff-v1.json").version.startswith("1.")
        assert load_handoff(FIXTURE_DIR / "handoff-v2-corrected.json").version.startswith("2.")

    def test_same_context_ids_in_both_formats(self, ordinary_doc, inline_doc):
        assert set(ordinary_doc.contexts) == {
            "ctx-shared",
            "ctx-port-explicit",
            "ctx-bay",
            "ctx-sib-text",
            "ctx-decimal",
            "ctx-literal",
        }
        assert set(inline_doc.contexts) == set(ordinary_doc.contexts)

    def test_same_fact_roster_in_document_order(self, ordinary_doc, inline_doc):
        assert len(ordinary_doc.facts) == 7
        assert len(inline_doc.facts) == 7
        for ordinal, (xbrl_fact, ix_fact) in enumerate(zip(ordinary_doc.facts, inline_doc.facts), start=1):
            assert xbrl_fact.ordinal == ordinal == ix_fact.ordinal
            assert xbrl_fact.context_ref == ix_fact.context_ref
            assert xbrl_fact.concept.resolved == ix_fact.concept.resolved
            assert xbrl_fact.value_text == ix_fact.value_text
        # Inline numeric facts are recognised as numeric, text facts as text.
        by_ordinal = {fact.ordinal: fact for fact in inline_doc.facts}
        assert by_ordinal[1].value_kind == "numeric"
        assert by_ordinal[4].value_kind == "text"
        assert by_ordinal[5].concept.resolved == SIB_TEXT_CLAKK
        assert by_ordinal[5].value_text == "t:Bay"

    def test_two_accounts_share_one_original_context(self, ordinary_doc):
        shared = ordinary_doc.contexts["ctx-shared"]
        port_dims = [member for member in shared.members if member.dimension.resolved == f"{{{PORT_NS}}}PortDim"]
        assert port_dims == []  # Port genuinely absent on the shared context
        assert any(member.dimension.lexical == "org:OrgDim" for member in shared.members)
        first = next(f for f in ordinary_doc.facts if f.ordinal == 1)
        second = next(f for f in ordinary_doc.facts if f.ordinal == 2)
        assert first.context_ref == second.context_ref == "ctx-shared"
        assert first.concept.lexical == "ex:FirstAccount"
        assert second.concept.lexical == "ex:SecondAccount"

    def test_shadowed_qname_resolves_to_isolated_bay(self, ordinary_doc):
        bay_context = ordinary_doc.contexts["ctx-bay"]
        typed = [
            member
            for member in bay_context.members
            if member.kind == "typed" and member.dimension.lexical == "bay:BayDim"
        ]
        assert len(typed) == 1
        qname = typed[0].qname
        assert qname is not None
        assert qname.lexical == "t:Bay"  # lexical form untouched
        assert qname.prefix == "t"
        assert qname.local == "Bay"
        assert qname.namespace == ISO_NS  # local binding wins over root t -> sibling
        assert qname.resolved == ISO_BAY_CLAKK
        assert len(qname.chain) == 2
        assert qname.chain[0].namespace == ISO_NS
        assert qname.chain[0].node_path.endswith("ex:QNameCarrier[1]")
        assert qname.chain[1].namespace == SIB_NS
        assert qname.chain[1].node_path.endswith("/xbrli:xbrl[1]")

    def test_literal_typed_member_keeps_raw_text(self, ordinary_doc):
        literal_ctx = ordinary_doc.contexts["ctx-literal"]
        member = literal_ctx.members[0]
        assert member.kind == "typed"
        assert member.raw_text == "t:Bay"
        decimal_ctx = ordinary_doc.contexts["ctx-decimal"]
        assert decimal_ctx.members[0].raw_text == "123.45"


# ---------------------------------------------------------------------------
# Round 1 routing rules (parameterised over both formats via bundle results)
# ---------------------------------------------------------------------------


class TestRound1Routing:
    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_first_account_default_enters_summary_and_appendix(self, bundle, source_kind):
        result = bundle.results[source_kind]["round1"]
        view = _view_by_ordinal(result, 1)
        assert view.status == "released"
        assert {assignment.table for assignment in view.assignments} == {"tbl-summary", "tbl-appendix"}
        by_table = {assignment.table: assignment for assignment in view.assignments}
        summary = by_table["tbl-summary"]
        assert summary.row_id == "FA-SUMMARY-PORT"
        assert summary.optional_row is True
        assert summary.basis["applied_defaults"][0]["dimension"] == "port:PortDim"
        assert summary.basis["applied_defaults"][0]["value"] == "X"
        assert summary.basis["effective_dimensions"][0]["source"] == "default"
        assert summary.basis["effective_dimensions"][0]["member_resolved"] == f"{{{PORT_NS}}}PortX"
        # The extra Org dimension is visible but tolerated by the row.
        assert "org:OrgDim" in [item["dimension"] for item in summary.basis["extra_dimensions"]]
        appendix = by_table["tbl-appendix"]
        assert appendix.row_id == "FA-APPENDIX-OLD"
        assert appendix.basis["effective_dimensions"][0]["source"] == "default"

        adopted = {(row.table, row.row_id) for row in view.row_decisions if row.adopted}
        assert ("tbl-summary", "FA-SUMMARY-PORT") in adopted
        assert ("tbl-appendix", "FA-APPENDIX-OLD") in adopted

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_second_account_lacks_required_port(self, bundle, source_kind):
        result = bundle.results[source_kind]["round1"]
        view = _view_by_ordinal(result, 2)
        assert view.status == "incomplete"
        assert view.assignments == []
        assert view.missing_dimensions == ["port:PortDim"]
        decision = next(decision for decision in view.row_decisions if decision.row_id == "SA-SUMMARY-PORT")
        assert decision.route_allowed is False
        assert decision.missing_dimensions == ["port:PortDim"]

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_explicit_default_value_is_kept_as_explicit(self, bundle, source_kind, ordinary_doc):
        result = bundle.results[source_kind]["round1"]
        view = _view_by_ordinal(result, 3)
        assert view.status == "released"
        for assignment in view.assignments:
            effective = assignment.basis["effective_dimensions"][0]
            assert effective["source"] == "explicit"
            assert effective["value"] == f"{{{PORT_NS}}}PortX"
            assert assignment.basis["applied_defaults"] == []
        # The original extracted context still carries the explicit member;
        # defaulting never rewrites the source record.
        explicit_members = ordinary_doc.contexts["ctx-port-explicit"].members
        port_member = next(member for member in explicit_members if member.dimension.lexical == "port:PortDim")
        assert port_member.kind == "explicit"
        assert port_member.member.lexical == "port:PortX"

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_isolated_bay_prohibition_fires_and_quarantines(self, bundle, source_kind):
        result = bundle.results[source_kind]["round1"]
        view = _view_by_ordinal(result, 4)
        assert view.status == "quarantined"
        assert view.assignments == []
        assert len(view.prohibition_hits) == 1
        hit = view.prohibition_hits[0]
        assert hit.prohibition_row_id == "BP-FORBID-ISO-BAY"
        assert hit.lexical == "t:Bay"
        assert hit.resolved == ISO_BAY_CLAKK
        assert hit.target == ISO_BAY_CLAKK
        assert hit.truly_points_to_target is True
        assert hit.shadowed is True
        assert view.blocked_tables == [
            {
                "table": "tbl-bay-review",
                "table_label": "Bay 情景核验分表",
                "positive_row": "BP-REVIEW",
                "prohibition_row": "BP-FORBID-ISO-BAY",
                "hit": hit.to_dict(),
            }
        ]
        decision = next(d for d in view.row_decisions if d.row_id == "BP-REVIEW")
        assert decision.checks_passed is True
        assert decision.route_allowed is False
        assert decision.prohibition_hit is not None

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_sibling_plain_text_t_bay_does_not_trigger(self, bundle, source_kind):
        result = bundle.results[source_kind]["round1"]
        view = _view_by_ordinal(result, 5)
        assert view.status == "released"
        assert view.prohibition_hits == []
        assert {a.table for a in view.assignments} == {"tbl-text-register"}
        assert view.assignments[0].row_id == "TN-PLAIN-TEXT"
        # The prohibition is a global scan outcome only for the Bay fact.
        all_hits = result.prohibition_hits()
        assert len(all_hits) == 1
        assert all_hits[0].prohibition_row_id == "BP-FORBID-ISO-BAY"

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_decimal_and_literal_typed_kinds(self, bundle, source_kind):
        result = bundle.results[source_kind]["round1"]
        decimal_view = _view_by_ordinal(result, 6)
        literal_view = _view_by_ordinal(result, 7)
        assert decimal_view.status == "released"
        decimal_eff = decimal_view.assignments[0].basis["effective_dimensions"][0]
        assert decimal_eff["source"] == "typed"
        assert decimal_eff["representation"]["typed_kind"] == "decimal"
        assert decimal_eff["value"] == "123.45"
        assert literal_view.status == "released"
        literal_eff = literal_view.assignments[0].basis["effective_dimensions"][0]
        assert literal_eff["representation"]["typed_kind"] == "text"
        assert literal_eff["value"] == "t:Bay"
        assert literal_view.prohibition_hits == []
        assert {a.table for a in decimal_view.assignments} == {"tbl-typed-values"}
        assert {a.table for a in literal_view.assignments} == {"tbl-typed-values"}

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_multi_table_bases_keep_one_original_occurrence(self, bundle, source_kind):
        result = bundle.results[source_kind]["round1"]
        counts = result.counts()
        assert counts["distinct_original_occurrences"] == 7
        assert counts["assignment_bases"] == 7
        first = _view_by_ordinal(result, 1)
        assert len(first.assignments) == 2
        assert len({assignment.occurrence_id for assignment in first.assignments}) == 1
        # Sub-table memberships reference the same occurrence id everywhere.
        for assignment in result.assignments():
            assert assignment.occurrence_id.startswith("gsb59434-")


# ---------------------------------------------------------------------------
# Correction cycle
# ---------------------------------------------------------------------------


class TestCorrection:
    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_one_correction_revokes_two_tables_and_grants_third(self, bundle, source_kind):
        plan = bundle.plans[source_kind]
        events = plan["events"]
        assert plan["correction_id"] == "CORR-GSB59434-001"
        assert plan["scope_concepts"] == ["ex:FirstAccount"]
        assert plan["new_in_period_occurrences"] == 0
        assert plan["order_preserved"] is True

        ord1 = [event for event in events if event["fact_order"] == 1]
        ord3 = [event for event in events if event["fact_order"] == 3]
        expected_sequence = [
            ("revoke", "tbl-summary", "FA-SUMMARY-PORT", None),
            ("revoke", "tbl-appendix", "FA-APPENDIX-OLD", None),
            ("grant", "tbl-reconciled", None, "FA-RECONCILED-V2"),
        ]
        for group in (ord1, ord3):
            actual = [(event["action"], event["table"], event["old_row"], event["new_row"]) for event in group]
            assert actual == expected_sequence
            for event in group:
                assert event["is_new_occurrence"] is False
                assert event["reported_as_period_new"] is False
                assert event["original_occurrence_id"] == event["occurrence_id"]
        assert [event["fact_order"] for event in events] == [1, 1, 1, 3, 3, 3]
        assert len(plan["resent_receipt_ids"]) == 6
        assert all("CORR-GSB59434-001" in rid for rid in plan["resent_receipt_ids"])

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_corrected_catalog_routes_first_to_third_table(self, bundle, source_kind):
        result = bundle.results[source_kind]["corrected"]
        defaulted = _view_by_ordinal(result, 1)
        explicit = _view_by_ordinal(result, 3)
        assert {a.table for a in defaulted.assignments} == {"tbl-reconciled"}
        assert defaulted.assignments[0].row_id == "FA-RECONCILED-V2"
        effective = defaulted.assignments[0].basis["effective_dimensions"][0]
        assert effective["source"] == "default"
        assert effective["value"] == "Y"
        assert effective["member"] == "port:PortY"

        assert {a.table for a in explicit.assignments} == {"tbl-reconciled"}
        explicit_eff = explicit.assignments[0].basis["effective_dimensions"][0]
        # The explicitly written Port=X survives the default correction to Y.
        assert explicit_eff["source"] == "explicit"
        assert explicit_eff["value"] == f"{{{PORT_NS}}}PortX"

        second = _view_by_ordinal(result, 2)
        assert second.status == "incomplete"
        assert second.missing_dimensions == ["port:PortDim"]
        bay = _view_by_ordinal(result, 4)
        assert bay.status == "quarantined"
        assert bay.prohibition_hits[0].prohibition_row_id == "BP-FORBID-ISO-BAY"
        text_note = _view_by_ordinal(result, 5)
        assert text_note.status == "released"

    @pytest.mark.parametrize("source_kind", ["xbrl", "ixbrl"])
    def test_only_first_account_items_are_resent(self, bundle, source_kind):
        plan = bundle.plans[source_kind]
        assert "ex:SecondAccount" in plan["untouched_concepts"]
        assert "ex:BayProbe" in plan["untouched_concepts"]
        resent_orders = {bundle.ledger.get(rid).fact_order for rid in plan["resent_receipt_ids"]}
        assert resent_orders == {1, 3}

    def test_second_old_receipt_remains_queryable(self, bundle):
        for source_kind, receipt_id in (
            ("xbrl", "RCP-R1-XBRL-O02-TBL-SUMMARY-REJECT"),
            ("ixbrl", "RCP-R1-IXBRL-O02-TBL-SUMMARY-REJECT"),
        ):
            receipt = bundle.ledger.get(receipt_id)
            assert receipt is not None
            assert receipt.round == 1
            assert receipt.item_type == "rejection"
            assert receipt.decision == "incomplete"
            assert receipt.basis["missing_dimensions"] == ["port:PortDim"]
            assert receipt.concept == "ex:SecondAccount"
            # The correction never issued a round-2 receipt for ordinal 2.
            assert not [
                item
                for item in bundle.ledger.for_occurrence(f"gsb59434-{source_kind}#02#ctx-shared#ex:SecondAccount")
                if item.round == 2
            ]

    def test_old_first_releases_are_retained_and_revocations_link(self, bundle):
        old_summary = bundle.ledger.get("RCP-R1-XBRL-O01-TBL-SUMMARY-RELEASE")
        old_appendix = bundle.ledger.get("RCP-R1-XBRL-O01-TBL-APPENDIX-RELEASE")
        assert old_summary is not None and old_summary.decision == "released"
        assert old_appendix is not None
        revoke_summary = bundle.ledger.get("RCP-R2-XBRL-O01-TBL-SUMMARY-REVOKE-CORR-GSB59434-001")
        assert revoke_summary.supersedes == old_summary.receipt_id
        grant = bundle.ledger.get("RCP-R2-XBRL-O01-TBL-RECONCILED-GRANT-CORR-GSB59434-001")
        assert grant is not None and grant.action == "grant"
        assert grant.row_id == "FA-RECONCILED-V2"
        historical = bundle.ledger.get("RCV-2025-APPENDIX-ORIGINAL-CALIBER")
        assert historical is not None and historical.action == "historical-signoff"

    def test_original_context_files_are_not_modified(self):
        xml_text = ORDINARY_XML.read_text(encoding="utf-8")
        html_text = INLINE_HTML.read_text(encoding="utf-8")
        assert 'id="ctx-shared"' in xml_text and 'id="ctx-shared"' in html_text
        assert 'xmlns:t="http://gsb1109.example/2026/isolated-bay"' in xml_text
        assert 'xmlns:t="http://gsb1109.example/2026/isolated-bay"' in html_text
        assert "<ex:SecondAccount" in xml_text
        assert 'name="ex:SecondAccount"' in html_text

    def test_ledger_save_and_load_roundtrip(self, bundle, tmp_path):
        ledger_path = tmp_path / "receipt-ledger.json"
        bundle.ledger.save(ledger_path)
        reloaded = SubmissionLedger.load(ledger_path)
        assert len(reloaded.all()) == len(bundle.ledger.all()) == 31
        receipt = reloaded.get("RCP-R1-IXBRL-O02-TBL-SUMMARY-REJECT")
        assert receipt is not None
        assert receipt.basis["missing_dimensions"] == ["port:PortDim"]


# ---------------------------------------------------------------------------
# Parity and re-readable artifact
# ---------------------------------------------------------------------------


class TestArtifactAndParity:
    def test_parity_between_xbrl_and_ixbrl(self, bundle):
        parity = bundle.report["parity"]
        assert parity["identical"] is True
        assert parity["differences"] == []
        assert all(parity["checks"].values())

    def test_write_artifacts_and_reread_each_fact(self, bundle, tmp_path):
        paths = write_artifacts(bundle, tmp_path)
        assert paths["report"].name == "acceptance-report.json"
        assert paths["ledger"].name == "receipt-ledger.json"
        assert paths["markdown"].name == "acceptance-report.md"
        markdown_text = paths["markdown"].read_text(encoding="utf-8")
        assert "CORR-GSB59434-001" in markdown_text
        assert "双格式一致性：通过" in markdown_text

        report = load_report(paths["report"])
        for source_kind in ("xbrl", "ixbrl"):
            views = fact_views(report, source_kind, "round1")
            assert len(views) == 7
            for view in views:
                # Every re-read fact carries the four required views.
                assert "actual_subtables" in view
                assert "adopted_acceptance_rows" in view
                assert "active_prohibitions" in view
                assert "missing_dimensions" in view
            by_ordinal = {view["fact"]["ordinal"]: view for view in views}
            bay = by_ordinal[4]
            assert bay["active_prohibitions"][0]["prohibition_row"] == "BP-FORBID-ISO-BAY"
            assert bay["active_prohibitions"][0]["resolved"] == ISO_BAY_CLAKK
            second = by_ordinal[2]
            assert second["missing_dimensions"] == ["port:PortDim"]
            first = by_ordinal[1]
            adopted = {item["table"]: item["row_id"] for item in first["adopted_acceptance_rows"]}
            assert adopted == {"tbl-summary": "FA-SUMMARY-PORT", "tbl-appendix": "FA-APPENDIX-OLD"}
            # The artifact is plain JSON and reloads with the ledger section.
            assert report["receipt_ledger"]["receipts"]

        # Flat JSONL read-back: 7 facts x 2 formats x 2 rounds.
        readback_lines = paths["readback"].read_text(encoding="utf-8").strip().splitlines()
        assert len(readback_lines) == 28
        readback = [json.loads(line) for line in readback_lines]
        bay_records = [record for record in readback if record["ordinal"] == 4 and record["round"] == "initial"]
        assert len(bay_records) == 2  # one per format
        for record in bay_records:
            assert record["active_prohibitions"][0]["prohibition_row"] == "BP-FORBID-ISO-BAY"
            assert record["active_prohibitions"][0]["resolved"] == ISO_BAY_CLAKK
            assert record["active_prohibitions"][0]["truly_points_to_target"] is True
        second_records = [record for record in readback if record["ordinal"] == 2 and record["round"] == "initial"]
        assert all(record["missing_dimensions"] == ["port:PortDim"] for record in second_records)
        corrected_first = [record for record in readback if record["ordinal"] == 1 and record["round"] == "correction"]
        assert all(
            [sub["table"] for sub in record["actual_subtables"]] == ["tbl-reconciled"] for record in corrected_first
        )

    def test_cli_main_builds_report_into_tmp(self, tmp_path, capsys):
        out_dir = tmp_path / "cli-out"
        exit_code = main(["--fixture-dir", str(FIXTURE_DIR), "--output-dir", str(out_dir)])
        assert exit_code == 0
        report = load_report(out_dir / "acceptance-report.json")
        assert report["task_id"] == "GSB1109-PERSONAL-59434"
        assert report["parity"]["identical"] is True
        assert (out_dir / "acceptance-report.md").is_file()
        assert "parity identical=True" in capsys.readouterr().out

    def test_default_fixture_dir_matches_repo_layout(self):
        assert (DEFAULT_FIXTURE_DIR / "handoff-v1.json").is_file()
        assert DEFAULT_FIXTURE_DIR == Path(__file__).parent / "data" / "acceptance"


# ---------------------------------------------------------------------------
# Namespace resolution edge cases and typed-domain boundary
# ---------------------------------------------------------------------------

MINIMAL_NAMESPACES = {
    "ex": EX_NS,
    "bay": BAY_NS,
    "iso": ISO_NS,
    "sib": SIB_NS,
    "t": SIB_NS,
    "port": PORT_NS,
    "org": ORG_NS,
}

BAY_POSITIVE_ROW = {
    "row_id": "P-REVIEW",
    "order": 1,
    "table": "tbl-p",
    "kind": "positive",
    "axis": "scenario",
    "required_dimensions": ["bay:BayDim"],
    "dimension_checks": [{"dimension": "bay:BayDim", "member_kind": "typed", "value_kind": "qname"}],
    "defaults": {},
    "allow_extra_dimensions": True,
}
BAY_PROHIBITION_ROW = {
    "row_id": "P-NO-ISOLATED-BAY",
    "order": 2,
    "table": "tbl-p",
    "kind": "prohibition",
    "linked_row": "P-REVIEW",
    "condition": {
        "type": "typed_qname_resolves_to",
        "axis": "scenario",
        "dimension": "bay:BayDim",
        "target_namespace": ISO_NS,
        "target_local": "Bay",
    },
}


def _bay_document(root_t_uri: str, *, local_t_decl: str | None = None) -> str:
    local_decl = f' xmlns:t="{local_t_decl}"' if local_t_decl else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl
  xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
  xmlns:ex="{EX_NS}"
  xmlns:bay="{BAY_NS}"
  xmlns:t="{root_t_uri}">
  <xbrli:context id="c1">
    <xbrli:entity><xbrli:identifier scheme="http://example/s">e</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2026-12-31</xbrli:instant></xbrli:period>
    <xbrli:scenario>
      <xbrldi:typedMember dimension="bay:BayDim">
        <ex:Carrier{local_decl}>t:Bay</ex:Carrier>
      </xbrldi:typedMember>
    </xbrli:scenario>
  </xbrli:context>
  <ex:Probe contextRef="c1">probe</ex:Probe>
</xbrli:xbrl>
"""


def _minimal_bay_catalog():
    return catalog_from_dict(
        {
            "handoff_id": "unit-bay",
            "version": "t",
            "namespaces": MINIMAL_NAMESPACES,
            "typed_domains": {"bay:BayDim": "qname"},
            "concepts": {"ex:Probe": {"label": "probe", "rows": [BAY_POSITIVE_ROW, BAY_PROHIBITION_ROW]}},
        }
    )


class TestQNameShadowingResolution:
    def test_inner_shadow_to_isolated_fires(self):
        doc = extract_xbrl_text(_bay_document(SIB_NS, local_t_decl=ISO_NS), source_id="shadow")
        result = evaluate_document(doc, _minimal_bay_catalog())
        view = result.views[0]
        assert view.status == "quarantined"
        assert view.prohibition_hits[0].resolved == ISO_BAY_CLAKK
        assert view.prohibition_hits[0].shadowed is True

    def test_outer_binding_already_isolated_fires(self):
        doc = extract_xbrl_text(_bay_document(ISO_NS), source_id="iso-root")
        result = evaluate_document(doc, _minimal_bay_catalog())
        view = result.views[0]
        assert view.status == "quarantined"
        assert view.prohibition_hits[0].resolved == ISO_BAY_CLAKK
        assert view.prohibition_hits[0].shadowed is False

    def test_sibling_binding_same_lexical_does_not_fire(self):
        doc = extract_xbrl_text(_bay_document(SIB_NS), source_id="sib-root")
        result = evaluate_document(doc, _minimal_bay_catalog())
        view = result.views[0]
        assert view.prohibition_hits == []
        assert view.status == "released"
        assert view.assignments[0].row_id == "P-REVIEW"


class TestTypedDomainBoundary:
    def test_unsupported_typed_kind_is_rejected_not_guessed(self):
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
            xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
            xmlns:ex="{EX_NS}">
  <xbrli:context id="c1">
    <xbrli:entity><xbrli:identifier scheme="s">e</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2026-12-31</xbrli:instant></xbrli:period>
    <xbrli:scenario>
      <xbrldi:typedMember dimension="ex:BadDim"><ex:DateCarrier>2026-12-31</ex:DateCarrier></xbrldi:typedMember>
    </xbrli:scenario>
  </xbrli:context>
  <ex:BadConcept contextRef="c1">x</ex:BadConcept>
</xbrli:xbrl>
"""
        catalog = catalog_from_dict(
            {
                "handoff_id": "unit-typed",
                "version": "t",
                "namespaces": {"ex": EX_NS},
                "typed_domains": {"ex:BadDim": "date"},
                "concepts": {
                    "ex:BadConcept": {
                        "rows": [
                            {
                                "row_id": "BAD-ROW",
                                "order": 1,
                                "table": "tbl-bad",
                                "kind": "positive",
                                "axis": "scenario",
                                "required_dimensions": ["ex:BadDim"],
                                "dimension_checks": [
                                    {"dimension": "ex:BadDim", "member_kind": "typed", "value_kind": "date"}
                                ],
                                "defaults": {},
                                "allow_extra_dimensions": True,
                            }
                        ]
                    }
                },
            }
        )
        result = evaluate_document(extract_xbrl_text(xml), catalog)
        view = result.views[0]
        assert view.assignments == []
        assert view.status == "rejected"
        decision = view.row_decisions[0]
        assert any("unsupported_typed_kind:ex:BadDim:date" in reason for reason in decision.failure_reasons)

    def test_malformed_decimal_is_a_failure(self):
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
            xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
            xmlns:ex="{EX_NS}">
  <xbrli:context id="c1">
    <xbrli:entity><xbrli:identifier scheme="s">e</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2026-12-31</xbrli:instant></xbrli:period>
    <xbrli:scenario>
      <xbrldi:typedMember dimension="ex:DecDim"><ex:DecCarrier>not-a-number</ex:DecCarrier></xbrldi:typedMember>
    </xbrli:scenario>
  </xbrli:context>
  <ex:DecConcept contextRef="c1">x</ex:DecConcept>
</xbrli:xbrl>
"""
        catalog = catalog_from_dict(
            {
                "handoff_id": "unit-dec",
                "version": "t",
                "namespaces": {"ex": EX_NS},
                "typed_domains": {"ex:DecDim": "decimal"},
                "concepts": {
                    "ex:DecConcept": {
                        "rows": [
                            {
                                "row_id": "DEC-ROW",
                                "order": 1,
                                "table": "tbl-dec",
                                "kind": "positive",
                                "axis": "scenario",
                                "required_dimensions": ["ex:DecDim"],
                                "dimension_checks": [
                                    {"dimension": "ex:DecDim", "member_kind": "typed", "value_kind": "decimal"}
                                ],
                                "defaults": {},
                                "allow_extra_dimensions": True,
                            }
                        ]
                    }
                },
            }
        )
        result = evaluate_document(extract_xbrl_text(xml), catalog)
        decision = result.views[0].row_decisions[0]
        assert any("invalid_decimal" in reason for reason in decision.failure_reasons)
        assert result.views[0].assignments == []

    def test_extra_dimension_rejected_when_not_allowed(self):
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
            xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
            xmlns:port="{PORT_NS}" xmlns:org="{ORG_NS}">
  <xbrli:context id="c1">
    <xbrli:entity><xbrli:identifier scheme="s">e</xbrli:identifier>
      <xbrli:segment>
        <xbrldi:explicitMember dimension="port:PortDim">port:PortX</xbrldi:explicitMember>
        <xbrldi:explicitMember dimension="org:OrgDim">org:OrgMain</xbrldi:explicitMember>
      </xbrli:segment>
    </xbrli:entity>
    <xbrli:period><xbrli:instant>2026-12-31</xbrli:instant></xbrli:period>
  </xbrli:context>
  <port:PortConcept contextRef="c1">x</port:PortConcept>
</xbrli:xbrl>
"""
        catalog = catalog_from_dict(
            {
                "handoff_id": "unit-extra",
                "version": "t",
                "namespaces": {"port": PORT_NS, "org": ORG_NS},
                "typed_domains": {},
                "concepts": {
                    "port:PortConcept": {
                        "rows": [
                            {
                                "row_id": "PORT-STRICT",
                                "order": 1,
                                "table": "tbl-port",
                                "kind": "positive",
                                "axis": "segment",
                                "required_dimensions": ["port:PortDim"],
                                "dimension_checks": [{"dimension": "port:PortDim", "member_kind": "explicit"}],
                                "defaults": {},
                                "allow_extra_dimensions": False,
                            }
                        ]
                    }
                },
            }
        )
        result = evaluate_document(extract_xbrl_text(xml), catalog)
        view = result.views[0]
        assert view.assignments == []
        assert any(
            "extra_dimension_not_allowed:org:OrgDim" in reason for reason in view.row_decisions[0].failure_reasons
        )

    def test_ordered_rows_adopt_first_route_allowed(self):
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
            xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
            xmlns:port="{PORT_NS}">
  <xbrli:context id="c1">
    <xbrli:entity><xbrli:identifier scheme="s">e</xbrli:identifier>
      <xbrli:segment/>
    </xbrli:entity>
    <xbrli:period><xbrli:instant>2026-12-31</xbrli:instant></xbrli:period>
  </xbrli:context>
  <port:PortConcept contextRef="c1">x</port:PortConcept>
</xbrli:xbrl>
"""
        catalog = catalog_from_dict(
            {
                "handoff_id": "unit-order",
                "version": "t",
                "namespaces": {"port": PORT_NS},
                "typed_domains": {},
                "concepts": {
                    "port:PortConcept": {
                        "rows": [
                            {
                                "row_id": "STRICT-NO-DEFAULT",
                                "order": 10,
                                "table": "tbl-port",
                                "kind": "positive",
                                "axis": "segment",
                                "required_dimensions": ["port:PortDim"],
                                "dimension_checks": [{"dimension": "port:PortDim", "member_kind": "explicit"}],
                                "defaults": {},
                                "allow_extra_dimensions": True,
                            },
                            {
                                "row_id": "DEFAULT-FALLBACK",
                                "order": 20,
                                "table": "tbl-port",
                                "kind": "positive",
                                "axis": "segment",
                                "required_dimensions": ["port:PortDim"],
                                "dimension_checks": [{"dimension": "port:PortDim", "member_kind": "explicit"}],
                                "defaults": {"port:PortDim": {"value": "X", "member": "port:PortX"}},
                                "allow_extra_dimensions": True,
                                "optional": True,
                            },
                        ]
                    }
                },
            }
        )
        result = evaluate_document(extract_xbrl_text(xml), catalog)
        view = result.views[0]
        assert view.status == "released"
        assert view.assignments[0].row_id == "DEFAULT-FALLBACK"
        adopted_ids = [row.row_id for row in view.row_decisions if row.adopted]
        assert adopted_ids == ["DEFAULT-FALLBACK"]


def test_report_json_is_valid_and_self_describing(bundle):
    # The in-memory report must serialize without Decimal/date leakage.
    encoded = json.dumps(bundle.report, ensure_ascii=False, default=str)
    assert "GSB1109-PERSONAL-59434" in encoded
    assert "reread_guide" in bundle.report
