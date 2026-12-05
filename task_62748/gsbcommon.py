"""Shared helpers for the GSB1109-PERSONAL-62748 DICOM review package.

Everything here is standard library only (the DICOM readers use pydicom).
The package is a self-contained reconstruction of the sealed measurement
handoff described in the task prompt:

* several sealed DICOM measurement segments (small openable volumes),
* two review endpoints - a linear-field-only reader and a pydicom
  Modality-LUT reader,
* signed, content-hashed attachment (calibration) documents and an
  approved binding manifest,
* an exhaustive minimum-attachment analysis and a conflict ledger.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

QUESTION_ID = "GSB1109-PERSONAL-62748"
TASK_DIR = Path(__file__).resolve().parent
PKG_DIR = TASK_DIR / "deliverables"
VOLUMES_DIR = PKG_DIR / "volumes"
ATTACHMENTS_DIR = PKG_DIR / "attachments"
ARCHIVE_DIR = PKG_DIR / "archive"
BINDINGS_DIR = PKG_DIR / "bindings"
REPORTS_DIR = PKG_DIR / "reports"

SEAL_KEY_ID = "GSB62748-SEAL-KEY-1"
# Simulated device-warehouse archive seal key.  The whole exercise is a
# reproducible local reconstruction, so the key is archived alongside the
# records (archive/SEAL.json) and used only to make the fixed references and
# the approved binding tamper-evident and independently re-checkable.
SEAL_KEY = b"gsb1109-personal-62748-device-vault-seal-20261206"

UID_ROOT = "1.2.826.0.1.3680043.8.1109.62748"
BUILDER_IMPLEMENTATION_UID = "1.2.826.0.1.3680043.8.1109.62748.999"
SEALED_DATE = "20261120"
HANDOFF_DATE = "20261206"
BINDING_ID = "BIND-GSB1109-PERSONAL-62748-APPROVED-1"


def canonical_json(obj: Any) -> bytes:
    """Deterministic canonical JSON bytes used for hashing and signatures."""
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def sha256_json(obj: Any) -> str:
    return sha256_bytes(canonical_json(obj))


def seal_hmac(payload: Any) -> str:
    return hmac.new(SEAL_KEY, canonical_json(payload), hashlib.sha256).hexdigest()


def verify_hmac(payload: Any, signature: str) -> bool:
    expected = seal_hmac(payload)
    return hmac.compare_digest(expected, signature)


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def mapping_value(attachment: dict[str, Any], code: int) -> int:
    """Evaluate an attachment's calibration mapping on one original code.

    All calibrated readings in this fixture are integral on the archived
    critical codes, so the linear form ``slope * code + intercept`` is an
    exact integer and the LUT entries encode the same integers.
    """
    linear = attachment["linear"]
    return int(round(float(linear["slope"]) * int(code) + float(linear["intercept"])))


def lut_entries(attachment: dict[str, Any]) -> list[int] | None:
    lut = attachment.get("lut")
    if not lut:
        return None
    first = int(lut["first_input_mapped"])
    count = int(lut["number_of_entries"])
    return [mapping_value(attachment, first + j) for j in range(count)]
