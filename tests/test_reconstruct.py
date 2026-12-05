"""Tests for archived LL-HLS switch-over reconstruction."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forensics.reconstruct import (
    CaseError,
    analyze_case,
    analyze_preload,
    parse_utc,
)

FIXTURES = Path(__file__).parents[1] / "forensics" / "fixtures"


def _target(result, target_id=None):
    if target_id is None:
        return result["targets"][0]
    return next(item for item in result["targets"] if item["id"] == target_id)


def test_reset_report_cannot_support_new_epoch_part():
    result = analyze_case(FIXTURES / "switch_case.json")
    target = _target(result)
    assert target["epoch"] == "cameraA-e1"
    assert target["timing"]["confirmed_pullable"] is True
    assert target["timing"]["pullable_uri"] == "chunkA_12.2.m4s"

    stale = [
        report
        for report in target["reports"]
        if report["declaring_snapshot"] == "B-200803"
    ]
    assert stale
    assert all(not report["supports_target"] for report in stale)
    assert all(report["report_epoch"] == "cameraA-e0" for report in stale)

    current = [
        report
        for report in target["reports"]
        if report["declaring_snapshot"] == "B-200805"
    ]
    assert current
    assert all(report["supports_target"] for report in current)


def test_access_window_separates_declaration_from_report():
    result = analyze_case(FIXTURES / "switch_case.json")
    timing = _target(result)["timing"]

    assert timing["access_window"]["earliest_proven_utc"] == "2026-11-30T20:08:03.000Z"
    assert timing["access_window"]["latest_proven_utc"] == "2026-11-30T20:08:07.000Z"
    assert timing["latest_program_aligned_utc"] == "2026-11-30T20:08:03.000Z"
    assert timing["earliest_report_utc"] == "2026-11-30T20:08:05.000Z"
    assert timing["next_absence_after_last_declaration_utc"] is None

    bracket = timing["publication_bracket"]
    assert bracket["through_utc"] == "2026-11-30T20:08:03.000Z"
    assert bracket["strictly_after_utc"] == "2026-11-30T20:08:01.000Z"
    assert bracket["lower_basis"] == (
        "latest archived, gap-free absence below the first publication proof"
    )


def test_same_media_number_on_other_camera_is_flagged_distinct():
    result = analyze_case(FIXTURES / "switch_case.json")
    counterpart = _target(result)["counterparts"][0]
    assert counterpart["camera"] == "cameraB"
    assert counterpart["same_media_number"] is True
    assert counterpart["distinct_object"] is True


def test_report_reaching_target_requires_same_msn_and_part_cover():
    result = analyze_case(FIXTURES / "report_case.json")
    target = _target(result)
    covering = [
        report for report in target["reports"] if report["declaring_snapshot"] == "B-200803"
    ]
    assert covering[0]["last_msn"] == 12
    assert covering[0]["last_part"] == 3
    assert covering[0]["supports_target"] is True

    assert target["timing"]["confirmed_pullable"] is False
    assert target["timing"]["access_window"]["earliest_proven_utc"] is None
    assert target["timing"]["publication_bracket"]["through_utc"] == (
        "2026-11-30T20:08:03.000Z"
    )
    assert result["verdict"] == "peer_published_desk_not_ready"


def test_ambiguous_case_yields_two_timelines_and_retrieval_hint():
    result = analyze_case(FIXTURES / "report_case.json")
    names = [timeline["name"] for timeline in result["timelines"]]
    assert names[0] == "peer published but desk had not reopened it"
    assert len(result["timelines"]) >= 1
    assert result["retrieve"]["through_utc"] == "2026-11-30T20:08:03.000Z"
    assert result["retrieve"]["camera"] == "cameraA"


def test_program_audit_requires_declaration_for_every_aligned_part():
    result = analyze_case(FIXTURES / "switch_case.json")
    audit = result["program_audit"]["cameraA"]
    assert audit["all_confirmable_parts_have_declaration"] is True
    assert all(piece["has_pullable_declaration"] for piece in audit["parts"])


def test_preload_hint_is_not_a_pullable_declaration():
    result = analyze_preload(FIXTURES / "preload_only.m3u8")
    assert result["has_preload_hint"] is True
    assert result["has_rendition_report"] is False
    assert result["hint_uri"] == "cameraA_100.2.m4s"
    assert result["hint_confirmed_pullable"] is False
    assert result["any_confirmed_pullable"] is True
    assert "prediction" in result["reason"]


def test_missing_manifest_is_a_case_error(tmp_path):
    case = tmp_path / "case.json"
    case.write_text(
        json.dumps(
            {
                "cameras": {
                    "cameraA": {
                        "snapshots": [
                            {
                                "id": "A-1",
                                "manifest": "missing.m3u8",
                                "captured_at_utc": "2026-11-30T20:00:00.000Z",
                            }
                        ]
                    }
                },
                "target": {
                    "id": "x",
                    "camera": "cameraA",
                    "epoch": "e0",
                    "msn": 1,
                    "part": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CaseError):
        analyze_case(case)


def test_naive_timestamp_is_rejected():
    with pytest.raises(CaseError):
        parse_utc("2026-11-30T20:00:00")


def test_mixed_explicit_and_implicit_epochs_are_rejected(tmp_path):
    case = tmp_path / "case.json"
    case.write_text(
        json.dumps(
            {
                "cameras": {
                    "cameraA": {
                        "snapshots": [
                            {
                                "id": "A-1",
                                "manifest": "a1.m3u8",
                                "captured_at_utc": "2026-11-30T20:00:00.000Z",
                                "epoch": "e0",
                            },
                            {
                                "id": "A-2",
                                "manifest": "a2.m3u8",
                                "captured_at_utc": "2026-11-30T20:00:02.000Z",
                            },
                        ]
                    }
                },
                "target": {
                    "id": "x",
                    "camera": "cameraA",
                    "epoch": "e0",
                    "msn": 1,
                    "part": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "a1.m3u8").write_text(
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:1\n#EXTINF:4,\na1.m4s\n",
        encoding="utf-8",
    )
    (tmp_path / "a2.m3u8").write_text(
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:2\n#EXTINF:4,\na2.m4s\n",
        encoding="utf-8",
    )
    with pytest.raises(CaseError):
        analyze_case(case)
