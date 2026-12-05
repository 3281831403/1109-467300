"""Earlier signings are retained across repeated audit runs."""

import json

from audit.build_fixtures import build
from audit.report import build_reports


def test_repeated_runs_keep_one_ledger_event_per_allocation(tmp_path):
    build(tmp_path)
    build_reports(tmp_path)
    ledger = tmp_path / "audit" / "history" / "ledger.jsonl"
    first_run = ledger.read_text().splitlines()
    assert first_run, "the ledger records the baseline allocations"

    build_reports(tmp_path)
    second_run = ledger.read_text().splitlines()
    assert second_run == first_run, "a rerun must not duplicate sign history"

    events = [json.loads(line) for line in second_run]
    scenarios = {event["scenario"] for event in events}
    assert scenarios == {"baseline", "a_outer_only"}
    batches = {event["sign_batch"] for event in events}
    assert batches == {"A", "B", "C"}


def test_snapshot_is_preserved_after_rerun(tmp_path):
    build(tmp_path)
    build_reports(tmp_path)
    snapshot = tmp_path / "audit" / "history" / "snapshot_baseline.json"
    original = snapshot.read_bytes()

    build_reports(tmp_path)
    assert snapshot.read_bytes() == original
