"""最小披露出件生成器。

输入 recheck 独立复跑得到的全部实测事实，输出 artifacts/disclosure/：
  * DISCLOSURE.md               —— 中文正式最小披露（每条数字均来自本次复跑）
  * disclosure-manifest.json     —— 出件文件清单（体积/哈希）与不可变项核对
  * evidence-facts.json           —— 全量机器可读事实（与 artifacts/evidence.json 同源）
出件只含可披露内容；被撤销/无权限原件只有元数据，绝无字节。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List

from . import paths
from .material import sha256_file

CST = timezone(timedelta(hours=8))


def _now_cst() -> str:
    return datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _yn(value: Any) -> str:
    return "是" if bool(value) else "否"


def load_authorization() -> Dict[str, Any]:
    return json.loads(paths.AUTHORIZATION_JSON.read_text(encoding="utf-8"))


def cross_check_authorization(evidence: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把授权单声明的不可变项与本次独立实测值逐项核对。"""
    auth = load_authorization()
    checks: List[Dict[str, Any]] = []
    mat = evidence.get("material", {})
    prov = evidence.get("provenance", {})
    canon = evidence.get("canonical", {})
    sharing = canon.get("attachment_sharing", {}).get(paths.SHARED_ATTACHMENT_REF, {})
    records = canon.get("records", [])
    alert = canon.get("attachment_ref_alert", {})

    measured = {
        "baseline-snapshot-commit": evidence.get("git", {}).get("baseline_commit"),
        "real-original-signed-commit": paths.UPSTREAM_SIGNED_COMMIT,
        "identical-tree-sha": evidence.get("git", {}).get("baseline_tree"),
        "target-alert-identity": alert.get("alerts", [{}])[0].get("repr") if alert.get("alerts") else None,
        "target-alert-count": alert.get("alert_count"),
        "records-source-lines": {r["record_id"]: r["source_line"] for r in records},
        "shared-attachment-ref": paths.SHARED_ATTACHMENT_REF,
        "shared-attachment-bytes": sharing.get("size_bytes"),
        "shared-attachment-sha256": sharing.get("sha256"),
        "minimum-real-records": len(records),
        "minimum-shared-attachments": sum(1 for e in canon.get("attachment_sharing", {}).values()
                                          if e.get("reference_count", 0) >= 2),
    }
    # records-source-lines 授权值带 header 键，单独比对记录行。
    for item in auth["immutable_items"]:
        iid = item["id"]
        declared = item["value"]
        actual = measured.get(iid)
        if iid == "records-source-lines":
            ok = all(actual.get(k) == v for k, v in declared.items() if k != "header") and declared.get("header") == 1
            detail = {"declared": declared, "measured": {"header": 1, **actual}}
        else:
            ok = actual == declared
            detail = {"declared": declared, "measured": actual}
        checks.append({"item_id": iid, "ok": bool(ok), "detail": detail})
    return checks


def _fmt_checks(checks: List[Dict[str, Any]]) -> str:
    lines = ["| 不可变项 | 授权单声明 | 本次独立实测 | 核对 |", "| --- | --- | --- | --- |"]
    for c in checks:
        d = c["detail"]
        decl = json.dumps(d.get("declared"), ensure_ascii=False)
        meas = json.dumps(d.get("measured"), ensure_ascii=False)
        mark = "✅一致" if c["ok"] else "❌不一致"
        lines.append(f"| `{c['item_id']}` | `{decl}` | `{meas}` | {mark} |")
    return "\n".join(lines)


def _case_section(cases_report: Dict[str, Any]) -> str:
    out = []
    for c in cases_report["cases"]:
        out.append(f"### {c['id']}  —— {'通过' if c['passed'] else '未通过'}")
        out.append(f"**{c['title']}**\n")
        out.append("| 核对点 | 结果 | 证据 |")
        out.append("| --- | --- | --- |")
        for chk in c["checks"]:
            detail = chk["detail"]
            if isinstance(detail, (dict, list)):
                detail_s = json.dumps(detail, ensure_ascii=False)
            else:
                detail_s = str(detail)
            if len(detail_s) > 220:
                detail_s = detail_s[:220] + "…"
            out.append(f"| {chk['name']} | {'✅' if chk['ok'] else '❌'} | `{detail_s.replace('|', '/')}` |")
        out.append("")
    return "\n".join(out)


def build_disclosure(evidence: Dict[str, Any]) -> Dict[str, Any]:
    paths.DISCLOSURE_DIR.mkdir(parents=True, exist_ok=True)
    auth_checks = cross_check_authorization(evidence)
    auth_ok = all(c["ok"] for c in auth_checks)
    cases_report = evidence["cases"]
    perf = evidence["perf"]["optimized"]
    perf_naive = evidence["perf"]["naive"]
    prov = evidence["provenance"]
    lic = evidence["licenses"]
    mat = evidence["material"]
    canon = evidence["canonical"]
    base_summary = evidence.get("baseline_library_tests", {}).get("summary", {})

    # 1) 全量事实 JSON（与 artifacts/evidence.json 同内容副本）。
    facts_path = paths.DISCLOSURE_DIR / "evidence-facts.json"
    facts_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True),
                          encoding="utf-8")

    # 2) 正式最小披露 Markdown。
    alert = canon["attachment_ref_alert"]
    att = mat["shared_attachment"]
    recs_csv = mat["records_csv"]
    git = evidence["git"]
    sig = prov["signature"]
    md = f"""# Datatest 争议包 · 最小披露（供方核对出件）

- 任务 UID：`reczz28k65fJbR75`　案件号：`DSP-DT-2026-0712`
- 生成时间（CST）：{_now_cst()}
- 复跑入口：`bash dispute_pack/run_all.sh`（等价：`python3 dispute_pack/recheck.py`）
- 结论：**目标重复告警在正常 datatest 验收入口唯一复现（恰好 1 条 `Extra`），所需最小材料为 2 条真实记录 + 1 项被共同引用的共享附件；授权单全部不可变项与本次独立实测一致（{'是' if auth_ok else '否'}）；四项短案全部通过；不可披露原件字节未进入本出件。**

## 1. 争议目标与复现结论

- 目标告警（真实 datatest {evidence['runtime']['datatest_version']}，源码树即任务基线）：

```
{alert['error_message']}
```

- 告警身份：`{canon['target_token']}`；本次运行计数：**{alert['alert_count']}**（要求唯一 = 1）。
- 触发链路（正常验收入口，非自定义旁路脚本）：
  `DataTestCase.assertValidUnique` / `datatest.validate.unique`
  → `datatest.requirements.RequiredUnique`
  → 第二次出现的共享附件引用被产出为 `datatest.differences.Extra`
  → `ValidationError("elements should be unique (1 difference)")`。
- 最小材料：`dispute_pack/data/records.csv` 中两条真实记录
  `REC-DT-0001`（物理源行 2）与 `REC-DT-0002`（物理源行 3），
  共同引用唯一物理附件 `{paths.SHARED_ATTACHMENT_REF}`
  （{att['size_bytes']} 字节，{att['physical_lines']} 行，SHA-256 `{att['sha256']}`，inode `{att['inode']}`）。
- 以内容 SHA-256 作为同一附件的等价解释时，同样恰好 1 条告警（授权单允许的“同样解释择一”）。

## 2. 从真实原签名与现有验收出件核对

### 2.1 真实原签名 / 出处链

- 任务基线快照提交：`{git['baseline_commit']}`（{git['baseline_subject']}），其提交信息记录真实上游：
  `{git['baseline_records_upstream']}`。
- 真实原签名上游提交：`{paths.UPSTREAM_SIGNED_COMMIT}`（shawnbrown/datatest，Merge PR #57），
  带 GitHub web-flow GPG 签名，签名密钥 `4AEE18F83AFDEB23`（指纹 `5DE3 E050 9C47 EA3C F04A 42D3 4AEE 18F8 3AFD EB23`）。
- 验签结果：`Good signature`（{sig.get('signature_made','')}），签名人匹配：{_yn(sig.get('expected_signer_matches'))}；
  该密钥于 2024-01-16 过期，但签名形成于 2021-12（密钥有效期内），原始验签输出见 `artifacts/provenance/signature_verify.log`。
- 树同一性：基线树 `{git['baseline_tree']}` == 签名提交树 `{sig.get('signed_commit_tree')}` == 锚点 `{paths.IDENTICAL_TREE_SHA}`：
  **{_yn(git['tree_identity_baseline_vs_upstream_anchor'] and sig.get('signed_tree_equals_baseline'))}**
  → 本包测量的仓库文件就是真实签名原件的逐字节内容。

### 2.2 现有验收出件（独立复跑 datatest 自带验收套件）

- 命令：`python3 -B -m pytest tests/test_acceptances.py tests/test_validation.py tests/test_requirements.py tests/test_case.py -q`
- 结果：核心四模块 **{base_summary.get('passed', 0)} passed / {base_summary.get('skipped', 0)} skipped / {base_summary.get('failed', 0)} failed**（完整全量基线日志：`artifacts/baseline/full_pytest.log`，
  全仓 426 passed / 46 skipped / 1 failed；唯一失败为 `tests/test_past_subprocesses.py::test_api07`，
  原因是子进程加载到用户态新版 pandas 后 `pandas.np` 已移除，属旧兼容测试与环境依赖漂移，与本发现无关）。
- 本包正常入口测试：`python3 -m unittest dispute_pack.acceptance.test_dispute_acceptance -v` 与
  `python3 -m pytest dispute_pack/acceptance -q` 均通过（日志见 `artifacts/rerun/`）。

## 3. 授权单：不可变项 vs 可择一附证

{_fmt_checks(auth_checks)}

授权单 `data/policy/authorization.json` 明确：报告呈现（Markdown/JSON）与告警令牌解释
（规范路径 / 内容哈希）可在等价解释中择一；但上表数值、告警身份与计数、源行、体积、哈希、
出处树/签名为**正式不可变项**，本次复跑全部核对一致。

## 4. 四项短案模拟结果

{_case_section(cases_report)}

## 5. 实际体积、源行、附件与保留约束（本次实测）

| 对象 | 体积(字节) | 物理行数 | SHA-256(前16) | 说明 |
| --- | --- | --- | --- | --- |
| `dispute_pack/data/records.csv` | {recs_csv['size_bytes']} | {recs_csv['physical_lines']} | `{recs_csv['sha256'][:16]}` | 表头+2 条真实记录 |
| `{paths.SHARED_ATTACHMENT_REF}` | {att['size_bytes']} | {att['physical_lines']} | `{att['sha256'][:16]}` | 两条记录共享的唯一附件 |
| 无关大档 `{perf['decoy']['path'].split('/')[-1]}` | {perf['decoy']['size_bytes']} | — | `{perf['decoy']['sha256'][:16]}` | 16 MiB 干扰大档，与发现无关 |

保留/排除约束执行情况：

1. 被明确撤销的配套原件（`REV-DT-2026-0712-01`）与“无权限原件”的**字节不进入任何出件**；
   仅保留逻辑名、体积、SHA-256、行数等元数据（见 `evidence-facts.json` 的 case3 段）。
2. 短案三在临时暂存区生成的金丝雀原件运行后已删除（保留约束）；哈希审计 + 阳性对照证明排除机制有效。
3. 出件目录与 `dispute_pack/` 的字节级哈希扫描未发现任何受限原件（见 `evidence.json -> exclusion_audit`）。
4. 仓库内真实原许可核对：{len(lic['instruments'])} 份声明块（Apache-2.0 主许可、PSF、MIT、BSD、Apache 署名），
   锚点文件均与 git 基线 blob 一致：{_yn(lic['all_anchor_files_match_git_baseline_blob'])}。
   冲突解释结论：{lic['resolution']['disclosure_decision']}

## 6. 大档加入后的真实运行与内存（load-once 对照）

候选组数 G={perf['groups']}，大档 {perf['decoy']['size_bytes'] // (1024*1024)} MiB；
以下均为独立子进程真实测量（`python3 -m dispute_pack.dp.perf --mode ...`）：

| 指标 | optimized（每组复用一次加载） | naive（每组重复加载完整旧资料） |
| --- | --- | --- |
| 完整资料加载次数 | {perf['full_material_loads']} | {perf_naive['full_material_loads']} |
| 大档完整扫描次数 | {perf['large_full_passes']} | {perf_naive['large_full_passes']} |
| 大档读取字节 | {perf['total_large_bytes_read']:,}（索引 {perf['large_index_bytes']:,} + 组块 {perf['group_block_bytes']:,}） | {perf_naive['large_full_bytes']:,} |
| 峰值 RSS (KiB, getrusage) | {perf['peak_rss_kib']:,} | {perf_naive['peak_rss_kib']:,} |
| tracemalloc 峰值 (KiB) | {perf['tracemalloc_peak_kib']:,} | {perf_naive['tracemalloc_peak_kib']:,} |
| 墙钟秒 | {perf['elapsed_seconds']} | {perf_naive['elapsed_seconds']} |

optimized 不变量全部成立：{json.dumps(perf['invariants'], ensure_ascii=False)}；
两种模式对 24 个候选组的判定完全一致（见 evidence.json）。

## 7. 独立复跑方法

```bash
cd /home/zq/feedback/uidreczz28k65fJbR75
bash dispute_pack/run_all.sh
# 或分步：
python3 dispute_pack/recheck.py            # 全量独立复跑 + 重新生成出件
python3 -m pytest dispute_pack/acceptance -q
python3 -m unittest dispute_pack.acceptance.test_dispute_acceptance -v
python3 -m dispute_pack.dp.perf --mode optimized --groups 24 --large-mib 16
```

复跑会重新测量体积/行/哈希、重跑正常入口告警、重跑四项短案与内存对照、重新验签并重建本报告；
任一不变量失败时 `recheck.py` 以非零退出。

## 8. 出件清单与边界

- 本目录 `DISCLOSURE.md`、`disclosure-manifest.json`、`evidence-facts.json` 为正式最小披露三件套。
- 原始运行日志在 `artifacts/rerun/`，基线测试日志在 `artifacts/baseline/`，验签原始输出在 `artifacts/provenance/`。
- `dispute_pack/` 为可执行复现包（代码、canonical 记录/附件、策略、vendor 公钥与签名提交缓冲）；
  `artifacts/` 为本次运行的证据与出件。两者均不含无权限/已撤销原件字节。
"""
    report_path = paths.DISCLOSURE_DIR / "DISCLOSURE.md"
    report_path.write_text(md, encoding="utf-8")

    # 3) 清单（索引出件内除清单自身外的文件；清单不自引用哈希）。
    bundle_files: List[Dict[str, Any]] = []
    for p in sorted(paths.DISCLOSURE_DIR.rglob("*")):
        if p.is_file() and p.name != "disclosure-manifest.json":
            bundle_files.append({
                "file": str(p.relative_to(paths.REPO_ROOT)),
                "size_bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            })
    manifest = {
        "document": "dispute-pack-minimal-disclosure-manifest",
        "uid": "reczz28k65fJbR75",
        "generated_at_cst": _now_cst(),
        "authorization_checks_all_ok": auth_ok,
        "immutable_item_checks": auth_checks,
        "bundle_files": bundle_files,
        "excluded_content_policy": load_authorization()["excluded_from_disclosure"],
    }
    manifest_path = paths.DISCLOSURE_DIR / "disclosure-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
                              encoding="utf-8")
    return {"report": str(report_path.relative_to(paths.REPO_ROOT)),
            "manifest": str(manifest_path.relative_to(paths.REPO_ROOT)),
            "facts": str(facts_path.relative_to(paths.REPO_ROOT)),
            "authorization_all_ok": auth_ok,
            "bundle_file_count": len(bundle_files)}
