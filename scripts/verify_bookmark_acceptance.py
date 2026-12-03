#!/usr/bin/env python3
"""GSB1109-PERSONAL-59407 acceptance bookmark verification.

Runs the task-scoped bookmark acceptance scenario with local driver doubles
(no network / no Neo4j server), asserts every rule from the task statement,
and writes the evidence-backed 库/书签表 to ``archive/``:

* ``archive/bookmark_table.json``  — full machine-readable report
* ``archive/bookmark_table.md``    — the human-readable library/bookmark table
* ``archive/commit_log.jsonl``     — durable successful-commit log (replay input)
* ``archive/commit_log.attempts.jsonl`` — started/rolled-back write attempts
* ``archive/receipts.jsonl``       — existing success receipts

Usage:
    .venv/bin/python scripts/verify_bookmark_acceptance.py
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from neo4j.archive_bookmarks.scenario import run_verification  # noqa: E402

ARCHIVE_DIR = ROOT / "archive"


def _db_label(database: str) -> str:
    return {"jia": "库甲", "yi": "库乙"}.get(database, database)


def _fmt_set(values) -> str:
    if not values:
        return "（空）"
    return ", ".join(f"`{value}`" for value in values)


def render_markdown(report: dict, result) -> str:
    lines: list[str] = []
    add = lines.append

    add("# GSB1109-PERSONAL-59407 库/书签验收表")
    add("")
    add(
        "> 依据**真实完成路径**（成功提交日志 + 既有回执 + driver 替身实发记录）"
        "生成；依赖只来自流程声明，不从同一 Python manager 的其他活动猜测。"
    )
    add("")
    add(
        f"- 生成时间（UTC）：{datetime.now(timezone.utc).isoformat(timespec='seconds')}"
    )
    add(
        f"- 核验结论：**{'全部通过' if report['all_passed'] else '存在失败'}** "
        f"（{report['summary']['checks_passed']}/{report['summary']['checks_total']} 项检查）"
    )
    add(
        f"- 提交证据 {report['summary']['commits']} 条；未提交/撤销尝试 "
        f"{report['summary']['attempts']} 条；回执 {report['summary']['receipts']} 张；"
        f"driver 替身运行 {report['summary']['driver_runs']} 次"
    )
    add("")

    # 1. Flow declarations
    add("## 1. 流程声明的等待关系（依赖的唯一来源）")
    add("")
    add("| 原任务号 | 目标库 | 声明等待的任务 | 固定到的提交尝试 |")
    add("| --- | --- | --- | --- |")
    for edge in report["flow_edges"]:
        deps = edge["declared_dependencies"]
        if deps:
            dep_text = "<br>".join(
                f"`{d['task']}`"
                + (
                    f" → 固定 `{d['pinned_attempt_id']}`"
                    if d["pinned_attempt_id"]
                    else "（取该任务最新已提交）"
                )
                for d in deps
            )
        else:
            dep_text = "无（源头任务）"
        pinned = (
            "<br>".join(
                d["pinned_attempt_id"] for d in deps if d["pinned_attempt_id"]
            )
            or "—"
        )
        add(
            f"| `{edge['task']}` | {_db_label(edge['database'])}（`{edge['database']}`）"
            f" | {dep_text} | {pinned} |"
        )
    add("")

    # 2. Commit evidence
    add("## 2. 真实提交证据台账（只有已提交才入表）")
    add("")
    add(
        "每条成功提交都带**稳定提交尝试号** `attempt_id`、**原任务号** `task_id`、"
        "尝试序号 `attempt_no`；重送同一提交保留该号。`observed` 是该事务写会话"
        "当时真正收到并采用的跨库书签。"
    )
    add("")
    add(
        "| 稳定提交尝试号 | 原任务号 | 尝试号 | 库 | 产出书签（新已提交） | 当时实际采用的书签 | 回执 | 日志序 |"
    )
    add("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for commit in report["commit_evidence"]:
        produced = ", ".join(
            f"`{b['token']}`@{_db_label(b['database'])}"
            for b in commit["produced"]
        )
        observed = (
            ", ".join(
                f"`{b['token']}`@{_db_label(b['database'])}"
                for b in commit["observed"]
            )
            or "—"
        )
        add(
            f"| `{commit['attempt_id']}` | `{commit['task_id']}` | {commit['attempt_no']} "
            f"| {_db_label(commit['database'])} | {produced} | {observed} "
            f"| `{commit['receipt_id'] or '—'}` | {commit['log_seq']} |"
        )
    add("")

    # 3. Non-committed attempts
    add("## 3. 开始写但未提交 / 被撤销的尝试（不补回执、不入清单）")
    add("")
    add("| 尝试号 | 原任务号 | 尝试序号 | 库 | 状态 | 说明 |")
    add("| --- | --- | --- | --- | --- | --- |")
    status_label = {
        "started": "已开始",
        "rolled_back": "未提交已撤销",
        "unconfirmed": "驱动已见书签但归档未确认",
        "committed": "已提交",
    }
    for attempt in report["attempt_journal"]:
        add(
            f"| `{attempt['attempt_id']}` | `{attempt['task_id']}` | {attempt['attempt_no']} "
            f"| {_db_label(attempt['database'])} | {status_label.get(attempt['status'], attempt['status'])} "
            f"| {attempt['note']} |"
        )
    add("")
    add(
        f"- 给 W 补成功回执被拒绝：**{('是' if report['w_receipt_refused'] else '否')}**；"
        f"拒绝原因：`{report['w_receipt_refusal_error'] or '—'}`"
    )
    add("")

    # 4. Per-acceptance minimal lists
    add("## 4. 每张小验收的「仅必需书签」读取清单（按库分别核）")
    add("")
    list_titles = {
        "q1_frozen_acceptance": "Q1 小验收（已签，冻结在真实看过的 P1）",
        "q1_spot_check": "抽查 Q1 的最小读取（driver 替身实跑）",
        "q2_acceptance": "Q2 小验收（明确依赖 P2，切换）",
        "q1_recovered_after_restart": "归档重启后凭 Q1 证据补回的 Q1 清单",
        "q1_after_p2_still_p1": "P2 出现后重算的 Q1 冻结清单（不变）",
        "q1_write_plan": "Q1 写事务的前置计划（仅声明依赖）",
        "q2_write_plan": "Q2 写事务的前置计划（固定 ATT-P-2）",
        "compaction_proven": "互含证明压缩后的清单",
        "compaction_no_proof": "无证明对照清单（两条都保留）",
    }
    role_label = {
        "declared_dependency": "流程声明依赖",
        "observed_input": "事务实际观测输入",
        "committed_output": "本任务已提交输出",
    }
    for key, title in list_titles.items():
        selection = report["acceptance_lists"].get(key)
        if selection is None:
            continue
        add(f"### {title}")
        add("")
        add(
            f"- 清单标识：`{selection['subject_id']}`；原始书签序列：{_fmt_set(selection['raw_values'])}"
        )
        add("")
        add("| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |")
        add("| --- | --- | --- | --- | --- |")
        for database, entries in selection["by_database"].items():
            for entry in entries:
                bm = entry["bookmark"]
                add(
                    f"| {_db_label(database)}（`{database}`） | `{bm['token']}` "
                    f"| {role_label.get(entry['role'], entry['role'])} "
                    f"| `{entry.get('task_id') or '—'}` "
                    f"| `{entry.get('attempt_id') or '—'}` |"
                )
        if selection["compactions"]:
            for comp in selection["compactions"]:
                add(
                    f"- 压缩审计：证明 `{comp['proof_id']}`（{_db_label(comp['database'])}）"
                    f"合并 {', '.join(f'`{t}`' for t in comp['merged_tokens'])} "
                    f"→ 代表 `{comp['representative']}`（依据：{comp['canonical_source']}）"
                )
        add("")

    # 5. Driver double reception
    add("## 5. 本机 driver 替身实际验收到的 bookmarks")
    add("")
    add(
        "替身按真实 `neo4j/_sync/work/workspace.py` 的书签协议调用："
        "`get_bookmarks()` 的返回即发往驱动的书签集合；成功提交后以启动快照调用 "
        "`update_bookmarks(previous, new)`；回滚不更新。"
    )
    add("")
    add(
        "| 运行 | 场景 | 模式 | 任务范围 | 目标库 | 替身收到的书签 | 提交返回 | 结果 |"
    )
    add("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for run in report["driver_runs"]:
        scope = run["scope_subject"] or "（未启用任务筛选/全局）"
        received = (
            ", ".join(f"`{v}`" for v in run["wire_bookmarks"]) or "（空）"
        )
        new = ", ".join(f"`{v}`" for v in run["new_bookmarks"]) or "—"
        if run["error"]:
            result_text = f"失败回滚（{run['error']}）"
        elif run["mode"] == "write":
            result_text = "提交成功" if run["committed"] else "未完成"
        else:
            result_text = "读取完成"
        add(
            f"| `{run['run_id']}` | {run['label']} | {run['mode']} | `{scope}` "
            f"| {_db_label(run['database'])} | {received} | {new} | {result_text} |"
        )
    add("")

    # 6. Compaction
    comp = report["compaction"]
    add("## 6. 书签压缩：仅承认库方的相互包含证明")
    add("")
    add(
        f"- 库方证明：`{comp['proof']['proof_id']}`，签发方 `{comp['proof']['issuer']}`，"
        f"类型 `{comp['proof']['kind']}`，`{comp['proof']['left_token']}` ↔ "
        f"`{comp['proof']['right_token']}`，证明指定规范令牌 "
        f"`{comp['proof']['canonical_token']}`。"
    )
    add(
        f"- 若按不透明字符串排序，字典序最小会选中 `{comp['lexicographic_min']}`；"
        f"系统按证明规范/完成路径选择代表 `{comp['survivors'][0] if comp['survivors'] else '—'}`。"
    )
    add(
        f"- 互含证明压缩后替身实收：{_fmt_set(comp['driver_after_compaction_wire'])}"
    )
    add(
        f"- 无证明对照保留：{_fmt_set(comp['no_proof_survivors'])}；"
        f"无证明压缩记录数 = {comp['no_proof_records']}"
    )
    add(
        f"- 仅单向包含事实（P1 包含 P2）时保留：{_fmt_set(comp['one_way_survivors'])}；"
        f"压缩记录数 = {comp['one_way_records']}"
    )
    add("")

    # 7. Replay
    replay = report["replay"]
    add("## 7. 归档重启回放、幂等消费与依赖补回")
    add("")
    add("| 回放指标 | 数量 |")
    add("| --- | --- |")
    add(
        f"| 消费的提交日志/尝试条目 | {replay['log_entries_seen']}（首次应用 {replay['log_entries_applied']}，重复忽略 {replay['log_duplicates_ignored']}） |"
    )
    add(
        f"| 消费的回执条目 | {replay['receipts_seen']}（首次应用 {replay['receipts_applied']}，重复忽略 {replay['receipts_duplicates_ignored']}） |"
    )
    add(
        f"| 回放后台账提交记录数 | {len(replay['commits'])}（同一 Q1 只认一次） |"
    )
    add(f"| 回放后未提交尝试数 | {len(replay['attempts'])} |")
    add("")
    legacy = report["legacy_compatibility"]
    add("### 重启时的 P2 隔离与旧接口兼容")
    add("")
    add(
        f"- 重启后全局 manager（模拟此时已更新 P2/R1）未筛选读取：{_fmt_set(legacy['restart_manager_global_read_with_p2'])}"
    )
    add(
        f"- 同一重启台账上按 Q1 证据的验收读取，替身实收：{_fmt_set(legacy['restart_q1_acceptance_wire'])}（不含 P2）"
    )
    add(
        f"- 现有 `Neo4jBookmarkManager` 初始集+supplier 读取：{_fmt_set(legacy['stock_manager_initial_plus_supplier_read'])}"
    )
    add(
        f"- 现有 manager 链式更新后读取：{_fmt_set(legacy['stock_manager_after_chaining_read'])}"
    )
    add(
        f"- 任务型 manager 在**未启用**任务 scope 时的常规读取：{_fmt_set(legacy['task_manager_unscoped_read'])}（与全局集合一致）"
    )
    add("")

    # 8. Checks
    add("## 8. 逐项核验结果")
    add("")
    add("| 结果 | 编号 | 核验项 | 证据细节 |")
    add("| --- | --- | --- | --- |")
    for check in report["checks"]:
        mark = "✅ 通过" if check["passed"] else "❌ 失败"
        detail = check["detail"].replace("|", "\\|")
        add(f"| {mark} | `{check['code']}` | {check['name']} | {detail} |")
    add("")

    # 9. Reproduce
    add("## 9. 复现方式")
    add("")
    add("```bash")
    add("# 端到端替身核验并重新生成本表")
    add(".venv/bin/python scripts/verify_bookmark_acceptance.py")
    add("")
    add("# 单元测试（每条规则都有对应断言）")
    add(
        ".venv/bin/python -m pytest tests/unit/sync/test_archive_bookmarks.py -q"
    )
    add(
        ".venv/bin/python -m pytest tests/unit/async_/test_archive_bookmarks_async.py -q"
    )
    add("")
    add("# 既有 bookmark manager 接口回归（不启用任务筛选时行为不变）")
    add(
        ".venv/bin/python -m pytest tests/unit/sync/test_bookmark_manager.py -q"
    )
    add("```")
    add("")
    add(
        "产物：`archive/bookmark_table.json`、`archive/bookmark_table.md`、"
        "`archive/commit_log.jsonl`、`archive/commit_log.attempts.jsonl`、`archive/receipts.jsonl`。"
    )
    add("")
    return "\n".join(lines)


def main() -> int:
    print("== GSB1109-PERSONAL-59407 bookmark acceptance verification ==")
    result = run_verification(ARCHIVE_DIR)
    report = result.report_dict()

    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    json_path = ARCHIVE_DIR / "bookmark_table.json"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False)
        + "\n",
        encoding="utf-8",
    )
    md = render_markdown(report, result)
    md_path = ARCHIVE_DIR / "bookmark_table.md"
    md_path.write_text(md, encoding="utf-8")

    for check in result.checks:
        marker = "PASS" if check.passed else "FAIL"
        print(f"[{marker}] {check.code:32s} {check.name}")
        if not check.passed:
            print(f"       detail: {check.detail}")

    print()
    print(
        f"checks: {sum(c.passed for c in result.checks)}/{len(result.checks)} passed"
    )
    print(f"JSON table: {json_path}")
    print(f"Markdown table: {md_path}")
    print(f"Durable log: {ARCHIVE_DIR / 'commit_log.jsonl'}")
    if result.all_passed:
        print(
            "VERIFICATION OK: every requirement is evidenced by the driver doubles."
        )
        return 0
    print("VERIFICATION FAILED:", [c.code for c in result.failed_checks()])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
