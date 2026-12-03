#!/usr/bin/env python3
"""End-to-end demonstration of the cadastral batch withdrawal entry point.

Runs the scenario contract from the task brief against a real on-disk Rtree
catalog (libspatialindex via the bundled ``rtree`` package):

1. R101/R102/R103 share public number 7 and an exact border; R104 shares the
   public number but sits on an adjacent border.  Withdrawing R102 removes
   only R102, for both insertion orders.
2. One order holds an existing R101 and an outline-identical legacy item
   without a registered original number.  The first run withdraws R101 and
   reports the second line unconfirmed; after the legacy item is supplemented
   with a verifiable number, the same order withdraws it on re-run.
3. A separate new volume with R102 + adjacent R104 is independent of the old
   volume's single R102 withdrawal.

Usage:
    .venv/bin/python scripts/cadastral_withdraw_demo.py [--workdir DIR]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rtree import cadastral as cad  # noqa: E402
from rtree import index  # noqa: E402

BORDER_MAIN = (0.0, 0.0, 10.0, 10.0)
BORDER_ADJACENT = (20.0, 20.0, 30.0, 30.0)
WIDE_WINDOW = (-5.0, -5.0, 35.0, 35.0)

RECORDS = [
    ("R101", 7, BORDER_MAIN, {"summary": "同一边框显示摘要"}),
    ("R102", 7, BORDER_MAIN, {"summary": "同一边框显示摘要"}),
    ("R103", 7, BORDER_MAIN, {"summary": "同一边框显示摘要"}),
    ("R104", 7, BORDER_ADJACENT, {"summary": "相邻边框显示摘要"}),
]


def seed(base: Path, records: list[tuple]) -> None:
    base.parent.mkdir(parents=True, exist_ok=True)
    idx = index.Index(str(base))
    for record_no, public_no, border, extra in records:
        obj = {"record_no": record_no, "public_no": public_no, **extra}
        idx.insert(public_no, border, obj)
    idx.close()


def remaining(base: Path) -> list[str | None]:
    idx = index.Index(str(base))
    try:
        items = list(idx.intersection(WIDE_WINDOW, objects=True))
    finally:
        idx.close()
    return sorted(
        (cad.read_record_no(item.object) for item in items),
        key=lambda value: (value is not None, value or ""),
    )


def order(path: Path, order_id: str, lines: list[dict]) -> Path:
    path.write_text(
        json.dumps(
            {"order_id": order_id, "items": lines}, ensure_ascii=False, indent=2
        ),
        encoding="utf-8",
    )
    return path


def section(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--workdir", default=str(REPO_ROOT / ".scratch" / "cadastral_demo")
    )
    args = parser.parse_args()
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    print(f"工作目录: {workdir}")

    # ---- Scenario 1: two insertion orders --------------------------------
    section("场景 1：同公开号 7 + 同一边框的 R101/R102/R103，相邻框 R104")
    for label, records in (
        ("插入顺序 A：R101→R102→R103→R104", RECORDS),
        ("插入顺序 B：R104→R103→R102→R101", list(reversed(RECORDS))),
    ):
        base = workdir / f"s1_{label[5]}" / "catalog"
        seed(base, records)
        order_path = order(
            workdir / f"order_{label[5]}.json",
            f"ORD-S1-{label[5]}",
            [{"record_no": "R102", "public_no": 7, "border": list(BORDER_MAIN)}],
        )
        result = cad.withdraw_batch(base, cad.load_order(order_path))
        unconfirmed = [item.record_no for item in result.unconfirmed]
        print(f"\n{label}")
        print(f"  撤下: {result.withdrawn}  未核收: {unconfirmed}")
        print(f"  intersection(objects=True) 核验剩余: {remaining(base)}")
        assert result.withdrawn == ["R102"]
        assert remaining(base) == ["R101", "R103", "R104"]

    # ---- Scenario 2: unregistered twin, supplement, same order ------------
    section("场景 2：一单含已登记 R101 与轮廓相同但无原登记号的旧项")
    base = workdir / "s2" / "catalog"
    seed(
        base,
        [
            ("R101", 7, BORDER_MAIN, {"summary": "相同轮廓摘要"}),
            (None, 7, BORDER_MAIN, {"summary": "相同轮廓摘要", "legacy": True}),
            ("R104", 7, BORDER_ADJACENT, {"summary": "相邻边框摘要"}),
        ],
    )
    order_path = order(
        workdir / "order_s2.json",
        "ORD-S2",
        [
            {"record_no": "R101", "public_no": 7, "border": list(BORDER_MAIN)},
            {"record_no": "R105", "public_no": 7, "border": list(BORDER_MAIN)},
        ],
    )
    first = cad.withdraw_batch(base, cad.load_order(order_path))
    print(f"首次执行  撤下: {first.withdrawn}")
    for item in first.unconfirmed:
        print(f"          未核收: {item.record_no} ({item.reason})")
    print(f"          目录剩余: {remaining(base)}")
    assert first.withdrawn == ["R101"]
    assert [u.record_no for u in first.unconfirmed] == ["R105"]
    assert remaining(base) == [None, "R104"]

    cad.assign_record_number(base, 7, BORDER_MAIN, "R105")
    print("\n已为无号旧项补登可核原号 R105")
    print(f"          目录剩余: {remaining(base)}")

    second = cad.withdraw_batch(base, cad.load_order(order_path))
    print(
        "同一撤件单重跑  "
        f"本次撤下: {second.withdrawn}  此前已撤: {second.already_withdrawn}"
    )
    print(f"          未核收: {[u.record_no for u in second.unconfirmed]}")
    print(f"          目录剩余: {remaining(base)}")
    assert second.withdrawn == ["R105"]
    assert second.already_withdrawn == ["R101"]
    assert remaining(base) == ["R104"]

    # ---- Scenario 3: two volumes ------------------------------------------
    section("场景 3：单独新卷同时签入 R102 与相邻框 R104；旧卷单项撤件不受影响")
    old_base = workdir / "old_volume" / "catalog"
    new_base = workdir / "new_volume" / "catalog"
    seed(old_base, RECORDS)
    seed(new_base, RECORDS)

    new_order = order(
        workdir / "order_new.json",
        "ORD-NEW",
        [
            {"record_no": "R102", "public_no": 7, "border": list(BORDER_MAIN)},
            {"record_no": "R104", "public_no": 7, "border": list(BORDER_ADJACENT)},
        ],
    )
    new_result = cad.withdraw_batch(new_base, cad.load_order(new_order))
    print(
        f"新卷批单  撤下: {sorted(new_result.withdrawn)}  剩余: {remaining(new_base)}"
    )
    assert sorted(new_result.withdrawn) == ["R102", "R104"]
    assert remaining(new_base) == ["R101", "R103"]

    old_order = order(
        workdir / "order_old.json",
        "ORD-OLD",
        [
            {"record_no": "R102", "public_no": 7, "border": list(BORDER_MAIN)},
        ],
    )
    old_result = cad.withdraw_batch(old_base, cad.load_order(old_order))
    print(f"旧卷单项  撤下: {old_result.withdrawn}  剩余: {remaining(old_base)}")
    assert old_result.withdrawn == ["R102"]
    assert remaining(old_base) == ["R101", "R103", "R104"]

    section(
        "全部演示断言通过 ✔  跨进程快照/中断恢复见 tests/test_cadastral_withdraw.py"
    )
    print(f"演示数据保留在: {workdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
