"""Acceptance tests for the GSB1109-PERSONAL-62748 DICOM review package.

These tests rebuild the package from the canonical scenario, solve the
minimum-attachment problem and run the two-endpoint reopen verifier, then
assert every clause of the task narrative and the headline counts.

Run from ``task_62748/``::

    ../.venv/bin/python -m pytest tests -q
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import pydicom

TASK_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TASK_DIR))

import gsbcommon as g  # noqa: E402
import build_package  # noqa: E402
import solve  # noqa: E402
import verify_reopen  # noqa: E402


@pytest.fixture(scope="session")
def pipeline():
    build_package.build_all()
    analysis = solve.solve_all()
    report = verify_reopen.run_verification()
    return {"analysis": analysis, "report": report}


def _report_frame(report, segment_id, frame_id):
    return next(
        f for f in report["frames"] if f["segment_id"] == segment_id and f["frame_id"] == frame_id
    )


def _check(report, segment_id, frame_id, code):
    fr = _report_frame(report, segment_id, frame_id)
    return next(c for c in fr["critical_checks"] if c["code"] == code)


# ---------------------------------------------------------------------------
# Real, openable DICOM measurement volumes
# ---------------------------------------------------------------------------

def test_twelve_real_part10_dicom_volumes(pipeline):
    dcm_files = sorted((g.VOLUMES_DIR).glob("SEG-*/**/*.dcm"))
    assert len(dcm_files) == 12
    for path in dcm_files:
        with path.open("rb") as fh:
            fh.seek(128)
            assert fh.read(4) == b"DICM", f"{path} missing Part-10 preamble"
        ds = pydicom.dcmread(path)  # strict reopen, no force
        assert ds.SOPClassUID == pydicom.uid.SecondaryCaptureImageStorage
        assert int(ds.BitsAllocated) == 16 and int(ds.PixelRepresentation) == 1
        assert ds.pixel_array is not None


def test_original_pixel_codes_preserved_at_recorded_positions(pipeline):
    report = pipeline["report"]
    assert report["all_passed"] is True
    assert report["counts"] == {
        "segments": 7,
        "frames": 12,
        "critical_code_checks": 47,
        "endpoint_verifications": 94,
    }
    for frame in report["frames"]:
        assert frame["dicom_reopen_ok"]
        assert frame["dicom_sha256_ok"]
        assert frame["pixels_preserved"]
        assert frame["frame_verification_passed"]
        for chk in frame["critical_checks"]:
            assert chk["code_preserved"]
            assert chk["stored_code_at_pixel"] == chk["code"]


def test_binding_and_reference_hmacs_and_hashes_verify(pipeline):
    seals = pipeline["report"]["seals"]
    assert seals["all_seal_and_hash_checks_passed"] is True
    assert seals["binding_seal_valid"] is True
    assert seals["reference_signatures_valid"] is True
    assert seals["attachment_hashes_valid"] is True
    assert seals["dicom_hashes_valid"] is True

    binding = g.read_json(g.BINDINGS_DIR / "approved_binding.json")
    payload = {k: v for k, v in binding.items() if k != "seal"}
    assert g.verify_hmac(payload, binding["seal"]["value"])
    for seg in binding["segments"]:
        for frame in seg["frames"]:
            ref = frame["fixed_reference"]
            ref_payload = {k: v for k, v in ref.items() if k not in ("alg", "signature")}
            assert g.verify_hmac(ref_payload, ref["signature"])


# ---------------------------------------------------------------------------
# Both review endpoints actually reopen and agree with the archive
# ---------------------------------------------------------------------------

def test_both_endpoints_pass_every_critical_code(pipeline):
    report = pipeline["report"]
    for frame in report["frames"]:
        for chk in frame["critical_checks"]:
            assert chk["linear"]["pass"], (frame["frame_id"], chk["code"], "linear")
            assert chk["pydicom_lut"]["pass"], (frame["frame_id"], chk["code"], "lut")
            assert chk["linear"]["origin_attachment"] is not None
            assert chk["pydicom_lut"]["origin_attachment"] is not None


def test_reviewer_cli_runs_as_separate_process(pipeline):
    dcm = g.VOLUMES_DIR / "SEG-05" / "S05-G.dcm"
    proc = subprocess.run(
        [sys.executable, str(TASK_DIR / "reviewers.py"), "both", str(dcm)],
        cwd=TASK_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "provenance attachment: ATT-D" in proc.stdout
    assert "provenance attachment: ATT-G" in proc.stdout
    assert "[188.0, 196.0, 200.0, 208.0" in proc.stdout
    assert "[282, 294, 300, 312" in proc.stdout


# ---------------------------------------------------------------------------
# Minimum attachment count and sharing structure
# ---------------------------------------------------------------------------

def test_minimum_attachments_is_eight_unique_set(pipeline):
    analysis = pipeline["analysis"]
    full = analysis["full"]
    assert full["minimum_attachment_count"] == 8
    assert full["unique_minimum"] is True
    assert full["minimum_sets"] == [
        ["ATT-A", "ATT-B", "ATT-C", "ATT-D", "ATT-G", "ATT-M1", "ATT-M2", "ATT-O"]
    ]
    assert set(full["carry_set"]) == {
        "ATT-A", "ATT-B", "ATT-C", "ATT-D", "ATT-G", "ATT-M1", "ATT-M2", "ATT-O"
    }
    assert analysis["headline_answer"]["minimum_attachments_to_carry"] == 8


def test_att_a_shared_by_noncontiguous_segments(pipeline):
    analysis = pipeline["analysis"]
    row = next(r for r in analysis["reference_sharing"] if r["attachment_id"] == "ATT-A")
    assert row["segments_touched"] == ["SEG-01", "SEG-04"]
    assert row["shared_by_multiple_noncontiguous_segments"] is True
    assert row["frame_reference_count"] == 4

    report = pipeline["report"]
    for seg, fid, att in [("SEG-01", "S01-F1", "ATT-A"), ("SEG-01", "S01-F2", "ATT-A"),
                           ("SEG-04", "S04-F1", "ATT-A"), ("SEG-04", "S04-F2", "ATT-A")]:
        fr = _report_frame(report, seg, fid)
        assert fr["linear_endpoint"]["resolved_origin_attachment"] == att
        assert fr["pydicom_lut_endpoint"]["resolved_origin_attachment"] == att


def test_seg02_frames_use_their_own_signed_parameters(pipeline):
    report = pipeline["report"]
    expected = {"S02-F1": "ATT-B", "S02-F2": "ATT-B", "S02-F3": "ATT-C"}
    for fid, att in expected.items():
        fr = _report_frame(report, "SEG-02", fid)
        assert fr["linear_endpoint"]["resolved_origin_attachment"] == att
        assert fr["pydicom_lut_endpoint"]["resolved_origin_attachment"] == att
    f3 = _check(report, "SEG-02", "S02-F3", 6)
    assert f3["linear"]["observed_reading"] == 4 * 6 + 80  # 104
    assert f3["pydicom_lut"]["observed_reading"] == 104


def test_legacy_series_label_pin_forces_att_o_no_rebind(pipeline):
    analysis = pipeline["analysis"]
    pins = analysis["forced_legacy_pins"]
    assert len(pins) == 1
    assert pins[0]["segment_id"] == "SEG-03"
    assert pins[0]["pinned_attachment"] == "ATT-O"
    assert pins[0]["no_rebind"] is True
    assert "OLD-SIGN-7" in pins[0]["label"]

    report = pipeline["report"]
    for fid in ("S03-F1", "S03-F2"):
        fr = _report_frame(report, "SEG-03", fid)
        assert fr["pydicom_lut_endpoint"]["mechanism"] == "rescale_fallback"
        assert fr["pydicom_lut_endpoint"]["has_embedded_lut"] is False
        assert fr["linear_endpoint"]["resolved_origin_attachment"] == "ATT-O"
        assert fr["pydicom_lut_endpoint"]["resolved_origin_attachment"] == "ATT-O"
    f1 = _check(report, "SEG-03", "S03-F1", -4)
    assert f1["linear"]["observed_reading"] == 96
    assert f1["pydicom_lut"]["observed_reading"] == 96


# ---------------------------------------------------------------------------
# Slope-rewrite incident and the +1 marginal
# ---------------------------------------------------------------------------

def test_seg05_slope_rewrite_divergence_is_reopened(pipeline):
    report = pipeline["report"]
    codes = [-6, -2, 0, 4]
    lin_expected = {c: 2 * c + 200 for c in codes}   # ATT-D (rewritten fields)
    lut_expected = {c: 3 * c + 300 for c in codes}   # ATT-G (surviving LUT)
    for code in codes:
        chk = _check(report, "SEG-05", "S05-G", code)
        assert chk["linear"]["observed_reading"] == lin_expected[code]
        assert chk["linear"]["origin_attachment"] == "ATT-D"
        assert chk["pydicom_lut"]["observed_reading"] == lut_expected[code]
        assert chk["pydicom_lut"]["origin_attachment"] == "ATT-G"
        assert chk["linear"]["observed_reading"] != chk["pydicom_lut"]["observed_reading"]
    fr = _report_frame(report, "SEG-05", "S05-G")
    assert fr["linear_endpoint"]["resolved_origin_attachment"] == "ATT-D"
    assert fr["pydicom_lut_endpoint"]["resolved_origin_attachment"] == "ATT-G"
    assert fr["pydicom_lut_endpoint"]["mechanism"] == "modality_lut"


def test_candidate_only_counterfactual_marginal_is_att_d(pipeline):
    co = pipeline["analysis"]["candidate_only_counterfactual"]
    assert co["minimum_attachment_count"] == 7
    assert co["carry_set"] == ["ATT-A", "ATT-B", "ATT-C", "ATT-G", "ATT-M1", "ATT-M2", "ATT-O"]
    assert co["marginal_extra_attachments"] == ["ATT-D"]
    assert co["count_delta"] == 1
    excluded = {(e["segment_id"], e["frame_id"], e["code"], e["endpoint"]) for e in co["excluded_checks"]}
    assert excluded == {
        ("SEG-05", "S05-G", code, "linear") for code in (-6, -2, 0, 4)
    }


# ---------------------------------------------------------------------------
# Middle-LUT pair and the shared negative-code witness
# ---------------------------------------------------------------------------

def test_negative_code_witness_proves_mid_pair_cannot_share(pipeline):
    mid = pipeline["analysis"]["mid_negative_merge_test"]
    assert mid["shared_codes"] == [-4, -3, -2, -1]
    assert mid["merge_feasible"] is False
    expected_m1 = {-4: 380, -3: 385, -2: 390, -1: 395}
    expected_m2 = {-4: 322, -3: 329, -2: 336, -1: 343}
    for witness in mid["witness"]:
        code = witness["code"]
        assert witness["readings_differ"] is True
        assert witness["SEG-06"]["reading"] == expected_m1[code]
        assert witness["SEG-07"]["reading"] == expected_m2[code]
        assert witness["SEG-06"]["origin"] == "ATT-M1"
        assert witness["SEG-07"]["origin"] == "ATT-M2"

    report = pipeline["report"]
    for code, value in expected_m1.items():
        assert _check(report, "SEG-06", "S06-M1", code)["pydicom_lut"]["observed_reading"] == value
    for code, value in expected_m2.items():
        assert _check(report, "SEG-07", "S07-M2", code)["pydicom_lut"]["observed_reading"] == value


def test_no_two_attachments_are_equivalent_on_verification_domain(pipeline):
    assert pipeline["analysis"]["any_two_attachments_mergeable"] is False
    for row in pipeline["analysis"]["attachment_equivalence_on_full_code_domain"]:
        assert row["mergeable_on_verification_domain"] is False
        assert row["differing_code_count"] > 0


# ---------------------------------------------------------------------------
# Conflict ledger and marginal annotations
# ---------------------------------------------------------------------------

def test_conflict_ledger_covers_every_non_joint_code_endpoint_with_marginal(pipeline):
    ledger = g.read_json(g.REPORTS_DIR / "conflict_ledger.json")["entries"]
    assert len(ledger) == 24
    non_joint = [r for r in ledger if r["ledger_class"] == "non_joint_code_endpoint"]
    assert len(non_joint) == 20  # 4 SEG-05 linear + 2 segments x 4 neg codes x 2 endpoints

    mut_linear = [r for r in non_joint if r["conflict_group"] == "CG-SLOPE-REWRITE"]
    assert len(mut_linear) == 4
    for row in mut_linear:
        marg = row["marginal_attachment_cost"]
        assert marg["added_attachment"] == "ATT-D"
        assert marg["count_delta"] == 1
        assert marg["preserved_old_check_id"] == row["old_critical_check_id"]
        assert row["reader_endpoint"] == "linear"

    neg_rows = [r for r in non_joint if r["conflict_group"] == "CG-NEG-SHARED"]
    assert len(neg_rows) == 16
    for row in neg_rows:
        marg = row["marginal_attachment_cost"]
        assert marg["count_delta"] == 1
        assert marg["added_attachment"] in ("ATT-M1", "ATT-M2")
        assert marg["preserved_old_check_id"] == row["old_critical_check_id"]
        expected_extra = "ATT-M2" if row["segment_id"] == "SEG-07" else "ATT-M1"
        assert marg["added_attachment"] == expected_extra

    csv_path = g.REPORTS_DIR / "conflict_ledger.csv"
    lines = csv_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 25  # header + 24 entries
    assert (g.REPORTS_DIR / "conflict_ledger.md").exists()
    assert (g.REPORTS_DIR / "min_attachments.md").exists()
    assert (g.REPORTS_DIR / "reopen_verification.md").exists()


# ---------------------------------------------------------------------------
# Reproducibility: rebuilding produces byte-stable DICOM artifacts
# ---------------------------------------------------------------------------

def test_rebuild_is_byte_deterministic():
    sample = g.VOLUMES_DIR / "SEG-05" / "S05-G.dcm"
    before = g.sha256_file(sample)
    build_package.build_all()
    after = g.sha256_file(sample)
    assert before == after
    report = verify_reopen.run_verification()
    assert report["all_passed"] is True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
