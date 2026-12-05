# -*- coding: utf-8 -*-
"""GSB1109-PERSONAL-62760 复盘方案的验收测试。

运行：
    .venv/bin/python -m pytest tests/test_gsb62760_reconstruction.py -o addopts='' -v
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import reconstruct_gsb62760 as rc  # noqa: E402


@pytest.fixture(scope="module")
def case():
    return rc.load_case(ROOT / "gsb62760_case.json")


@pytest.fixture(scope="module")
def result(case):
    return rc.build_result(case)


def test_base_lexicon_matches_prompt(case):
    """底本‘重行’在仓库原词库中就是 chong xing，且‘重行库’无整词。"""
    base = rc.load_base_lexicon()
    assert base["重行"] == [["chóng"], ["xíng"]]
    assert "重行库" not in base

    oracle = rc.PinyinSnapshotOracle()
    try:
        state = rc.effective_phrases(base, case["patches"], [])
        output, segmentation = oracle.query(state, "重行")
        assert output == ["chong", "xing"]
        assert segmentation == ["重行"]
    finally:
        oracle.restore(base)


@pytest.mark.parametrize("patch_order,query,expected", [
    (["A"], "重行", ["zhong", "xing"]),
    (["A", "B"], "重行", ["chong", "hang"]),
    (["A", "B", "C"], "重行库", ["zhong", "hang", "ku"]),
    (["A", "C"], "重行", ["zhong", "xing"]),
    (["A", "C"], "重行库", ["zhong", "hang", "ku"]),
    (["C"], "重行", ["chong", "xing"]),
])
def test_pypinyin_snapshot_readings(case, patch_order, query, expected):
    """各历史时点快照经真实 pypinyin 查询的读音必须与题面写法一致。"""
    base = rc.load_base_lexicon()
    oracle = rc.PinyinSnapshotOracle()
    try:
        state = rc.effective_phrases(base, case["patches"], patch_order)
        output, _ = oracle.query(state, query)
        assert output == expected
    finally:
        oracle.restore(base)


def test_canonical_slips_all_replay_pass(result):
    rows = {row["slip_id"]: row for row in result["canonical_replay_rows"]}
    assert set(rows) == {"S1", "S2", "S3", "S4", "S5"}
    for slip_id, row in rows.items():
        assert row["pass"] is True, f"{slip_id} 回放失败: {row}"
    assert rows["S1"]["pypinyin_output_normal"] == ["zhong", "xing"]
    assert rows["S2"]["pypinyin_output_normal"] == ["chong", "hang"]
    assert rows["S3"]["pypinyin_output_normal"] == ["zhong", "hang", "ku"]
    # 撤 B 后：A 回到分组端，C 仍撑住整名端长词
    assert rows["S4"]["active_patches_in_install_order"] == ["A", "C"]
    assert rows["S4"]["pypinyin_output_normal"] == ["zhong", "xing"]
    assert rows["S5"]["pypinyin_output_normal"] == ["zhong", "hang", "ku"]
    assert rows["S3"]["pypinyin_segmentation"] == ["重行库"]
    assert rows["S1"]["pypinyin_segmentation"] == ["重行"]


def test_branch_ra_first_semantics(result):
    rows = {row["slip_id"]: row for row in result["branch_replay_rows"]}
    assert rows["B1"]["pypinyin_output_normal"] == ["chong", "hang"]
    assert rows["B1"]["active_patches_in_install_order"] == ["B", "C"]
    assert rows["B2"]["pypinyin_output_normal"] == ["chong", "xing"]
    assert rows["B2"]["active_patches_in_install_order"] == ["C"]
    assert rows["B3"]["pypinyin_output_normal"] == ["zhong", "hang", "ku"]
    assert all(row["pass"] for row in rows.values())


def test_minimal_full_chain_is_exactly_four_tickets(result):
    search = result["minimality"]["full_case_main_search"]
    assert search["searched_subsets"] == 16
    assert search["min_ticket_count"] == 4
    assert search["winner_subsets"] == [["T-IA", "T-IB", "T-IC", "T-RB"]]
    assert result["answer"]["minimal_actual_tickets_full_case"] == [
        "T-IA", "T-IB", "T-IC", "T-RB",
    ]
    assert result["checks_passed"] is True


def test_slips_only_minimal_chain_is_three_installs(result):
    search = result["minimality"]["historical_slips_only_search"]
    assert search["min_ticket_count"] == 3
    assert search["winner_subsets"] == [["T-IA", "T-IB", "T-IC"]]


def test_extended_catalog_with_ra_still_excludes_ra(case, result):
    search = result["minimality"]["extended_catalog_with_RA_search"]
    assert search["searched_subsets"] == 32
    assert search["min_ticket_count"] == 4
    assert search["winner_subsets"] == [["T-IA", "T-IB", "T-IC", "T-RB"]]

    # 直接复核完整枚举：任何含 T-RA 的子集都无法同时满足主线 S1-S5
    full = rc.search_minimal_subsets(
        case, "extended_search_timeline",
        candidate_ids=["T-IA", "T-IB", "T-IC", "T-RB", "T-RA"],
    )
    ra_items = [item for item in full["all_subset_results"] if "T-RA" in item["subset"]]
    assert ra_items, "扩展目录中应存在含 T-RA 的子集"
    assert all(item["feasible"] is False for item in ra_items)
    ra_winner = [item for item in full["winner_subsets"] if "T-RA" in item]
    assert ra_winner == []


def test_wrong_removal_strategies_are_caught(result):
    by_id = {item["id"]: item for item in result["semantic_contrasts"]}
    c2 = by_id["C2-naive-key-revert-base"]
    assert c2["bug_demonstrated"] is True
    assert c2["group_output"] == ["chong", "xing"]  # 错误回滚到底本
    assert c2["correct_group_output"] == ["zhong", "xing"]
    c4 = by_id["C4-cascade-removal-same-key"]
    assert c4["bug_demonstrated"] is True
    assert c4["group_output_after_RA"] == ["chong", "xing"]  # 连坐后露底本
    assert c4["correct_output_while_B_active"] == ["chong", "hang"]


def test_cli_end_to_end_writes_artifacts():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "reconstruct_gsb62760.py")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    report_json = ROOT / "gsb62760_output" / "reconstruction_report.json"
    report_md = ROOT / "gsb62760_output" / "reconstruction_report.md"
    report_csv = ROOT / "gsb62760_output" / "replay_table.csv"
    assert report_json.exists() and report_md.exists() and report_csv.exists()
    payload = json.loads(report_json.read_text(encoding="utf-8"))
    assert payload["checks_passed"] is True
    assert payload["answer"]["minimal_actual_tickets_full_case"] == [
        "T-IA", "T-IB", "T-IC", "T-RB",
    ]
    md = report_md.read_text(encoding="utf-8")
    for needle in ["zhong xing", "chong hang", "zhong hang ku", "T-RB", "最少"]:
        assert needle in md
