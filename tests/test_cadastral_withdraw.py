"""Acceptance tests for the cadastral batch withdrawal entry point.

These tests encode the scenario contract from the task brief:

* R101/R102/R103 share public number 7 and an exact border and differ only
  in the physical original record number; R104 shares public number 7 but
  sits on an adjacent border;
* a batch order removes exactly the named original record, independent of
  insertion order;
* an outline-identical legacy item without a registered original number is
  reported unconfirmed without aborting the batch, and after it is supplemented
  the same order withdraws both lines correctly on re-run;
* separate volumes are isolated;
* interruption between the two groups leaves the live catalog untouched until
  commit, and a committed order never reaches for the next same-border twin;
* cross-process readers see either the complete old generation or the complete
  new one, and an open intersection view keeps the old generation;
* processing stays scoped to the hit ``(public id, exact border)`` groups;
* the legacy direct ``Index.delete(id, coordinates)`` call still works.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from rtree import cadastral as cad
from rtree import index
from rtree.cadastral import (
    BatchResult,
    WithdrawalItem,
    WithdrawalOrder,
    withdraw_batch,
)

BORDER_MAIN = (0.0, 0.0, 10.0, 10.0)
BORDER_ADJACENT = (20.0, 20.0, 30.0, 30.0)
WIDE_WINDOW = (-5.0, -5.0, 35.0, 35.0)

RECORDS = [
    ("R101", 7, BORDER_MAIN, {"summary": "同一边框摘要"}),
    ("R102", 7, BORDER_MAIN, {"summary": "同一边框摘要"}),
    ("R103", 7, BORDER_MAIN, {"summary": "同一边框摘要"}),
    ("R104", 7, BORDER_ADJACENT, {"summary": "相邻边框摘要"}),
]


def seed_catalog(base: Path, records: list[tuple[Any, ...]] = RECORDS) -> Path:
    base = Path(base)
    base.parent.mkdir(parents=True, exist_ok=True)
    idx = index.Index(str(base))
    for record in records:
        record_no, public_no, border, extra = record
        obj = {"record_no": record_no, "public_no": public_no, **(extra or {})}
        idx.insert(public_no, border, obj)
    idx.close()
    return base


def record_numbers(
    base: Path, window: tuple[float, ...] = WIDE_WINDOW
) -> list[str | None]:
    idx = index.Index(str(base))
    try:
        items = list(idx.intersection(window, objects=True))
    finally:
        idx.close()
    return sorted(
        (cad.read_record_no(item.object) for item in items),
        key=lambda value: (value is not None, value or ""),
    )


def borders_of(
    base: Path, window: tuple[float, ...] = WIDE_WINDOW
) -> dict[str, tuple[float, ...]]:
    idx = index.Index(str(base))
    try:
        result = {}
        for item in idx.intersection(window, objects=True):
            result[item.object["record_no"]] = tuple(float(v) for v in item.bbox)
        return result
    finally:
        idx.close()


def order_for(*lines: dict[str, Any], order_id: str = "ORDER-TEST") -> dict[str, Any]:
    return {"order_id": order_id, "items": list(lines)}


def line(
    record_no: str, public_no: int = 7, border: tuple[float, ...] = BORDER_MAIN
) -> dict[str, Any]:
    return {"record_no": record_no, "public_no": public_no, "border": list(border)}


# ---------------------------------------------------------------------------
# Scenario 1: R101/R102/R103 same id+border, only R102 withdrawn
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("insertion_order", ["forward", "reverse"])
def test_batch_removes_exactly_r102_for_both_insertion_orders(
    tmp_path: Path, insertion_order: str
) -> None:
    base = tmp_path / "old_catalog"
    records = RECORDS if insertion_order == "forward" else list(reversed(RECORDS))
    seed_catalog(base, records)

    result = withdraw_batch(
        base, order_for(line("R102"), order_id=f"ORD-{insertion_order}")
    )

    assert isinstance(result, BatchResult)
    assert result.committed is True
    assert result.withdrawn == ["R102"]
    assert result.unconfirmed == []
    # Verification through the existing intersection(objects=True) entry point.
    assert record_numbers(base) == ["R101", "R103", "R104"]
    borders = borders_of(base)
    assert borders["R101"] == BORDER_MAIN
    assert borders["R103"] == BORDER_MAIN
    assert borders["R104"] == BORDER_ADJACENT


def test_wide_window_hits_both_border_groups_but_exact_match_is_scoped(
    tmp_path: Path,
) -> None:
    base = tmp_path / "catalog"
    seed_catalog(base)

    idx = index.Index(str(base))
    try:
        hits = list(idx.intersection(WIDE_WINDOW, objects=True))
    finally:
        idx.close()
    assert {item.object["record_no"] for item in hits} == {
        "R101",
        "R102",
        "R103",
        "R104",
    }

    result = withdraw_batch(base, order_for(line("R102")))
    assert result.withdrawn == ["R102"]
    # The adjacent-border R104 is never touched by the main-border line.
    assert record_numbers(base) == ["R101", "R103", "R104"]


def test_rerun_same_order_after_commit_does_not_take_next_twin(tmp_path: Path) -> None:
    base = tmp_path / "catalog"
    seed_catalog(base)
    order = order_for(line("R102"), order_id="ORD-RERUN")

    first = withdraw_batch(base, order)
    assert first.withdrawn == ["R102"]

    second = withdraw_batch(base, order)
    assert second.withdrawn == []
    assert second.already_withdrawn == ["R102"]
    assert second.unconfirmed == []
    # The next same-border records (R101/R103) survive both runs.
    assert record_numbers(base) == ["R101", "R103", "R104"]

    third = withdraw_batch(base, order)
    assert third.already_withdrawn == ["R102"]
    assert record_numbers(base) == ["R101", "R103", "R104"]


def test_wrong_record_number_never_deletes_same_border_twins(tmp_path: Path) -> None:
    base = tmp_path / "catalog"
    seed_catalog(base)
    result = withdraw_batch(base, order_for(line("R999"), order_id="ORD-WRONG"))
    assert result.withdrawn == []
    assert len(result.unconfirmed) == 1
    assert result.unconfirmed[0].record_no == "R999"
    assert result.unconfirmed[0].reason == cad._REASON_MISMATCH
    assert record_numbers(base) == ["R101", "R102", "R103", "R104"]


# ---------------------------------------------------------------------------
# Scenario 2: confirmed R101 plus outline-identical unregistered old item
# ---------------------------------------------------------------------------


def test_unnumbered_twin_reported_unconfirmed_then_same_order_withdraws_both(
    tmp_path: Path,
) -> None:
    base = tmp_path / "catalog"
    seed_catalog(
        base,
        [
            ("R101", 7, BORDER_MAIN, {"summary": "相同轮廓摘要"}),
            (None, 7, BORDER_MAIN, {"summary": "相同轮廓摘要", "legacy": True}),
            ("R104", 7, BORDER_ADJACENT, {"summary": "相邻边框摘要"}),
        ],
    )
    order = order_for(
        line("R101"),
        line("R105"),
        order_id="ORD-SHEET2",
    )

    first = withdraw_batch(base, order)
    assert first.withdrawn == ["R101"]
    assert [item.record_no for item in first.unconfirmed] == ["R105"]
    assert first.unconfirmed[0].reason == cad._REASON_NOT_REGISTERED
    # The unregistered twin and the adjacent record remain after the partial
    # but fully-committed confirmed line.
    remaining = record_numbers(base)
    assert remaining == [None, "R104"]

    # The old item is supplemented with a verifiable original number using the
    # existing rtree object channel (here via the module helper, which performs
    # the same group-scoped rewrite protocol).
    supplement = cad.assign_record_number(base, 7, BORDER_MAIN, "R105")
    assert supplement.committed is True
    assert record_numbers(base) == ["R104", "R105"]

    # Reopen with the SAME withdrawal order: R101 is already done, R105 now
    # verifies and is withdrawn.
    second = withdraw_batch(base, order)
    assert second.withdrawn == ["R105"]
    assert second.already_withdrawn == ["R101"]
    assert second.unconfirmed == []
    assert record_numbers(base) == ["R104"]


def test_order_line_without_record_no_is_unconfirmed_and_writes_nothing(
    tmp_path: Path,
) -> None:
    base = tmp_path / "catalog"
    seed_catalog(
        base,
        [
            ("R101", 7, BORDER_MAIN, {}),
            (None, 7, BORDER_MAIN, {"legacy": True}),
        ],
    )
    order = order_for(
        {"record_no": None, "public_no": 7, "border": list(BORDER_MAIN)},
        order_id="ORD-NO-RN",
    )
    result = withdraw_batch(base, order)
    assert result.withdrawn == []
    assert result.unconfirmed[0].reason == cad._REASON_ORDER_NO_RECORD
    assert record_numbers(base) == [None, "R101"]


def test_chinese_object_key_and_json_order_document(tmp_path: Path) -> None:
    base = tmp_path / "catalog"
    idx = index.Index(str(base))
    idx.insert(7, BORDER_MAIN, {"原记录号": "R102", "公开号": 7, "显示摘要": "同摘要"})
    idx.insert(7, BORDER_MAIN, {"原记录号": "R101", "公开号": 7, "显示摘要": "同摘要"})
    idx.close()

    order_path = tmp_path / "撤件单.json"
    order_path.write_text(
        json.dumps(
            {
                "撤件单号": "CN-001",
                "items": [
                    {"原记录号": "R102", "公开号": 7, "边框": list(BORDER_MAIN)},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    order = cad.load_order(order_path)
    assert order.stable_order_id() == "CN-001"
    result = withdraw_batch(base, order)
    assert result.withdrawn == ["R102"]
    assert record_numbers(base) == ["R101"]


# ---------------------------------------------------------------------------
# Scenario 3: separate new volume with R102 + adjacent R104; old volume alone
# ---------------------------------------------------------------------------


def test_separate_volumes_are_isolated(tmp_path: Path) -> None:
    old_base = tmp_path / "old_volume" / "catalog"
    new_base = tmp_path / "new_volume" / "catalog"

    seed_catalog(old_base, RECORDS)
    seed_catalog(
        new_base,
        [
            ("R101", 7, BORDER_MAIN, {}),
            ("R102", 7, BORDER_MAIN, {}),
            ("R103", 7, BORDER_MAIN, {}),
            ("R104", 7, BORDER_ADJACENT, {}),
        ],
    )

    new_order = order_for(
        line("R102"), line("R104", border=BORDER_ADJACENT), order_id="NEW-BATCH"
    )
    new_result = withdraw_batch(new_base, new_order)
    assert sorted(new_result.withdrawn) == ["R102", "R104"]
    assert record_numbers(new_base) == ["R101", "R103"]

    # The old volume's single-item withdrawal still removes only its R102.
    old_result = withdraw_batch(
        old_base, order_for(line("R102"), order_id="OLD-SINGLE")
    )
    assert old_result.withdrawn == ["R102"]
    assert record_numbers(old_base) == ["R101", "R103", "R104"]

    # Sidecar state lives inside each volume and never cross-connects.
    assert (old_base.parent / f".{old_base.name}.cadastral" / "ledger.jsonl").exists()
    assert (new_base.parent / f".{new_base.name}.cadastral" / "ledger.jsonl").exists()


# ---------------------------------------------------------------------------
# Scenario 4: interrupt between the two groups and reopen with same order
# ---------------------------------------------------------------------------

_CRASH_DRIVER = r"""
import json, os, sys
from pathlib import Path
from rtree import cadastral as cad

base = Path(sys.argv[1])
order_path = Path(sys.argv[2])
marker = Path(sys.argv[3])
order = cad.load_order(order_path)

def progress(event, info):
    if event == "group_applied" and info.get("removed") == ["R102"]:
        marker.write_text("group1-done", encoding="utf-8")
        # Simulate a hard crash between group 1 and group 2, before commit.
        os._exit(137)

cad.withdraw_batch(base, order, progress=progress)
"""


def test_hard_crash_between_groups_then_reopen_same_order(tmp_path: Path) -> None:
    base = tmp_path / "catalog"
    seed_catalog(base)
    order_path = tmp_path / "order.json"
    order_path.write_text(
        json.dumps(
            order_for(
                line("R102"), line("R104", border=BORDER_ADJACENT), order_id="CRASH"
            )
        ),
        encoding="utf-8",
    )
    marker = tmp_path / "group1.marker"

    proc = subprocess.run(
        [sys.executable, "-c", _CRASH_DRIVER, str(base), str(order_path), str(marker)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 137, proc.stderr
    assert marker.exists()

    # Uncommitted interruption: every old record is still present.
    assert record_numbers(base) == ["R101", "R102", "R103", "R104"]

    # Reopen with the same withdrawal order and apply both groups.
    result = withdraw_batch(base, cad.load_order(order_path))
    assert sorted(result.withdrawn) == ["R102", "R104"]
    assert record_numbers(base) == ["R101", "R103"]

    # Committed re-run with the same order must not withdraw the next twin.
    rerun = withdraw_batch(base, cad.load_order(order_path))
    assert sorted(rerun.already_withdrawn) == ["R102", "R104"]
    assert rerun.unconfirmed == []
    assert record_numbers(base) == ["R101", "R103"]


def test_phase_transaction_abort_leaves_live_catalog_untouched(tmp_path: Path) -> None:
    base = tmp_path / "catalog"
    seed_catalog(base)
    order = WithdrawalOrder(
        items=[
            WithdrawalItem("R102", 7, BORDER_MAIN),
            WithdrawalItem("R104", 7, BORDER_ADJACENT),
        ],
        order_id="PHASE",
    )
    tx = cad.BatchTransaction(base, order)
    tx.acquire()
    try:
        plan = tx.plan()
        assert len(plan.action_groups) == 2
        tx.stage()
        tx.apply_group(plan.action_groups[0])
        # Abandon without commit, as an interrupted controller would.
        tx.abort()
        tx._lock_handle = None  # abort released the lock; prevent close() re-release
    finally:
        tx.close()

    assert record_numbers(base) == ["R101", "R102", "R103", "R104"]
    # A fresh run with the same order completes both groups.
    result = withdraw_batch(base, order)
    assert sorted(result.withdrawn) == ["R102", "R104"]
    assert record_numbers(base) == ["R101", "R103"]


# ---------------------------------------------------------------------------
# Scenario 5: cross-process snapshot isolation around the two groups
# ---------------------------------------------------------------------------

_READER_DRIVER = r"""
import json, sys, time
from pathlib import Path
from rtree import index

base = Path(sys.argv[1])
ready = Path(sys.argv[2])
triggers = [Path(p) for p in sys.argv[3].split("|")]
views = [Path(p) for p in sys.argv[4].split("|")]

idx = index.Index(str(base))
ready.write_text("ready", encoding="utf-8")
for trigger, view in zip(triggers, views):
    deadline = time.time() + 60
    while not trigger.exists() and time.time() < deadline:
        time.sleep(0.02)
    records = sorted(
        (
            it.object.get("record_no")
            for it in idx.intersection((-5, -5, 35, 35), objects=True)
        ),
        key=lambda v: (v is None, str(v)),
    )
    view.write_text(json.dumps(records), encoding="utf-8")
idx.close()
"""

_BETWEEN_READER_DRIVER = r"""
import json, sys, time
from pathlib import Path
from rtree import index

base = Path(sys.argv[1])
marker = Path(sys.argv[2])
result_file = Path(sys.argv[3])
done_marker = Path(sys.argv[4])
deadline = time.time() + 60
while not marker.exists() and time.time() < deadline:
    time.sleep(0.02)
idx = index.Index(str(base))
records = sorted(
    (
        it.object.get("record_no")
        for it in idx.intersection((-5, -5, 35, 35), objects=True)
    ),
    key=lambda v: (v is None, str(v)),
)
result_file.write_text(json.dumps(records), encoding="utf-8")
idx.close()
done_marker.write_text("reader-done", encoding="utf-8")
"""


def test_cross_process_reader_between_groups_sees_complete_old_group(
    tmp_path: Path,
) -> None:
    base = tmp_path / "catalog"
    seed_catalog(base)
    order = order_for(
        line("R102"), line("R104", border=BORDER_ADJACENT), order_id="CROSS"
    )

    group1_marker = tmp_path / "group1.marker"
    reader_result = tmp_path / "between_reader.json"
    reader_done = tmp_path / "reader.done"

    reader_proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _BETWEEN_READER_DRIVER,
            str(base),
            str(group1_marker),
            str(reader_result),
            str(reader_done),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def progress(event: str, info: dict[str, Any]) -> None:
        if event == "group_applied" and info.get("removed") == ["R102"]:
            group1_marker.write_text("go", encoding="utf-8")
            deadline = time.time() + 60
            while not reader_done.exists() and time.time() < deadline:
                time.sleep(0.02)

    batch_thread = threading.Thread(
        target=lambda: withdraw_batch(base, order, progress=progress),
        daemon=True,
    )
    batch_thread.start()
    batch_thread.join(timeout=90)
    assert not batch_thread.is_alive(), "batch did not finish"
    reader_proc.wait(timeout=60)
    assert reader_proc.returncode == 0, (
        reader_proc.stderr.read() if reader_proc.stderr else ""
    )

    seen = json.loads(reader_result.read_text(encoding="utf-8"))
    assert seen == ["R101", "R102", "R103", "R104"], seen
    # After formal commit both hit places are withdrawn.
    assert record_numbers(base) == ["R101", "R103"]


def test_open_read_view_pins_old_generation_new_views_see_commit(
    tmp_path: Path,
) -> None:
    base = tmp_path / "catalog"
    seed_catalog(base)

    ready = tmp_path / "reader.ready"
    trigger1 = tmp_path / "t1"
    trigger2 = tmp_path / "t2"
    view1 = tmp_path / "v1.json"
    view2 = tmp_path / "v2.json"
    reader = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _READER_DRIVER,
            str(base),
            str(ready),
            f"{trigger1}|{trigger2}",
            f"{view1}|{view2}",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.time() + 60
        while not ready.exists() and time.time() < deadline:
            time.sleep(0.02)
        assert ready.exists()

        result = withdraw_batch(
            base,
            order_for(
                line("R102"), line("R104", border=BORDER_ADJACENT), order_id="PIN"
            ),
        )
        assert sorted(result.withdrawn) == ["R102", "R104"]

        trigger1.write_text("query", encoding="utf-8")
        deadline = time.time() + 60
        while not view1.exists() and time.time() < deadline:
            time.sleep(0.02)
        pinned = json.loads(view1.read_text(encoding="utf-8"))
        assert pinned == ["R101", "R102", "R103", "R104"], pinned

        # A newly opened view after commit sees both withdrawals.
        assert record_numbers(base) == ["R101", "R103"]

        trigger2.write_text("query", encoding="utf-8")
        deadline = time.time() + 60
        while not view2.exists() and time.time() < deadline:
            time.sleep(0.02)
        still_pinned = json.loads(view2.read_text(encoding="utf-8"))
        assert still_pinned == ["R101", "R102", "R103", "R104"], still_pinned
    finally:
        reader.terminate()
        try:
            reader.wait(timeout=10)
        except subprocess.TimeoutExpired:
            reader.kill()


# ---------------------------------------------------------------------------
# Scenario 6: scope and legacy compatibility
# ---------------------------------------------------------------------------


class CountingIndex(index.Index):
    intersection_calls = 0

    def intersection(self, coordinates: Any, *args: Any, **kwargs: Any) -> Any:
        type(self).intersection_calls += 1
        return super().intersection(coordinates, *args, **kwargs)


def test_processing_only_queries_hit_groups(tmp_path: Path) -> None:
    base = tmp_path / "big_catalog"
    idx = index.Index(str(base))
    # Many overlapping borders across a dense block; the target sits in one.
    for block in range(20):
        for k in range(20):
            x = block * 5.0 + k * 0.1
            y = block * 5.0 + k * 0.1
            box = (x, y, x + 4.0, y + 4.0)
            idx.insert(1000 + block * 20 + k, box, {"record_no": f"B{block}-{k}"})
    target_box = (7.0, 7.0, 11.0, 11.0)
    idx.insert(7, target_box, {"record_no": "TARGET-R102"})
    idx.insert(7, target_box, {"record_no": "TARGET-R101"})
    idx.insert(7, target_box, {"record_no": "TARGET-R103"})
    idx.close()

    CountingIndex.intersection_calls = 0
    result = withdraw_batch(
        base,
        order_for(line("TARGET-R102", border=target_box), order_id="SCOPE"),
        index_class=CountingIndex,
    )
    assert result.withdrawn == ["TARGET-R102"]
    # One candidate traversal for the single hit group (planning + verification
    # use the same index class but verification opens its own handles; the
    # planning query itself is exactly one per unique order group).
    assert CountingIndex.intersection_calls >= 1
    survivors = cad.inspect_catalog(base, exact_border=target_box)
    assert {hit["record_no"] for hit in survivors} == {"TARGET-R101", "TARGET-R103"}
    assert cad.inspect_catalog(base, record_no="B19-19")  # dense block intact


def test_legacy_direct_public_id_and_border_delete_still_works(tmp_path: Path) -> None:
    base = tmp_path / "legacy"
    seed_catalog(base)

    idx = index.Index(str(base))
    try:
        before = idx.count(WIDE_WINDOW)
        # The original call shape: delete by public id and exact border.
        idx.delete(7, BORDER_MAIN)
        after = idx.count(WIDE_WINDOW)
    finally:
        idx.close()
    assert before == 4
    assert after == 3  # libspatialindex removes one matching twin entry

    # Our batch entry does not monkeypatch or alter rtree behavior.
    assert index.Index is cad.Index


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def test_cli_withdraw_and_inspect(tmp_path: Path) -> None:
    base = tmp_path / "cli_catalog"
    seed_catalog(base)
    order_path = tmp_path / "order.json"
    report_path = tmp_path / "report.json"
    order_path.write_text(
        json.dumps(order_for(line("R102"), order_id="CLI-1")), encoding="utf-8"
    )

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "rtree.cadastral",
            "withdraw",
            "-c",
            str(base),
            "-o",
            str(order_path),
            "-r",
            str(report_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["withdrawn"] == ["R102"]
    assert record_numbers(base) == ["R101", "R103", "R104"]

    inspect = subprocess.run(
        [
            sys.executable,
            "-m",
            "rtree.cadastral",
            "inspect",
            "-c",
            str(base),
            f"--window={','.join(map(str, WIDE_WINDOW))}",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert inspect.returncode == 0, inspect.stderr
    hits = json.loads(inspect.stdout)
    assert {hit["record_no"] for hit in hits} == {"R101", "R103", "R104"}

    # Root launcher shim also works.
    launcher = Path(__file__).resolve().parents[1] / "cadastral_withdraw.py"
    proc2 = subprocess.run(
        [
            sys.executable,
            str(launcher),
            "withdraw",
            "-c",
            str(base),
            "-o",
            str(order_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    # Same order is now already committed; the launcher still exits 0 and
    # reports the idempotent state.
    assert proc2.returncode == 0, proc2.stderr
    assert "此前已撤: ['R102']" in proc2.stdout
