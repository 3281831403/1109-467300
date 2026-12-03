#!/usr/bin/env python3
# coding: utf-8
"""GSB1109 质检纵转宽场景一键运行入口。

用法（在仓库根目录）::

    .venv/bin/python scripts/gsb_qc_scenario.py build
    .venv/bin/python scripts/gsb_qc_scenario.py query --draft CORRECTED-Q1 \\
        --store ST01 --batch B2026Q1-001 --definition MW-MM-Q1

默认读取 ``data/gsb_qc/`` 来源材料与 ``rules/gsb_pivot_rules.json`` 保存规则，
把宽表、复原纵表、核损表、月报增量包、查询答案与自检报告写到
``deliverables/gsb-qc/``。自检任一失败时退出码为 1。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rows.qc_pivot import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
