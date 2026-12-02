"""Handoff pins resolve partial cross-terminal order; sparse runs stay compressed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from inventory_query.core import CellStatus, compressed_regions
from inventory_query.ledger import ConstraintCycleError, load_manifest
from inventory_query.query import build_range_report, report_to_dict
from v8serialize import dumps
from v8serialize.jstypes import JSArray

from .conftest import FIXTURES_DIR

SHRINK = "admin.length-shrink-6-to-3"
EXPAND = "admin.length-expand-3-to-6"
INCREMENT = "store.increment-01"


def _write_pin_manifest(tmp_path: Path, pins: list[dict]) -> Path:
    manifest = {
        "task_id": "pin-test",
        "query": {"range": [0, 6]},
        "snapshot": {
            "payload": str(FIXTURES_DIR / "original.node.v8.bin"),
            "declared_length": 6,
        },
        "terminals": {
            "admin": {"local_order": [SHRINK, EXPAND]},
            "store": {"local_order": [INCREMENT]},
        },
        "events": [
            {
                "id": SHRINK,
                "type": "length_declaration",
                "terminal": "admin",
                "new_length": 3,
                "expected_length_before": 6,
                "citation": "length declaration 6->3",
            },
            {
                "id": EXPAND,
                "type": "length_declaration",
                "terminal": "admin",
                "new_length": 6,
                "expected_length_before": 3,
                "citation": "length declaration 3->6 no restore",
            },
            {
                "id": INCREMENT,
                "type": "increment",
                "terminal": "store",
                "payload": str(FIXTURES_DIR / "increment-store-01.node.v8.bin"),
                "atomic": True,
                "citation": "original increment",
            },
        ],
        "handoff_pins": pins,
        "confirmations": [],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_handoff_pin_shrink_before_increment_selects_after_expand_world(
    tmp_path,
) -> None:
    path = _write_pin_manifest(
        tmp_path, [{"before": SHRINK, "after": INCREMENT, "source": "handoff record"}]
    )
    manifest = load_manifest(path)
    report = build_range_report(manifest)

    assert len(report.legal_orders) == 1
    assert report.legal_orders[0].order == (SHRINK, EXPAND, INCREMENT)
    assert report.verdicts[4].guaranteed
    assert report.verdicts[4].distinct_states[0].status is CellStatus.CHECKED_EMPTY
    assert report.verdicts[5].distinct_states[0].status is CellStatus.REVOKED


def test_handoff_pin_increment_before_shrink_selects_before_shrink_world(
    tmp_path,
) -> None:
    path = _write_pin_manifest(
        tmp_path, [{"before": INCREMENT, "after": SHRINK, "source": "handoff record"}]
    )
    manifest = load_manifest(path)
    report = build_range_report(manifest)

    assert len(report.legal_orders) == 1
    assert report.legal_orders[0].order == (INCREMENT, SHRINK, EXPAND)
    assert report.verdicts[4].guaranteed
    assert report.verdicts[4].distinct_states[0].status is CellStatus.ABSENT
    assert report.verdicts[5].distinct_states[0].status is CellStatus.ABSENT
    assert report.verdicts[1].distinct_states[0].value == "item-A1"


def test_cyclic_pins_are_rejected(tmp_path) -> None:
    path = _write_pin_manifest(
        tmp_path,
        [
            {"before": SHRINK, "after": INCREMENT, "source": "a"},
            {"before": INCREMENT, "after": SHRINK, "source": "b"},
        ],
    )
    manifest = load_manifest(path)
    with pytest.raises(ConstraintCycleError):
        build_range_report(manifest)


def test_compressed_regions_keep_huge_empty_runs_as_one_region() -> None:
    from inventory_query.core import CellState

    length = 10_000_000
    cells = {
        1: CellState(CellStatus.STOCK, value="near"),
        9_999_999: CellState(CellStatus.STOCK, value="far"),
    }
    regions = compressed_regions(length, cells)

    assert sum(region.length for region in regions) == length
    assert len(regions) == 4
    big_gap = next(
        region for region in regions if region.start == 2 and region.end == 9_999_999
    )
    assert big_gap.length == 9_999_997
    assert big_gap.state.status is CellStatus.ABSENT


def test_big_sparse_range_report_does_not_materialise_each_shelf(tmp_path) -> None:
    big_payload = tmp_path / "big.v8.bin"
    big_payload.write_bytes(dumps(JSArray({1: "near", 9_999_999: "far"})))

    manifest = {
        "task_id": "sparse-scale",
        "query": {"range": [0, 10_000_000]},
        "snapshot": {"payload": str(big_payload), "declared_length": 10_000_000},
        "terminals": {},
        "events": [],
        "handoff_pins": [],
        "confirmations": [],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loaded = load_manifest(manifest_path)
    report = build_range_report(loaded)

    assert sum(row.length for row in report.rows) == 10_000_000
    assert len(report.rows) == 4
    big_row = next(
        row for row in report.rows if row.start == 2 and row.end == 9_999_999
    )
    assert big_row.length == 9_999_997
    assert big_row.guaranteed and big_row.state.status is CellStatus.ABSENT

    # The structured report must remain JSON-serializable at scale.
    json.dumps(report_to_dict(report), ensure_ascii=False)
