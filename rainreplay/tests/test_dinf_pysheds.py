"""Pysheds D-infinity proportion provenance and fractional replay tests."""

import json

import pytest

from rainreplay.dinf import compute_dinf_splits
from rainreplay.replay import run_correction, run_first

from .conftest import DEM_PATH, DINF_CASE


@pytest.fixture(scope="module")
def splits():
    return compute_dinf_splits(DEM_PATH)


def test_pysheds_produces_real_dinf_splits(splits):
    assert len(splits) > 1000
    for split in splits[:50]:
        assert 0.0 < split.proportion0 < 1.0
        assert 0.0 < split.proportion1 < 1.0
        assert split.proportion0 + split.proportion1 == pytest.approx(1.0, abs=1e-9)


def test_shipped_fixture_proportions_match_fresh_pysheds(splits):
    provenance = json.loads((DINF_CASE / "dinf_provenance.json").read_text(encoding="utf-8"))
    selected = provenance["selected"]
    cell = selected["source_cell"]
    match = [s for s in splits if s.row == cell["row"] and s.col == cell["col"]]
    assert len(match) == 1
    fresh = match[0]

    graph = json.loads((DINF_CASE / "incoming" / "graph.json").read_text(encoding="utf-8"))
    edges = {edge["id"]: edge for edge in graph["edges"]}
    assert edges["e_JR0"]["proportion"] == pytest.approx(fresh.proportion0, abs=1e-9)
    assert edges["e_JR1"]["proportion"] == pytest.approx(fresh.proportion1, abs=1e-9)
    assert edges["e_JR0"]["proportion_source"]["direction_code"] == fresh.code0
    assert edges["e_JR1"]["proportion_source"]["direction_code"] == fresh.code1


def test_dinf_case_replay_scales_splits_and_carries_g(tmp_path):
    oracle = json.loads((DINF_CASE / "expected_oracle.json").read_text(encoding="utf-8"))
    v1 = run_first(DINF_CASE / "incoming", tmp_path / "v1", issuance="V1")
    v2, diff = run_correction(
        v1.run_dir,
        [DINF_CASE / "corrections" / "corr_D_10_to_4.json"],
        tmp_path / "v2",
        issuance="V2",
    )

    v1_sign = {(s["source_id"], s["port_id"]): s["amount"] for s in v1.snapshot["signings"]}
    assert v1_sign[("D", "R0")] == pytest.approx(oracle["v1"]["D_R0_at_minute_3_amount"], rel=1e-9)
    assert v1_sign[("D", "R1")] == pytest.approx(oracle["v1"]["D_R1_at_minute_4_amount"], rel=1e-9)
    assert v1_sign[("G", "Q2")] == pytest.approx(4.0)

    v2_sign = {(s["source_id"], s["port_id"]): s["amount"] for s in v2.snapshot["signings"]}
    assert v2_sign[("D", "R0")] == pytest.approx(oracle["v2"]["D_R0_at_minute_3_amount"], rel=1e-9)
    assert v2_sign[("D", "R1")] == pytest.approx(oracle["v2"]["D_R1_at_minute_4_amount"], rel=1e-9)
    assert v2_sign[("G", "Q2")] == pytest.approx(4.0)

    deltas = {(row["edge_id"]): row for row in diff.edge_handover_deltas}
    assert deltas["e_JR0"]["delta"] == pytest.approx(-6 * oracle["p0"], abs=1e-7)
    assert deltas["e_JR1"]["delta"] == pytest.approx(-6 * oracle["p1"], abs=1e-7)

    carry = {row["source_id"]: row for row in diff.carry_forward}
    assert carry["G"]["identical"] is True
    assert carry["G"]["in_blast_radius"] is False
    assert diff.blast_radius_sources == ["D"]
    assert diff.receipt_carry_guarantee is True
