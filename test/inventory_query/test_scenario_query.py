"""The GSB1109-PERSONAL-59346 scenario: all-orders invariants and confirmation."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from inventory_query.cli import main as cli_main
from inventory_query.cli import run_scenario
from inventory_query.core import CellStatus
from inventory_query.ledger import load_manifest
from inventory_query.query import build_range_report, crosscheck_report, report_to_dict

from .conftest import FIXTURES_DIR, MANIFEST_PATH

SHRINK = "admin.length-shrink-6-to-3"
EXPAND = "admin.length-expand-3-to-6"
INCREMENT = "store.increment-01"


@pytest.fixture(scope="module")
def manifest():
    return load_manifest(MANIFEST_PATH)


def test_base_records_have_two_legal_orders_and_one_invalid_middle(manifest) -> None:
    report = build_range_report(manifest)

    assert report.variant == "base"
    assert len(report.all_orders) == 3
    assert len(report.legal_orders) == 2
    assert len(report.rejected_orders) == 1

    # Canonical narrative order puts "increment before shrink" first.
    assert report.legal_orders[0].order == (INCREMENT, SHRINK, EXPAND)
    assert report.legal_orders[1].order == (SHRINK, EXPAND, INCREMENT)

    rejected = report.rejected_orders[0]
    assert rejected.order == (SHRINK, INCREMENT, EXPAND)
    assert "disabled shelf" in (rejected.invalid_reason or "")
    assert "4" in (rejected.invalid_reason or "") and "5" in (
        rejected.invalid_reason or ""
    )


def test_guaranteed_shelves_0_1_2_3_hold_in_every_order(manifest) -> None:
    report = build_range_report(manifest, range_start=0, range_end=6)

    verdict1 = report.verdicts[1]
    assert verdict1.guaranteed
    assert verdict1.distinct_states[0].status is CellStatus.STOCK
    assert verdict1.distinct_states[0].value == "item-A1"

    absent_rows = [
        row
        for row in report.rows
        if row.guaranteed and row.state.status is CellStatus.ABSENT
    ]
    covered = [index for row in absent_rows for index in range(row.start, row.end)]
    assert set(covered) == {0, 2, 3}

    stock_rows = [
        row
        for row in report.rows
        if row.guaranteed and row.state.status is CellStatus.STOCK
    ]
    assert len(stock_rows) == 1 and stock_rows[0].start == 1
    assert stock_rows[0].state.value == "item-A1"


def test_uncertain_shelves_4_and_5_have_exactly_two_possible_outcomes(manifest) -> None:
    report = build_range_report(manifest)

    verdict4 = report.verdicts[4]
    verdict5 = report.verdicts[5]
    assert not verdict4.guaranteed
    assert not verdict5.guaranteed

    outcomes4 = {state.status for state in verdict4.distinct_states}
    outcomes5 = {state.status for state in verdict5.distinct_states}
    assert outcomes4 == {CellStatus.ABSENT, CellStatus.CHECKED_EMPTY}
    assert outcomes5 == {CellStatus.ABSENT, CellStatus.REVOKED}

    by_order4 = {cell.order_index: cell.state for cell in verdict4.outcomes}
    # order 0 = increment before shrink -> shrink wipes the writes -> absent
    assert by_order4[0].status is CellStatus.ABSENT
    # order 1 = increment after expand -> null recorded as checked empty
    assert by_order4[1].status is CellStatus.CHECKED_EMPTY
    assert by_order4[1].source == INCREMENT

    by_order5 = {cell.order_index: cell.state for cell in verdict5.outcomes}
    assert by_order5[0].status is CellStatus.ABSENT
    assert by_order5[1].status is CellStatus.REVOKED
    assert by_order5[1].source == INCREMENT


def test_each_legal_order_has_the_expected_final_ledger(manifest) -> None:
    crosscheck = crosscheck_report(manifest)
    assert len(crosscheck.orders) == 2

    before_shrink = crosscheck.orders[0]
    assert before_shrink.order == (INCREMENT, SHRINK, EXPAND)
    final_before = {
        index: region.state
        for region in before_shrink.regions
        for index in range(region.start, region.end)
    }
    assert final_before[1].status is CellStatus.STOCK
    assert final_before[1].value == "item-A1"
    assert final_before[4].status is CellStatus.ABSENT
    assert final_before[5].status is CellStatus.ABSENT

    after_expand = crosscheck.orders[1]
    assert after_expand.order == (SHRINK, EXPAND, INCREMENT)
    final_after = {
        index: region.state
        for region in after_expand.regions
        for index in range(region.start, region.end)
    }
    assert final_after[1].status is CellStatus.STOCK
    assert final_after[4].status is CellStatus.CHECKED_EMPTY
    assert final_after[5].status is CellStatus.REVOKED


def test_increment_is_atomic_no_cell_split_across_orders(manifest) -> None:
    # Every simulation applies the increment in exactly one step containing
    # both explicit cells 4 and 5; there is no per-cell ordering.
    report = build_range_report(manifest)
    for simulation in report.all_orders:
        increment_steps = [
            step for step in simulation.steps if step.event_id == INCREMENT
        ]
        if simulation.valid:
            assert len(increment_steps) == 1
            assert set(increment_steps[0].written) == {4, 5}
        else:
            assert increment_steps == []


def test_confirmation_pin_resolves_both_pending_shelves_at_once(manifest) -> None:
    confirmed = build_range_report(manifest, include_confirmations=True)

    assert confirmed.variant == "confirmed"
    assert len(confirmed.legal_orders) == 1
    assert confirmed.legal_orders[0].order == (SHRINK, EXPAND, INCREMENT)
    assert len(confirmed.rejected_orders) == 0

    assert confirmed.verdicts[1].distinct_states[0].status is CellStatus.STOCK
    assert confirmed.verdicts[4].guaranteed
    assert confirmed.verdicts[4].distinct_states[0].status is CellStatus.CHECKED_EMPTY
    assert confirmed.verdicts[5].guaranteed
    assert confirmed.verdicts[5].distinct_states[0].status is CellStatus.REVOKED


def test_named_01_property_is_reported_but_never_a_shelf(manifest) -> None:
    report = build_range_report(manifest)
    notes = [note for note in report.named_properties if note.key == "01"]
    assert len(notes) == 1
    assert notes[0].value == "named-property-01"
    assert not any(row.start == 1 and row.verdict is None for row in report.rows)

    bundle = report_to_dict(report)
    assert bundle["named_properties"][-1]["key"] == "01"


def test_cli_query_json_and_confirm(manifest_path) -> None:
    stdout = io.StringIO()
    with redirect_stdout(stdout):
        exit_code = cli_main(
            ["query", "--manifest", str(manifest_path), "--range", "0:6", "--json"]
        )
    assert exit_code == 0
    payload = json.loads(stdout.getvalue())
    assert payload["legal_order_count"] == 2
    assert payload["shelf_verdicts"]["4"]["guaranteed"] is False
    assert payload["shelf_verdicts"]["5"]["guaranteed"] is False

    stdout_confirmed = io.StringIO()
    with redirect_stdout(stdout_confirmed):
        exit_code = cli_main(
            [
                "query",
                "--manifest",
                str(manifest_path),
                "--range",
                "0:6",
                "--confirm",
                "--json",
            ]
        )
    assert exit_code == 0
    confirmed_payload = json.loads(stdout_confirmed.getvalue())
    assert confirmed_payload["legal_order_count"] == 1
    assert confirmed_payload["shelf_verdicts"]["4"]["guaranteed"] is True


def test_run_scenario_writes_versioned_delivery_and_keeps_old_version(
    tmp_path: Path,
) -> None:
    delivery = run_scenario(
        data_dir=MANIFEST_PATH.parent,
        output_root=tmp_path / "deliverables",
        version="v1",
    )
    assert (delivery / "answer.md").exists()
    bundle = json.loads((delivery / "query-result.json").read_text(encoding="utf-8"))
    assert bundle["base"]["legal_order_count"] == 2
    assert bundle["confirmed"]["legal_order_count"] == 1

    answer = (delivery / "answer.md").read_text(encoding="utf-8")
    assert "已查空(null)" in answer
    assert "已撤回(undefined)" in answer
    assert '"01"' in answer or "“01”" in answer

    # A delivered version directory must not be silently overwritten.
    with pytest.raises(FileExistsError):
        run_scenario(
            data_dir=MANIFEST_PATH.parent,
            output_root=tmp_path / "deliverables",
            version="v1",
        )

    # Re-running a new version preserves v1 and writes v2.
    v2 = run_scenario(
        data_dir=MANIFEST_PATH.parent,
        output_root=tmp_path / "deliverables",
        version="v2",
    )
    assert (tmp_path / "deliverables" / "v1" / "answer.md").exists()
    assert (v2 / "answer.md").exists()


def test_manifest_and_fixture_paths_exist() -> None:
    assert MANIFEST_PATH.exists()
    assert (FIXTURES_DIR / "original.node.v8.bin").exists()
    assert (FIXTURES_DIR / "increment-store-01.node.v8.bin").exists()
    assert (FIXTURES_DIR / "generate_node_fixtures.mjs").exists()
