"""Tests for the GSB1109-PERSONAL-62762 serial reconstruction engine.

Run from ``case62762_recon/``::

    ../.venv/bin/python -m pytest tests/ -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from recon import case_spec
from recon.engine import Engine
from recon.enumerate import run_enumeration
from recon.model import Direction, Fragment, SampleWindow, Settings, XON, XOFF
from recon.reconcile import wire_signature
from recon.replay import replay_bundle
from recon.registry import DeviceRegistry

DATA = Path(__file__).resolve().parent.parent / "case_data"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def registry():
    return DeviceRegistry.load(DATA / "device_registry.json", registry_id=case_spec.REGISTRY_ID)


@pytest.fixture(scope="module")
def enumeration(registry):
    return run_enumeration(registry=registry,
                           registry_path=DATA / "device_registry.json")


def _outcome(enum, timeline_id):
    return next(o for o in enum.outcomes if o["timeline_id"] == timeline_id)


def test_registry_registers_clear_rules(registry):
    triggers = {rule.trigger for rule in registry.rules}
    assert "host_reset_output_buffer" in triggers
    assert "device_apply_link_config" in triggers
    clear = next(r for r in registry.rules if r.rule_id == "CLR-DEV-RX-ON-CFG-APPLY")
    assert clear.target == "dev_rx" and clear.leaves_wire_trace is False


def test_write_returns_count_is_not_wire_delivery(enumeration):
    ref = _outcome(enumeration, enumeration.reference_id)
    audit = {row["fragment_id"]: row for row in ref["write_audit"]}
    # The program logged full write() returns (kernel queue acceptance).
    assert audit["SEG-CFG-A"]["write_returned"] == 8
    assert audit["SEG-CFG-B"]["write_returned"] == 9
    assert audit["SEG-Q3"]["write_returned"] == 4
    # Yet the config bytes only cross the wire at ticks 122..138, long after
    # being written at ticks 70/74, because the link was paused.
    attr = ref["round_attribution"]["SEG-CFG-A"]
    assert all(byte["tick_wire"] >= 122 for byte in attr["bytes"])
    assert all(byte["status"] == "wire_observed" for byte in attr["bytes"])


def test_split_fragment_attribution_across_gap_and_round3(enumeration):
    a = _outcome(enumeration, "ORD-peer-host-sett__apply_clear_hit")
    q3 = a["round_attribution"]["SEG-Q3"]["bytes"]
    by_index = {row["index"]: row for row in q3}
    assert by_index[0]["round"] == "GAP" and by_index[0]["hex"] == "51"  # 'Q'
    assert by_index[1]["round"] == "R3" and by_index[1]["hex"] == "33"  # '3'
    assert by_index[2]["round"] == "R3" and by_index[2]["hex"] == "0D"
    assert by_index[3]["round"] == "R3" and by_index[3]["hex"] == "0A"
    rounds = {item["round"]: item["byte_index_range"]
              for item in a["round_attribution"]["SEG-Q3"]["round_attribution"]}
    assert rounds["GAP"] == [0, 0]
    assert rounds["R3"] == [1, 3]
    # The archived signature itself carries the same split.
    sig = enumeration.archive_signature
    assert sig["GAP"]["H2D"].endswith("0D0A51")      # config CRLF + 'Q'
    assert sig["R3"]["H2D"].startswith("330D0A")      # '3\r\n'


def test_exactly_two_archive_consistent_timelines(enumeration):
    matching_ids = [o["timeline_id"] for o in enumeration.matching]
    assert matching_ids == [
        "ORD-peer-host-sett__apply_clear_hit",
        "ORD-peer-host-sett__apply_clear_miss",
    ]
    assert len(enumeration.timeline_classes) == 2
    roles = {o["apply_variant"] for o in enumeration.matching}
    assert roles == {"apply_clear_hit", "apply_clear_miss"}


def test_timeline_a_clear_hit_sinks_trailing_bytes(enumeration):
    a = _outcome(enumeration, "ORD-peer-host-sett__apply_clear_hit")
    sunk = {(s["fragment_id"], s["byte_index"], s["cleared_by"])
            for s in a["pending_and_sinks"]["sunk_bytes"]}
    assert ("SEG-Q3", 0, "CLR-DEV-RX-ON-CFG-APPLY") in sunk
    assert ("SEG-Q3", 1, "CLR-DEV-RX-ON-CFG-APPLY") in sunk
    assert ("SEG-Q3", 2, "CLR-DEV-RX-ON-CFG-APPLY") in sunk
    assert ("SEG-Q3", 3, "CLR-DEV-RX-ON-CFG-APPLY") not in sunk
    # Both timelines reproduce the archived signature.
    assert a["archive_signature_match"] is True


def test_timeline_b_clear_miss_has_no_sink(enumeration):
    b = _outcome(enumeration, "ORD-peer-host-sett__apply_clear_miss")
    assert b["pending_and_sinks"]["sunk_bytes"] == []
    q3 = b["round_attribution"]["SEG-Q3"]["bytes"]
    assert all(row["status"] == "wire_observed" for row in q3)
    assert b["archive_signature_match"] is True


def test_no_timeline_invents_device_acknowledgement(enumeration):
    for outcome in enumeration.outcomes:
        assert outcome["explicit_acks"] == []
        for fragment_id, attr in outcome["round_attribution"].items():
            assert attr["explicit_device_ack"] is False
            assert "暂停解除" in attr["ack_note"] or "ACK" in attr["ack_note"]


def test_both_timelines_replay_to_archive(enumeration):
    for timeline_id in ("ORD-peer-host-sett__apply_clear_hit",
                        "ORD-peer-host-sett__apply_clear_miss"):
        outcome = _outcome(enumeration, timeline_id)
        bundle = {"timeline_id": timeline_id, "ops": outcome["ops"],
                  "signature": outcome["signature"]}
        report = replay_bundle(bundle, registry_path=DATA / "device_registry.json")
        assert report["replay_ok"] is True


def test_xon_xoff_bytes_become_data_when_option_disabled(registry):
    """The ordering that flips xonxoff before the peer XON must treat 0x11 as
    ordinary data and must not clear the peer pause latch."""
    enum = run_enumeration(registry=registry, registry_path=DATA / "device_registry.json")
    bad = _outcome(enum, "ORD-sett-peer-host__apply_clear_miss")
    kinds = [c["kind"] for c in bad["controls"]]
    assert "control_as_data" in kinds
    assert "ixon_xon_release" not in kinds
    # With the peer latch never cleared, the queued config batch never reaches
    # the wire in GAP/R3 -- the archive therefore rejects this ordering.
    assert bad["signature"]["GAP"]["H2D"] == ""
    assert bad["signature"]["R3"]["H2D"] == ""
    assert bad["archive_signature_match"] is False
    control = next(c for c in bad["control_bytes"] if c["byte"] == "0x11")
    assert control["lds_consumed"] is False


def test_xon_xoff_consumed_when_enabled(enumeration):
    ref = _outcome(enumeration, enumeration.reference_id)
    xon = next(c for c in ref["control_bytes"] if c["byte"] == "0x11")
    xoff = next(c for c in ref["control_bytes"] if c["byte"] == "0x13")
    assert xon["lds_consumed"] is True and xon["round"] == "GAP"
    assert xoff["lds_consumed"] is True and xoff["round"] == "R2"


def test_local_resume_does_not_clear_peer_latch(registry):
    """Minimal latch test: TCOON clears only the local latch; a peer XOFF that
    was intercepted keeps host TX paused until an intercepted XON."""
    archive = type(case_spec.build_archive())(
        case_id="UNIT", title="latch", registry_id="WS-720",
        settings_original=Settings(xonxoff=True),
        windows=[SampleWindow("W", 0, 200, "w")],
        fragments=[Fragment("F1", Direction.H2D, b"HELLO\r\n", written_tick=10,
                             write_returned=8, kind="command")],
    )
    engine = Engine(archive, registry, horizon=120,
                    config_fragment_ids=set())
    ops = [
        {"tick": 20, "kind": "dev_xoff"},
        {"tick": 30, "kind": "host_tcooff"},
        {"tick": 40, "kind": "host_tcoon"},   # resume: clears LOCAL only
    ]
    result = engine.run("latch-race", ops)
    # F1 written at 10 before the pause; its bytes drain ticks 10..17 before
    # XOFF at 20, so use a fragment written after the pause instead.
    archive.fragments.append(Fragment("F2", Direction.H2D, b"WORLD\r\n", written_tick=50,
                                      write_returned=7, kind="command"))
    result = engine.run("latch-race2", ops)
    f2_wire = [w for w in result.wire if w.fragment_id == "F2"]
    assert f2_wire == []  # peer XOFF latch still active after TCOON
    # Now release the peer with an intercepted XON at tick 70.
    ops.append({"tick": 70, "kind": "dev_xon"})
    result = engine.run("latch-race3", ops)
    f2_wire = [w for w in result.wire if w.fragment_id == "F2"]
    assert len(f2_wire) == 7
    assert min(w.tick for w in f2_wire) >= 71


def test_generated_outputs_exist_after_pipeline():
    out = ROOT / "out"
    if not (out / "enumeration_summary.json").exists():
        pytest.skip("run run_recon.py first to materialise out/")
    summary = json.loads((out / "enumeration_summary.json").read_text(encoding="utf-8"))
    assert summary["replay"]["A_ok"] is True
    assert summary["replay"]["B_ok"] is True
    assert (out / "timeline_A_clear_hit.json").exists()
    assert (out / "timeline_B_clear_miss.json").exists()
    assert (out / "archive" / "wire_capture.jsonl").exists()
