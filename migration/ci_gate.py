"""CI gate for the readings migration.

Exit code is zero only when every converted resource is fully reversible on
the exhaustive declared domain AND every row round-trips through the target
schema. A two-row sample check is run deliberately and must be shown to be
insufficient on its own, so nobody can sign off because the sample is small.
"""

from __future__ import annotations

import sys
from decimal import Decimal

import migrate
from migrate import (
    LINEAGE_DIR, PLAN2_DIR, RECOMMENDED_DIR, SOURCE_DIR, RECEIVER_SCALE,
    build_recommended, classify, domain_collision_check, expected_state,
    load_package, read_rows, read_through_schema, run,
)


def sample_only_check() -> list[str]:
    """The trap: validate only the first two rows, ignore the rest."""
    package = load_package(SOURCE_DIR)
    warnings = []
    for resource in package["resources"]:
        if resource["name"] == "aux-log":
            continue
        rows = read_rows(resource, SOURCE_DIR)[:2]
        cells = classify(resource, rows)
        states = {cell.state for cell in cells}
        if len(states) < 4:
            warnings.append(
                f"{resource['name']}: a 2-row sample only covers "
                f"{sorted(states)}; placeholder, sentinel, status and absent "
                "states are never exercised")
    return warnings


def main() -> int:
    run(plan=1)
    run(plan=2)
    build_recommended()
    failures = []

    package = load_package(SOURCE_DIR)
    convertible = [resource for resource in package["resources"]
                   if resource["name"] != "aux-log"]

    # 1. Exhaustive injectivity over the whole declared domain.
    #    The receiver mandates two decimal places: that scale must be
    #    collision-free. Coarser scales are evidence only, explaining why the
    #    granted decimal position matters; they do not gate the migration.
    for resource in convertible:
        mandated = domain_collision_check(resource, RECEIVER_SCALE)
        if mandated["collision_count"]:
            failures.append(
                f"{resource['name']} receiver scale "
                f"{RECEIVER_SCALE}: "
                f"{mandated['collision_count']} domain collisions")
        for scale in (0, 1):
            coarser = domain_collision_check(resource, scale)
            print(f"  info: {resource['name']} scale {scale} would create "
                  f"{coarser['collision_count']} collisions over "
                  f"{coarser['domain_size']} declared values")

    # 2. Full row-level round-trip through the target schema route (plan 2).
    plan2 = load_package(PLAN2_DIR)
    for target_resource in plan2["resources"]:
        typed_rows = read_through_schema(target_resource, PLAN2_DIR)
        source = next(resource for resource in convertible
                      if resource["name"] == target_resource["name"])
        source_rows = read_rows(source, SOURCE_DIR)
        observed_states = set()
        for line, (typed, source_row) in enumerate(
                zip(typed_rows, source_rows), start=2):
            observed_states.add(expected_state(source, source_row))
            expected_raw = None if source_row["reading"] == "" \
                else source_row["reading"]
            if typed["reading_raw"] != expected_raw:
                failures.append(
                    f"{source['name']} row {line}: raw not reversible "
                    f"({typed['reading_raw']!r} != {expected_raw!r})")
            if typed["reading"] is not None and not isinstance(
                    typed["reading"], Decimal):
                failures.append(
                    f"{source['name']} row {line}: reading is not decimal")
        required = {"measured", "missing:placeholder", "absent"}
        if source["name"] == "station-a":
            required.add("missing:sentinel")
        if source["name"] == "station-b":
            required.add("instrument-status")
        missing_states = required - observed_states
        if missing_states:
            failures.append(
                f"{source['name']}: states never distinguished: "
                f"{sorted(missing_states)}")

    # 3. The unit-ambiguous resource must stay in the legacy package.
    held = {hold["resource"] for hold in plan2["x-holdback"]}
    if "aux-log" not in held:
        failures.append("aux-log must remain held back in the legacy package")

    # 3b. The recommended package picks the minimum columns that stay
    #     reversible: station B no extra column, station A one raw column.
    recommended = build_recommended()
    by_name = {resource["name"]: resource
               for resource in recommended["resources"]}
    b_fields = {field_meta["name"]
                for field_meta in by_name["station-b"]["schema"]["fields"]}
    a_fields = {field_meta["name"]
                for field_meta in by_name["station-a"]["schema"]["fields"]}
    if "reading_raw" in b_fields:
        failures.append("station B must not carry an extra column")
    if "reading_raw" not in a_fields:
        failures.append("station A requires reading_raw to stay reversible")
    for target_resource in recommended["resources"]:
        source = next(resource for resource in convertible
                      if resource["name"] == target_resource["name"])
        typed_rows = read_through_schema(target_resource, RECOMMENDED_DIR)
        source_rows = read_rows(source, SOURCE_DIR)
        factor = Decimal(source["x-station"]["scale_to_receiver"]["factor"])
        for line, (typed, source_row) in enumerate(
                zip(typed_rows, source_rows), start=2):
            if "reading_raw" in typed:
                expected_raw = None if source_row["reading"] == "" \
                    else source_row["reading"]
                if typed["reading_raw"] != expected_raw:
                    failures.append(
                        f"recommended {source['name']} row {line}: "
                        f"{typed['reading_raw']!r} != {expected_raw!r}")
                continue
            # No extra column: measured values must invert exactly, and every
            # non-measured state must still be recoverable from qflag alone.
            state = migrate.expected_state(source, source_row)
            if state == "measured":
                inverted = migrate.decimal_only_inverse(typed["reading"],
                                                         factor)
                if inverted != source_row["reading"]:
                    failures.append(
                        f"recommended {source['name']} row {line}: inverse "
                        f"{inverted!r} != {source_row['reading']!r}")
            elif state == "absent":
                if typed["reading"] is not None or typed["qflag"] is not None:
                    failures.append(
                        f"recommended {source['name']} row {line}: absent "
                        "cell not preserved")
            else:
                if typed["reading"] is not None or not typed["qflag"]:
                    failures.append(
                        f"recommended {source['name']} row {line}: state "
                        f"{state} not carried by qflag")

    # 4. The small sample must demonstrably fail to cover the states.
    sample_warnings = sample_only_check()
    print("sample-only check (must NOT be used as the gate):")
    for warning in sample_warnings:
        print("  -", warning)
    if not sample_warnings:
        failures.append("sample-only check failed to expose its own weakness")

    if failures:
        print("\nCI GATE FAILED:")
        for failure in failures:
            print("  -", failure)
        return 1
    print("\nCI gate passed: exhaustive domain check + full schema "
          "round-trip on plan 2; plan 1 stays documented as lossless only "
          "for station B. Reports in", LINEAGE_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
