# -*- coding: utf-8 -*-
"""四个短案模拟的 pytest 入口（供 ``pytest dispute_pack/acceptance`` 统一跑绿）。"""

from __future__ import annotations

import json

from dispute_pack.dp.cases import run_all_cases


def test_four_short_cases_all_pass():
    report = run_all_cases()
    failed = [
        {"case": c["id"],
        "failed_checks": [chk for chk in c["checks"] if not chk["ok"]]}
        for c in report["cases"] if not c["passed"]
    ]
    assert report["all_passed"], "短案存在未通过核对: " + json.dumps(failed, ensure_ascii=False)


def test_perf_module_imports_and_decoy_helper():
    # 轻量冒烟：perf 模块可作为包模块导入（完整内存对照由 recheck 以子进程运行）。
    from dispute_pack.dp import perf
    assert perf.BLOCK == 64 * 1024
    assert perf.DECOY_NAME == "large-unrelated-decoy.bin"
