#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GSB1109-PERSONAL-62760 仓名查询时序复盘。

用仓库自带的 pypinyin 0.55.0 复盘“重行 / 重行库”的补丁装入与下架历史：

* 原词库：``pypinyin/phrases_dict.json``（底本 ``重行 = chóng xíng``）。
* 补丁 A：``重行 -> zhòng xíng``（先装）。
* 补丁 B：``重行 -> chóng háng``（后装，同键覆盖 A）。
* 补丁 C：整词 ``重行库 -> zhòng háng kù``（独立键）。
* 两台索引各自只读取“那次刷新已生效的字典”：分组端按原合同拆词查词组
  ``重行``；整名端把全名 ``重行库`` 整串交给 pypinyin。
* 下架单只撤销指定补丁；有效词库由“底本 + 当前仍有效补丁按签入次序重放”
  重建，而不是按键回滚或连坐同键补丁。

本脚本读取同目录 ``gsb62760_case.json``（从题面复原的输入清单），
逐条回放签条，枚举获准票据子集证明最小性，并生成 JSON/Markdown/CSV 报告。

用法::

    .venv/bin/python reconstruct_gsb62760.py
    .venv/bin/python reconstruct_gsb62760.py --case gsb62760_case.json --out gsb62760_output
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import sys
from collections import OrderedDict
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pypinyin  # noqa: E402
from pypinyin import Style, lazy_pinyin  # noqa: E402
from pypinyin.constants import PHRASES_DICT  # noqa: E402
from pypinyin.seg import mmseg  # noqa: E402

CASE_PATH = ROOT / "gsb62760_case.json"
OUT_DIR = ROOT / "gsb62760_output"
BASE_LEXICON_PATH = ROOT / "pypinyin" / "phrases_dict.json"


# ---------------------------------------------------------------------------
# 输入装载
# ---------------------------------------------------------------------------

def load_case(case_path: Path = CASE_PATH) -> dict:
    with open(case_path, encoding="utf-8") as fp:
        return json.load(fp)


def load_base_lexicon() -> dict:
    """直接读取仓库原词库 JSON，作为底本（与 pypinyin 启动时载入的一致）。"""
    with open(BASE_LEXICON_PATH, encoding="utf-8") as fp:
        return json.load(fp)


# ---------------------------------------------------------------------------
# 字典快照 + pypinyin 回放
# ---------------------------------------------------------------------------

class PinyinSnapshotOracle:
    """把 pypinyin 的全局词库切换到某个刷新时点的快照后再查询。

    pypinyin 的 ``PHRASES_DICT`` 是 converter 与分词器共享的全局词库；
    ``load_phrases_dict`` 只做 update，无法表达“回到历史快照”。这里在每次
    回放前整体替换词库内容并重新训练最大匹配分词器，等价于该台索引在那次
    刷新时冻结并载入的字典。
    """

    def __init__(self) -> None:
        self._live_dict = PHRASES_DICT

    def use_snapshot(self, effective_phrases: dict) -> None:
        self._live_dict.clear()
        for word, readings in effective_phrases.items():
            self._live_dict[word] = [list(syllables) for syllables in readings]
        mmseg.retrain(mmseg.seg)

    def query(self, effective_phrases: dict, query: str) -> tuple[list[str], list[str]]:
        self.use_snapshot(effective_phrases)
        segmented = list(mmseg.seg.cut(query))
        result = list(lazy_pinyin(query, style=Style.NORMAL, errors="default"))
        return result, segmented

    def restore(self, base_lexicon: dict) -> None:
        self.use_snapshot(copy.deepcopy(base_lexicon))


def effective_phrases(base_lexicon: dict, patches: dict, active_install_order: list[str]) -> dict:
    """按“底本 + 仍有效补丁的签入次序”重建某时点的有效词库。

    同一词键被多个补丁写入时，签入次序靠后的补丁生效（覆盖）；补丁被下架
    后即从次序中移除，其余补丁仍按原次序重放——这正是“下架只撤指定补丁”。
    """
    state = copy.deepcopy(base_lexicon)
    for patch_id in active_install_order:
        patch = patches[patch_id]
        for word, readings in patch["entries_tone"].items():
            state[word] = [list(syllables) for syllables in readings]
    return state


def explain_result(query: str, result: list[str], active_order: list[str], case: dict) -> str:
    """给一条回放结果标注它由哪份当时生效的词条解释。"""
    base_norm = case["base_lexicon_facts"]
    candidates: list[tuple[str, list[str]]] = []
    if query == "重行":
        candidates.append(("底本", base_norm["重行_normal"]))
    if query == "重行库":
        candidates.append(("底本整串拆读", base_norm["重行库_base_composition_normal"]))
    for patch_id in active_order:
        patch = case["patches"][patch_id]
        for word, norm in patch["readings_normal"].items():
            if word == query:
                candidates.append((f"补丁{patch_id}", norm[word] if isinstance(norm, dict) else norm))
    for label, expected in candidates:
        if result == expected:
            return f"由{label}当时生效的词条解释"
    return "无匹配的已知词条"


def replay_timeline(case: dict, timeline: list[dict], oracle: PinyinSnapshotOracle,
                    memo: dict | None = None) -> list[dict]:
    """按时间线回放所有刷新事件，返回每张签条/核验点的回放行。"""
    tickets_by_id = {ticket["id"]: ticket for ticket in case["tickets"]}
    base_lexicon = load_base_lexicon()
    active_order: list[str] = []
    rows: list[dict] = []

    for event in timeline:
        if event["kind"] == "ticket":
            ticket = tickets_by_id[event["ticket"]]
            patch_id = ticket["patch"]
            if ticket["action"] == "install":
                if patch_id not in active_order:
                    active_order.append(patch_id)
            elif ticket["action"] == "remove":
                # 只撤这一张单指定的补丁；不动同键的其他补丁。
                if patch_id in active_order:
                    active_order.remove(patch_id)
            continue

        sig = (tuple(active_order), event["query"])
        if memo is not None and sig in memo:
            result, segmented = memo[sig]
        else:
            snapshot = effective_phrases(base_lexicon, case["patches"], list(active_order))
            result, segmented = oracle.query(snapshot, event["query"])
            if memo is not None:
                memo[sig] = (result, segmented)

        expected = event["observed_normal"]
        rows.append(OrderedDict([
            ("t", event["t"]),
            ("slip_id", event.get("slip_id", "")),
            ("refresh_id", event["refresh_id"]),
            ("machine", event["machine"]),
            ("query", event["query"]),
            ("evidence_quote", event.get("evidence_quote", "")),
            ("active_patches_in_install_order", list(active_order)),
            ("pypinyin_segmentation", segmented),
            ("pypinyin_output_normal", result),
            ("observed_normal", expected),
            ("pass", result == expected),
            ("explanation", explain_result(event["query"], result, active_order, case)),
        ]))
    return rows


# ---------------------------------------------------------------------------
# 最小票据子集枚举
# ---------------------------------------------------------------------------

def search_minimal_subsets(case: dict, timeline_key: str, candidate_ids: list[str],
                           required_slip_ids: set[str] | None = None) -> dict:
    """枚举候选票据的全部子集，按签过次序过滤时间线并逐点用 pypinyin 回放。

    子集内票据保持题面给定的签入/事件次序（过滤而非重排），对应“当时签过
    的先后照用”。返回全部子集结果、最小基数与全部最小获胜子集。
    """
    timeline = case[timeline_key]
    oracle = PinyinSnapshotOracle()
    memo: dict = {}
    all_subset_results: list[dict] = []

    for size in range(len(candidate_ids) + 1):
        for subset in combinations(candidate_ids, size):
            subset_set = set(subset)
            filtered = [
                event for event in timeline
                if event["kind"] != "ticket" or event["ticket"] in subset_set
            ]
            rows = replay_timeline(case, filtered, oracle, memo)
            check_rows = rows if required_slip_ids is None else [
                row for row in rows if row["slip_id"] in required_slip_ids
            ]
            feasible = bool(check_rows) and all(row["pass"] for row in check_rows)
            all_subset_results.append({
                "subset": list(subset),
                "size": size,
                "feasible": feasible,
                "checked_slip_ids": [row["slip_id"] for row in check_rows],
                "failed_slip_ids": [row["slip_id"] for row in check_rows if not row["pass"]],
                "rows": rows,
            })

    oracle.restore(load_base_lexicon())

    feasible_results = [item for item in all_subset_results if item["feasible"]]
    min_size = min((item["size"] for item in feasible_results), default=None)
    winners = [item for item in feasible_results if item["size"] == min_size]
    return {
        "timeline_key": timeline_key,
        "candidate_ids": list(candidate_ids),
        "required_slip_ids": sorted(required_slip_ids) if required_slip_ids else "ALL",
        "searched_subsets": len(all_subset_results),
        "min_ticket_count": min_size,
        "winner_subsets": [item["subset"] for item in winners],
        "winner_details": winners,
        "all_subset_results": all_subset_results,
    }


# ---------------------------------------------------------------------------
# 错误做法对照（证明语义根因）
# ---------------------------------------------------------------------------

def run_semantic_contrasts(case: dict) -> list[dict]:
    oracle = PinyinSnapshotOracle()
    base = load_base_lexicon()
    patches = case["patches"]
    contrasts: list[dict] = []

    # C2：撤 B 时错误地把键“重行”直接回滚成底本值（忽略仍有效的 A）。
    wrong_state = effective_phrases(base, patches, ["A", "B", "C"])
    wrong_state["重行"] = [list(s) for s in base["重行"]]  # 按键回滚到底本
    group_out, group_seg = oracle.query(wrong_state, "重行")
    whole_out, whole_seg = oracle.query(wrong_state, "重行库")
    contrasts.append({
        "id": "C2-naive-key-revert-base",
        "description": "撤 B 后把‘重行’键直接回滚为底本（错误：A 仍有效）",
        "group_query": "重行",
        "group_output": group_out,
        "group_segmentation": group_seg,
        "correct_group_output": ["zhong", "xing"],
        "bug_demonstrated": group_out != ["zhong", "xing"],
        "whole_query": "重行库",
        "whole_output": whole_out,
        "whole_segmentation": whole_seg,
    })

    # C4：撤 A 时按同键连坐，把后装覆盖者 B 一并拿掉。
    cascade_state = effective_phrases(base, patches, ["C"])  # A、B 都被连坐移除
    group_out, group_seg = oracle.query(cascade_state, "重行")
    contrasts.append({
        "id": "C4-cascade-removal-same-key",
        "description": "撤 A 时连坐移除同键后装补丁 B（错误：B 应继续生效）",
        "group_query": "重行",
        "group_output_after_RA": group_out,
        "group_segmentation": group_seg,
        "correct_output_while_B_active": ["chong", "hang"],
        "bug_demonstrated": group_out != ["chong", "hang"],
    })

    oracle.restore(base)
    return contrasts


# ---------------------------------------------------------------------------
# 汇总与报告
# ---------------------------------------------------------------------------

def build_result(case: dict) -> dict:
    oracle = PinyinSnapshotOracle()
    memo: dict = {}
    canonical_rows = replay_timeline(case, case["main_timeline"], oracle, memo)
    oracle.restore(load_base_lexicon())

    main_search = search_minimal_subsets(
        case, "main_timeline",
        candidate_ids=["T-IA", "T-IB", "T-IC", "T-RB"],
    )
    slips_search = search_minimal_subsets(
        case, "main_timeline",
        candidate_ids=["T-IA", "T-IB", "T-IC", "T-RB"],
        required_slip_ids={"S1", "S2", "S3"},
    )
    extended_search = search_minimal_subsets(
        case, "extended_search_timeline",
        candidate_ids=["T-IA", "T-IB", "T-IC", "T-RB", "T-RA"],
    )

    branch_oracle = PinyinSnapshotOracle()
    branch_rows = replay_timeline(case, case["branch_ra_first_timeline"], branch_oracle, {})
    branch_oracle.restore(load_base_lexicon())

    contrasts = run_semantic_contrasts(case)

    canonical_ok = all(row["pass"] for row in canonical_rows)
    branch_ok = all(row["pass"] for row in branch_rows)
    main_winner = main_search["winner_subsets"]
    slips_winner = slips_search["winner_subsets"]
    extended_winner = extended_search["winner_subsets"]

    expected_main_chain = ["T-IA", "T-IB", "T-IC", "T-RB"]
    expected_slips_chain = ["T-IA", "T-IB", "T-IC"]
    checks_passed = (
        canonical_ok
        and branch_ok
        and main_winner == [expected_main_chain]
        and slips_winner == [expected_slips_chain]
        and extended_winner == [expected_main_chain]
        and all(item["bug_demonstrated"] for item in contrasts)
    )

    return {
        "question_id": case["question_id"],
        "pypinyin_version": pypinyin.__version__,
        "python_version": sys.version.split()[0],
        "base_lexicon_file": case["pypinyin"]["base_lexicon_file"],
        "base_lexicon_size": len(load_base_lexicon()),
        "answer": {
            "minimal_actual_tickets_full_case": expected_main_chain,
            "minimal_tickets_for_historical_slips_only": expected_slips_chain,
            "evidence_order_chain": [
                "T-IA 装入 A（重行=zhong xing）",
                "R-G1 分组索引刷新① → S1 只见 A：zhong xing",
                "T-IB 装入 B（重行=chong hang，同键覆盖 A）",
                "R-G2 分组索引刷新② → S2 读 B：chong hang",
                "T-IC 装入 C（重行库=zhong hang ku，独立整词键）",
                "R-W1 整名索引刷新 → S3 整名交库命中 C：zhong hang ku",
                "T-RB 下架 B（只撤 B 这张单）",
                "R-G3 分组端复盘 → 仍有效的 A 回归：zhong xing（S4）",
                "R-W2 整名端复盘 → C 长词仍在：zhong hang ku（S5）",
            ],
            "conditional_branch_if_RA_first": [
                "T-IA → T-IB → T-IC → T-RA（先撤 A）",
                "R-B1：B 仍为同键后装生效者，重行仍 chong hang（不立即变）",
                "T-RB（再撤 B）",
                "R-B2：活跃补丁清空，露底本 chong xing",
                "R-B3：C 不受影响，重行库仍 zhong hang ku",
                "S1 曾见 A 只是 R-G1 历史快照，不构成重新装入 A 的理由",
            ],
        },
        "canonical_replay_rows": canonical_rows,
        "branch_replay_rows": branch_rows,
        "minimality": {
            "full_case_main_search": _summarize_search(main_search),
            "historical_slips_only_search": _summarize_search(slips_search),
            "extended_catalog_with_RA_search": _summarize_search(extended_search),
        },
        "minimality_audit": {
            "full_case_main_search": _subset_audit(main_search),
            "historical_slips_only_search": _subset_audit(slips_search),
            "extended_catalog_with_RA_search": _subset_audit(extended_search),
        },
        "semantic_contrasts": contrasts,
        "checks_passed": checks_passed,
    }


def _subset_audit(search: dict) -> list[dict]:
    return [
        {
            "subset": item["subset"],
            "size": item["size"],
            "feasible": item["feasible"],
            "failed_slip_ids": item["failed_slip_ids"],
        }
        for item in search["all_subset_results"]
    ]


def _summarize_search(search: dict) -> dict:
    return {
        "timeline_key": search["timeline_key"],
        "candidate_ids": search["candidate_ids"],
        "required_slip_ids": search["required_slip_ids"],
        "searched_subsets": search["searched_subsets"],
        "min_ticket_count": search["min_ticket_count"],
        "winner_subsets": search["winner_subsets"],
    }


def write_csv(result: dict, out_dir: Path) -> Path:
    csv_path = out_dir / "replay_table.csv"
    fields = ["timeline", "t", "slip_id", "refresh_id", "machine", "query",
              "active_patches_in_install_order", "pypinyin_segmentation",
              "pypinyin_output_normal", "observed_normal", "pass", "explanation",
              "evidence_quote"]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fields)
        writer.writeheader()
        for row in result["canonical_replay_rows"]:
            line = dict(row)
            line["timeline"] = "main"
            line["active_patches_in_install_order"] = "|".join(row["active_patches_in_install_order"])
            line["pypinyin_segmentation"] = "/".join(row["pypinyin_segmentation"])
            line["pypinyin_output_normal"] = " ".join(row["pypinyin_output_normal"])
            line["observed_normal"] = " ".join(row["observed_normal"])
            writer.writerow({key: line.get(key, "") for key in fields})
        for row in result["branch_replay_rows"]:
            line = dict(row)
            line["timeline"] = "branch_RA_first"
            line["active_patches_in_install_order"] = "|".join(row["active_patches_in_install_order"])
            line["pypinyin_segmentation"] = "/".join(row["pypinyin_segmentation"])
            line["pypinyin_output_normal"] = " ".join(row["pypinyin_output_normal"])
            line["observed_normal"] = " ".join(row["observed_normal"])
            writer.writerow({key: line.get(key, "") for key in fields})
    return csv_path


def render_markdown(result: dict) -> str:
    ans = result["answer"]
    lines: list[str] = []
    add = lines.append

    add("# GSB1109-PERSONAL-62760 仓名查询时序复盘报告")
    add("")
    add(f"- 复盘工具：仓库自带 `pypinyin {result['pypinyin_version']}`"
        f"（Python {result['python_version']}），原词库 `{result['base_lexicon_file']}`"
        f"（{result['base_lexicon_size']} 条）")
    add("- 输入：`gsb62760_case.json`（从题面复原的原词库、获准装入/下架单、两台索引刷新锚点与原查询签条）")
    add("- 回放方式：每个刷新时点把 pypinyin 全局词库整体切换为该时点生效快照并重训最大匹配分词，"
        "再以 `Style.NORMAL` 查询；两台机器各自只读自己那次刷新已生效的字典。")
    add("")

    add("## 最终答案：最少实际票据链（4 单）")
    add("")
    add("能解释全部签条与撤后状态的最少实际装入/下架单为 **3 张装入单 + 1 张下架单，共 4 单**，"
        "按当时签过、且被刷新时点锚定的次序：")
    add("")
    for step in ans["evidence_order_chain"]:
        add(f"- {step}")
    add("")
    add("- 仅解释三张历史签条 S1–S3（不含“撤 B”这一实际下架事件）的最小子集是 **3 张装入单 "
        "`T-IA → T-IB → T-IC`**；但本题要求复盘撤后回归，`T-RB` 是题面明示的实际下架单且决定 S4，故完整答案为 4 单。")
    add("- 主线 **不含 `T-RA`（撤 A）**：题面明确撤 B 后是“没撤的 A”回归；若把撤 A 单纳入主线，"
        "S4 将露底本，与证据矛盾。")
    add("")

    add("## 逐签条 pypinyin 回放（主线）")
    add("")
    add("| 签条 | 刷新/机器 | 查询 | 时点活跃补丁(签入序) | pypinyin 分词 | pypinyin 输出 | 签条观测 | 结果 | 词条解释 |")
    add("|---|---|---|---|---|---|---|---|---|")
    for row in result["canonical_replay_rows"]:
        active = "+".join(row["active_patches_in_install_order"]) or "底本"
        seg = "/".join(row["pypinyin_segmentation"])
        out = " ".join(row["pypinyin_output_normal"])
        obs = " ".join(row["observed_normal"])
        ok = "✅" if row["pass"] else "❌"
        add(f"| {row['slip_id']} | {row['refresh_id']}/{row['machine']} | `{row['query']}` | "
            f"{active} | {seg} | `{out}` | `{obs}` | {ok} | {row['explanation']} |")
    add("")
    add("关键对照（撤 B 后的同一快照，两台机器合同不同）：")
    add("")
    add("- 分组端按原合同拆词 `重行库 → [重行, 库]`，词组 `重行` 命中仍有效的 A → `zhong xing`（+ `ku`）。")
    add("- 整名端整串 `重行库` 交库，pypinyin 最大匹配命中 C 的整词键 → `zhong hang ku`。")
    add("")

    add("## 条件分支：若 A 此前已被撤（T-RA 在先）")
    add("")
    for step in ans["conditional_branch_if_RA_first"]:
        add(f"- {step}")
    add("")
    add("| 核验点 | 查询 | 活跃补丁 | pypinyin 输出 | 期望 | 结果 |")
    add("|---|---|---|---|---|---|")
    for row in result["branch_replay_rows"]:
        active = "+".join(row["active_patches_in_install_order"]) or "底本"
        out = " ".join(row["pypinyin_output_normal"])
        obs = " ".join(row["observed_normal"])
        ok = "✅" if row["pass"] else "❌"
        add(f"| {row['slip_id']} | `{row['query']}` | {active} | `{out}` | `{obs}` | {ok} |")
    add("")
    add("这证明：下架是**补丁级**操作，有效词库始终由活跃补丁按签入次序重建；"
        "S1 历史上见过 A 只属于 R-G1 快照，不能据此在撤 B 后“复活”A。")
    add("")

    add("## 最小性枚举证明")
    add("")
    for name, summary in result["minimality"].items():
        add(f"### {name}")
        add("")
        add(f"- 时间线：`{summary['timeline_key']}`；候选票据 {len(summary['candidate_ids'])} 张，"
            f"共枚举 {summary['searched_subsets']} 个子集（每个子集都按签过次序过滤时间线并逐刷新调用 pypinyin）。")
        add(f"- 必过签条：`{summary['required_slip_ids']}`；最小票据数：**{summary['min_ticket_count']}**；"
            f"最小获胜子集：`{summary['winner_subsets']}`。")
        add("")
    add("失败原因链（为何少一单都不行）：")
    add("")
    add("- 缺 `T-IA`：R-G1 时 `重行` 只有底本 → `chong xing`，S1 看不到 A。")
    add("- 缺 `T-IB`：R-G2 时 `重行` 仍是 A → `zhong xing`，S2 读不到 B 的 `chong hang`。")
    add("- 缺 `T-IC`：R-W1 整名端无长词键，`重行库` 被拆成 `重行+库` 读 `chong hang ku`，解释不了 C 的 `zhong hang ku`。")
    add("- 缺 `T-RB`：撤后 R-G3 仍被后装的 B 覆盖 → `chong hang`，“撤 B 后 A 回归”不成立。")
    add("- 纳入 `T-RA`：撤 B 后 A 也已下架，R-G3 只能露底本 `chong xing`，与主线 S4 的 `zhong xing` 矛盾。")
    add("")

    add("## 错误做法对照（根因）")
    add("")
    for item in result["semantic_contrasts"]:
        add(f"### {item['id']}")
        add("")
        add(f"- {item['description']}")
        if "group_output" in item:
            add(f"- 错误回放 `{item['group_query']}` 输出 `{' '.join(item['group_output'])}`"
                f"（分词 `{'/'.join(item['group_segmentation'])}`）；正确应为 `{' '.join(item['correct_group_output'])}`。"
                f"缺陷复现：{'是' if item['bug_demonstrated'] else '否'}。")
            if "whole_output" in item:
                add(f"- 同快照整名 `{item['whole_query']}` 输出 `{' '.join(item['whole_output'])}`"
                    f"（分词 `{'/'.join(item['whole_segmentation'])}`）。")
        else:
            add(f"- 错误回放 `{item['group_query']}` 在撤 A 后输出 `{' '.join(item['group_output_after_RA'])}`"
                f"（分词 `{'/'.join(item['group_segmentation'])}`）；B 仍有效时正确应为 "
                f"`{' '.join(item['correct_output_while_B_active'])}`。缺陷复现：{'是' if item['bug_demonstrated'] else '否'}。")
        add("")

    add("## 复现")
    add("")
    add("```bash")
    add("cd <workspace>")
    add(".venv/bin/python reconstruct_gsb62760.py")
    add(".venv/bin/python -m pytest tests/test_gsb62760_reconstruction.py -o addopts='' -v")
    add("```")
    add("")
    add(f"机器校验总结果 `checks_passed = {str(result['checks_passed']).lower()}`。")
    add("")
    return "\n".join(lines)


def write_outputs(result: dict, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "reconstruction_report.json"
    md_path = out_dir / "reconstruction_report.md"
    csv_path = write_csv(result, out_dir)
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(result), encoding="utf-8")
    return {"json": json_path, "markdown": md_path, "csv": csv_path}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GSB1109-PERSONAL-62760 pypinyin 时序复盘")
    parser.add_argument("--case", type=Path, default=CASE_PATH, help="题面输入清单 JSON")
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="报告输出目录")
    args = parser.parse_args(argv)

    case = load_case(args.case)
    result = build_result(case)
    paths = write_outputs(result, args.out)

    print("=" * 72)
    print(f"GSB1109-PERSONAL-62760  pypinyin {result['pypinyin_version']} 复盘完成")
    print("=" * 72)
    print("最少实际票据链（4 单）:", " -> ".join(result["answer"]["minimal_actual_tickets_full_case"]))
    print("仅历史签条最小链（3 装）:", " -> ".join(result["answer"]["minimal_tickets_for_historical_slips_only"]))
    print("\n主线签条回放:")
    for row in result["canonical_replay_rows"]:
        mark = "PASS" if row["pass"] else "FAIL"
        print(f"  [{mark}] {row['slip_id']} {row['refresh_id']}/{row['machine']} "
              f"{row['query']} -> {' '.join(row['pypinyin_output_normal'])} "
              f"(观测 {' '.join(row['observed_normal'])})  {row['explanation']}")
    print("\n条件分支(先撤A)回放:")
    for row in result["branch_replay_rows"]:
        mark = "PASS" if row["pass"] else "FAIL"
        print(f"  [{mark}] {row['slip_id']} {row['query']} -> "
              f"{' '.join(row['pypinyin_output_normal'])} (期望 {' '.join(row['observed_normal'])})")
    print("\n最小性搜索:")
    for name, summary in result["minimality"].items():
        print(f"  - {name}: 枚举 {summary['searched_subsets']} 子集, "
              f"最小 {summary['min_ticket_count']} 单, 获胜 {summary['winner_subsets']}")
    print("\n产物:")
    for kind, path in paths.items():
        print(f"  - {kind}: {path}")
    print(f"\nchecks_passed = {result['checks_passed']}")
    return 0 if result["checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
