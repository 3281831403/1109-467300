#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
Thermo connector audit-sheet demo for Drain3 rejection counter-examples.

This script walks through the GSB1109-PERSONAL-59369 acceptance scenario:

  * Two same-length groups are loaded from an audit sheet:
      group 1: thermo east stable 0   (verified rejection: thermo east broken 0)
      group 2: thermo east other <*>  (no rejection restrictions)
  * `thermo east stable 1` only widens group 1's last numeric slot.
  * `thermo east transient 0` would widen group 1's third slot and thereby
    cover `thermo east broken 0`; the update is blocked and the exact
    counter-example is reported. With sim_th=0.75 group 2 is below threshold,
    so a new cluster is opened and group 1 stays untouched.
  * A round where group 2 reaches the threshold counts a later qualified row
    only into the selected group.
  * A lower-threshold variant shows the fallback chain: group 1 blocked,
    group 2 accepts the row.

Run from the repository root with the project virtualenv:
    .venv/bin/python examples/thermo_rejection_audit.py
"""

import sys
from os.path import dirname, abspath, join

sys.path.insert(0, dirname(dirname(abspath(__file__))))

from drain3 import TemplateMiner  # noqa: E402
from drain3.template_miner_config import TemplateMinerConfig  # noqa: E402


BROKEN = "thermo east broken 0"

AUDIT_SHEET = {
    "clusters": [
        {
            "cluster_id": 1,
            "template": "thermo east stable 0",
            "size": 1,
            "rejection_examples": [BROKEN],
        },
        {
            "cluster_id": 2,
            "template": "thermo east other <*>",
            "size": 2,
            "rejection_examples": [],
        },
    ]
}


def make_miner(sim_th):
    config = TemplateMinerConfig()
    config.drain_sim_th = sim_th
    return TemplateMiner(None, config, audit_sheet=AUDIT_SHEET)


def print_candidate_report(result, report):
    print(f"  训练行: {report.tokens and ' '.join(report.tokens)}")
    print(f"  最终结果: {result['change_type']} -> cluster {result['cluster_id']} "
          f"({result['template_mined']}, size={result['cluster_size']})")
    for candidate in report.candidates:
        label = candidate.to_dict()["decision_label"]
        learned = ""
        if candidate.decision == "accepted":
            learned = "  [习得新内容: " + candidate.change_type + "]" \
                if candidate.change_type == "cluster_template_changed" else "  [模板无变化]"
        blocked = ""
        if candidate.blocking_examples:
            blocked = "  被挡反例: " + ", ".join(candidate.blocking_examples)
        print(f"    #{candidate.rank} C{candidate.cluster_id} "
              f"sim={candidate.similarity:.2f} th={candidate.threshold:.2f} "
              f"达标={candidate.threshold_met} -> {candidate.decision}（{label}）"
              f"{learned}{blocked}")
    if result["blocked_rejection_examples"]:
        print(f"  >> 本轮被拒收证据拦下的具体反例: {result['blocked_rejection_examples']}")


def main():
    failures = []

    # Round 1: stable 1 safely widens only the last numeric position.
    print("\n[轮次1] thermo east stable 1 @ sim_th=0.75（应只扩大第一组末位数值）")
    miner = make_miner(0.75)
    result, report = miner.add_log_message_with_report("thermo east stable 1")
    print_candidate_report(result, report)
    c1 = miner.drain.id_to_cluster[1]
    assert c1.get_template() == "thermo east stable <*>", c1.get_template()
    assert c1.size == 2
    assert miner.drain.id_to_cluster[2].size == 2
    assert miner.match(BROKEN) is None
    assert miner.add_log_message("thermo east stable 2")["change_type"] == "none"
    assert c1.size == 3

    # Round 2: transient widens position 3 -> would admit broken; blocked;
    # group 2 is below threshold -> new cluster; group 1 untouched.
    print("\n[轮次2] thermo east transient 0 @ sim_th=0.75（第三位置变宽会接纳 broken）")
    miner = make_miner(0.75)
    c1_before = (miner.drain.id_to_cluster[1].get_template(), miner.drain.id_to_cluster[1].size)
    c2_before = (miner.drain.id_to_cluster[2].get_template(), miner.drain.id_to_cluster[2].size)
    result, report = miner.add_log_message_with_report("thermo east transient 0")
    print_candidate_report(result, report)
    c1 = miner.drain.id_to_cluster[1]
    c2 = miner.drain.id_to_cluster[2]
    assert result["change_type"] == "cluster_created"
    assert result["blocked_rejection_examples"] == [BROKEN]
    blocked = report.candidate(1)
    assert blocked.decision == "rejection_blocked"
    assert blocked.blocking_examples == (BROKEN,)
    assert blocked.proposed_template == "thermo east <*> 0"
    assert report.candidate(2).decision == "not_similar"
    assert (c1.get_template(), c1.size) == c1_before
    assert (c2.get_template(), c2.size) == c2_before
    assert miner.drain.id_to_cluster[3].get_template() == "thermo east transient 0"

    # Round 3a: group 2 reaches 0.75 with `other 9`; follow-up counts only C2.
    print("\n[轮次3a] thermo east other 9 @ sim_th=0.75（第二候选确实达标）")
    miner = make_miner(0.75)
    result, report = miner.add_log_message_with_report("thermo east other 9")
    print_candidate_report(result, report)
    assert result["cluster_id"] == 2
    assert report.candidate(2).decision == "accepted"
    assert report.candidate(1).decision == "not_similar"
    follow_up = miner.add_log_message("thermo east other 7")
    print(f"  后续合格行 thermo east other 7 -> cluster {follow_up['cluster_id']}")
    assert follow_up["cluster_id"] == 2
    assert miner.drain.id_to_cluster[2].size == 4
    assert miner.drain.id_to_cluster[1].size == 1

    # Round 3b: lower threshold -> C1 blocked, C2 passes and takes the row;
    # the next qualified row is attributed to C2 only.
    print("\n[轮次3b] thermo east transient 0 @ sim_th=0.5（阻断后后继第二候选接管）")
    miner = make_miner(0.5)
    result, report = miner.add_log_message_with_report("thermo east transient 0")
    print_candidate_report(result, report)
    assert result["cluster_id"] == 2
    assert result["change_type"] == "cluster_template_changed"
    assert report.candidate(1).decision == "rejection_blocked"
    assert report.candidate(2).decision == "accepted"
    follow_up = miner.add_log_message("thermo east other 5")
    print(f"  后续合格行 thermo east other 5 -> cluster {follow_up['cluster_id']} "
          f"({follow_up['change_type']})")
    assert follow_up["cluster_id"] == 2
    assert miner.drain.id_to_cluster[2].size == 4
    assert miner.drain.id_to_cluster[1].size == 1
    assert miner.drain.id_to_cluster[1].get_template() == "thermo east stable 0"

    print("\n全部稽核场景断言通过 ✔")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
