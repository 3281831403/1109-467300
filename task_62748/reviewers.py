"""The two review endpoints from the task, implemented on real pydicom reads.

* :func:`linear_review` models the review party that only inspects the linear
  fields ``RescaleSlope`` (0028,1053) and ``RescaleIntercept`` (0028,1052).
  It deliberately never touches ``ModalityLUTSequence``.
* :func:`pydicom_lut_review` models the party that recognises the Modality
  LUT exactly as ``pydicom.pixels.apply_modality_lut`` does (LUT sequence
  wins; otherwise the rescale pair is used).

Both functions work on a freshly ``pydicom.dcmread``-ed dataset, so the
verification is a genuine reopen of the produced DICOM volumes.

CLI::

    .venv/bin/python task_62748/reviewers.py linear  task_62748/deliverables/volumes/SEG-05/S05-G.dcm
    .venv/bin/python task_62748/reviewers.py lut     task_62748/deliverables/volumes/SEG-05/S05-G.dcm
    .venv/bin/python task_62748/reviewers.py both   <dcm>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pydicom
from pydicom.pixels import apply_modality_lut

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gsbcommon as g


def linear_transform(raw: np.ndarray, ds: pydicom.Dataset) -> np.ndarray:
    """Apply only RescaleSlope/RescaleIntercept (the linear-only reviewer)."""
    if "RescaleSlope" in ds and "RescaleIntercept" in ds:
        return raw.astype(np.float64) * float(ds.RescaleSlope) + float(
            ds.RescaleIntercept
        )
    return raw.astype(np.float64)


def extract_lut_entries(ds: pydicom.Dataset) -> list[int] | None:
    """Return the embedded Modality LUT entries as plain ints, or None."""
    if not ds.get("ModalityLUTSequence"):
        return None
    item = ds.ModalityLUTSequence[0]
    data = item["LUTData"]
    if getattr(data, "VR", None) and data.VR == "OW":
        from struct import unpack

        count = int(item.LUTDescriptor[0]) or 2**16
        is_little = ds.file_meta._tsyntax_encoding[1] if hasattr(ds, "file_meta") else True
        endian = "<" if is_little else ">"
        return list(unpack(f"{endian}{count}H", bytes(data)))
    return [int(v) for v in data]


def pydicom_lut_transform(raw: np.ndarray, ds: pydicom.Dataset) -> tuple[np.ndarray, str]:
    """Apply pydicom's Modality LUT semantics; return (mapped, mechanism)."""
    if ds.get("ModalityLUTSequence"):
        return apply_modality_lut(raw, ds), "modality_lut"
    return linear_transform(raw, ds), "rescale_fallback"


def resolve_linear_attachment(
    attachment_docs: dict[str, dict[str, Any]], slope: float, intercept: float
) -> str | None:
    for aid, doc in attachment_docs.items():
        lin = doc["linear"]
        if abs(float(lin["slope"]) - float(slope)) < 1e-12 and abs(
            float(lin["intercept"]) - float(intercept)
        ) < 1e-12:
            return aid
    return None


def resolve_lut_attachment(
    attachment_docs: dict[str, dict[str, Any]], entries: list[int]
) -> str | None:
    for aid, doc in attachment_docs.items():
        ref = doc.get("lut_entries")
        if ref is not None and list(ref) == list(entries):
            return aid
    return None


def review_file(path: str | Path, attachment_docs: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Reopen one DICOM file and run both endpoints; return a evidence dict."""
    path = Path(path)
    ds = pydicom.dcmread(path)
    raw = ds.pixel_array
    lin_mapped = linear_transform(raw, ds)
    lut_mapped, mechanism = pydicom_lut_transform(raw, ds)
    lut_entries = extract_lut_entries(ds)

    if attachment_docs is None:
        attachment_docs = {
            p.stem: g.read_json(p) for p in g.ATTACHMENTS_DIR.glob("ATT-*.json")
        }

    lin_origin = resolve_linear_attachment(
        attachment_docs, float(ds.RescaleSlope), float(ds.RescaleIntercept)
    ) if "RescaleSlope" in ds else None
    lut_origin = (
        resolve_lut_attachment(attachment_docs, lut_entries)
        if lut_entries is not None
        else lin_origin
    )

    return {
        "file": str(path),
        "sop_instance_uid": str(ds.SOPInstanceUID),
        "series_instance_uid": str(ds.SeriesInstanceUID),
        "series_description": str(getattr(ds, "SeriesDescription", "")),
        "pixel_dtype": str(raw.dtype),
        "raw_pixels": raw.tolist(),
        "has_modality_lut_sequence": bool(ds.get("ModalityLUTSequence")),
        "rescale": {
            "slope": float(ds.RescaleSlope) if "RescaleSlope" in ds else None,
            "intercept": float(ds.RescaleIntercept) if "RescaleIntercept" in ds else None,
        },
        "linear_review": {
            "mechanism": "rescale_fields",
            "mapped_pixels": lin_mapped.tolist(),
            "origin_attachment": lin_origin,
        },
        "pydicom_lut_review": {
            "mechanism": mechanism,
            "mapped_pixels": np.asarray(lut_mapped, dtype=int).tolist(),
            "embedded_lut_entries": lut_entries,
            "origin_attachment": lut_origin,
        },
    }


def _main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] not in {"linear", "lut", "both"}:
        print(__doc__)
        return 2
    mode, path = argv[1], argv[2]
    report = review_file(path)
    if mode in {"linear", "both"}:
        print(f"[linear-only reviewer] {path}")
        print("  RescaleSlope/Intercept:", report["rescale"])
        print("  mapped:", np.asarray(report["linear_review"]["mapped_pixels"]).tolist())
        print("  provenance attachment:", report["linear_review"]["origin_attachment"])
    if mode in {"lut", "both"}:
        pr = report["pydicom_lut_review"]
        print(f"[pydicom Modality-LUT reviewer] {path}")
        print("  mechanism:", pr["mechanism"])
        print("  has LUT sequence:", report["has_modality_lut_sequence"])
        print("  mapped:", pr["mapped_pixels"])
        print("  provenance attachment:", pr["origin_attachment"])
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
