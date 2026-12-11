"""四个短案模拟（任务书明确要求）：

  case 1 shared_attachment_reuse  —— 同一附件被两条真实记录复用，目标告警唯一出现
  case 2 rule_not_narrowed        —— 规则不可缩小：删除/收窄唯一校验后正常入口无法复现
  case 3 license_revoked          —— 明确撤销配套许可；无权限原件字节不进入出件且临时件销毁
  case 4 same_size_combo          —— 同体积组合：等体积不同内容不得按体积误判，身份按引用+哈希

每个短案都返回结构化核对结果；需要子进程证明“正常验收入口”的地方，
一律用真实 python + 真实 datatest DataTestCase 模块作为子进程运行并留存日志。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import paths, licenses as licenses_mod
from .material import file_facts, scan_files_for_hashes, sha256_file
from .rules import (
    TARGET_ALERT_TOKEN,
    canonical_evaluation,
    evaluate_unique,
    narrowed_evaluation_by_record_id,
    load_records as _load_records,
)


def _run_subprocess(cmd: List[str], *, log_name: str, cwd: Optional[Path] = None,
                     env: Optional[Dict[str, str]] = None, timeout: int = 180) -> Dict[str, Any]:
    t0 = time.perf_counter()
    p = subprocess.run(
        cmd, cwd=str(cwd or paths.REPO_ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout,
    )
    elapsed = round(time.perf_counter() - t0, 3)
    log_path = paths.RERUN_DIR / log_name
    log_path.write_text(
        f"$ {' '.join(cmd)}\n# cwd={cwd or paths.REPO_ROOT}\n# exit={p.returncode} elapsed={elapsed}s\n\n{p.stdout}",
        encoding="utf-8",
    )
    return {"cmd": cmd, "returncode": p.returncode, "elapsed_seconds": elapsed,
            "log": str(log_path.relative_to(paths.REPO_ROOT)), "output": p.stdout}


def _check(checks: List[Dict[str, Any]], name: str, ok: bool, detail: Any = "") -> bool:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    return bool(ok)


# ---------------------------------------------------------------------------
# Case 1: 同一附件复用 + 目标告警唯一
# ---------------------------------------------------------------------------

def case_shared_attachment_reuse() -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    ev = canonical_evaluation()
    inv = ev["invariants"]
    _check(checks, "至少两条真实记录", inv["at_least_two_real_records"],
           [r["record_id"] for r in ev["records"]])
    _check(checks, "源行号为表头1/记录2与3",
           [r["source_line"] for r in ev["records"]] == [2, 3],
           [r["source_line"] for r in ev["records"]])
    _check(checks, "至少一项共享附件且被>=2条记录引用", inv["at_least_one_shared_attachment"],
           {ref: {"reference_count": e["reference_count"], "size_bytes": e["size_bytes"]}
            for ref, e in ev["attachment_sharing"].items()})
    sharing = ev["attachment_sharing"][paths.SHARED_ATTACHMENT_REF]
    _check(checks, "共享附件解析为同一物理文件(device+inode)",
           inv["shared_attachment_is_single_physical_file"],
           {"inode": sharing["inode"], "device": sharing["device"], "refs": sharing["referenced_by_records"]})
    _check(checks, "CSV 声明哈希与实测一致", inv["declared_hashes_match"], sharing["sha256"])
    alert = ev["attachment_ref_alert"]
    _check(checks, "目标重复告警恰好出现一次", inv["target_alert_exactly_once"],
           alert["alert_count"])
    _check(checks, "告警身份精确等于目标 Extra 令牌", inv["target_alert_identity_matches"],
           alert["alerts"])
    _check(checks, "等价的 SHA-256 令牌解释同样只产生一条告警",
           inv["equivalent_hash_interpretation_also_one"],
           ev["attachment_hash_alert"]["alert_count"])
    records_facts = file_facts(paths.RECORDS_CSV, rel_to=paths.REPO_ROOT)
    attachment_facts = file_facts(paths.attachment_path(paths.SHARED_ATTACHMENT_REF),
                                  rel_to=paths.DATA_DIR)
    passed = all(c["ok"] for c in checks)
    return {
        "id": "case1_shared_attachment_reuse",
        "title": "短案一：同一附件复用，目标重复告警唯一出现（≥2 真实记录 + 1 共享附件）",
        "passed": passed,
        "checks": checks,
        "measurements": {"records_csv": records_facts, "shared_attachment": attachment_facts,
                         "alert": alert, "hash_alert_count": ev["attachment_hash_alert"]["alert_count"]},
    }


# ---------------------------------------------------------------------------
# Case 2: 规则不可缩小（删除校验要求 / 收窄作用域的对照）
# ---------------------------------------------------------------------------

_VARIANT_TEMPLATE = '''# -*- coding: utf-8 -*-
"""生成的正常验收入口变体（短案二对照实验，运行后可删除）。"""
import sys, csv
REPO_ROOT = {repo_root!r}
RECORDS_CSV = {records_csv!r}
sys.path.insert(0, REPO_ROOT)
import unittest
from datatest import DataTestCase

def _rows():
    with open(RECORDS_CSV, "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))

class VariantAcceptance(DataTestCase):
    def test_attachment_uniqueness(self):
{rule_body}

if __name__ == "__main__":
    unittest.main(verbosity=2)
'''


def _write_variant(name: str, rule_body: str) -> Path:
    vdir = paths.CASE_WORK_DIR / "variants"
    vdir.mkdir(parents=True, exist_ok=True)
    mod = vdir / f"variant_{name}.py"
    mod.write_text(_VARIANT_TEMPLATE.format(
        repo_root=str(paths.REPO_ROOT), records_csv=str(paths.RECORDS_CSV),
        rule_body=rule_body), encoding="utf-8")
    return mod


def case_rule_not_narrowed() -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    logs: Dict[str, str] = {}

    full_body = (
        '        refs = [r["attachment_ref"] for r in _rows()]\n'
        '        # 完整正式规则：不可缩小的唯一性校验（上一版被删掉的正是这一条）\n'
        '        self.assertValidUnique(refs)'
    )
    deleted_body = (
        '        _rows()\n'
        '        # [上一版缩文件做法] 唯一性校验要求被删除：正常入口不再检查重复\n'
        '        self.assertTrue(True)'
    )
    narrowed_body = (
        '        refs = [r["record_id"] for r in _rows()]  # 作用域被收窄到记录主键\n'
        '        self.assertValidUnique(refs)'
    )

    variants = {
        "full": (_write_variant("full", full_body), "case2_variant_full.log"),
        "deleted": (_write_variant("deleted", deleted_body), "case2_variant_deleted.log"),
        "narrowed": (_write_variant("narrowed", narrowed_body), "case2_variant_narrowed.log"),
    }
    runs = {}
    for name, (mod, log_name) in variants.items():
        runs[name] = _run_subprocess([sys.executable, "-B", str(mod)], log_name=log_name,
                                     cwd=paths.CASE_WORK_DIR)
        logs[name] = runs[name]["log"]

    full_out = runs["full"]["output"]
    deleted_out = runs["deleted"]["output"]
    narrowed_out = runs["narrowed"]["output"]

    _check(checks, "完整规则经正常 DataTestCase 入口复现目标告警（进程非零）",
           runs["full"]["returncode"] != 0 and TARGET_ALERT_TOKEN in full_out
           and "elements should be unique" in full_out,
           {"rc": runs["full"]["returncode"], "log": logs["full"]})
    _check(checks, "删除唯一校验后同一正常入口通过、无法复现（rc=0 且无告警令牌）",
           runs["deleted"]["returncode"] == 0 and "OK" in deleted_out
           and TARGET_ALERT_TOKEN not in deleted_out,
           {"rc": runs["deleted"]["returncode"], "log": logs["deleted"]})
    _check(checks, "收窄到 record_id 后规则漏报（rc=0 且无目标告警）",
           runs["narrowed"]["returncode"] == 0 and TARGET_ALERT_TOKEN not in narrowed_out,
           {"rc": runs["narrowed"]["returncode"], "log": logs["narrowed"]})

    records = _load_records()
    full_inproc = evaluate_unique([r.attachment_ref for r in records],
                                  requirement="unique(attachment_ref)", subject="in-process full")
    narrowed_inproc = narrowed_evaluation_by_record_id(records)
    _check(checks, "进程内精确计数：完整规则 1 条，收窄规则 0 条",
           full_inproc.alert_count == 1 and narrowed_inproc.alert_count == 0,
           {"full": full_inproc.alert_count, "narrowed": narrowed_inproc.alert_count})

    passed = all(c["ok"] for c in checks)
    return {
        "id": "case2_rule_not_narrowed",
        "title": "短案二：规则不可缩小——删除/收窄校验即无法在正常验收入口复现",
        "passed": passed,
        "checks": checks,
        "measurements": {"subprocess_runs": {k: {"returncode": v["returncode"], "log": v["log"]}
                                            for k, v in runs.items()},
                        "full_inprocess_alert_count": full_inproc.alert_count,
                        "narrowed_inprocess_alert_count": narrowed_inproc.alert_count},
    }


# ---------------------------------------------------------------------------
# Case 3: 明确撤销配套许可 + 无权限原件排除 + 保留约束
# ---------------------------------------------------------------------------

CANARY_SIZE = 4096


def _canary_bytes(seed: str = "RESTRICTED-CONFIDENTIAL-ORIGINAL-CANARY") -> bytes:
    lines = []
    i = 0
    while sum(len(x) for x in lines) < CANARY_SIZE:
        lines.append(f"{seed} line={i:05d} token={hashlib_sha(seed + str(i))[:16]}\n".encode())
        i += 1
    return b"".join(lines)[:CANARY_SIZE]


def hashlib_sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def case_license_revoked() -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    revocation = json.loads(paths.REVOCATION_JSON.read_text(encoding="utf-8"))
    _check(checks, "撤销文书字段完整且明确（编号/生效时间/动作）",
           all(revocation.get(k) for k in
               ("revocation_id", "companion_grant_id", "effective_at", "reason", "actions_required")),
           {"revocation_id": revocation.get("revocation_id")})

    stage = Path(tempfile.mkdtemp(prefix="dt-restricted-stage-"))
    canary_path = stage / revocation["revoked_subject"]["logical_name"]
    canary = _canary_bytes()
    canary_path.write_bytes(canary)
    canary_facts = file_facts(canary_path)
    canary_sha = canary_facts["sha256"]

    # 模拟出件过滤：被撤销原件只允许元数据进入 bundle。
    bundle_dir = paths.CASE_WORK_DIR / "case3_bundle"
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    bundle_dir.mkdir(parents=True)
    metadata_only = {
        "logical_name": canary_path.name,
        "excluded": True,
        "reason": revocation["reason"],
        "revocation_id": revocation["revocation_id"],
        "size_bytes": canary_facts["size_bytes"],
        "sha256": canary_sha,
        "physical_lines": canary_facts["physical_lines"],
        "bytes_included_in_disclosure": False,
    }
    (bundle_dir / "revoked-original-metadata.json").write_text(
        json.dumps(metadata_only, ensure_ascii=False, indent=2), encoding="utf-8")

    hits = scan_files_for_hashes(bundle_dir, [canary_sha])
    _check(checks, "出件模拟目录不含被撤销原件字节（哈希审计为空）", hits == [], hits)

    # 阳性对照：若错误地把原件放进目录，扫描器必须能发现。
    positive_dir = paths.CASE_WORK_DIR / "case3_positive_control"
    if positive_dir.exists():
        shutil.rmtree(positive_dir)
    positive_dir.mkdir(parents=True)
    shutil.copy2(canary_path, positive_dir / canary_path.name)
    positive_hits = scan_files_for_hashes(positive_dir, [canary_sha])
    _check(checks, "排除审计具备阳性检出能力（放入即被发现）",
           len(positive_hits) == 1 and positive_hits[0]["sha256"] == canary_sha, positive_hits)
    shutil.rmtree(positive_dir, ignore_errors=True)

    # 保留约束：临时暂存原件在运行结束后销毁。
    shutil.rmtree(stage, ignore_errors=True)
    _check(checks, "临时无权限原件暂存已销毁（保留约束）", not stage.exists(), str(stage))
    metadata_kept = bundle_dir / "revoked-original-metadata.json"
    _check(checks, "元数据记录保留在出件中", metadata_kept.exists(), str(metadata_kept))

    # 任务提示的兜底：核对仓库内两项真实原许可及其冲突解释。
    lic = licenses_mod.audit_real_licenses()
    ids = [i["license_id"] for i in lic["instruments"]]
    pair_ok = any("PSF" in x or "Python-2.0" in x for x in ids) and any("MIT" in x for x in ids)
    _check(checks, "已查相冲突/不同的两项原许可（PSF 与 MIT 声明块）并给出适用结论",
           pair_ok and lic["all_anchor_files_match_git_baseline_blob"],
           {"instruments": [{"id": i["instrument_id"], "license": i["license_id"],
                             "lines": i["lines"], "git_match": i["working_matches_git_blob"]}
                            for i in lic["instruments"]],
            "resolution": lic["resolution"]["disclosure_decision"]})

    passed = all(c["ok"] for c in checks)
    return {
        "id": "case3_license_revoked",
        "title": "短案三：明确撤销配套许可，无权限原件排除且临时件销毁",
        "passed": passed,
        "checks": checks,
        "measurements": {"revocation": revocation, "restricted_canary_metadata": {
            "logical_name": canary_path.name, **{k: canary_facts[k] for k in
                                                 ("size_bytes", "sha256", "physical_lines")}},
            "real_license_audit": lic},
    }


# ---------------------------------------------------------------------------
# Case 4: 同体积组合（等体积不同内容）
# ---------------------------------------------------------------------------

def _exact_bytes(seed: str, n: int) -> bytes:
    out = bytearray()
    i = 0
    while len(out) < n:
        out += f"{seed}|{i:06d}|{hashlib_sha(seed + str(i))[:24]}\n".encode("utf-8")
        i += 1
    return bytes(out[:n])


def case_same_size_combo() -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    combo_dir = paths.CASE_WORK_DIR / "combo"
    combo_dir.mkdir(parents=True, exist_ok=True)
    a_path = combo_dir / "size-eq-a.bin"
    b_path = combo_dir / "size-eq-b.bin"
    a_path.write_bytes(_exact_bytes("COMBO-A", 4096))
    b_path.write_bytes(_exact_bytes("COMBO-B", 4096))
    fa, fb = file_facts(a_path), file_facts(b_path)

    _check(checks, "两个组合附件体积相同（均 4096 字节）",
           fa["size_bytes"] == fb["size_bytes"] == 4096,
           {"a": fa["size_bytes"], "b": fb["size_bytes"]})
    _check(checks, "同体积但内容哈希不同（确为两个不同附件）",
           fa["sha256"] != fb["sha256"], {"sha_a": fa["sha256"], "sha_b": fb["sha256"]})

    refs = ["size-eq-a.bin", "size-eq-b.bin", "size-eq-a.bin"]
    by_ref = evaluate_unique(refs, requirement="unique(attachment_ref)", subject="same-size combo refs")
    _check(checks, "按引用/身份判定：真正复用的 A 只产生 1 条目标告警",
           by_ref.alert_count == 1 and by_ref.alerts[0]["repr"] == "Extra('size-eq-a.bin')",
           by_ref.alerts)

    by_hash = evaluate_unique([fa["sha256"], fb["sha256"], fa["sha256"]],
                              requirement="unique(attachment_sha256)", subject="same-size combo hashes")
    _check(checks, "按内容哈希判定同样只有 A 的 1 条告警", by_hash.alert_count == 1,
           by_hash.alert_count)

    size_only = evaluate_unique([4096, 4096, 4096],
                                requirement="unique(size_bytes)  # 错误的同体积身份键",
                                subject="size-only naive key")
    _check(checks, "反证：仅按体积去重会把三个等体积项判成 2 条重复告警（误判）",
           size_only.alert_count == 2, size_only.alerts)
    _check(checks, "体积键不会把 B 误并为 A（身份规则告警值始终是 A）",
           all(a.get("extra_value") == "size-eq-a.bin" for a in by_ref.alerts),
           [a.get("extra_value") for a in by_ref.alerts])

    passed = all(c["ok"] for c in checks)
    return {
        "id": "case4_same_size_combo",
        "title": "短案四：同体积组合——等体积不等于同件，身份按引用+哈希",
        "passed": passed,
        "checks": checks,
        "measurements": {"file_a": fa, "file_b": fb,
                         "identity_rule_alerts": by_ref.to_dict(),
                         "hash_rule_alert_count": by_hash.alert_count,
                         "size_only_naive_alert_count": size_only.alert_count},
    }


def run_all_cases() -> Dict[str, Any]:
    results = [
        case_shared_attachment_reuse(),
        case_rule_not_narrowed(),
        case_license_revoked(),
        case_same_size_combo(),
    ]
    return {
        "case_count": len(results),
        "all_passed": all(r["passed"] for r in results),
        "cases": results,
    }
