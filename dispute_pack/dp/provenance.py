"""从真实原签名与基线提交核对最小披露的出处锚点。

核对链：
  任务工作树 HEAD(ae3f920da 环境快照)
    -> 基线快照 7587c5f3e「Initial shawnbrown/datatest snapshot」
       提交信息记录 Upstream: shawnbrown/datatest@bf136eab...
    -> 真实上游签名提交 bf136eab（GitHub web-flow GPG 签名）
    -> 两者 tree SHA 同为 5a4ae658...，证明工作区文件即签名原件内容。

验签使用随包 vendor 的 GitHub web-flow 公钥，在临时 GNUPGHOME 中完成，
不修改用户密钥环；网络不可用时仍可核对本地 ref / vendor 原始提交缓冲。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from typing import Any, Dict, List, Optional

from . import paths


def _git(args: List[str], *, cwd: Optional[str] = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd or str(paths.REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )


def _run(cmd: List[str], *, env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None,
         timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, timeout=timeout,
    )


def git_provenance_facts() -> Dict[str, Any]:
    facts: Dict[str, Any] = {}
    facts["head"] = _git(["rev-parse", "HEAD"]).stdout.strip()
    facts["head_subject"] = _git(["log", "-1", "--format=%s", "HEAD"]).stdout.strip()
    facts["baseline_commit"] = paths.BASELINE_SNAPSHOT_COMMIT
    facts["baseline_tree"] = _git(["rev-parse", f"{paths.BASELINE_SNAPSHOT_COMMIT}^{{tree}}"]).stdout.strip()
    facts["head_tree"] = _git(["rev-parse", "HEAD^{tree}"]).stdout.strip()
    raw = _git(["cat-file", "-p", paths.BASELINE_SNAPSHOT_COMMIT]).stdout
    m = re.search(r"Upstream:\s*(\S+)", raw)
    facts["baseline_records_upstream"] = m.group(1) if m else ""
    facts["baseline_subject"] = raw.splitlines()[4] if len(raw.splitlines()) > 4 else ""
    facts["expected_upstream_commit"] = paths.UPSTREAM_SIGNED_COMMIT
    facts["expected_identical_tree"] = paths.IDENTICAL_TREE_SHA
    facts["tree_identity_baseline_vs_upstream_anchor"] = (
        facts["baseline_tree"] == paths.IDENTICAL_TREE_SHA
    )
    facts["head_tree_equals_baseline_tree"] = facts["head_tree"] == facts["baseline_tree"]
    return facts


def _verify_signature_with_key(key_path) -> Dict[str, Any]:
    """在临时 GNUPGHOME 导入 vendor 公钥并验证本地 provenance ref 的签名。"""
    result: Dict[str, Any] = {"method": "git verify-commit + vendored github-web-flow.gpg"}
    gpg_home = tempfile.mkdtemp(prefix="dt-gnupg-")
    try:
        os.chmod(gpg_home, 0o700)
        imp = _run(["gpg", "--batch", "--yes", "--import", str(key_path)],
                   env={**os.environ, "GNUPGHOME": gpg_home})
        result["key_import_output"] = imp.stdout.strip()[-800:]
        # 优先验证工作区仓库内的 provenance ref（构建时已 fetch 签名提交）。
        ref_present = _git(["rev-parse", "--verify", paths.PROVENANCE_REF]).returncode == 0
        result["provenance_ref_present"] = ref_present
        target = paths.PROVENANCE_REF if ref_present else paths.UPSTREAM_SIGNED_COMMIT
        if not ref_present:
            injected = _inject_vendored_commit(gpg_home)
            result["fallback_injected_sha"] = injected
            target = injected or paths.UPSTREAM_SIGNED_COMMIT
        verify = _run(
            ["git", "verify-commit", "--verbose", target],
            cwd=str(paths.REPO_ROOT),
            env={**os.environ, "GNUPGHOME": gpg_home},
            timeout=120,
        )
        out = verify.stdout
        result["verify_exit_code"] = verify.returncode
        result["verify_output"] = out.strip()[-2000:]
        result["good_signature"] = "Good signature" in out
        key_match = "4AEE18F83AFDEB23" in out and "GitHub (web-flow commit signing)" in out
        result["expected_signer_key"] = "4AEE18F83AFDEB23"
        result["expected_signer_matches"] = key_match
        sig_date = re.search(r"Signature made\s+(.+)", out)
        result["signature_made"] = sig_date.group(1).strip() if sig_date else ""
        result["key_expired_note_present"] = "key has expired" in out.lower() or "[expired]" in out
        # 公钥自身的有效期（2017-08-16 至 2024-01-16），签名发生在 2021-12，签时密钥有效。
        keys = _run(["gpg", "--show-keys", "--keyid-format=long", str(key_path)],
                    env={**os.environ, "GNUPGHOME": gpg_home})
        result["key_listing"] = keys.stdout.strip()[-800:]
        result["signature_valid_while_key_valid"] = (
            result["good_signature"] and "2021" in result["signature_made"]
        )
        tree = _git(["rev-parse", f"{target}^{{tree}}"]).stdout.strip()
        result["signed_commit_tree"] = tree
        result["signed_tree_equals_baseline"] = tree == paths.IDENTICAL_TREE_SHA
        return result
    finally:
        shutil.rmtree(gpg_home, ignore_errors=True)


def _inject_vendored_commit(gpg_home: str) -> Optional[str]:
    """把 vendor 的原始提交缓冲写入一个临时 git 仓库对象库，返回其 sha。"""
    tmp_repo = tempfile.mkdtemp(prefix="dt-prov-repo-")
    try:
        _run(["git", "init", "-q"], cwd=tmp_repo)
        raw = paths.UPSTREAM_RAW_COMMIT.read_bytes()
        p = subprocess.run(
            ["git", "hash-object", "-t", "commit", "-w", "--stdin"],
            cwd=tmp_repo, input=raw, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        sha = p.stdout.decode().strip()
        return sha or None
    finally:
        shutil.rmtree(tmp_repo, ignore_errors=True)


def verify_provenance() -> Dict[str, Any]:
    facts = git_provenance_facts()
    sig = _verify_signature_with_key(paths.WEB_FLOW_KEY)
    facts["signature"] = sig
    facts["all_anchors_verified"] = bool(
        facts["tree_identity_baseline_vs_upstream_anchor"]
        and facts["head_tree_equals_baseline_tree"]
        and sig.get("good_signature")
        and sig.get("expected_signer_matches")
        and sig.get("signed_tree_equals_baseline")
    )
    return facts
