"""Post-seal boundary: correction rounds must run from receipts alone."""

import inspect
import json
import shutil
from pathlib import Path

import pytest

from rainreplay import replay as replay_module
from rainreplay.replay import run_correction, run_first

from .conftest import PROMPT_CASE


def test_correction_runs_after_original_rain_pages_are_removed(tmp_path):
    bundle_copy = tmp_path / "bundle"
    shutil.copytree(PROMPT_CASE / "incoming", bundle_copy)
    correction_copy = tmp_path / "corr_A.json"
    shutil.copy(PROMPT_CASE / "corrections" / "corr_A_no_rain.json", correction_copy)

    v1 = run_first(bundle_copy, tmp_path / "v1", issuance="V1")

    rain_pages = bundle_copy / "rain_pages"
    assert rain_pages.exists()
    shutil.rmtree(rain_pages)
    assert not rain_pages.exists()

    v2, diff = run_correction(
        v1.run_dir, [correction_copy], tmp_path / "v2", issuance="V2",
    )
    signings = {s["source_id"]: (s["port_id"], s["minute"]) for s in v2.snapshot["signings"]}
    assert signings["B"] == ("O", 2)
    assert signings["C"] == ("Q", 3)
    assert "A" not in signings
    assert diff.receipt_carry_guarantee is True


def test_correction_path_does_not_reference_bundle_or_rain_pages():
    source = inspect.getsource(replay_module.run_correction)
    assert "load_bundle" not in source
    assert "rain_pages" not in source
    assert "open(" not in source.replace("sha256_file", "")


def test_second_correction_continues_from_previous_receipts(tmp_path):
    bundle_copy = tmp_path / "bundle"
    shutil.copytree(PROMPT_CASE / "incoming", bundle_copy)
    v1 = run_first(bundle_copy, tmp_path / "v1", issuance="V1")

    corr_a = tmp_path / "corr_a.json"
    shutil.copy(PROMPT_CASE / "corrections" / "corr_A_no_rain.json", corr_a)
    v2, diff2 = run_correction(v1.run_dir, [corr_a], tmp_path / "v2")
    assert v2.issuance == "V2"

    corr_c = tmp_path / "corr_c.json"
    corr_c.write_text(json.dumps({
        "correction_id": "CORR-C-03",
        "page_id": "CORR-PAGE-C-03",
        "source_id": "C",
        "old_amount": 1,
        "new_amount": 0,
        "note": "C 分支也被更正为无雨",
    }), encoding="utf-8")

    v3, diff3 = run_correction(v2.run_dir, [corr_c], tmp_path / "v3")
    assert v3.issuance == "V3"
    signings = {(s["source_id"], s["port_id"], s["minute"]) for s in v3.snapshot["signings"]}
    assert signings == {("B", "O", 2)}
    changes = {row["source_id"]: row["status"] for row in diff3.destination_changes}
    assert changes["C"] == "removed"
    assert changes["B"] == "unchanged"
    assert diff3.receipt_carry_guarantee is True
    assert set(diff3.blast_radius_sources) == {"C"}


def test_seal_manifest_records_page_hashes(tmp_path):
    v1 = run_first(PROMPT_CASE / "incoming", tmp_path / "v1")
    manifest = json.loads((v1.run_dir / "seal_manifest.json").read_text(encoding="utf-8"))
    assert manifest["graph_sha256"] == v1.graph.content_hash()
    assert manifest["input_files"]
    assert any(name.endswith("A.json") for name in manifest["input_files"])
    assert len(manifest["artifact_files"]) == 4
