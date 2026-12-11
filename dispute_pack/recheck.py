#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Datatest 争议包 —— 独立复跑与最小出件生成主入口。

用法：
    python3 dispute_pack/recheck.py [--groups 24] [--large-mib 16]

本脚本不相信任何既有结论：每次运行都重新
  1. 测量 records.csv / 共享附件 / 策略 / 许可锚点的真实体积、行数、哈希；
  2. 经真实 datatest 正常入口重跑目标重复告警（进程内 + DataTestCase 子进程）；
  3. 重跑 datatest 自带验收套件核心用例作为“现有验收出件”基线；
  4. 运行四个短案模拟（含正常入口变体对照、撤销排除、同体积组合）；
  5. 以独立子进程跑 load-once vs 每组重载的大档内存/IO 对照；
  6. 用 vendor 公钥核对真实原签名提交与树同一性；
  7. 审计真实原许可声明；
  8. 做不可披露内容字节级排除扫描；
  9. 生成 artifacts/disclosure/ 最小披露三件套与 artifacts/evidence.json。

任一硬性不变量失败 -> 退出码 1。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List

# 脚本方式运行时把 dispute_pack/ 放进 sys.path，以便 `import dp...`。
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from dp import paths  # noqa: E402
from dp.material import file_facts, scan_files_for_hashes  # noqa: E402
from dp.rules import canonical_evaluation  # noqa: E402
from dp.cases import run_all_cases, _canary_bytes  # noqa: E402
from dp.provenance import verify_provenance  # noqa: E402
from dp.licenses import audit_real_licenses  # noqa: E402
from dp.disclose import build_disclosure  # noqa: E402

CST = timezone(timedelta(hours=8))
HARD_GATES: List[Dict[str, Any]] = []


def gate(name: str, ok: bool, detail: Any = "") -> bool:
    HARD_GATES.append({"gate": name, "ok": bool(ok), "detail": detail})
    print(f"[GATE] {'PASS' if ok else 'FAIL'}  {name}  {'' if ok else '-> ' + json.dumps(detail, ensure_ascii=False)[:400]}")
    return bool(ok)


def run_cmd(cmd: List[str], log_name: str, cwd: Path | None = None,
            timeout: int = 300) -> Dict[str, Any]:
    p = subprocess.run(cmd, cwd=str(cwd or paths.REPO_ROOT),
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, timeout=timeout)
    log_path = paths.RERUN_DIR / log_name
    log_path.write_text(
        f"$ {' '.join(cmd)}\n# cwd={cwd or paths.REPO_ROOT} exit={p.returncode}\n\n{p.stdout}",
        encoding="utf-8")
    return {"cmd": cmd, "returncode": p.returncode, "output": p.stdout,
            "log": str(log_path.relative_to(paths.REPO_ROOT))}


def parse_pytest_summary(output: str) -> Dict[str, int]:
    out = {"passed": 0, "skipped": 0, "failed": 0, "errors": 0}
    for key, pat in (("passed", r"(\d+)\s+passed"),
                     ("failed", r"(\d+)\s+failed"),
                     ("skipped", r"(\d+)\s+skipped"),
                     ("errors", r"(\d+)\s+error")):
        m = re.search(pat, output)
        if m:
            out[key] = int(m.group(1))
    return out


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--groups", type=int, default=24)
    ap.add_argument("--large-mib", type=int, default=16)
    args = ap.parse_args(argv)
    started = datetime.now(CST)
    print(f"=== Datatest 争议包独立复跑开始 {started.isoformat()} ===")
    print(f"python={sys.version.split()[0]} platform={platform.platform()} cwd={paths.REPO_ROOT}")

    evidence: Dict[str, Any] = {"started_at_cst": started.strftime("%Y-%m-%dT%H:%M:%S+08:00")}

    # ---- runtime / datatest 版本 -------------------------------------------------
    import datatest
    evidence["runtime"] = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "executable": sys.executable,
        "datatest_version": getattr(datatest, "__version__", "unknown"),
        "datatest_file": datatest.__file__,
    }
    gate("datatest 来自任务仓库源码树",
         str(datatest.__file__).startswith(str(paths.REPO_ROOT)), datatest.__file__)

    # ---- git / provenance --------------------------------------------------------
    git_facts = {
        "head": run_cmd(["git", "rev-parse", "HEAD"], "git_head.log")["output"].strip(),
        "head_subject": run_cmd(["git", "log", "-1", "--format=%s", "HEAD"], "git_head_subject.log")["output"].strip(),
        "baseline_commit": paths.BASELINE_SNAPSHOT_COMMIT,
        "baseline_tree": run_cmd(["git", "rev-parse", f"{paths.BASELINE_SNAPSHOT_COMMIT}^{{tree}}"],
                                 "git_baseline_tree.log")["output"].strip(),
        "head_tree": run_cmd(["git", "rev-parse", "HEAD^{tree}"], "git_head_tree.log")["output"].strip(),
    }
    raw_commit = run_cmd(["git", "cat-file", "-p", paths.BASELINE_SNAPSHOT_COMMIT],
                         "git_baseline_commit.log")["output"]
    m = re.search(r"Upstream:\s*(\S+)", raw_commit)
    git_facts["baseline_records_upstream"] = m.group(1) if m else ""
    git_facts["baseline_subject"] = raw_commit.splitlines()[4] if len(raw_commit.splitlines()) > 4 else ""
    git_facts["tree_identity_baseline_vs_upstream_anchor"] = git_facts["baseline_tree"] == paths.IDENTICAL_TREE_SHA
    git_facts["head_tree_equals_baseline_tree"] = git_facts["head_tree"] == git_facts["baseline_tree"]
    evidence["git"] = git_facts
    gate("基线树 == 真实原签名提交锚点树", git_facts["tree_identity_baseline_vs_upstream_anchor"],
         {"baseline_tree": git_facts["baseline_tree"], "expected": paths.IDENTICAL_TREE_SHA})

    print("[..] 核对真实原签名（GPG）...")
    prov = verify_provenance()
    evidence["provenance"] = prov
    sig = prov["signature"]
    gate("上游真实提交 GPG Good Signature（web-flow 密钥）",
         sig.get("good_signature") and sig.get("expected_signer_matches"),
         {k: sig.get(k) for k in ("good_signature", "expected_signer_matches", "verify_output")})
    gate("签名提交树 == 基线树（内容同一）", sig.get("signed_tree_equals_baseline"),
         sig.get("signed_commit_tree"))
    # 把验签原始输出单独落盘，便于不看 evidence.json 也能独立核对。
    paths.PROVENANCE_EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (paths.PROVENANCE_EVIDENCE_DIR / "signature_verify.log").write_text(
        f"# git verify-commit {paths.PROVENANCE_REF} (GNUPGHOME temp + vendored "
        f"dispute_pack/provenance/github-web-flow.gpg)\n"
        f"# verify_exit_code={sig.get('verify_exit_code')} "
        f"(非0 源于已过期密钥的提示；Good signature 为密码学结论)\n\n"
        f"{sig.get('verify_output', '')}\n\n"
        f"# vendored key listing:\n{sig.get('key_listing', '')}\n",
        encoding="utf-8")
    (paths.PROVENANCE_EVIDENCE_DIR / "provenance_facts.json").write_text(
        json.dumps({"git": git_facts, "signature": {k: v for k, v in sig.items()
                                                     if k not in ("verify_output", "key_listing", "key_import_output")}},
                   ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    # ---- 实测材料事实 ------------------------------------------------------------
    records_csv_facts = file_facts(paths.RECORDS_CSV, rel_to=paths.REPO_ROOT)
    shared_facts = file_facts(paths.attachment_path(paths.SHARED_ATTACHMENT_REF), rel_to=paths.DATA_DIR)
    evidence["material"] = {"records_csv": records_csv_facts, "shared_attachment": shared_facts}
    print(f"[measure] records.csv {records_csv_facts['size_bytes']}B/{records_csv_facts['physical_lines']}L "
          f"sha={records_csv_facts['sha256'][:12]}")
    print(f"[measure] shared attachment {shared_facts['size_bytes']}B/{shared_facts['physical_lines']}L "
          f"sha={shared_facts['sha256'][:12]} inode={shared_facts['inode']}")

    # ---- 目标告警：进程内真实 datatest 链路 ---------------------------------------
    canon = canonical_evaluation()
    evidence["canonical"] = canon
    inv = canon["invariants"]
    for name, ok in inv.items():
        gate(f"canonical::{name}", ok, canon["attachment_ref_alert"].get("alerts"))

    # ---- 现有验收出件基线：datatest 自带核心套件 ----------------------------------
    print("[..] 复跑 datatest 自带验收套件核心用例（现有验收出件基线）...")
    base = run_cmd([sys.executable, "-B", "-m", "pytest",
                    "tests/test_acceptances.py", "tests/test_validation.py",
                    "tests/test_requirements.py", "tests/test_case.py",
                    "-q", "-p", "no:cacheprovider"],
                   "00_library_core_tests.log", timeout=420)
    base_summary = parse_pytest_summary(base["output"])
    evidence["baseline_library_tests"] = {"command_log": base["log"], "summary": base_summary,
                                          "raw_tail": base["output"][-1200:]}
    gate("datatest 自带核心验收套件全部通过（263 passed 量级）",
         base["returncode"] == 0 and base_summary.get("failed", 0) == 0
         and base_summary.get("passed", 0) >= 200, base_summary)

    # ---- 本包正常验收入口：DataTestCase（unittest 与 pytest 两条入口） --------------
    print("[..] 复跑本包 DataTestCase 正常入口（unittest）...")
    uni = run_cmd([sys.executable, "-B", "-m", "unittest",
                   "dispute_pack.acceptance.test_dispute_acceptance", "-v"],
                  "01_canonical_unittest.log", timeout=180)
    evidence["canonical_unittest"] = {"returncode": uni["returncode"], "log": uni["log"],
                                      "tail": uni["output"][-1500:]}
    gate("DataTestCase 正常入口特征化验收通过（unittest）",
         uni["returncode"] == 0 and "OK" in uni["output"], uni["output"][-800:])

    print("[..] 复跑本包 acceptance 目录（pytest：特征化 + 四短案）...")
    pt = run_cmd([sys.executable, "-B", "-m", "pytest", "dispute_pack/acceptance",
                  "-q", "-p", "no:cacheprovider"],
                 "02_dispute_pack_pytest.log", timeout=420)
    pt_summary = parse_pytest_summary(pt["output"])
    evidence["dispute_pack_pytest"] = {"returncode": pt["returncode"], "log": pt["log"],
                                       "summary": pt_summary, "tail": pt["output"][-2000:]}
    gate("dispute_pack acceptance 全部测试通过（pytest）",
         pt["returncode"] == 0 and pt_summary.get("failed", 0) == 0, pt_summary)

    # ---- 四个短案（进程内结构化结果；子进程日志已落盘） ----------------------------
    print("[..] 运行四个短案模拟 ...")
    cases_report = run_all_cases()
    evidence["cases"] = cases_report
    for c in cases_report["cases"]:
        gate(f"cases::{c['id']}", c["passed"],
             [chk for chk in c["checks"] if not chk["ok"]])

    # ---- 大档 load-once 内存/IO 对照（两个独立子进程，各自真实 RSS） ---------------
    print(f"[..] 大档内存/IO 对照（groups={args.groups}, large={args.large_mib}MiB）...")
    perf_runs: Dict[str, Dict[str, Any]] = {}
    for mode, log_name in (("optimized", "03_perf_optimized.log"), ("naive", "04_perf_naive.log")):
        pr = run_cmd([sys.executable, "-B", "-m", "dispute_pack.dp.perf",
                      "--mode", mode, "--groups", str(args.groups),
                      "--large-mib", str(args.large_mib)],
                     log_name=log_name, timeout=300)
        try:
            perf_runs[mode] = json.loads(pr["output"].strip())
        except json.JSONDecodeError:
            start = pr["output"].find("{")
            perf_runs[mode] = json.loads(pr["output"][start:])
        gate(f"perf_subprocess::{mode}::exit0", pr["returncode"] == 0, pr["output"][-800:])
    opt = perf_runs["optimized"]
    naive = perf_runs["naive"]
    evidence["perf"] = {"optimized": opt, "naive": naive,
                        "decisions_identical": opt["decisions"] == naive["decisions"]}
    (paths.PERF_DIR / "perf_evidence.json").write_text(
        json.dumps(evidence["perf"], ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    for name, ok in opt["invariants"].items():
        gate(f"perf_optimized::{name}", ok, opt)
    gate("perf::两种模式候选组判定一致", evidence["perf"]["decisions_identical"])
    gate("perf::naive 基线确实每组重载（对照成立）",
         naive["invariants"]["reloads_equal_groups"] and naive["invariants"]["bytes_read_equals_groups_times_size"])

    # ---- 真实原许可审计 -------------------------------------------------------------
    print("[..] 审计仓库真实原许可声明 ...")
    lic = audit_real_licenses()
    evidence["licenses"] = lic
    gate("真实许可锚点文件均与 git 基线 blob 一致", lic["all_anchor_files_match_git_baseline_blob"],
         [i["instrument_id"] for i in lic["instruments"] if not i["working_matches_git_blob"]])

    # ---- 不可披露内容字节级排除审计（出件生成前） -----------------------------------
    canary_sha = hashlib.sha256(_canary_bytes()).hexdigest()
    audit: Dict[str, Any] = {"forbidden_sha256": [canary_sha],
                             "forbidden_logical_names": ["confidential-original.bin"]}
    audit["scan_dispute_pack"] = scan_files_for_hashes(paths.DP_DIR, [canary_sha])
    audit["scan_artifacts_tree"] = scan_files_for_hashes(paths.ARTIFACTS_DIR, [canary_sha])
    # 文件名层面的补充扫描。
    name_hits = []
    for root in (paths.DP_DIR, paths.DISCLOSURE_DIR):
        if root.exists():
            for p in root.rglob("*"):
                if p.is_file() and p.name in audit["forbidden_logical_names"]:
                    name_hits.append(str(p))
    audit["forbidden_name_hits"] = name_hits
    evidence["exclusion_audit"] = audit
    gate("排除审计::dispute_pack 内无受限原件字节", audit["scan_dispute_pack"] == [])
    gate("排除审计::artifacts 内无受限原件字节（临时件已销毁）", audit["scan_artifacts_tree"] == [])
    gate("排除审计::无受限原件文件名进入包/出件目录", name_hits == [])

    # ---- 生成最小披露三件套（第一遍，便于对成品目录做扫描） --------------------------
    print("[..] 生成最小披露出件 ...")
    paths.DISCLOSURE_DIR.mkdir(parents=True, exist_ok=True)
    for old in paths.DISCLOSURE_DIR.glob("*"):
        if old.is_file():
            old.unlink()
    bundle_info = build_disclosure(evidence)
    evidence["disclosure_build"] = bundle_info

    bundle_hits = scan_files_for_hashes(paths.DISCLOSURE_DIR, [canary_sha])
    audit["scan_disclosure_bundle_pass1"] = bundle_hits
    gate("排除审计::披露成品目录无受限原件字节", bundle_hits == [], bundle_hits)

    # 把成品扫描结果并入证据后再重建一次，使 evidence-facts.json 与 evidence.json 同源完整。
    audit["scan_disclosure_bundle_clean"] = not bundle_hits
    bundle_info2 = build_disclosure(evidence)
    final_bundle_hits = scan_files_for_hashes(paths.DISCLOSURE_DIR, [canary_sha])
    audit["scan_disclosure_bundle_final"] = final_bundle_hits
    gate("排除审计::重建后披露成品仍干净", final_bundle_hits == [])

    evidence["finished_at_cst"] = datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    paths.EVIDENCE_JSON.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    # ---- 汇总 ----------------------------------------------------------------------
    failed_gates = [g for g in HARD_GATES if not g["ok"]]
    summary_lines = [
        f"Datatest 争议包独立复跑 SUMMARY  {evidence['finished_at_cst']}",
        f"gates total={len(HARD_GATES)} passed={len(HARD_GATES) - len(failed_gates)} failed={len(failed_gates)}",
        f"target alert count = {canon['attachment_ref_alert']['alert_count']} "
        f"identity_ok={inv['target_alert_identity_matches']}",
        f"cases all_passed = {cases_report['all_passed']} ({len(cases_report['cases'])} cases)",
        f"perf optimized RSS={opt['peak_rss_kib']}KiB loads={opt['full_material_loads']} "
        f"bytes_read={opt['total_large_bytes_read']} vs naive loads={naive['full_material_loads']}",
        f"provenance good_signature={sig.get('good_signature')} tree_match={sig.get('signed_tree_equals_baseline')}",
        f"authorization immutable checks all ok = {bundle_info2['authorization_all_ok']}",
        f"disclosure = {bundle_info2['report']} / {bundle_info2['manifest']}",
        "",
        "FAILED GATES:" if failed_gates else "ALL GATES PASSED",
    ]
    for g in failed_gates:
        summary_lines.append(f"  - {g['gate']}: {json.dumps(g['detail'], ensure_ascii=False)[:300]}")
    summary = "\n".join(summary_lines) + "\n"
    paths.SUMMARY_TXT.write_text(summary, encoding="utf-8")
    print("\n" + summary)
    print(f"[out] evidence -> {paths.EVIDENCE_JSON.relative_to(paths.REPO_ROOT)}")
    print(f"[out] summary  -> {paths.SUMMARY_TXT.relative_to(paths.REPO_ROOT)}")
    return 1 if failed_gates or not bundle_info2["authorization_all_ok"] or not cases_report["all_passed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
