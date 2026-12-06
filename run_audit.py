#!/usr/bin/env python3
"""本题核查的一键入口：生成夹具（如缺失）→ 运行完整核查与题面断言。

用法：``.venv/bin/python run_audit.py``（或 ``python run_audit.py``，
若环境已安装 vcdvcd）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    gap_vcd = ROOT / "fixtures" / "waveforms" / "case_gap.vcd"
    if not gap_vcd.exists():
        gen = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "build_fixtures.py")],
            cwd=str(ROOT),
            check=False,
        )
        if gen.returncode != 0:
            return gen.returncode

    sys.path.insert(0, str(ROOT))
    from collision_audit.runner import run_full_audit

    result = run_full_audit(ROOT / "fixtures", ROOT / "output")
    sc = result["self_check"]
    print()
    for c in sc["checks"]:
        mark = "PASS" if c["passed"] else "FAIL"
        print(f"[{mark}] {c['id']} {c['description']}")
        if not c["passed"]:
            print(f"       {c['detail']}")
    print()
    print(f"全部自检通过: {sc['all_passed']}")
    print(f"报告见 {ROOT / 'output' / 'audit_report.md'}")
    return 0 if sc["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
