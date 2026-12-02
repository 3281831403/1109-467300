"""Legacy readings package -> receiver-format migration workbench.

Stdlib only. Every numeric operation goes through decimal.Decimal so that
scale, fixed decimal places and rounding policies are auditable.

Cell states that must stay distinguishable end to end:
  measured             - a real instrument value
  missing:placeholder  - a declared missing token such as NA
  missing:sentinel     - a numeric token repurposed as explicit missing
                         (station A: literal 0 with qflag=M)
  instrument-status    - a numeric token carrying instrument state
                         (station B: -0.00 with qflag=STATUS)
  absent               - the cell was empty

Two receiver plans are evaluated:
  P1  decimal-only 'reading' + pre-existing qflag, no extra column
  P2  same decimal column + one optional verbatim 'reading_raw' column
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, ROUND_HALF_EVEN, localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE_DIR = ROOT / "sources"
TARGET_DIR = ROOT / "target"
PLAN2_DIR = ROOT / "target-plan2-raw"
RECOMMENDED_DIR = ROOT / "target-recommended"
LINEAGE_DIR = ROOT / "lineage"

# Plan 1 needs no extra column and is preferred whenever it is fully
# reversible. Station B qualifies; station A needs the verbatim column because
# its NA placeholder and missing-0 sentinel share qflag=M.
RECOMMENDED_PLAN = {
    "station-a": 2,
    "station-b": 1,
}

RECEIVER_SCALE = 2
ROUNDING = {
    "ROUND_HALF_UP": ROUND_HALF_UP,
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
}


@dataclass
class Cell:
    row_number: int
    raw: str
    state: str
    canonical: str | None = None  # receiver decimal text, None when not emitted
    note: str = ""


def load_package(package_dir: Path) -> dict:
    with (package_dir / "datapackage.json").open(encoding="utf-8") as handle:
        return json.load(handle)


def read_rows(resource: dict, package_dir: Path) -> list[dict]:
    with (package_dir / resource["path"]).open(
            encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _sentinel_match(station: dict, row: dict, raw: str) -> dict | None:
    for sentinel in station.get("sentinels", []):
        if sentinel["token"] != raw:
            continue
        if all(row.get(key) == value
               for key, value in sentinel.get("when", {}).items()):
            return sentinel
    return None


def expected_state(resource: dict, source_row: dict) -> str:
    raw = source_row["reading"]
    station = resource["x-station"]
    if raw == "":
        return "absent"
    if raw in station["missing_tokens"]:
        return "missing:placeholder"
    sentinel = _sentinel_match(station, source_row, raw)
    if sentinel:
        return ("instrument-status" if "status" in sentinel["meaning"]
                else "missing:sentinel")
    return "measured"


def classify(resource: dict, rows: list[dict]) -> list[Cell]:
    """Classify every reading cell using the station metadata only."""
    station = resource["x-station"]
    missing_tokens = set(station["missing_tokens"])
    cells: list[Cell] = []
    for offset, row in enumerate(rows, start=2):  # header is line 1
        raw = row["reading"]
        if raw == "":
            cells.append(Cell(offset, raw, "absent"))
            continue
        if raw in missing_tokens:
            cells.append(Cell(offset, raw, "missing:placeholder",
                             note=f"declared missing token {raw!r}"))
            continue
        sentinel = _sentinel_match(station, row, raw)
        if sentinel:
            state = ("instrument-status" if "status" in sentinel["meaning"]
                     else "missing:sentinel")
            cells.append(Cell(offset, raw, state, note=sentinel["meaning"]))
            continue
        cells.append(Cell(offset, raw, "measured"))
    return cells


def quantize(value: Decimal, scale: int, rounding: str) -> Decimal:
    quantum = Decimal(1).scaleb(-scale)
    return value.quantize(quantum, rounding=ROUNDING[rounding])


def build_canonical(resource: dict, cells: list[Cell], scale: int) -> None:
    """Fill receiver decimal text for measured cells only.

    Non-measured cells never occupy the decimal-only column; their state is
    carried by the pre-existing qflag column and, in plan 2, reading_raw.
    """
    station = resource["x-station"]
    factor = Decimal(station["scale_to_receiver"]["factor"])
    rounding = station["rounding"]
    for cell in cells:
        if cell.state != "measured":
            continue
        with localcontext() as context:
            context.prec = 40
            converted = Decimal(cell.raw) * factor
            cell.canonical = str(quantize(converted, scale, rounding))


def target_fields(plan: int) -> list[dict]:
    reading_field = {
        "name": "reading",
        "type": "number",
        "format": "decimal",
        "decimalChar": ".",
        "title": "reading (receiver decimal, yuan, fixed 2 places)",
        "description": (
            "Measured values only, fixed two decimal places. Empty for absent "
            "cells, declared missing placeholders and status/sentinel tokens; "
            "state is carried by qflag and (plan 2) the verbatim reading_raw."),
    }
    fields = [
        {"name": "timestamp", "type": "datetime"},
        reading_field,
    ]
    if plan == 2:
        fields.append({
            "name": "reading_raw",
            "type": "string",
            "constraints": {"required": False},
            "title": "reading (original literal, optional)",
            "description": (
                "Verbatim original token exactly as received, including NA, "
                "the missing 0 sentinel and -0.00. Empty only for absent "
                "cells. Keeps the legacy field semantics recoverable."),
        })
    fields.append({
        "name": "qflag",
        "type": "string",
        "description": "Legacy quality flag retained under its original name: "
                       "OK measured, M explicit missing, STATUS instrument "
                       "state, empty for absent.",
    })
    return fields


def lineage_block(resource: dict, source_field: str, transform: str,
                  plan: int) -> dict:
    declaration = next(
        field_meta["x-declaration"]
        for field_meta in resource["schema"]["fields"]
        if field_meta["name"] == source_field)
    return {
        "source_resource": resource["name"],
        "source_field": source_field,
        "declaration_id": declaration["id"],
        "declaration_version": declaration["version"],
        "effective_from": declaration["effective_from"],
        "source_ref": declaration["source"],
        "transform": transform,
        "plan": f"P{plan}",
    }


def write_target(resource: dict, rows: list[dict], cells: list[Cell],
                 out_dir: Path, plan: int) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "data").mkdir(exist_ok=True)
    station = resource["x-station"]
    transform = (
        f"factor {station['scale_to_receiver']['factor']} "
        f"{station['scale_to_receiver']['from_unit']}->"
        f"{station['scale_to_receiver']['to_unit']}, "
        f"quantize scale {RECEIVER_SCALE} {station['rounding']}")

    out_path = out_dir / "data" / f"{resource['name']}.csv"
    fieldnames = [field_meta["name"] for field_meta in target_fields(plan)]
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row, cell in zip(rows, cells):
            out_row = {
                "timestamp": row["timestamp"],
                "reading": cell.canonical if cell.state == "measured" else "",
                "qflag": row.get("qflag", ""),
            }
            if plan == 2:
                out_row["reading_raw"] = "" if cell.state == "absent" \
                    else cell.raw
            writer.writerow(out_row)

    schema_fields = []
    for field_meta in target_fields(plan):
        schema_field = dict(field_meta)
        if schema_field["name"] == "reading":
            schema_field["x-lineage"] = lineage_block(
                resource, "reading", transform, plan)
        elif schema_field["name"] == "reading_raw":
            schema_field["x-lineage"] = lineage_block(
                resource, "reading", "verbatim original literal", plan)
        elif schema_field["name"] == "qflag":
            schema_field["x-lineage"] = lineage_block(
                resource, "qflag", "carried verbatim", plan)
        else:
            schema_field["x-lineage"] = lineage_block(
                resource, schema_field["name"], "carried verbatim", plan)
        schema_fields.append(schema_field)

    return {
        "name": resource["name"],
        "title": resource["title"],
        "path": f"data/{resource['name']}.csv",
        "format": "csv",
        "schema": {"fields": schema_fields, "missingValues": [""]},
        "x-station": station,
        "x-lineage": {
            "source_package": "readings-legacy-v1",
            "source_resource": resource["name"],
            "declarations": [
                lineage_block(resource, field_meta["name"],
                              "carried verbatim", plan)
                for field_meta in resource["schema"]["fields"]
                if field_meta["name"] in ("timestamp", "qflag")
            ] + [lineage_block(resource, "reading", transform, plan)],
        },
    }


def _distinct_origins(origins: list[dict]) -> bool:
    signatures = {(origin["raw"], origin["state"]) for origin in origins}
    return len(signatures) > 1


def collision_buckets(cells: list[Cell]) -> dict[str, list[dict]]:
    """Origins that a decimal-only, no-side-column receiver would merge."""
    buckets: dict[str, list[dict]] = {}
    for cell in cells:
        key = cell.canonical if cell.canonical is not None else "<empty>"
        buckets.setdefault(key, []).append({
            "row": cell.row_number,
            "raw": cell.raw,
            "state": cell.state,
        })
    return {key: origins for key, origins in buckets.items()
            if _distinct_origins(origins)}


def forced_decimal_projection(resource: dict, cells: list[Cell]) -> dict:
    """Simulate a receiver that accepts ONLY the single decimal column.

    Every numeric token (including the missing 0 sentinel and the -0.00
    status) is forced through the same scale/rounding projection; missing
    placeholders and absent cells collapse to null. Returns the concrete
    rows that would become indistinguishable receiver values.
    """
    station = resource["x-station"]
    factor = Decimal(station["scale_to_receiver"]["factor"])
    rounding = station["rounding"]
    buckets: dict[str, list[dict]] = {}
    for cell in cells:
        if cell.state in ("absent", "missing:placeholder"):
            key = "<null>"
        else:
            # Unary plus normalizes signed zero: a numeric decimal column
            # cannot preserve -0.00 as distinct from 0.00.
            projected = +quantize(Decimal(cell.raw) * factor,
                                  RECEIVER_SCALE, rounding)
            key = str(projected)
        buckets.setdefault(key, []).append({
            "row": cell.row_number, "raw": cell.raw, "state": cell.state})
    return {key: origins for key, origins in buckets.items()
            if _distinct_origins(origins)}


def signed_zero_collisions(cells: list[Cell]) -> list[dict]:
    """Decimal parsers normalize -0.00 and 0.00 to the same number."""
    zeroish = [cell for cell in cells
               if cell.state in ("measured", "instrument-status")
               and Decimal(cell.raw) == 0]
    if len({cell.raw for cell in zeroish}) <= 1:
        return []
    return [{
        "row": cell.row_number,
        "raw": cell.raw,
        "state": cell.state,
        "numeric_value": "0",
    } for cell in zeroish]


def what_if_scale(resource: dict, cells: list[Cell], scales: list[int]
                  ) -> dict[str, dict[str, list[dict]]]:
    station = resource["x-station"]
    factor = Decimal(station["scale_to_receiver"]["factor"])
    rounding = station["rounding"]
    report = {}
    for scale in scales:
        buckets: dict[str, list[dict]] = {}
        for cell in cells:
            if cell.state != "measured":
                continue
            converted = Decimal(cell.raw) * factor
            key = str(quantize(converted, scale, rounding))
            buckets.setdefault(key, []).append({
                "row": cell.row_number, "raw": cell.raw,
                "state": cell.state})
        report[str(scale)] = {
            key: origins for key, origins in buckets.items()
            if _distinct_origins(origins)}
    return report


def domain_collision_check(resource: dict, scale: int) -> dict:
    """Exhaustive injectivity check over the declared value domain.

    CI must not sign off because the two-row sample happens to be clean: the
    whole declared domain is enumerated, not sampled.
    """
    station = resource["x-station"]
    factor = Decimal(station["scale_to_receiver"]["factor"])
    rounding = station["rounding"]
    domain = station.get("domain")
    if not domain:
        return {"checked": False, "reason": "no domain declared"}
    if domain["type"] == "integer-points":
        values = [Decimal(value) for value in
                  range(domain["min"], domain["max"] + 1)]
    elif domain["type"] == "fixed-decimals":
        step = Decimal(1).scaleb(-domain["places"])
        values = []
        value = Decimal(domain["min"])
        ceiling = Decimal(domain["max"])
        while value <= ceiling:
            values.append(value)
            value += step
    else:
        return {"checked": False,
                "reason": f"unknown domain {domain['type']}"}

    seen: dict[str, str] = {}
    collisions = []
    for value in values:
        key = str(quantize(value * factor, scale, rounding))
        if key in seen and seen[key] != str(value):
            collisions.append({"first": seen[key], "second": str(value),
                               "receiver_value": key})
        else:
            seen.setdefault(key, str(value))
    return {
        "checked": True,
        "scale": scale,
        "domain_size": len(values),
        "collision_count": len(collisions),
        "first_collisions": collisions[:10],
    }


def _inverse_measured(text: str, factor: Decimal) -> str:
    value = Decimal(text) / factor
    if factor == 1:
        return str(value)
    return str(int(value))  # integer-points station


def decimal_only_inverse(value: Decimal | None, factor: Decimal) -> str | None:
    """Invert the receiver decimal back to the original measured literal."""
    if value is None:
        return None
    if factor == 1:
        return str(value)
    return str(int(value / factor))


def _sentinel_token(station: dict, keyword: str) -> str:
    return next(sentinel["token"] for sentinel in station["sentinels"]
                if keyword in sentinel["meaning"])


def roundtrip(resource: dict, target_resource: dict, package_dir: Path,
              plan: int) -> list[dict]:
    """Read target rows back through the target schema route and reconstruct."""
    target_rows = read_rows(target_resource, package_dir)
    source_rows = read_rows(resource, SOURCE_DIR)
    station = resource["x-station"]
    factor = Decimal(station["scale_to_receiver"]["factor"])
    report = []
    for line, (target_row, source_row) in enumerate(
            zip(target_rows, source_rows), start=2):
        expected = expected_state(resource, source_row)
        ambiguity = ""
        if plan == 2:
            raw_text = target_row["reading_raw"]
            if raw_text == "":
                reconstructed, state = "", "absent"
            elif raw_text in station["missing_tokens"]:
                reconstructed, state = raw_text, "missing:placeholder"
            else:
                sentinel = _sentinel_match(station, target_row, raw_text)
                if sentinel:
                    state = ("instrument-status"
                             if "status" in sentinel["meaning"]
                             else "missing:sentinel")
                else:
                    state = "measured"
                reconstructed = raw_text
        else:
            if target_row["reading"]:
                state = "measured"
                reconstructed = _inverse_measured(target_row["reading"], factor)
            elif target_row["qflag"] == "STATUS":
                state = "instrument-status"
                reconstructed = _sentinel_token(station, "status")
            elif target_row["qflag"] == "M":
                missing_sentinel = next(
                    (sentinel for sentinel in station.get("sentinels", [])
                     if "missing" in sentinel["meaning"]), None)
                if missing_sentinel is None:
                    # Station B: qflag=M only ever denotes the NA placeholder
                    state = "missing:placeholder"
                    reconstructed = station["missing_tokens"][0]
                else:
                    state = "ambiguous:placeholder-or-sentinel"
                    ambiguity = (
                        "qflag=M with an empty decimal column cannot tell the "
                        "NA placeholder from the 0 missing sentinel; plan 1 is "
                        "not lossless here")
                    reconstructed = missing_sentinel["token"]
            else:
                state, reconstructed = "absent", ""
        report.append({
            "row": line,
            "source_raw": source_row["reading"],
            "source_qflag": source_row.get("qflag", ""),
            "target_decimal": target_row["reading"],
            "state_recovered": state,
            "state_expected": expected,
            "reconstructed_raw": reconstructed,
            "ambiguity": ambiguity,
            "roundtrip_ok": (
                reconstructed == source_row["reading"]
                and state == expected and not ambiguity),
        })
    return report


def read_through_schema(resource: dict, package_dir: Path) -> list[dict]:
    """Parse target CSV through the target schema declaration itself.

    This is the 'existing schema route': missingValues are applied exactly as
    the descriptor declares, number cells come back as Decimal, everything
    else as string. Returns typed rows so tests can prove numeric values,
    absence, placeholders and original states stay distinguishable.
    """
    rows = read_rows(resource, package_dir)
    missing = set(resource["schema"].get("missingValues", []))
    typed_rows = []
    for row in rows:
        typed = {}
        for field_meta in resource["schema"]["fields"]:
            text = row.get(field_meta["name"], "")
            if text == "" or text in missing:
                typed[field_meta["name"]] = None
            elif field_meta.get("type") == "number":
                typed[field_meta["name"]] = Decimal(text)
            else:
                typed[field_meta["name"]] = text
        typed_rows.append(typed)
    return typed_rows


def hold_back(resource: dict) -> dict:
    return {
        "resource": resource["name"],
        "held_back": True,
        "reason": (
            "Field 'reading' is optional and was populated in multiple units "
            "(point, yuan) on identically named physical columns; no single "
            "decimal conversion preserves every valid original value."),
        "legacy_path": resource["path"],
        "legacy_declaration": next(
            field_meta["x-declaration"]
            for field_meta in resource["schema"]["fields"]
            if field_meta["name"] == "reading"),
    }


def run(plan: int = 1) -> dict:
    package = load_package(SOURCE_DIR)
    out_dir = TARGET_DIR if plan == 1 else PLAN2_DIR
    target_resources = []
    collision_report = {}
    domain_report = {}
    roundtrip_report = {}
    held_back = []

    for resource in package["resources"]:
        rows = read_rows(resource, SOURCE_DIR)
        if resource["name"] == "aux-log":
            held_back.append(hold_back(resource))
            continue
        cells = classify(resource, rows)
        build_canonical(resource, cells, RECEIVER_SCALE)
        target_resource = write_target(resource, rows, cells, out_dir, plan)
        target_resources.append(target_resource)

        collision_report[resource["name"]] = {
            "receiver_scale": RECEIVER_SCALE,
            "decimal_only_buckets": collision_buckets(cells),
            "forced_single_decimal_column": forced_decimal_projection(
                resource, cells),
            "signed_zero": signed_zero_collisions(cells),
            "what_if_scales": what_if_scale(resource, cells, [0, 1, 2]),
        }
        domain_report[resource["name"]] = {
            "scale_2": domain_collision_check(resource, RECEIVER_SCALE),
            "by_scale": {
                str(scale): domain_collision_check(resource, scale)
                for scale in (0, 1, 2)},
        }
        roundtrip_report[resource["name"]] = roundtrip(
            resource, target_resource, out_dir, plan)

    target_package = {
        "name": "readings-receiver",
        "profile": "tabular-data-package",
        "version": "2026.12.0",
        "description": (
            "Receiver format. Decimal-only 'reading' column (measured values, "
            "fixed two decimals); the pre-existing qflag keeps state and "
            "plan 2 adds one optional verbatim reading_raw. Resources that "
            "cannot be converted losslessly stay in the legacy package, see "
            "x-holdback."),
        "resources": target_resources,
        "x-holdback": held_back,
        "x-source-package": package["name"] + "@" + package["version"],
    }
    with (out_dir / "datapackage.json").open(
            "w", encoding="utf-8") as handle:
        json.dump(target_package, handle, indent=2, ensure_ascii=False)

    LINEAGE_DIR.mkdir(exist_ok=True)
    reports = {
        "plan": plan,
        "collisions": collision_report,
        "domain_check": domain_report,
        "roundtrip": roundtrip_report,
        "held_back": held_back,
    }
    with (LINEAGE_DIR / f"migration-report-plan{plan}.json").open(
            "w", encoding="utf-8") as handle:
        json.dump(reports, handle, indent=2, ensure_ascii=False)
    return reports


def build_recommended() -> dict:
    """Per-resource preferred plan: no extra column unless required."""
    package = load_package(SOURCE_DIR)
    RECOMMENDED_DIR.mkdir(parents=True, exist_ok=True)
    (RECOMMENDED_DIR / "data").mkdir(exist_ok=True)
    target_resources = []
    chosen = {}
    held_back = []
    for resource in package["resources"]:
        rows = read_rows(resource, SOURCE_DIR)
        if resource["name"] == "aux-log":
            held_back.append(hold_back(resource))
            continue
        plan = RECOMMENDED_PLAN[resource["name"]]
        cells = classify(resource, rows)
        build_canonical(resource, cells, RECEIVER_SCALE)
        target_resource = write_target(
            resource, rows, cells, RECOMMENDED_DIR, plan)
        target_resource["x-selected-plan"] = f"P{plan}"
        target_resource["x-selection-reason"] = (
            "no extra column needed: fully reversible via qflag"
            if plan == 1 else
            "verbatim reading_raw required to separate the NA placeholder "
            "from the missing-0 sentinel that share qflag=M")
        target_resources.append(target_resource)
        chosen[resource["name"]] = f"P{plan}"

    recommended = {
        "name": "readings-receiver",
        "profile": "tabular-data-package",
        "version": "2026.12.0",
        "description": (
            "Recommended receiver package. The decimal-only 'reading' column "
            "is mandatory; station B needs no extra column, station A adds the "
            "single optional reading_raw because it is the minimum change that "
            "keeps every original value reversible. aux-log stays legacy."),
        "resources": target_resources,
        "x-holdback": held_back,
        "x-source-package": package["name"] + "@" + package["version"],
        "x-selected-plans": chosen,
    }
    with (RECOMMENDED_DIR / "datapackage.json").open(
            "w", encoding="utf-8") as handle:
        json.dump(recommended, handle, indent=2, ensure_ascii=False)
    return recommended


def write_field_lineage(package: dict) -> None:
    LINEAGE_DIR.mkdir(exist_ok=True)
    out_path = LINEAGE_DIR / "field-lineage.csv"
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "target_resource", "target_field", "source_resource",
            "source_field", "declaration_id", "declaration_version",
            "effective_from", "source_ref", "transform"])
        for resource in package["resources"]:
            for field_meta in resource["schema"]["fields"]:
                lineage = field_meta["x-lineage"]
                writer.writerow([
                    resource["name"], field_meta["name"],
                    lineage["source_resource"], lineage["source_field"],
                    lineage["declaration_id"],
                    lineage["declaration_version"],
                    lineage["effective_from"], lineage["source_ref"],
                    lineage["transform"]])


if __name__ == "__main__":
    run(plan=1)
    run(plan=2)
    recommended = build_recommended()
    write_field_lineage(recommended)
    print("migration plans written to", TARGET_DIR, ",", PLAN2_DIR,
          "and recommended", RECOMMENDED_DIR)
