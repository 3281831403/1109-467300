"""Tests for evidence-boundary behavior in the reconstruction engine."""

from __future__ import annotations

import json
from pathlib import Path

from forensics.reconstruct import analyze_case, analyze_preload

FIXTURES = Path(__file__).parents[1] / "forensics" / "fixtures"


def _case(tmp_path, report_epochs, peer_epochs):
    fixtures = tmp_path
    (fixtures / "switch_a_200803.m3u8").write_text(
        (FIXTURES / "switch_a_200803.m3u8").read_text(encoding="utf-8")
    )
    (fixtures / "switch_b_200803.m3u8").write_text(
        (FIXTURES / "switch_b_200805.m3u8").read_text(encoding="utf-8")
    )
    a_snapshots = [
        {
            "id": f"A-{index}",
            "manifest": "switch_a_200803.m3u8",
            "captured_at_utc": f"2026-11-30T20:08:0{index + 1}.000Z",
            "epoch": epoch,
        }
        for index, epoch in enumerate(peer_epochs)
    ]
    payload = {
        "cameras": {
            "cameraA": {"snapshots": a_snapshots},
            "cameraB": {
                "report_peers": [{"uri_regex": "cameraA", "peer": "cameraA"}],
                "snapshots": [
                    {
                        "id": "B-1",
                        "manifest": "switch_b_200803.m3u8",
                        "captured_at_utc": "2026-11-30T20:08:03.000Z",
                        "epoch": "cameraB-e0",
                        "report_epochs": report_epochs,
                    }
                ],
            },
        },
        "target": {
            "id": "A-M12-P2",
            "camera": "cameraA",
            "epoch": "cameraA-e1",
            "msn": 12,
            "part": 2,
        },
        "join": {
            "at_utc": "2026-11-30T20:08:03.000Z",
            "primary_target": "A-M12-P2",
            "observed_replay_delay_s": 2.0,
        },
    }
    path = fixtures / "case.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_report_without_epoch_binding_never_supports_target(tmp_path):
    result = analyze_case(
        _case(tmp_path, {}, peer_epochs=["cameraA-e0", "cameraA-e1"])
    )
    target = result["targets"][0]
    assert target["reports"]
    assert all(not report["supports_target"] for report in target["reports"])
    assert all(
        report["epoch_binding"] == "unbound_across_epochs"
        for report in target["reports"]
    )


def test_single_peer_epoch_binds_report_without_override(tmp_path):
    result = analyze_case(_case(tmp_path, {}, peer_epochs=["cameraA-e1"]))
    target = result["targets"][0]
    assert any(report["supports_target"] for report in target["reports"])
    assert all(
        report["epoch_binding"] == "single_peer_epoch"
        for report in target["reports"]
    )


def test_report_with_explicit_target_epoch_supports_target(tmp_path):
    result = analyze_case(
        _case(tmp_path, {"cameraA": "cameraA-e1"}, ["cameraA-e0", "cameraA-e1"])
    )
    target = result["targets"][0]
    assert any(report["supports_target"] for report in target["reports"])


def test_preload_hint_without_reports_is_still_not_confirmed(tmp_path):
    manifest = tmp_path / "preload.m3u8"
    manifest.write_text(
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:5\n"
        "#EXT-X-PART:DURATION=1.0,URI=\"part.0.m4s\"\n"
        "#EXT-X-PRELOAD-HINT:TYPE=PART,URI=\"part.1.m4s\"\n",
        encoding="utf-8",
    )
    result = analyze_preload(manifest)
    assert result["has_rendition_report"] is False
    assert result["hint_confirmed_pullable"] is False
