# -*- coding: utf-8 -*-
"""重建入口演示：跑全部验收场景并打印每段取材与目标区间证据。

用法：.venv/bin/python rebuild_demo.py
"""

from rebuild import (
    LayoutConflictError,
    PendingFieldError,
    evidence_report,
    plan_layout,
    rebuild_record,
)
from rebuild.scenarios import (
    scenario_multi_pointer,
    scenario_overlap_rejected,
    scenario_p_only_8,
    scenario_partial_overlap,
    scenario_pending_material,
    scenario_pqr,
)


def _run(name, builder, inline_names, checksum_name="checksum"):
    print("=" * 78)
    print("场景:", name)
    print("=" * 78)
    spec, fmt, slots = builder()
    plan = plan_layout(spec)
    result = rebuild_record(
        spec, fmt, plan, slots,
        inline_names=inline_names, checksum_name=checksum_name,
    )
    print(evidence_report(plan, result))
    print("最终字节:", result.data.hex(" "))
    print()


def main():
    _run("PQR 主样本（P=12, Q=8, R=16 原地，回溯证据）",
         scenario_pqr, ("batch", "mode"))
    _run("一字节部分重叠（同数不同端，逐字节核后共用）",
         scenario_partial_overlap, ("batch", "mode", "reserved"))
    _run("重叠字节不同 -> 让到下一批准区间",
         scenario_overlap_rejected, ("batch", "mode", "reserved"))
    _run("多指针多引用（N1 被 p/s 复用，不独立覆盖）",
         scenario_multi_pointer, ("batch", "mode"))

    print("=" * 78)
    print("场景: P 限定只能指 8 -> 无解证据")
    print("=" * 78)
    spec, _slots = scenario_p_only_8()
    try:
        plan_layout(spec)
    except LayoutConflictError as error:
        for attempt in error.attempts:
            print("- %s 目标=%d 可行=%s %s"
                  % (attempt.owner, attempt.target, attempt.feasible,
                     attempt.reason))
            for offset, owner, current, wanted in attempt.conflicts:
                print("    冲突 @%d 属主=%s 现有=0x%02x 申请=0x%02x"
                      % (offset, owner, current, wanted))
    print()

    print("=" * 78)
    print("场景: 材料未给足 -> 待核，禁止暗取原卷")
    print("=" * 78)
    spec = scenario_pending_material()
    try:
        plan_layout(spec)
    except PendingFieldError as error:
        print("待核字段:", error.pending)
    print()


if __name__ == "__main__":
    main()
