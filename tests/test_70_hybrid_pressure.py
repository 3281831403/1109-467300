"""Acceptance tests for the hybrid half-level pressure calibration archive.

The scenarios are driven by real GRIB2 files synthesised with ecCodes via
``hybrid_grib_factory`` and mirror the task brief:

* two members report hybrid h=5 with member-confirmed A/B tables and Ps and
  both evaluate to P=600 from different evidence;
* a revision-2 delta changes only member 乙's Ps to 900 -> 650 while 甲 stays 600
  and the original cfgrib array view keeps both masks;
* a legacy GRIB carries h=4/h=5 A/B components with one missing half-level
  label and h=4 coefficients must not be used to resolve h=5;
* missing coefficient or Ps evidence is reported per member/run and never
  borrowed across members;
* calibration state is shared only for exactly identical coefficient tables;
* every query result exposes half-level, original units, coefficient table
  and surface-value location; queries stay inside the requested shard.
"""

from __future__ import annotations

import json
import os
import sys

import numpy as np
import pytest
from click.testing import CliRunner

import cfgrib
from cfgrib import HybridArchive, EvidenceMissingError
from cfgrib.__main__ import cfgrib_cli
from cfgrib.hybrid import (
    GAP_MISSING_A,
    GAP_MISSING_B,
    GAP_MISSING_LEVEL_LABEL,
    GAP_MISSING_PS,
    CoefficientTable,
    LevelCoefficients,
    RunKey,
    evaluate_hybrid_pressure,
    pressure_dataarray,
    query_hybrid_pressure,
    scan_shard,
    ShardRef,
    MessageLocation,
    Evidence,
    ROLE_A,
    ROLE_B,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hybrid_grib_factory as factory  # noqa: E402


def _archive_with(path, **kwargs):
    archive = HybridArchive(member_labels={factory.MEMBER_JIA: "甲", factory.MEMBER_YI: "乙"})
    archive.add_grib(path, **kwargs)
    return archive


def test_pure_formula_matches_brief_numbers() -> None:
    assert evaluate_hybrid_pressure(100.0, 0.5, 1000.0) == pytest.approx(600.0)
    assert evaluate_hybrid_pressure(200.0, 0.5, 800.0) == pytest.approx(600.0)
    assert evaluate_hybrid_pressure(200.0, 0.5, 900.0) == pytest.approx(650.0)


def test_two_members_same_h5_equal_pressure_different_sources(tmp_path) -> None:
    shard = str(tmp_path / "members-rev1.grib2")
    factory.build_two_member_shard(shard, revision=1, order=1)

    archive = _archive_with(shard, shard_id="members-day", revision=1, order=1)
    reading_jia = archive.query(member=factory.MEMBER_JIA, level=5)
    reading_yi = archive.query(member=factory.MEMBER_YI, level=5)

    assert reading_jia.valid and reading_yi.valid
    assert reading_jia.pressure == pytest.approx(600.0)
    assert reading_yi.pressure == pytest.approx(600.0)

    # Same reported half-level number and same B, but different confirmed tables.
    assert reading_jia.level == 5 and reading_yi.level == 5
    assert (reading_jia.a, reading_jia.b, reading_jia.ps) == (100.0, 0.5, 1000.0)
    assert (reading_yi.a, reading_yi.b, reading_yi.ps) == (200.0, 0.5, 800.0)
    assert reading_jia.coefficient_fingerprint != reading_yi.coefficient_fingerprint
    assert reading_jia.coefficient_table_id != reading_yi.coefficient_table_id
    assert reading_jia.calibration_shared is False
    assert reading_yi.calibration_shared is False

    # Each reading carries the used half-level, original units, table and locations.
    for reading, expected_units in ((reading_jia, "Pa"), (reading_yi, "Pa")):
        payload = reading.to_dict()
        assert payload["half_level"] == 5
        assert payload["formula"] == "P = A + B * Ps"
        assert payload["pressure_units"] == expected_units
        assert set(payload["coefficient_evidence"]) == {"A", "B"}
        for role in ("A", "B"):
            evidence = reading.coefficient_evidence[role]
            assert evidence.units
            assert evidence.level == 5
            assert evidence.label_status == "labeled"
            location = evidence.location
            assert location.path == os.path.abspath(shard)
            assert location.message_index >= 1
            assert location.offset >= 0
            assert "paramId" in location.keys or "parameterNumber" in location.keys
        surface = reading.surface_evidence
        assert surface is not None
        assert reading.ps_units == "Pa"
        assert surface.location.path == os.path.abspath(shard)
        assert surface.location.message_index >= 1
        assert surface.location.offset >= 0
        assert surface.location.message_index != reading.coefficient_evidence["A"].location.message_index
        assert payload["validity"]["complete"] is True
        json.dumps(payload)  # fully JSON serialisable

    # The two sources are distinct messages with distinct offsets.
    assert (
        reading_jia.surface_evidence.location.offset
        != reading_yi.surface_evidence.location.offset
    )
    assert (
        reading_jia.coefficient_evidence["A"].location.offset
        != reading_yi.coefficient_evidence["A"].location.offset
    )

    # Label-based query resolves 甲/乙 through the shard member labels.
    by_label_jia = archive.query(member="甲", level=5)
    by_label_yi = archive.query(member="乙", level=5)
    assert by_label_jia.pressure == pytest.approx(600.0)
    assert by_label_yi.pressure == pytest.approx(600.0)
    assert by_label_jia.member_label == "甲"
    assert by_label_yi.member_label == "乙"


def test_revision_delta_updates_only_member_yi_ps(tmp_path) -> None:
    shard1 = str(tmp_path / "members-rev1.grib2")
    delta2 = str(tmp_path / "ps-yi-rev2.grib2")
    factory.build_two_member_shard(shard1, revision=1, order=1)
    factory.build_ps_delta_shard(delta2, member=factory.MEMBER_YI, value=900.0, revision=2, order=2)

    archive = HybridArchive(member_labels={1: "甲", 2: "乙"})
    ref1 = archive.add_grib(shard1, shard_id="members", revision=1, order=1)
    ref2 = archive.add_grib(delta2, shard_id="ps-delta", revision=2, order=2, kind="delta")

    assert [ref.order for ref in archive.shards] == [1, 2]
    assert [ref.revision for ref in archive.shards] == [1, 2]

    reading_jia = archive.query(member=1, level=5)
    reading_yi = archive.query(member=2, level=5)
    assert reading_jia.pressure == pytest.approx(600.0)
    assert reading_yi.pressure == pytest.approx(650.0)

    # 乙's Ps is confirmed by the revision-2 delta message; 甲's Ps stays rev1.
    assert reading_yi.ps == 900.0
    assert reading_yi.surface_evidence.shard.revision == 2
    assert reading_yi.surface_evidence.shard.order == 2
    assert reading_yi.surface_evidence.location.path == os.path.abspath(delta2)
    assert reading_yi.coefficient_evidence["A"].shard.revision == 1
    assert reading_yi.coefficient_evidence["B"].shard.revision == 1

    assert reading_jia.ps == 1000.0
    assert reading_jia.surface_evidence.shard.revision == 1
    assert reading_jia.surface_evidence.location.path == os.path.abspath(shard1)

    shard_ids = {shard.shard_id for shard in reading_yi.shards}
    assert {"members", "ps-delta"} <= shard_ids
    manifest = archive.manifest()
    assert [item["order"] for item in manifest["shards"]] == [1, 2]
    json.dumps(manifest)

    # Revision filter can inspect the original revision-1 confirmation for 乙 (Ps=800 -> 600).
    reading_yi_rev1 = archive.query(member=2, level=5, revision=1)
    assert reading_yi_rev1.pressure == pytest.approx(600.0)
    assert reading_yi_rev1.ps == 800.0


def test_cfgrib_array_view_keeps_both_members_and_original_masks(tmp_path) -> None:
    shard1 = str(tmp_path / "members-rev1.grib2")
    factory.build_two_member_shard(shard1, revision=1, order=1)

    dataset = cfgrib.open_dataset(shard1, backend_kwargs={"indexpath": ""})
    try:
        assert list(dataset["number"].values) == [1, 2]
        assert float(np.asarray(dataset["hybrid"].values).ravel()[0]) == 5.0
        assert "t" in dataset.data_vars
        temperature = dataset["t"]
        assert temperature.dims == ("number", "latitude", "longitude")
        assert temperature.shape == (2, factory.GRID_POINTS // 16, 16)

        values = temperature.values
        member_jia_flat = np.asarray(values[0], dtype=np.float64).ravel()
        member_yi_flat = np.asarray(values[1], dtype=np.float64).ravel()
        assert set(np.argwhere(np.isnan(member_jia_flat)).ravel().tolist()) == {3, 10}
        assert set(np.argwhere(np.isnan(member_yi_flat)).ravel().tolist()) == {5, 495}
        assert np.isfinite(np.nanmax(member_jia_flat))
        assert np.isfinite(np.nanmax(member_yi_flat))

        # The archive pressure view aligns with the same member/level coordinates.
        archive = _archive_with(shard1, revision=1, order=1)
        pressure_da, readings = pressure_dataarray(dataset, archive)
        assert pressure_da.dims == ("number", "hybrid")
        assert pressure_da.shape == (2, 1)
        assert np.allclose(pressure_da.values.ravel(), [600.0, 600.0])
        assert len(readings) == 2 and all(reading.valid for reading in readings)
    finally:
        dataset.close()


def test_legacy_grib_missing_label_does_not_borrow_h4_coefficients(tmp_path) -> None:
    legacy = str(tmp_path / "legacy-h4-h5.grib2")
    factory.build_legacy_shard(legacy)

    scanned = scan_shard(
        legacy,
        ShardRef(shard_id="legacy", path=os.path.abspath(legacy), revision=1, order=1),
    )
    unlabeled_b = [
        evidence
        for evidence in scanned
        if evidence.role == ROLE_B and evidence.level is None and evidence.label_status == "missing_label"
    ]
    assert len(unlabeled_b) == 1
    assert unlabeled_b[0].value == pytest.approx(0.5)
    assert unlabeled_b[0].location.message_index >= 1

    archive = HybridArchive()
    archive.add_grib(legacy, shard_id="legacy", revision=1, order=1)

    reading_h4 = archive.query(member=1, level=4, data_date=factory.LEGACY_RUN_DATE)
    assert reading_h4.valid
    assert reading_h4.pressure == pytest.approx(400.0 + 0.2 * 1000.0)
    assert reading_h4.a == pytest.approx(400.0)
    assert reading_h4.b == pytest.approx(0.2)
    assert reading_h4.coefficient_evidence["B"].level == 4

    reading_h5 = archive.query(member=1, level=5, data_date=factory.LEGACY_RUN_DATE)
    assert reading_h5.status == "incomplete"
    assert reading_h5.pressure is None
    codes = {gap.code for gap in reading_h5.gaps}
    assert GAP_MISSING_LEVEL_LABEL in codes
    assert GAP_MISSING_B in codes
    label_gap = next(gap for gap in reading_h5.gaps if gap.code == GAP_MISSING_LEVEL_LABEL)
    assert label_gap.location is not None
    assert label_gap.location.message_index == unlabeled_b[0].location.message_index
    assert label_gap.detail["value"] == pytest.approx(0.5)

    # The h=4 B coefficient (0.2) must not be substituted for the unlabeled h=5 B (0.5).
    assert reading_h5.b is None
    with pytest.raises(EvidenceMissingError) as excinfo:
        archive.pressure(member=1, level=5, data_date=factory.LEGACY_RUN_DATE)
    assert excinfo.value.gaps

    # h=4 remains independently computable through the strict API.
    assert archive.pressure(member=1, level=4, data_date=factory.LEGACY_RUN_DATE) == pytest.approx(600.0)


def test_missing_ps_and_coefficient_are_reported_per_member(tmp_path) -> None:
    path = str(tmp_path / "gaps.grib2")
    with open(path, "wb"):
        pass
    # Member 1: complete h=5 evidence -> 600.
    factory.write_coefficient_message(path, member=1, level=5, role="A", value=100.0)
    factory.write_coefficient_message(path, member=1, level=5, role="B", value=0.5)
    factory.write_surface_pressure(path, member=1, value=1000.0)
    # Member 2: A/B at h=5 but no surface pressure.
    factory.write_coefficient_message(path, member=2, level=5, role="A", value=200.0)
    factory.write_coefficient_message(path, member=2, level=5, role="B", value=0.5)
    # Member 3: B + Ps but no A coefficient.
    factory.write_coefficient_message(path, member=3, level=5, role="B", value=0.25)
    factory.write_surface_pressure(path, member=3, value=800.0)

    archive = HybridArchive()
    archive.add_grib(path, revision=1, order=1)

    complete = archive.query(member=1, level=5)
    assert complete.valid and complete.pressure == pytest.approx(600.0)

    missing_ps = archive.query(member=2, level=5)
    assert not missing_ps.valid
    assert {gap.code for gap in missing_ps.gaps} == {GAP_MISSING_PS}
    assert missing_ps.ps is None and missing_ps.surface_evidence is None
    assert missing_ps.coefficient_evidence["A"].run.member == 2
    with pytest.raises(EvidenceMissingError):
        archive.pressure(member=2, level=5)

    missing_a = archive.query(member=3, level=5)
    assert not missing_a.valid
    assert GAP_MISSING_A in {gap.code for gap in missing_a.gaps}
    assert missing_a.b == pytest.approx(0.25) and missing_a.ps == pytest.approx(800.0)

    # No cross-member borrowing: member 2's gap ledger never references member 1 Ps.
    for gap in missing_ps.gaps:
        assert gap.run.member == 2
    assert archive.query(member=2, level=5).surface_evidence is None


def test_calibration_shared_only_for_exactly_identical_tables() -> None:
    location = MessageLocation(path="/tmp/shard.grib2", message_index=1, offset=0)
    run_jia = RunKey(member=1, data_date=20261203, data_time=0, step="0")
    run_bing = RunKey(member=3, data_date=20261203, data_time=0, step="0")
    run_yi = RunKey(member=2, data_date=20261203, data_time=0, step="0")

    def evidence(role, value, units="unknown", run=run_jia, level=5):
        return Evidence(
            role=role,
            value=value,
            units=units,
            location=location,
            run=run,
            level=level,
            label_status="labeled",
            matched_by="parameterCode",
        )

    table_jia = CoefficientTable(
        run_jia,
        {5: LevelCoefficients(level=5, a=evidence(ROLE_A, 100.0), b=evidence(ROLE_B, 0.5))},
    )
    table_bing = CoefficientTable(
        run_bing,
        {
            5: LevelCoefficients(
                level=5,
                a=evidence(ROLE_A, 100.0, run=run_bing),
                b=evidence(ROLE_B, 0.5, run=run_bing),
            )
        },
    )
    table_yi = CoefficientTable(
        run_yi,
        {
            5: LevelCoefficients(
                level=5,
                a=evidence(ROLE_A, 200.0, run=run_yi),
                b=evidence(ROLE_B, 0.5, run=run_yi),
            )
        },
    )
    table_near = CoefficientTable(
        run_jia,
        {
            5: LevelCoefficients(
                level=5,
                a=evidence(ROLE_A, 100.0000001),
                b=evidence(ROLE_B, 0.5),
            )
        },
    )
    table_units = CoefficientTable(
        run_jia,
        {
            5: LevelCoefficients(
                level=5,
                a=evidence(ROLE_A, 100.0, units="Pa"),
                b=evidence(ROLE_B, 0.5),
            )
        },
    )

    assert table_jia.fingerprint == table_bing.fingerprint
    assert table_jia.exactly_matches(table_bing)
    assert table_jia.fingerprint != table_yi.fingerprint
    assert table_jia.fingerprint != table_near.fingerprint
    assert table_jia.fingerprint != table_units.fingerprint

    registry = cfgrib.hybrid.CalibrationRegistry()
    first, shared_first = registry.register(table_jia)
    second, shared_second = registry.register(table_bing)
    assert shared_first is False and shared_second is True
    assert first is second


def test_identical_tables_share_state_across_members_but_keep_own_ps(tmp_path) -> None:
    path = str(tmp_path / "sharing.grib2")
    with open(path, "wb"):
        pass
    # Member 1 (甲) and member 3 (丙) have exactly identical A/B; own Ps differ.
    for member, ps in ((1, 1000.0), (3, 700.0), (2, 800.0)):
        a_value = 100.0 if member in (1, 3) else 200.0
        factory.write_coefficient_message(path, member=member, level=5, role="A", value=a_value)
        factory.write_coefficient_message(path, member=member, level=5, role="B", value=0.5)
        factory.write_surface_pressure(path, member=member, value=ps)

    archive = HybridArchive()
    archive.add_grib(path, revision=1, order=1)
    jia = archive.query(member=1, level=5)
    bing = archive.query(member=3, level=5)
    yi = archive.query(member=2, level=5)

    assert jia.pressure == pytest.approx(600.0)
    assert bing.pressure == pytest.approx(450.0)  # 100 + 0.5 * 700
    assert yi.pressure == pytest.approx(600.0)

    assert jia.calibration_shared is True
    assert bing.calibration_shared is True
    assert yi.calibration_shared is False
    assert any(run.member == 3 for run in jia.shared_with)
    assert any(run.member == 1 for run in bing.shared_with)
    assert jia.coefficient_fingerprint == bing.coefficient_fingerprint
    assert jia.coefficient_fingerprint != yi.coefficient_fingerprint


def test_one_shot_query_is_scoped_to_the_requested_shard(tmp_path) -> None:
    day_a = str(tmp_path / "day-a.grib2")
    day_b = str(tmp_path / "day-b.grib2")
    factory.build_two_member_shard(day_a, revision=1, order=1, write_sidecar=False)
    factory.build_two_member_shard(
        day_b, revision=1, order=1, ps_values={1: 1111.0, 2: 2222.0}, write_sidecar=False
    )

    reading = query_hybrid_pressure(day_a, member=1, level=5)
    assert reading.valid and reading.pressure == pytest.approx(600.0)
    all_locations = [
        evidence.location
        for evidence in reading.coefficient_evidence.values()
    ] + ([reading.surface_evidence.location] if reading.surface_evidence else [])
    assert all(location.path == os.path.abspath(day_a) for location in all_locations)

    other = query_hybrid_pressure(day_b, member=1, level=5)
    assert other.pressure == pytest.approx(100.0 + 0.5 * 1111.0)


def test_cli_hybrid_pressure_json_and_strict_gaps(tmp_path) -> None:
    shard = str(tmp_path / "cli-members.grib2")
    factory.build_two_member_shard(shard, write_sidecar=False)
    legacy = str(tmp_path / "cli-legacy.grib2")
    factory.build_legacy_shard(legacy)

    runner = CliRunner()
    result = runner.invoke(
        cfgrib_cli,
        ["hybrid-pressure", shard, "--member", "1", "--level", "5", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "ok"
    assert payload["pressure"] == pytest.approx(600.0)
    assert payload["half_level"] == 5
    assert payload["surface_evidence"]["location"]["message_index"] >= 1

    human = runner.invoke(
        cfgrib_cli,
        ["hybrid-pressure", shard, "--member", "乙", "--level", "5"],
    )
    # No sidecar labels in this file; "乙" is not resolvable as a member id -> no-run gap.
    assert human.exit_code == 0
    assert "incomplete" in human.output

    strict = runner.invoke(
        cfgrib_cli,
        ["hybrid-pressure", legacy, "--member", "1", "--level", "5", "--strict"],
    )
    assert strict.exit_code == 2
    assert "missing_level_label" in strict.output

    ok_legacy = runner.invoke(
        cfgrib_cli,
        ["hybrid-pressure", legacy, "--member", "1", "--level", "4", "--date", "20190101", "--json"],
    )
    assert ok_legacy.exit_code == 0, ok_legacy.output
    legacy_payload = json.loads(ok_legacy.output)
    assert legacy_payload["pressure"] == pytest.approx(600.0)


def test_query_all_and_directory_load(tmp_path) -> None:
    shard = str(tmp_path / "members.grib2")
    factory.build_two_member_shard(shard, write_sidecar=False)

    archive = HybridArchive.load(str(tmp_path))
    readings = archive.query_all()
    by_member_level = {(reading.member, reading.level): reading for reading in readings}
    assert (1, 5) in by_member_level and (2, 5) in by_member_level
    assert by_member_level[(1, 5)].pressure == pytest.approx(600.0)
    assert by_member_level[(2, 5)].pressure == pytest.approx(600.0)

    only_jia = archive.query_all(member=1)
    assert [reading.member for reading in only_jia] == [1]

    manifest = archive.manifest()
    assert manifest["evidence_counts"] == {"A": 2, "B": 2, "Ps": 2}
    assert len(manifest["coefficient_tables"]) == 2
    json.dumps(manifest)
