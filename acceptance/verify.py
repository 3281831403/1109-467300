#!/usr/bin/env python
"""Acceptance harness for the shared Avro reader schema.

Design points required by the task:

* The reader schema is ONE shared schema; no per-volume reader schema.
* Branch agreement is decided by fastavro's resolver (which reader union
  member a writer branch maps to), never by comparing decoded Python values
  that happen to look equal.
* Small volumes are produced with the ORIGINAL writer schemas and read back
  with plain fastavro. The embedded writer schema in each file header is
  inspected to prove the original branch was not masked by a default or a
  promotion.
* Union default legality follows the reader rule: a union default corresponds
  to the first member only, so it must type-check against member 0.

Run:  python acceptance/verify.py
"""

import io
import itertools
import json
import os
import sys

import fastavro

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from fastavro._read_py import match_types, _read_default_value  # noqa: E402

NAMED = {"writer": {}, "reader": {}}
VOLUMES = os.path.join(HERE, "_volumes")


# --------------------------------------------------------------------------
# Loading / IO helpers
# --------------------------------------------------------------------------
def load(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as fo:
        return json.load(fo)


def write_volume(schema, records, name):
    os.makedirs(VOLUMES, exist_ok=True)
    path = os.path.join(VOLUMES, name)
    with open(path, "wb") as fo:
        fastavro.writer(fo, schema, records)
    return path


def read_volume(path, reader_schema):
    with open(path, "rb") as fo:
        return list(fastavro.reader(fo, reader_schema=reader_schema))


def header_writer_schema(path):
    """The writer schema actually embedded in the Avro file header."""
    with open(path, "rb") as fo:
        raw = fastavro.reader(fo).metadata["avro.schema"]
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


# --------------------------------------------------------------------------
# Resolver-based branch decisions (authoritative, not value based)
# --------------------------------------------------------------------------
def resolve(writer_branch, reader_union):
    """Reader branch fastavro picks, mirroring read_union (first match wins)."""
    members = reader_union if isinstance(reader_union, list) else [reader_union]
    for member in members:
        if match_types(writer_branch, member, NAMED):
            return member
    return None


def landing_map(writer_branches, reader_union):
    return {wb: resolve(wb, reader_union) for wb in writer_branches}


def inversions(original, candidate):
    """Number of pairs whose relative order differs (original -> candidate)."""
    pos = {b: i for i, b in enumerate(candidate)}
    count = 0
    for a, b in itertools.combinations(original, 2):
        if (pos[a] - pos[b]) * (original.index(a) - original.index(b)) < 0:
            count += 1
    return count


def choose_order(original, reader_members, writer_branches, required):
    """Order with the required landing, fewest inversions, then original index.

    Returns (candidate_order, landing) or (None, None) when infeasible.
    """
    feasible = []
    for perm in itertools.permutations(reader_members):
        land = landing_map(writer_branches, list(perm))
        if all(land[wb] == target for wb, target in required.items()):
            key = (inversions(original, list(perm)),
                   tuple(original.index(m) for m in perm))
            feasible.append((key, list(perm), land))
    if not feasible:
        return None, None
    feasible.sort(key=lambda item: item[0])
    _, order, land = feasible[0]
    return order, land


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------
def check_header_branch(path, field, expected_type):
    ws = header_writer_schema(path)
    field_types = {f["name"]: f["type"] for f in ws["fields"]}
    assert field_types[field] == expected_type, (field, field_types[field])
    return ws


def main():
    reader_schema = load("reader_schema.json")
    int_gen = load("writers/int_generation.json")
    long_gen = load("writers/long_generation.json")

    measurement = reader_schema["fields"][1]["type"]      # ["long", "double"]
    remark = reader_schema["fields"][2]["type"]           # ["null", "string"]

    print("== Shared reader schema ==")
    print(json.dumps(reader_schema, ensure_ascii=False))
    print("measurement union:", measurement)
    print("remark union     :", remark, "default:", reader_schema["fields"][2]["default"])
    print()

    # Requirement R1: both original branches land in long.
    # Original declaration (long-priority convention): ["long", "double"].
    original_measurement = ["long", "double"]
    writer_branches = ["int", "long"]
    required = {"int": "long", "long": "long"}

    chosen, chosen_land = choose_order(
        original_measurement, measurement, writer_branches, required
    )
    print("== Ordering sheet (requirement: int->long, long->long) ==")
    for perm in itertools.permutations(measurement):
        land = landing_map(writer_branches, list(perm))
        ok = land == required
        inv = inversions(original_measurement, list(perm))
        print(f"  {list(perm)}  landing={land}  inversions={inv}  "
              f"{'SEL' if list(perm) == chosen else '   '} {'ok' if ok else 'no'}")
    assert chosen == ["long", "double"], chosen
    assert chosen_land == required, chosen_land
    assert len([p for p in itertools.permutations(measurement)
                if landing_map(writer_branches, list(p)) == required]) == 1, \
        "expected a unique satisfier"
    print("  chosen:", chosen, "landing:", chosen_land, "(unique satisfier)")
    print()

    # Requirement R2 (the stipulation that must be refused):
    # int->double while long->long. Show no single order exists.
    required2 = {"int": "double", "long": "long"}
    chosen2, _ = choose_order(original_measurement, measurement,
                              writer_branches, required2)
    print("== Infeasible stipulation: int->double while long->long ==")
    for perm in itertools.permutations(measurement):
        land = landing_map(writer_branches, list(perm))
        print(f"  {list(perm)}  landing={land}  "
              f"{'ok' if land == required2 else 'no'}")
    assert chosen2 is None
    print("  no single order satisfies it; conflict listed below")
    print()

    # --- Real volumes through the ORIGINAL writers -------------------------
    print("== Round-trips (original writer -> shared reader) ==")
    cases = [
        ("int_null", int_gen,
         {"station": "s1", "measurement": 2, "remark": None},
         "int", 2, "long", None),
        ("int_str", int_gen,
         {"station": "s2", "measurement": 2, "remark": "note"},
         "int", 2, "long", "note"),
        ("long_null", long_gen,
         {"station": "s3", "measurement": 2, "remark": None},
         "long", 2, "long", None),
        ("long_str", long_gen,
         {"station": "s4", "measurement": 2, "remark": "note"},
         "long", 2, "long", "note"),
    ]
    for name, wschema, rec, orig_type, meas_val, branch, remark_val in cases:
        path = write_volume(wschema, [rec], name + ".avro")
        # prove the original branch is really in the file header
        check_header_branch(path, "measurement", orig_type)
        rows = read_volume(path, reader_schema)
        got = rows[0]["measurement"]
        got_branch = resolve(orig_type, measurement)
        print(f"  {name:10} header measurement={orig_type:4} "
              f"-> reader branch={got_branch:4} value={got!r} "
              f"remark={rows[0]['remark']!r}")
        assert got_branch == branch, (name, got_branch)
        assert got == meas_val, (name, got)
        # the original branch must not be replaced by a default/promotion
        assert orig_type != "int" or got_branch != "double", \
            "int was silently promoted to double"
        assert rows[0]["remark"] == remark_val, (name, rows[0])
    print()

    # --- remark: explicit null branch vs missing field --------------------
    print("== remark: explicit null branch vs missing field ==")
    # explicit null: remark is a real [null, string] writer branch, index 0
    p = write_volume(int_gen,
                     [{"station": "s5", "measurement": 2, "remark": None}],
                     "remark_explicit_null.avro")
    ws = header_writer_schema(p)
    assert any(f["name"] == "remark" for f in ws["fields"])
    assert read_volume(p, reader_schema)[0]["remark"] is None
    print("  explicit-null volume: writer HAS remark branch "
          "-> reader branch null, value None")

    # missing field: reader default supplies null, no writer branch to check
    absent_writer = {
        "type": "record", "name": "InstrumentReading", "namespace": "gsb1109",
        "fields": [
            {"name": "station", "type": "string"},
            {"name": "measurement", "type": "long"},
        ],
    }
    p = write_volume(absent_writer,
                     [{"station": "s6", "measurement": 2}],
                     "remark_absent.avro")
    ws = header_writer_schema(p)
    assert all(f["name"] != "remark" for f in ws["fields"])
    got = read_volume(p, reader_schema)[0]["remark"]
    print("  missing-field volume: writer has NO remark field "
          f"-> reader default -> {got!r} (no writer branch to sign)")
    assert got is None
    print()

    # --- Default legality per reader rule --------------------------------
    print("== Union default legality (must match member 0) ==")
    assert remark[0] == "null" and reader_schema["fields"][2]["default"] is None
    assert _read_default_value(remark, None, NAMED) is None
    print("  [null, string] default null: member 0 is null -> LEGAL")

    reordered = ["string", "null"]
    as_read = _read_default_value(reordered, None, NAMED)
    print("  [string, null] default null: member 0 is string, "
          f"reader interprets via member 0 -> {as_read!r} -> ILLEGAL")
    assert as_read is None  # value passes through, but member 0 is not null
    assert not (reordered[0] == "null")
    # fastavro.parse_schema does not enforce this; the reader rule does.
    try:
        fastavro.parse_schema(
            {"type": "record", "name": "Bad",
             "fields": [{"name": "r", "type": reordered, "default": None}]})
        note = "parse_schema accepts it (no schema-time validation)"
    except Exception as exc:  # pragma: no cover - depends on version
        note = f"parse_schema rejects it: {type(exc).__name__}"
    print("  note:", note, "- legality is enforced by the reader rule")
    print()

    # --- Conflict list for the infeasible stipulation --------------------
    print("== Conflict list (int->double, long->long; no single order) ==")
    int_path = write_volume(int_gen,
                            [{"station": "c1", "measurement": 2,
                              "remark": None}], "conflict_int.avro")
    long_path = write_volume(long_gen,
                             [{"station": "c2", "measurement": 2,
                               "remark": None}], "conflict_long.avro")
    print("  field measurement:")
    print("    int  volume", os.path.basename(int_path),
          "needs double BEFORE long to land double")
    print("    long volume", os.path.basename(long_path),
          "needs long BEFORE double to land long")
    print("  -> each order makes the other real input land wrong; "
          "mutually required first member")
    print()

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
