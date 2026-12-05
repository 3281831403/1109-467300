"""Build the GSB1109-PERSONAL-62748 review package.

Outputs (under ``task_62748/deliverables/``):

* ``volumes/SEG-xx/<frame>.dcm`` - real Part-10 DICOM measurement mini
  volumes, written with pydicom and reopenable by plain ``dcmread``;
  original signed-16-bit pixel codes are fixed here and never modified by
  any later step.
* ``attachments/ATT-*.json`` - signed calibration attachment documents
  (linear pair + Modality LUT descriptor/entries).
* ``archive/code_domains.json``      - per-frame archived code domain and
  critical-code pixel placements for post-hoc re-verification.
* ``archive/passed_readings.json``  - the readings each review endpoint
  already passed, per critical code.
* ``archive/candidates.json``        - the one approved candidate
  calibration per segment/frame.
* ``archive/SEAL.json``              - archived seal key id/value used by
  the HMAC fixed references and the binding seal.
* ``bindings/approved_binding.json`` - the approved binding: per-frame
  signed fixed references, legacy label pins, incident view origins,
  file/content hashes, HMAC signatures and the attachment closure.
* ``archive/scenario_snapshot.json`` - the authored fixture snapshot.

Run: ``.venv/bin/python task_62748/build_package.py`` from the repo root
or ``python build_package.py`` from inside ``task_62748/``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pydicom
from pydicom.dataset import Dataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gsbcommon as g
import scenario as sc


def frame_uid(segment: dict[str, Any], frame: dict[str, Any]) -> str:
    return f"{g.UID_ROOT}.4.{segment['index']}{frame['frame_no']:02d}"


def study_uid(segment: dict[str, Any]) -> str:
    return f"{g.UID_ROOT}.2.{segment['index']}"


def series_uid(segment: dict[str, Any]) -> str:
    return f"{g.UID_ROOT}.3.{segment['index']}"


def relative_dcm_path(segment: dict[str, Any], frame: dict[str, Any]) -> str:
    return f"volumes/{segment['segment_id']}/{frame['frame_id']}.dcm"


def build_attachment_documents() -> dict[str, dict[str, Any]]:
    g.ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    docs: dict[str, dict[str, Any]] = {}
    for aid, att in sc.ATTACHMENTS.items():
        parameter_payload = {
            "id": aid,
            "linear": att["linear"],
            "lut": att["lut"],
        }
        parameter_sha = g.sha256_json(parameter_payload)
        doc = {
            "attachment_id": aid,
            "title": att["title"],
            "role": att["role"],
            "status": att["status"],
            "used_by": att["used_by"],
            "narrative": att["narrative"],
            "linear": att["linear"],
            "lut": att["lut"],
            "lut_entries": g.lut_entries(att),
            "parameter_sha256": parameter_sha,
            "seal_key_id": g.SEAL_KEY_ID,
        }
        if "legacy_sticker" in att:
            doc["legacy_sticker"] = att["legacy_sticker"]
        path = g.ATTACHMENTS_DIR / f"{aid}.json"
        g.write_json(path, doc)
        doc["_file_sha256"] = g.sha256_file(path)
        docs[aid] = doc
    g.write_json(
        g.ARCHIVE_DIR / "SEAL.json",
        {
            "seal_key_id": g.SEAL_KEY_ID,
            "alg": "HMAC-SHA256",
            "key": g.SEAL_KEY.decode("ascii"),
            "note": (
                "Simulated device-warehouse archive seal key for the reproducible "
                "local reconstruction. Used to sign the originally-fixed frame "
                "references and the approved binding; the verifier recomputes "
                "every HMAC and every content hash."
            ),
        },
    )
    return docs


def _lut_dataset(att: dict[str, Any]) -> Dataset:
    lut_spec = att["lut"]
    first = int(lut_spec["first_input_mapped"])
    count = int(lut_spec["number_of_entries"])
    bits = int(lut_spec["bits_per_entry"])
    entries = g.lut_entries(att)
    assert entries is not None and len(entries) == count
    lut_ds = Dataset()
    lut_ds.LUTDescriptor = [count, first, bits]
    lut_ds.LUTExplanation = f"{att['id']} m={att['linear']['slope']}*c+{att['linear']['intercept']}"[:64]
    # OW little-endian uint16 LUT data; pydicom's apply_modality_lut takes
    # this exact branch for VR=OW and honours the file meta endianness.
    lut_ds.LUTData = np.asarray(entries, dtype="<u2").tobytes()
    return lut_ds


def write_part10_dicom(path: Path, ds: Dataset) -> None:
    """Write a standard Part-10 DICOM file (preamble + DICM + file meta).

    Uses the pydicom 3.x ``enforce_file_format`` API when available and falls
    back to ``write_like_original=False`` on older pydicom releases.
    """
    try:
        pydicom.dcmwrite(path, ds, enforce_file_format=True)
    except TypeError:  # pydicom < 3.0
        pydicom.dcmwrite(path, ds, write_like_original=False)


def build_dicom_file(
    segment: dict[str, Any],
    frame: dict[str, Any],
    attachment_docs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    codes = [code for code, _scope in frame["codes"]]
    columns = len(codes) + sc.FILLER_COLUMNS
    pixels = np.full((1, columns), sc.FILLER_CODE, dtype=np.int16)
    pixels[0, : len(codes)] = np.asarray(codes, dtype=np.int16)

    sop_uid = frame_uid(segment, frame)
    path = g.PKG_DIR / relative_dcm_path(segment, frame)
    path.parent.mkdir(parents=True, exist_ok=True)

    ds = Dataset()
    ds.file_meta = Dataset()
    ds.file_meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    ds.file_meta.MediaStorageSOPInstanceUID = sop_uid
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta.ImplementationClassUID = g.BUILDER_IMPLEMENTATION_UID
    ds.file_meta.ImplementationVersionName = "GSB62748-BUILD-1"

    ds.SOPClassUID = SecondaryCaptureImageStorage
    ds.SOPInstanceUID = sop_uid
    ds.SpecificCharacterSet = "ISO_IR 192"  # UTF-8 so Chinese labels round-trip
    ds.PatientName = "GSB62748^DEVICE-VAULT"
    ds.PatientID = g.QUESTION_ID
    ds.PatientBirthDate = ""
    ds.PatientSex = "O"
    ds.StudyInstanceUID = study_uid(segment)
    ds.StudyDescription = "GSB1109-PERSONAL-62748 DICOM review package"
    ds.StudyDate = g.SEALED_DATE
    ds.StudyTime = "090000"
    ds.SeriesInstanceUID = series_uid(segment)
    ds.SeriesNumber = segment["index"]
    ds.SeriesDescription = segment["series_description"]
    ds.Modality = "OT"
    ds.StationName = "DEV-VAULT-62748"
    ds.Manufacturer = "GSB Device Warehouse"
    ds.ManufacturerModelName = "SealedMeasurementMiniVolume"
    ds.InstanceNumber = frame["frame_no"]
    ds.ContentDate = g.SEALED_DATE
    ds.ContentTime = "090000"

    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows = 1
    ds.Columns = columns
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 1  # signed: negative original codes are real
    ds.PixelData = pixels.tobytes()

    linear_att = sc.ATTACHMENTS[frame["linear_attachment"]]
    ds.RescaleSlope = float(linear_att["linear"]["slope"])
    ds.RescaleIntercept = float(linear_att["linear"]["intercept"])

    if frame.get("lut_attachment"):
        lut_att = sc.ATTACHMENTS[frame["lut_attachment"]]
        ds.ModalityLUTSequence = [_lut_dataset(lut_att)]

    write_part10_dicom(path, ds)

    # Reopen once immediately to prove the artifact is a valid openable file
    # and that the sealed codes survive the write.
    reopened = pydicom.dcmread(path)
    raw = reopened.pixel_array
    assert raw.dtype == np.int16
    assert raw[0, : len(codes)].tolist() == codes

    return {
        "file": relative_dcm_path(segment, frame),
        "absolute": str(path),
        "sha256": g.sha256_file(path),
        "sop_instance_uid": sop_uid,
        "study_instance_uid": study_uid(segment),
        "series_instance_uid": series_uid(segment),
        "grid_shape": [1, columns],
        "codes": codes,
        "pixel_values": pixels.tolist(),
    }


def build_archives(
    dicom_records: dict[tuple[str, str], dict[str, Any]],
    attachment_docs: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    code_domains: dict[str, Any] = {"question_id": g.QUESTION_ID, "segments": {}}
    passed: dict[str, Any] = {"question_id": g.QUESTION_ID, "segments": {}}
    candidates: dict[str, Any] = {"question_id": g.QUESTION_ID, "segments": {}}

    for segment in sc.SEGMENTS:
        seg_id = segment["segment_id"]
        dom_frames: dict[str, Any] = {}
        pass_frames: dict[str, Any] = {}
        frame_candidates: dict[str, str] = {}

        for frame in segment["frames"]:
            key = (seg_id, frame["frame_id"])
            rec = dicom_records[key]
            placements = []
            for seq, (code, scope) in enumerate(frame["codes"]):
                placements.append(
                    {
                        "seq": seq,
                        "code": code,
                        "pixel_index": seq,
                        "scope": scope,
                        "check_id": sc.check_id(frame["frame_id"], code, seq),
                    }
                )
            stored_codes = sorted({int(v) for row in rec["pixel_values"] for v in row})
            dom_frames[frame["frame_id"]] = {
                "frame_id": frame["frame_id"],
                "sop_instance_uid": rec["sop_instance_uid"],
                "file": rec["file"],
                "sha256": rec["sha256"],
                "grid_shape": rec["grid_shape"],
                "pixel_layout": "first row, flat indices 0..k-1 hold the ordered critical codes",
                "placements": placements,
                "critical_codes": [c for c, _s in frame["codes"]],
                "stored_pixel_codes": stored_codes,
                "original_pixels_immutable": True,
            }

            linear_att = sc.ATTACHMENTS[frame["linear_attachment"]]
            lut_id = frame.get("lut_attachment")
            linear_readings: dict[str, int] = {}
            lut_readings: dict[str, int] = {}
            for code, _scope in frame["codes"]:
                lin_value = g.mapping_value(linear_att, code)
                linear_readings[str(code)] = lin_value
                if lut_id:
                    lut_value = g.mapping_value(sc.ATTACHMENTS[lut_id], code)
                    mechanism = "pydicom_apply_modality_lut"
                else:
                    lut_value = lin_value
                    mechanism = "pydicom_rescale_fallback"
                lut_readings[str(code)] = lut_value
            pass_frames[frame["frame_id"]] = {
                "frame_id": frame["frame_id"],
                "linear_only_reviewer": {
                    "reader": "linear fields RescaleSlope/RescaleIntercept only",
                    "mechanism": "rescale_fields",
                    "origin_attachment": frame["linear_attachment"],
                    "passed_readings_by_code": linear_readings,
                },
                "pydicom_lut_reviewer": {
                    "reader": "pydicom.pixels.apply_modality_lut",
                    "mechanism": "modality_lut" if lut_id else "rescale_fallback",
                    "origin_attachment": lut_id or frame["linear_attachment"],
                    "embedded_lut_attachment": lut_id,
                    "passed_readings_by_code": lut_readings,
                },
            }
            frame_candidates[frame["frame_id"]] = frame["approved_candidate"]

        code_domains["segments"][seg_id] = {
            "segment_id": seg_id,
            "index": segment["index"],
            "title": segment["title"],
            "series_instance_uid": series_uid(segment),
            "series_description_label": segment["series_description"],
            "frames": dom_frames,
        }
        passed["segments"][seg_id] = {
            "segment_id": seg_id,
            "title": segment["title"],
            "frames": pass_frames,
        }
        candidates["segments"][seg_id] = {
            "segment_id": seg_id,
            "title": segment["title"],
            "segment_approved_candidate": (
                segment["frames"][0]["approved_candidate"]
                if len({f["approved_candidate"] for f in segment["frames"]}) == 1
                else None
            ),
            "frame_candidates": frame_candidates,
            "note": (
                "Each original segment is archived with one approved candidate "
                "calibration; SEG-02 carries distinct per-frame candidates via "
                "its signed fixed references."
            ),
        }

    g.write_json(g.ARCHIVE_DIR / "code_domains.json", code_domains)
    g.write_json(g.ARCHIVE_DIR / "passed_readings.json", passed)
    g.write_json(g.ARCHIVE_DIR / "candidates.json", candidates)
    return code_domains, passed, candidates


def build_binding(
    dicom_records: dict[tuple[str, str], dict[str, Any]],
    attachment_docs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    attachment_refs = []
    closure: set[str] = set()
    for aid in sc.ATTACHMENTS:
        doc = attachment_docs[aid]
        attachment_refs.append(
            {
                "attachment_id": aid,
                "path": f"attachments/{aid}.json",
                "file_sha256": doc["_file_sha256"],
                "parameter_sha256": doc["parameter_sha256"],
                "status": sc.ATTACHMENTS[aid]["status"],
            }
        )
        closure.add(aid)

    binding_segments = []
    for segment in sc.SEGMENTS:
        seg_entry: dict[str, Any] = {
            "segment_id": segment["segment_id"],
            "index": segment["index"],
            "title": segment["title"],
            "role": segment["role"],
            "sharing_group": segment.get("sharing_group"),
            "study_instance_uid": study_uid(segment),
            "series_instance_uid": series_uid(segment),
            "series_label": segment["series_description"],
            "frames": [],
        }
        if "legacy_label" in segment:
            seg_entry["legacy_label_pin"] = segment["legacy_label"]
            closure.add(segment["legacy_label"]["pinned_attachment"])
        if "incident" in segment:
            seg_entry["incident"] = segment["incident"]
            closure.add(segment["incident"]["rewritten_linear_attachment"])
            closure.add(segment["incident"]["surviving_lut_attachment"])
        if "supplementary_crosscheck" in segment:
            seg_entry["supplementary_crosscheck"] = segment["supplementary_crosscheck"]
            closure.update(
                {f["approved_candidate"] for f in segment["frames"]}
            )

        for frame in segment["frames"]:
            key = (segment["segment_id"], frame["frame_id"])
            rec = dicom_records[key]
            closure.add(frame["linear_attachment"])
            if frame.get("lut_attachment"):
                closure.add(frame["lut_attachment"])
            closure.add(frame["approved_candidate"])

            ref_payload = {
                "ref_id": frame["reference_id"],
                "kind": frame["reference_kind"],
                "segment_id": segment["segment_id"],
                "frame_id": frame["frame_id"],
                "sop_instance_uid": rec["sop_instance_uid"],
                "dcm_file": rec["file"],
                "dcm_sha256": rec["sha256"],
                "attachment_id": frame["approved_candidate"]
                if frame["reference_kind"] != "signed_original_lut"
                else frame["lut_attachment"],
                "attachment_file_sha256": attachment_docs[
                    frame["approved_candidate"]
                ]["_file_sha256"],
            }
            reference = dict(ref_payload)
            reference["alg"] = "HMAC-SHA256"
            reference["signature"] = g.seal_hmac(ref_payload)

            frame_entry = {
                "frame_id": frame["frame_id"],
                "sop_instance_uid": rec["sop_instance_uid"],
                "dcm_file": rec["file"],
                "dcm_sha256": rec["sha256"],
                "code_count": len(frame["codes"]),
                "approved_candidate": frame["approved_candidate"],
                "embedded_linear_attachment": frame["linear_attachment"],
                "embedded_lut_attachment": frame.get("lut_attachment"),
                "fixed_reference": reference,
            }
            if "view_origins" in frame:
                frame_entry["view_origins"] = frame["view_origins"]
            seg_entry["frames"].append(frame_entry)
        binding_segments.append(seg_entry)

    carry_plan = {
        "question": "附件容量受限时，完成两家重开与全部临界码事后重验最少要带多少份附件",
        "minimum_attachment_ids": sorted(closure),
        "minimum_attachment_count": len(closure),
        "derivation": (
            "闭包 = 全部帧固定引用/旧签钉绑/批准候选/突变组两个读端视源所引用的不同附件身份；"
            "solve.py 用穷举子集搜索独立复核该最小数并输出反事实边际。"
        ),
        "sharing_rules": [
            "ATT-A 由不连续的 SEG-01 与 SEG-04 共用（同一签名附件身份）。",
            "SEG-02 段内帧经各自固定引用分别取 ATT-B（F1/F2）与 ATT-C（F3）。",
            "SEG-03 的旧签只允许 ATT-O，禁止新建附件改读他参。",
            "SEG-06/SEG-07 的 ATT-M1/ATT-M2 因共用负码读数不同而不可合并。",
            "SEG-05 线性视源 ATT-D 与 LUT 视源/批准候选 ATT-G 必须同时在闭包内。",
        ],
        "analysis_report": "reports/min_attachments.json",
        "conflict_ledger": "reports/conflict_ledger.json",
        "reopen_verification": "reports/reopen_verification.json",
    }

    binding = {
        "binding_id": g.BINDING_ID,
        "question_id": g.QUESTION_ID,
        "issued_date": g.HANDOFF_DATE,
        "seal_key_id": g.SEAL_KEY_ID,
        "alg": "HMAC-SHA256",
        "package_root": "deliverables",
        "reader_endpoints": {
            "linear": "只读取 (0028,1053) RescaleSlope 与 (0028,1052) RescaleIntercept，不看 LUT",
            "pydicom_lut": "按 pydicom.pixels.apply_modality_lut：有 ModalityLUTSequence 则 LUT 优先，否则回退线性字段",
        },
        "attachments": attachment_refs,
        "segments": binding_segments,
        "carry_plan": carry_plan,
    }
    binding["seal"] = {
        "alg": "HMAC-SHA256",
        "key_id": g.SEAL_KEY_ID,
        "value": g.seal_hmac({k: v for k, v in binding.items() if k != "seal"}),
    }
    g.write_json(g.BINDINGS_DIR / "approved_binding.json", binding)
    return binding


def build_all() -> dict[str, Any]:
    for directory in (
        g.PKG_DIR,
        g.VOLUMES_DIR,
        g.ATTACHMENTS_DIR,
        g.ARCHIVE_DIR,
        g.BINDINGS_DIR,
        g.REPORTS_DIR,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    attachment_docs = build_attachment_documents()

    dicom_records: dict[tuple[str, str], dict[str, Any]] = {}
    for segment, frame in sc.iter_frames():
        rec = build_dicom_file(segment, frame, attachment_docs)
        dicom_records[(segment["segment_id"], frame["frame_id"])] = rec

    build_archives(dicom_records, attachment_docs)
    binding = build_binding(dicom_records, attachment_docs)

    g.write_json(
        g.ARCHIVE_DIR / "scenario_snapshot.json",
        {
            "question_id": g.QUESTION_ID,
            "shared_negative_codes": sc.SHARED_NEGATIVE_CODES,
            "attachments": sc.ATTACHMENTS,
            "segments": sc.SEGMENTS,
        },
    )

    n_dcm = len(dicom_records)
    n_att = len(attachment_docs)
    print(
        f"[build] wrote {n_dcm} DICOM instances under {g.VOLUMES_DIR.relative_to(g.TASK_DIR)}/"
    )
    print(f"[build] wrote {n_att} attachment documents under attachments/")
    print(f"[build] approved binding: {g.BINDINGS_DIR / 'approved_binding.json'}")
    print(f"[build] binding closure size: {binding['carry_plan']['minimum_attachment_count']}")
    return {"dicom_count": n_dcm, "attachment_count": n_att, "binding": binding}


if __name__ == "__main__":
    build_all()
