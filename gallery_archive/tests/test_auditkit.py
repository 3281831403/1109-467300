"""Rule-level tests for the GSB1109-PERSONAL-59429 XMP archive audit.

These tests build the exact scenario packs described in the task into a
temporary directory and verify the reconciliation semantics end to end through
pypdf's XMP read port.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfReader

from gallery_archive.auditkit.cli import main as cli_main
from gallery_archive.auditkit.reconcile import audit_pack, find_simple_cycles
from gallery_archive.auditkit.render import render_pack_markdown
from gallery_archive.build_packs import (
    build_series_d,
    build_series_d_fp_mismatch,
    build_series_e_conflict,
)


def _row(audit, receipt_id: str):
    return next(row for row in audit.receipts if row.receipt_id == receipt_id)


def test_pypdf_ordinary_read_keeps_B_despite_embedded_C(tmp_path: Path) -> None:
    pack = build_series_d(tmp_path)
    b_pdf = pack / "pdfs" / "series-D" / "D-B.pdf"

    # The mandated read path: ordinary xmp_metadata attribute access on the
    # original PDF must return the MAIN document instance, not the embedded C.
    reader = PdfReader(str(b_pdf))
    xmp = reader.xmp_metadata
    assert xmp is not None
    assert xmp.xmpmm_document_id == "D"
    assert xmp.xmpmm_instance_id == "B"

    audit = audit_pack(pack)
    b_row = _row(audit, "RCV-D-002")
    xmp_dict = b_row.xmp
    assert xmp_dict["main_instance_id"] == "B"
    assert xmp_dict["main_document_id"] == "D"

    iid_declarations = [
        (decl["value"], decl["location"]["scope"])
        for decl in xmp_dict["id_declarations"]
        if decl["name"] == "InstanceID"
    ]
    assert any(
        value == "B" and scope == "main-document" for value, scope in iid_declarations
    )
    embedded_c = next(decl for decl in xmp_dict["id_declarations"] if decl["value"] == "C")
    assert "embedded-resource" in embedded_c["location"]["scope"]
    assert embedded_c["namespace_redeclarations"], "embedded resource must show its own xmlns"
    assert any(item["prefix"] == "xmpMM" for item in embedded_c["namespace_redeclarations"])
    assert embedded_c["location"]["xpath"].endswith("xmpMM:InstanceID[1]")

    claim = xmp_dict["derived_claims"][0]
    assert claim["scope"] == "main-document"
    ref = claim["refs"][0]
    assert ref["raw_document_id"] == "D"
    assert ref["raw_instance_id"] == "A"
    assert "stRef:instanceID" in ref["struct_xml"]


def test_same_fingerprint_a_is_one_physical_instance_with_two_receipts(tmp_path: Path) -> None:
    pack = build_series_d(tmp_path)
    audit = audit_pack(pack)

    assert all(
        check["ok"]
        for check in audit.checks
        if check["id"] == "C2-intake-fingerprint-verified"
    )

    a1 = _row(audit, "RCV-D-001")
    a4 = _row(audit, "RCV-D-004")
    assert a1.fingerprint_verified and a4.fingerprint_verified
    assert a1.physical_group_id == a4.physical_group_id
    assert set(a1.same_physical_receipts) == {"RCV-D-001", "RCV-D-004"}
    assert set(a4.same_physical_receipts) == {"RCV-D-001", "RCV-D-004"}

    # The resend file is byte-identical to the original A.
    assert (pack / a1.path).read_bytes() == (pack / a4.path).read_bytes()


def test_b_parent_is_exact_a_from_derivedfrom_structured_value(tmp_path: Path) -> None:
    pack = build_series_d(tmp_path)
    audit = audit_pack(pack)

    b_row = _row(audit, "RCV-D-002")
    assert b_row.verdict_status == "exact-parent"
    assert len(b_row.edges) == 1
    edge = b_row.edges[0]
    assert edge.resolution == "exact"
    assert edge.raw_document_id == "D"
    assert edge.raw_instance_id == "A"
    assert "RCV-D-001" in edge.verdict and "RCV-D-004" in edge.verdict
    assert edge.evidence_location["xpath"].endswith("xmpMM:DerivedFrom[1]")
    assert edge.evidence_location["metadata_object"] is not None


def test_c_series_only_is_unproven_even_though_date_is_latest(tmp_path: Path) -> None:
    pack = build_series_d(tmp_path)
    audit = audit_pack(pack)

    c_row = _row(audit, "RCV-D-003")
    b_row = _row(audit, "RCV-D-002")

    # C's save date is strictly later than B's (the clerk's date-order trap).
    assert c_row.xmp["modify_date"] > b_row.xmp["modify_date"]

    assert c_row.verdict_status == "series-only-unproven"
    edge = c_row.edges[0]
    assert edge.resolution == "series-only"
    assert edge.raw_document_id == "D"
    assert edge.raw_instance_id is None
    assert "未证项" in c_row.verdict
    # No date-inferred edge C -> B exists anywhere.
    assert all(e.raw_instance_id != "B" for e in c_row.edges)
    assert all(e.resolution != "exact" for e in c_row.edges)


def test_differing_fingerprint_a_makes_b_link_pending_without_first_pick(tmp_path: Path) -> None:
    pack = build_series_d_fp_mismatch(tmp_path)
    audit = audit_pack(pack)

    b_row = _row(audit, "RCV-FP-002")
    edge = b_row.edges[0]
    assert edge.resolution == "pending-ambiguous"
    assert b_row.verdict_status == "pending-ambiguous"
    assert len(edge.candidates) == 2
    candidate_receipt_sets = [set(candidate["receipt_ids"]) for candidate in edge.candidates]
    assert {"RCV-FP-001"} in candidate_receipt_sets
    assert {"RCV-FP-004"} in candidate_receipt_sets
    assert all(candidate["fingerprint_verified"] for candidate in edge.candidates)
    assert "待核" in b_row.verdict and "不猜测" in b_row.verdict

    # The differing A claimant stands alone as its own physical instance.
    a_claimant = _row(audit, "RCV-FP-004")
    assert a_claimant.same_physical_receipts == ["RCV-FP-004"]

    # Re-audit is deterministic: candidates are fully enumerated each time.
    audit_again = audit_pack(pack)
    edge_again = _row(audit_again, "RCV-FP-002").edges[0]
    assert [c["physical_group"] for c in edge_again.candidates] == [
        c["physical_group"] for c in edge.candidates
    ]

    check = next(c for c in audit.checks if c["id"] == "C5-no-first-selection-on-ambiguity")
    assert check["ok"]


def test_mutual_p_ref_q_cycle_conflict_but_r_branch_verified(tmp_path: Path) -> None:
    pack = build_series_e_conflict(tmp_path)
    audit = audit_pack(pack)

    assert find_simple_cycles([("P", "Q"), ("Q", "P")]) == [["P", "Q"]]
    assert audit.cycles == [["P", "Q"]]

    p_row = _row(audit, "RCV-E-001")
    q_row = _row(audit, "RCV-E-002")
    r_row = _row(audit, "RCV-E-003")

    p_edge = p_row.edges[0]
    q_edge = q_row.edges[0]
    r_edge = r_row.edges[0]

    assert p_edge.raw_instance_id == "Q"
    assert q_edge.raw_instance_id == "P"
    assert p_edge.graph_status == "cycle-conflict"
    assert q_edge.graph_status == "cycle-conflict"
    assert p_row.verdict_status == "conflict-cycle"
    assert q_row.verdict_status == "conflict-cycle"
    assert "循环" in p_row.verdict and "循环" in q_row.verdict

    # The other same-series branch remains independently evidenced.
    assert r_edge.raw_instance_id == "Q"
    assert r_edge.resolution == "exact"
    assert r_edge.graph_status == "ok"
    assert r_row.verdict_status == "exact-parent"
    assert "RCV-E-002" in r_row.verdict

    # Q is the evidenced upstream of R via the reverse index implicit in verdicts.
    assert "RCV-E-002" in r_edge.verdict


def test_markdown_ledger_and_cli_audit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pack = build_series_d(tmp_path)
    audit = audit_pack(pack)
    markdown = render_pack_markdown(audit)
    for token in (
        "RCV-D-001",
        "RCV-D-002",
        "RCV-D-003",
        "RCV-D-004",
        "确切父稿",
        "未证项",
        "xmpMM:DerivedFrom",
        "embedded-resource",
        "同物理实例",
    ):
        assert token in markdown

    exit_code = cli_main(["audit", str(pack)])
    assert exit_code == 0
    assert (pack / "LEDGER.md").exists()
    assert (pack / "ledger.json").exists()
    output = capsys.readouterr().out
    assert "[audit] series_d" in output
    assert "[PASS] C1-pypdf-xmp-read-port" in output


def test_all_generated_pdfs_open_with_pypdf(tmp_path: Path) -> None:
    for builder in (build_series_d, build_series_d_fp_mismatch, build_series_e_conflict):
        pack = builder(tmp_path)
        for pdf in (pack / "pdfs").rglob("*.pdf"):
            reader = PdfReader(str(pdf))
            assert len(reader.pages) >= 1
            assert reader.xmp_metadata is not None
