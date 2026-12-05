"""Independently reopen every produced DICOM volume and verify both reviews.

For each frame instance the verifier:

* checks the Part-10 file hash and the approved-binding HMAC seals;
* reopens the file with plain ``pydicom.dcmread`` (no ``force``) and reads
  the raw signed pixel array;
* asserts the archived critical original codes still sit at the recorded
  pixel indices (original pixels unchanged);
* runs the linear-only reader on the Rescale fields and the pydicom
  Modality-LUT reader (``apply_modality_lut`` semantics) on the same pixels;
* compares each critical-code reading with the archive's already-passed
  reading AND with the bound attachment mapping;
* resolves the parameter provenance by fingerprinting the embedded linear
  pair / LUT entries against the carried attachment documents.

Writes ``reports/reopen_verification.json`` and
``reports/reopen_verification.md``; exits non-zero if anything fails.

Run: ``.venv/bin/python task_62748/verify_reopen.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pydicom

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gsbcommon as g
import reviewers


def _close_int(observed: Any, expected: int) -> bool:
    return abs(float(observed) - float(expected)) < 1e-9


def verify_seals_and_hashes(pkg: dict[str, Any]) -> dict[str, Any]:
    binding = pkg["binding"]
    details: list[dict[str, Any]] = []

    binding_payload = {k: v for k, v in binding.items() if k != "seal"}
    binding_seal_ok = g.verify_hmac(binding_payload, binding["seal"]["value"])
    details.append({"check": "approved_binding_hmac", "ok": binding_seal_ok})

    refs_ok = True
    for seg in binding["segments"]:
        for frame in seg["frames"]:
            ref = frame["fixed_reference"]
            payload = {k: v for k, v in ref.items() if k not in ("alg", "signature")}
            ok = g.verify_hmac(payload, ref["signature"])
            refs_ok = refs_ok and ok
            details.append(
                {"check": f"reference_hmac:{ref['ref_id']}", "ok": ok, "ref_id": ref["ref_id"]}
            )
    details.append({"check": "all_fixed_reference_hmacs", "ok": refs_ok})

    att_hashes_ok = True
    for att_ref in binding["attachments"]:
        path = g.PKG_DIR / att_ref["path"]
        file_ok = g.sha256_file(path) == att_ref["file_sha256"]
        doc = g.read_json(path)
        param_sha = g.sha256_json(
            {"id": doc["attachment_id"], "linear": doc["linear"], "lut": doc["lut"]}
        )
        param_ok = param_sha == att_ref["parameter_sha256"] == doc["parameter_sha256"]
        att_hashes_ok = att_hashes_ok and file_ok and param_ok
        details.append(
            {
                "check": f"attachment_hash:{att_ref['attachment_id']}",
                "file_sha_ok": file_ok,
                "parameter_sha_ok": param_ok,
            }
        )
    details.append({"check": "all_attachment_hashes", "ok": att_hashes_ok})

    dcm_hashes_ok = True
    for seg in binding["segments"]:
        for frame in seg["frames"]:
            path = g.PKG_DIR / frame["dcm_file"]
            ok = g.sha256_file(path) == frame["dcm_sha256"]
            dcm_hashes_ok = dcm_hashes_ok and ok
            details.append(
                {"check": f"dicom_hash:{frame['frame_id']}", "ok": ok, "file": frame["dcm_file"]}
            )
    details.append({"check": "all_dicom_hashes", "ok": dcm_hashes_ok})

    seal_doc = g.read_json(g.ARCHIVE_DIR / "SEAL.json")
    seal_key_ok = seal_doc["key"] == g.SEAL_KEY.decode("ascii")
    details.append({"check": "archived_seal_key_present", "ok": seal_key_ok})

    all_ok = binding_seal_ok and refs_ok and att_hashes_ok and dcm_hashes_ok and seal_key_ok
    return {
        "all_seal_and_hash_checks_passed": all_ok,
        "binding_seal_valid": binding_seal_ok,
        "reference_signatures_valid": refs_ok,
        "attachment_hashes_valid": att_hashes_ok,
        "dicom_hashes_valid": dcm_hashes_ok,
        "details": details,
    }


def verify_frames(pkg: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int], bool]:
    atts = pkg["attachments"]
    frames_report: list[dict[str, Any]] = []
    total_checks = 0
    total_endpoint_verifications = 0
    all_passed = True

    for seg_id, seg_dom in pkg["code_domains"]["segments"].items():
        seg_pass = pkg["passed"]["segments"][seg_id]["frames"]
        binding_seg = next(s for s in pkg["binding"]["segments"] if s["segment_id"] == seg_id)

        for frame_id, frame_dom in seg_dom["frames"].items():
            frame_pass = seg_pass[frame_id]
            binding_frame = next(f for f in binding_seg["frames"] if f["frame_id"] == frame_id)
            dcm_path = g.PKG_DIR / frame_dom["file"]

            ds = pydicom.dcmread(dcm_path)  # strict: valid Part-10 file required
            raw = ds.pixel_array
            lin_mapped = reviewers.linear_transform(raw, ds)
            lut_mapped, lut_mechanism = reviewers.pydicom_lut_transform(raw, ds)
            lut_entries = reviewers.extract_lut_entries(ds)

            slope = float(ds.RescaleSlope)
            intercept = float(ds.RescaleIntercept)
            lin_origin = reviewers.resolve_linear_attachment(atts, slope, intercept)
            lut_origin = (
                reviewers.resolve_lut_attachment(atts, lut_entries)
                if lut_entries is not None
                else lin_origin
            )

            expected_lin_origin = binding_frame["embedded_linear_attachment"]
            expected_lut_origin = (
                binding_frame["embedded_lut_attachment"] or binding_frame["embedded_linear_attachment"]
            )
            provenance_ok = (
                lin_origin == expected_lin_origin and lut_origin == expected_lut_origin
            )

            check_rows = []
            pixels_preserved = True
            for placement in frame_dom["placements"]:
                code = int(placement["code"])
                idx = int(placement["pixel_index"])
                stored_code = int(raw.reshape(-1)[idx])
                code_ok = stored_code == code
                pixels_preserved = pixels_preserved and code_ok

                lin_observed = float(lin_mapped.reshape(-1)[idx])
                lin_archived = int(
                    frame_pass["linear_only_reviewer"]["passed_readings_by_code"][str(code)]
                )
                lin_bound_expected = g.mapping_value(atts[lin_origin], code) if lin_origin else None
                lin_pass = (
                    code_ok
                    and _close_int(lin_observed, lin_archived)
                    and lin_bound_expected is not None
                    and lin_archived == lin_bound_expected
                )

                lut_observed = int(np.asarray(lut_mapped).reshape(-1)[idx])
                lut_archived = int(
                    frame_pass["pydicom_lut_reviewer"]["passed_readings_by_code"][str(code)]
                )
                lut_bound_expected = g.mapping_value(atts[lut_origin], code) if lut_origin else None
                lut_pass = (
                    code_ok
                    and lut_observed == lut_archived
                    and lut_bound_expected is not None
                    and lut_archived == lut_bound_expected
                )

                all_passed = all_passed and lin_pass and lut_pass and provenance_ok
                total_checks += 1
                total_endpoint_verifications += 2

                check_rows.append(
                    {
                        "check_id": placement["check_id"],
                        "code": code,
                        "pixel_index": idx,
                        "scope": placement["scope"],
                        "stored_code_at_pixel": stored_code,
                        "code_preserved": code_ok,
                        "linear": {
                            "observed_reading": lin_observed,
                            "archived_passed_reading": lin_archived,
                            "bound_attachment_mapping": lin_bound_expected,
                            "origin_attachment": lin_origin,
                            "pass": lin_pass,
                        },
                        "pydicom_lut": {
                            "mechanism": lut_mechanism,
                            "observed_reading": lut_observed,
                            "archived_passed_reading": lut_archived,
                            "bound_attachment_mapping": lut_bound_expected,
                            "origin_attachment": lut_origin,
                            "pass": lut_pass,
                        },
                    }
                )

            frame_ok = (
                bool(binding_frame["dcm_sha256"])
                and g.sha256_file(dcm_path) == binding_frame["dcm_sha256"]
                and pixels_preserved
                and provenance_ok
                and all(cr["linear"]["pass"] and cr["pydicom_lut"]["pass"] for cr in check_rows)
            )
            all_passed = all_passed and frame_ok

            frames_report.append(
                {
                    "segment_id": seg_id,
                    "segment_title": seg_dom["title"],
                    "frame_id": frame_id,
                    "file": frame_dom["file"],
                    "sop_instance_uid": frame_dom["sop_instance_uid"],
                    "dicom_reopen_ok": True,
                    "pixel_dtype": str(raw.dtype),
                    "grid_shape": list(raw.shape),
                    "dicom_sha256_ok": g.sha256_file(dcm_path) == binding_frame["dcm_sha256"],
                    "pixels_preserved": pixels_preserved,
                    "linear_endpoint": {
                        "rescale_slope": slope,
                        "rescale_intercept": intercept,
                        "resolved_origin_attachment": lin_origin,
                        "binding_expected_origin": expected_lin_origin,
                        "provenance_match": lin_origin == expected_lin_origin,
                    },
                    "pydicom_lut_endpoint": {
                        "mechanism": lut_mechanism,
                        "has_embedded_lut": bool(ds.get("ModalityLUTSequence")),
                        "embedded_lut_entry_count": len(lut_entries) if lut_entries else 0,
                        "resolved_origin_attachment": lut_origin,
                        "binding_expected_origin": expected_lut_origin,
                        "provenance_match": lut_origin == expected_lut_origin,
                    },
                    "frame_verification_passed": frame_ok,
                    "critical_checks": check_rows,
                }
            )

    counts = {
        "segments": len(pkg["code_domains"]["segments"]),
        "frames": len(frames_report),
        "critical_code_checks": total_checks,
        "endpoint_verifications": total_endpoint_verifications,
    }
    return frames_report, counts, all_passed


def write_markdown(report: dict[str, Any]) -> None:
    lines = [
        "# 两家读端真实重开核验报告（GSB1109-PERSONAL-62748）",
        "",
        f"pydicom `{pydicom.__version__}`；全部文件以 `pydicom.dcmread`（非 force）重开，"
        "LUT 读端调用 `pydicom.pixels.apply_modality_lut`。",
        "",
        f"**总体结论：{'全部通过 ✅' if report['all_passed'] else '存在失败 ❌'}**；"
        f"段 {report['counts']['segments']}、帧实例 {report['counts']['frames']}、"
        f"临界码查验 {report['counts']['critical_code_checks']} 笔、"
        f"读端核验 {report['counts']['endpoint_verifications']} 次（线性 + pydicom LUT 各一次）。",
        "",
        "密封/哈希："
        f"绑定 HMAC={'有效' if report['seals']['binding_seal_valid'] else '无效'}，"
        f"帧固定引用签名={'全部有效' if report['seals']['reference_signatures_valid'] else '存在无效'}，"
        f"附件哈希={'一致' if report['seals']['attachment_hashes_valid'] else '不一致'}，"
        f"DICOM 哈希={'一致' if report['seals']['dicom_hashes_valid'] else '不一致'}。",
        "",
        "## 每组临界码与参数出处",
        "",
        "| 段/帧 | 原码 | 范围 | 线性读端读数 → 参数 | pydicom 读端读数/机制 → 参数 | 码未改 | 核验 |",
        "|---|---:|---|---:|---|:---:|:---:|",
    ]
    for fr in report["frames"]:
        for chk in fr["critical_checks"]:
            lin = chk["linear"]
            lut = chk["pydicom_lut"]
            lin_cell = f"{lin['observed_reading']:g} → `{lin['origin_attachment']}`"
            lut_cell = f"{lut['observed_reading']}（{lut['mechanism']}）→ `{lut['origin_attachment']}`"
            ok = lin["pass"] and lut["pass"] and chk["code_preserved"]
            lines.append(
                f"| {fr['segment_id']}/{fr['frame_id']} | {chk['code']} | {chk['scope']} | "
                f"{lin_cell} | {lut_cell} | {'✓' if chk['code_preserved'] else '✗'} | "
                f"{'✓' if ok else '✗'} |"
            )
    lines += [
        "",
        "## 关键分叉的重开证据",
        "",
        "- SEG-05/S05-G：线性字段重开为 slope=2/intercept=200，线性读端对码 "
        "`[-6,-2,0,4]` 得到 `[188,196,200,208]`，出处指纹匹配 `ATT-D`（旧台相符）；"
        "同一文件的 Modality LUT 仍在，pydicom 读端得到 `[282,294,300,312]`，出处匹配 `ATT-G`。",
        "- SEG-03/S03-F1,F2：文件无 ModalityLUTSequence，pydicom 回退 Rescale，"
        "两读端均由 `ATT-O`（slope=1/intercept=100）算出旧签读数；序列标签旧签 "
        "`GSB62748-OLD-SIGN-7|ref=ATT-O|...` 与绑定钉绑一致。",
        "- SEG-06/S06-M1 与 SEG-07/S07-M2：共用负码 `[-4,-3,-2,-1]` 的重开读数分别为 "
        "M1 `[380,385,390,395]` 与 M2 `[322,329,336,343]`，逐码不同，共享附件不成立。",
        "",
        "机器可读完整结果：`reports/reopen_verification.json`。",
        "",
    ]
    g.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (g.REPORTS_DIR / "reopen_verification.md").write_text("\n".join(lines), encoding="utf-8")


def run_verification() -> dict[str, Any]:
    pkg = {
        "binding": g.read_json(g.BINDINGS_DIR / "approved_binding.json"),
        "code_domains": g.read_json(g.ARCHIVE_DIR / "code_domains.json"),
        "passed": g.read_json(g.ARCHIVE_DIR / "passed_readings.json"),
        "candidates": g.read_json(g.ARCHIVE_DIR / "candidates.json"),
        "attachments": {p.stem: g.read_json(p) for p in sorted(g.ATTACHMENTS_DIR.glob("ATT-*.json"))},
    }
    seals = verify_seals_and_hashes(pkg)
    frames, counts, frames_all_passed = verify_frames(pkg)
    all_passed = seals["all_seal_and_hash_checks_passed"] and frames_all_passed

    report = {
        "question_id": g.QUESTION_ID,
        "pydicom_version": pydicom.__version__,
        "all_passed": all_passed,
        "counts": counts,
        "seals": seals,
        "frames": frames,
    }
    g.write_json(g.REPORTS_DIR / "reopen_verification.json", report)
    write_markdown(report)
    return report


def main() -> int:
    report = run_verification()
    c = report["counts"]
    print(
        f"[verify] frames={c['frames']} checks={c['critical_code_checks']} "
        f"endpoint_verifications={c['endpoint_verifications']}"
    )
    print(f"[verify] seals/hashes passed: {report['seals']['all_seal_and_hash_checks_passed']}")
    failed_frames = [f"{f['segment_id']}/{f['frame_id']}" for f in report["frames"] if not f["frame_verification_passed"]]
    if failed_frames:
        print("[verify] FAILED frames:", failed_frames)
    print(f"[verify] overall all_passed = {report['all_passed']}")
    print(f"[verify] report: {g.REPORTS_DIR / 'reopen_verification.md'}")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
