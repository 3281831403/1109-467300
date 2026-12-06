"""命令行入口：``python -m collision_audit.cli run``。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .runner import DEFAULT_FIXTURES, DEFAULT_OUTPUT, run_full_audit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="collision_audit",
        description="用 vcdvcd 核碰撞波形：接线版本/回执核对、三拍门槛、缺录缺口与证据台账。",
    )
    parser.add_argument("command", nargs="?", default="run", choices=["run"], help="运行完整核查（默认 run）")
    parser.add_argument("--fixtures", default=str(DEFAULT_FIXTURES), help="单据与波形根目录（含 work_orders.json 等）")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="产物输出目录")
    args = parser.parse_args(argv)

    result = run_full_audit(args.fixtures, args.output)
    sc = result["self_check"]
    print(f"核查完成：自检 {sum(c['passed'] for c in sc['checks'])}/{len(sc['checks'])} 通过")
    for c in sc["checks"]:
        mark = "PASS" if c["passed"] else "FAIL"
        print(f"  [{mark}] {c['id']}: {c['description']}")
        if not c["passed"]:
            print(f"         实测: {c['detail']}")
    out = Path(args.output)
    print(f"报告: {out / 'audit_report.md'}")
    print(f"结果: {out / 'audit_result.json'}")
    print(f"台账: {out / 'continuity_ledger.json'}")
    return 0 if sc["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
