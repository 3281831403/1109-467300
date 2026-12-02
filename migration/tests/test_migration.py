import sys
from decimal import Decimal
from pathlib import Path

import pytest

MIGRATION_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MIGRATION_DIR))

import migrate  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def generated():
    migrate.run(plan=1)
    migrate.run(plan=2)
    return True


@pytest.fixture
def package():
    return migrate.load_package(migrate.SOURCE_DIR)


def _resource(package, name):
    return next(resource for resource in package["resources"]
                if resource["name"] == name)


def _cells(resource):
    rows = migrate.read_rows(resource, migrate.SOURCE_DIR)
    return migrate.classify(resource, rows)


def test_station_a_four_states_are_classified(package):
    cells = _cells(_resource(package, "station-a"))
    states = {cell.state for cell in cells}
    assert states == {
        "measured", "missing:placeholder", "missing:sentinel", "absent"}
    real_zero, missing_zero = cells[0], cells[1]
    assert real_zero.raw == "0" and real_zero.state == "measured"
    assert missing_zero.raw == "0" and missing_zero.state == "missing:sentinel"


def test_station_b_states_include_instrument_status(package):
    cells = _cells(_resource(package, "station-b"))
    assert cells[1].raw == "-0.00"
    assert cells[1].state == "instrument-status"
    assert cells[0].state == "measured"  # literal 0.00 stays measured


def test_canonical_values_use_station_scale_and_rounding(package):
    resource = _resource(package, "station-a")
    cells = _cells(resource)
    migrate.build_canonical(resource, cells, migrate.RECEIVER_SCALE)
    measured = [cell for cell in cells if cell.state == "measured"]
    assert [cell.canonical for cell in measured] == [
        "0.00", "1.50", "1.20", "1.70"]  # points * 0.1, half-up
    assert all(cell.canonical is None
               for cell in cells if cell.state != "measured")


def test_forced_single_decimal_column_names_concrete_collisions(package):
    resource = _resource(package, "station-a")
    cells = _cells(resource)
    migrate.build_canonical(resource, cells, migrate.RECEIVER_SCALE)
    buckets = migrate.forced_decimal_projection(resource, cells)
    # real 0 (row 2) and the missing 0 sentinel (row 3) both become 0.00
    assert {entry["row"] for entry in buckets["0.00"]} == {2, 3}
    # NA placeholder (row 4) and absent cell (row 5) both become null
    assert {entry["row"] for entry in buckets["<null>"]} == {4, 5}


def test_signed_zero_collision_on_station_b(package):
    cells = _cells(_resource(package, "station-b"))
    collisions = migrate.signed_zero_collisions(cells)
    assert {(entry["row"], entry["raw"]) for entry in collisions} == {
        (2, "0.00"), (3, "-0.00")}


def test_domain_check_is_exhaustive_not_sampled(package):
    station_a = _resource(package, "station-a")
    result = migrate.domain_collision_check(
        station_a, migrate.RECEIVER_SCALE)
    assert result["checked"] is True
    assert result["domain_size"] == 1000  # whole 0..999 domain enumerated
    assert result["collision_count"] == 0
    # scale 0 (integer yuan position) genuinely folds distinct points
    coarse = migrate.domain_collision_check(station_a, 0)
    assert coarse["collision_count"] > 0
    station_b = _resource(package, "station-b")
    result_b = migrate.domain_collision_check(
        station_b, migrate.RECEIVER_SCALE)
    assert result_b["domain_size"] == 10000
    assert result_b["collision_count"] == 0


def test_plan1_roundtrip_flags_station_a_ambiguity_only(package):
    report = migrate.run(plan=1)
    station_a = report["roundtrip"]["station-a"]
    failures = [row for row in station_a if not row["roundtrip_ok"]]
    assert {row["row"] for row in failures} == {3, 4}
    assert all("ambiguous" in row["state_recovered"] for row in failures)
    station_b = report["roundtrip"]["station-b"]
    assert all(row["roundtrip_ok"] for row in station_b)


def test_plan2_full_roundtrip_and_schema_route_distinguish_states(package):
    report = migrate.run(plan=2)
    for station in ("station-a", "station-b"):
        assert all(row["roundtrip_ok"]
                   for row in report["roundtrip"][station])

    target_package = migrate.load_package(migrate.PLAN2_DIR)
    target_a = _resource(target_package, "station-a")
    typed = migrate.read_through_schema(target_a, migrate.PLAN2_DIR)
    # absent cell parses to None, never to the NA string or 0
    assert typed[3]["reading"] is None and typed[3]["reading_raw"] is None
    # NA placeholder stays its literal token
    assert typed[2]["reading"] is None and typed[2]["reading_raw"] == "NA"
    # missing 0 sentinel stays literal 0 while the decimal column stays empty
    assert typed[1]["reading"] is None and typed[1]["reading_raw"] == "0"
    # measured 0 is a real Decimal
    assert typed[0]["reading"] == Decimal("0.00")
    assert isinstance(typed[0]["reading"], Decimal)

    target_b = _resource(target_package, "station-b")
    typed_b = migrate.read_through_schema(target_b, migrate.PLAN2_DIR)
    assert typed_b[1]["reading_raw"] == "-0.00"
    assert typed_b[1]["reading"] is None
    assert typed_b[0]["reading"] == Decimal("0.00")


def test_aux_log_is_held_back_with_original_caliber(package):
    report = migrate.run(plan=2)
    held = {entry["resource"]: entry for entry in report["held_back"]}
    assert "aux-log" in held
    assert held["aux-log"]["legacy_path"] == "data/aux-log.csv"
    assert held["aux-log"]["legacy_declaration"]["id"] == "DS-C-reading"
    target_package = migrate.load_package(migrate.PLAN2_DIR)
    target_names = {resource["name"]
                    for resource in target_package["resources"]}
    assert "aux-log" not in target_names


def test_every_target_field_traces_to_declaration_and_version():
    target_package = migrate.load_package(migrate.PLAN2_DIR)
    for resource in target_package["resources"]:
        for field_meta in resource["schema"]["fields"]:
            lineage = field_meta["x-lineage"]
            assert lineage["declaration_id"]
            assert lineage["declaration_version"]
            assert lineage["effective_from"]
            assert lineage["source_ref"].startswith("ckan://")


def test_legacy_field_names_are_kept():
    target_package = migrate.load_package(migrate.PLAN2_DIR)
    for resource in target_package["resources"]:
        names = {field_meta["name"]
                 for field_meta in resource["schema"]["fields"]}
        assert "reading" in names and "qflag" in names


def test_ci_gate_rejects_sample_only_approval():
    from ci_gate import sample_only_check
    warnings = sample_only_check()
    assert warnings  # the two-row sample demonstrably misses states
    assert any("station-a" in warning for warning in warnings)


def test_recommended_package_uses_minimum_columns():
    recommended = migrate.build_recommended()
    by_name = {resource["name"]: resource
               for resource in recommended["resources"]}
    a_names = {field_meta["name"]
               for field_meta in by_name["station-a"]["schema"]["fields"]}
    b_names = {field_meta["name"]
               for field_meta in by_name["station-b"]["schema"]["fields"]}
    assert "reading_raw" in a_names  # required to disambiguate station A
    assert "reading_raw" not in b_names  # no extra column when reversible
    assert recommended["x-selected-plans"] == {
        "station-a": "P2", "station-b": "P1"}
    assert {hold["resource"] for hold in recommended["x-holdback"]} == {
        "aux-log"}
    # every field in the recommended package still carries full lineage
    for resource in recommended["resources"]:
        for field_meta in resource["schema"]["fields"]:
            assert field_meta["x-lineage"]["declaration_version"]
