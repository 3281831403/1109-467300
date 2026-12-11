"""统一路径解析：包内数据、策略、出处材料与 artifacts 出件目录。"""

from __future__ import annotations

from pathlib import Path

from . import DP_DIR, REPO_ROOT

DATA_DIR = DP_DIR / "data"
RECORDS_CSV = DATA_DIR / "records.csv"
ATTACHMENTS_DIR = DATA_DIR / "attachments"
SHARED_ATTACHMENT_REF = "attachments/shared-evidence.txt"
POLICY_DIR = DATA_DIR / "policy"
AUTHORIZATION_JSON = POLICY_DIR / "authorization.json"
REVOCATION_JSON = POLICY_DIR / "revocation.json"
PROVENANCE_DIR = DP_DIR / "provenance"
WEB_FLOW_KEY = PROVENANCE_DIR / "github-web-flow.gpg"
UPSTREAM_RAW_COMMIT = PROVENANCE_DIR / "upstream-bf136eab.commit.raw"

ARTIFACTS_DIR = REPO_ROOT / "artifacts"
RERUN_DIR = ARTIFACTS_DIR / "rerun"
DISCLOSURE_DIR = ARTIFACTS_DIR / "disclosure"
CASE_WORK_DIR = ARTIFACTS_DIR / "case-work"
PERF_DIR = ARTIFACTS_DIR / "perf"
PROVENANCE_EVIDENCE_DIR = ARTIFACTS_DIR / "provenance"

EVIDENCE_JSON = ARTIFACTS_DIR / "evidence.json"
SUMMARY_TXT = RERUN_DIR / "SUMMARY.txt"

UPSTREAM_SIGNED_COMMIT = "bf136eab23c2b6ea36c201e1446fca9243c3fba6"
BASELINE_SNAPSHOT_COMMIT = "7587c5f3e2baabf5bfe95220795f5ce242720b7c"
IDENTICAL_TREE_SHA = "5a4ae6581fa70025a3c6cd4a8d8b0e179f10a7dc"
PROVENANCE_REF = "refs/provenance/upstream-bf136eab"

for _d in (RERUN_DIR, DISCLOSURE_DIR, CASE_WORK_DIR, PERF_DIR, PROVENANCE_EVIDENCE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def attachment_path(ref: str) -> Path:
    """把 records.csv 中的附件相对引用解析为磁盘绝对路径（相对 data/ 目录）。"""
    return (DATA_DIR / ref).resolve()
