#!/usr/bin/env python3
"""Independent ordinary-XML acceptance checker for the reading-table merge.

This script builds the finished KML products from the shipped fixtures through
:mod:`simplekml.reading`, then reads them back with :mod:`xml.etree` only and
verifies the contract of the task:

* the single fixed public schema declares the reserved columns in fixed
  name/type/position order;
* every ``schemaUrl`` in the product resolves to a ``<Schema>`` declared in the
  same document and schema ids are unique (the per-file ``#reading`` ids from
  the three teams are never mixed);
* each track's real arrays match its point count and the exact approved
  converted values;
* unapproved source fields (notably 乙's grade text ``"3.5"``) survive only in
  per-source private tables and never occupy a public column;
* the short 乙 array is withheld while other signable fields stay visible;
* the Celsius/Fahrenheit conflict track publishes nothing from either version
  before the replacement ticket, and only the replacement version afterwards,
  with the public declaration unchanged;
* two deliveries with swapped source-file order under the same valid tickets
  produce identical approved public columns (and byte-identical products).

Exit code is 0 when every check passes, 1 otherwise.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from simplekml.reading import (  # noqa: E402
    PublicContract,
    PolicySet,
    load_tickets,
    load_json,
    merge_reading_sources,
)

FIXTURES = ROOT / "fixtures"
SOURCES = FIXTURES / "sources"
OUTPUT = ROOT / "output"

EXPECTED_PUBLIC_FIELDS = [
    ("SimpleField", "load_kg", "float"),
    ("SimpleField", "observer", "string"),
    ("SimpleArrayField", "temp_c", "float"),
]

# feature output placemark id -> expectations in the replacement-ticket product
REPLACEMENT_EXPECTATIONS = {
    "jia__JIA-PT-LOAD": {
        "kind": "Point", "points": 1,
        "public": {"load_kg": ("scalar", 3500.0)},
        "public_absent": ["observer", "temp_c"],
        "private": {"reading_private_jia": {"load": ["3.5"]}},
    },
    "jia__JIA-TRK-TEMP": {
        "kind": "Track", "points": 3,
        "public": {"temp_c": ("array", [20.1, 21.4, 22.0])},
        "public_absent": ["load_kg", "observer"],
        "private": {"reading_private_jia": {"temp": ["20.1", "21.4", "22.0"]}},
    },
    "yi__YI-PT-GRADE": {
        "kind": "Point", "points": 1,
        "public": {"observer": ("scalar", "乙-观测员05")},
        "public_absent": ["load_kg", "temp_c"],
        "private": {"reading_private_yi": {"load": ["3.5"], "observer": ["乙-观测员05"]}},
    },
    "yi__YI-TRK-OK": {
        "kind": "Track", "points": 5,
        "public": {"observer": ("scalar", "乙-观测员07"),
                   "temp_c": ("array", [18.0, 18.6, 19.1, 19.8, 20.3])},
        "public_absent": ["load_kg"],
        "private": {"reading_private_yi": {"load": ["3.5"],
                                            "temp": ["18.0", "18.6", "19.1", "19.8", "20.3"]}},
    },
    "yi__YI-TRK-SHORT": {
        "kind": "Track", "points": 6,
        "public": {"observer": ("scalar", "乙-观测员08")},
        "public_absent": ["load_kg", "temp_c"],
        "private": {"reading_private_yi": {"load": ["3.5"],
                                            "temp": ["17.0", "17.5", "18.0", "18.5", "19.0"]}},
    },
    "bing__BING-PT-LOAD": {
        "kind": "Point", "points": 1,
        "public": {"load_kg": ("scalar", 3500.0), "observer": ("scalar", "丙-观测员03")},
        "public_absent": ["temp_c"],
        "private": {"reading_private_bing": {"load": ["3500"], "observer": ["丙-观测员03"]}},
    },
    "bing__BING-TRK-LOAD": {
        "kind": "Track", "points": 4,
        "public": {"load_kg": ("scalar", 1200.0), "observer": ("scalar", "丙-观测员04")},
        "public_absent": ["temp_c"],
        "private": {"reading_private_bing": {"load": ["1200"], "observer": ["丙-观测员04"]}},
    },
    "ding__DING-TRK-CF": {
        "kind": "Track", "points": 4,
        "public": {"temp_c": ("array", [10.0, 12.5, 14.0, 15.5])},
        "public_absent": ["load_kg", "observer", "temp_f"],
        "private": {"reading_private_ding": {
            "temp_c": ["10.0", "12.5", "14.0", "15.5"],
            "temp_f": ["50.0", "54.0", "57.0", "60.0"],
        }},
    },
}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) and "}" in tag else tag


def norm_url(url: str | None) -> str:
    return (url or "").lstrip("#")


class Product:
    """Minimal ordinary-XML view of a finished KML product."""

    def __init__(self, path: Path):
        self.path = path
        self.text = path.read_text(encoding="utf-8")
        self.root = ET.fromstring(self.text)
        self.schemas: dict[str, dict] = {}
        self.schema_id_duplicates: list[str] = []
        seen: dict[str, int] = {}
        for schema in self.root.iter():
            if local(schema.tag) != "Schema":
                continue
            sid = schema.get("id")
            seen[sid] = seen.get(sid, 0) + 1
            fields = []
            for child in list(schema):
                name = local(child.tag)
                if name in ("SimpleField", "SimpleArrayField"):
                    fields.append((name, child.get("name"), child.get("type")))
            self.schemas[sid] = {"name": schema.get("name"), "fields": fields}
        self.schema_id_duplicates = [sid for sid, count in seen.items() if count > 1]
        self.placemarks: dict[str, dict] = {}
        for pm in self.root.iter():
            if local(pm.tag) != "Placemark":
                continue
            pid = pm.get("id")
            name_el = next((c for c in list(pm) if local(c.tag) == "name"), None)
            name = (name_el.text or "").strip() if name_el is not None and name_el.text else ""
            track = next((e for e in pm.iter() if local(e.tag) == "Track"), None)
            point = next((e for e in pm.iter() if local(e.tag) == "Point"), None)
            coords = []
            kind = "other"
            if track is not None:
                kind = "Track"
                for coord in [c for c in list(track) if local(c.tag) == "coord"]:
                    coords.extend((coord.text or "").split())
            elif point is not None:
                kind = "Point"
                coord_el = next((c for c in list(point) if local(c.tag) == "coordinates"), None)
                if coord_el is not None and coord_el.text:
                    coords = coord_el.text.replace(",", " ").split()
            blocks = []
            for sd in pm.iter():
                if local(sd.tag) != "SchemaData":
                    continue
                simple = {}
                arrays = {}
                for child in list(sd):
                    cname = local(child.tag)
                    if cname == "SimpleData":
                        simple[child.get("name")] = (child.text or "").strip()
                    elif cname == "SimpleArrayData":
                        arrays[child.get("name")] = [
                            (v.text or "").strip() for v in list(child) if local(v.tag) == "value"
                        ]
                blocks.append({"url": norm_url(sd.get("schemaUrl")), "simple": simple, "arrays": arrays})
            self.placemarks[pid or name] = {
                "id": pid, "name": name, "kind": kind, "coord_tokens": coords, "blocks": blocks,
            }
        self.schema_urls = [
            norm_url(sd.get("schemaUrl"))
            for sd in self.root.iter() if local(sd.tag) == "SchemaData"
        ]

    def public_block(self, pid: str) -> dict | None:
        pm = self.placemarks.get(pid)
        if pm is None:
            return None
        for block in pm["blocks"]:
            if block["url"] == "reading_public":
                return block
        return None

    def private_block(self, pid: str, schema_id: str) -> dict | None:
        pm = self.placemarks.get(pid)
        if pm is None:
            return None
        for block in pm["blocks"]:
            if block["url"] == schema_id:
                return block
        return None

    def public_schema_xml(self) -> str:
        match = re.search(r'<Schema[^>]*id="reading_public".*?</Schema>', self.text, re.S)
        return match.group(0) if match else ""


def close_numbers(actual: list[str] | str, expected: Any) -> bool:
    if isinstance(expected, (int, float)):
        return abs(float(actual) - float(expected)) < 1e-9
    if isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        return all(abs(float(a) - float(e)) < 1e-9 for a, e in zip(actual, expected))
    return str(actual) == str(expected)


def run_checks(verbose: bool = True) -> list[str]:
    failures: list[str] = []
    checks_run = 0

    def check(label: str, condition: bool, detail: str = "") -> None:
        nonlocal checks_run
        checks_run += 1
        if verbose:
            print(f"{'PASS' if condition else 'FAIL'}  {label}" + (f"  -- {detail}" if detail and not condition else ""))
        if not condition:
            failures.append(f"{label}: {detail}")

    contract = PublicContract.from_dict(load_json(FIXTURES / "contract.json"))
    policies = PolicySet.load(FIXTURES / "policies.json")
    tickets = load_tickets(FIXTURES / "tickets.json")
    tickets_before = load_tickets(FIXTURES / "tickets_before_replacement.json")

    source_files = sorted(SOURCES.glob("*.kml"))
    reversed_files = list(reversed(source_files))
    OUTPUT.mkdir(parents=True, exist_ok=True)

    product_a_path = OUTPUT / "merged.kml"
    product_b_path = OUTPUT / "merged_swapped.kml"
    conflict_path = OUTPUT / "merged_conflict.kml"
    root_copy = ROOT / "merged.kml"

    outcome_a = merge_reading_sources(
        source_files, contract=contract, tickets=tickets, policies=policies,
        output_path=product_a_path, report_path=OUTPUT / "merged.report.json",
    )
    outcome_b = merge_reading_sources(
        reversed_files, contract=contract, tickets=tickets, policies=policies,
        output_path=product_b_path, report_path=OUTPUT / "merged_swapped.report.json",
    )
    outcome_c = merge_reading_sources(
        source_files, contract=contract, tickets=tickets_before, policies=policies,
        output_path=conflict_path, report_path=OUTPUT / "merged_conflict.report.json",
    )
    root_copy.write_text(product_a_path.read_text(encoding="utf-8"), encoding="utf-8")

    product_a = Product(product_a_path)
    product_b = Product(product_b_path)
    product_c = Product(conflict_path)

    # --- fixed public declaration -----------------------------------------
    pub_schema = product_a.schemas.get("reading_public")
    check("fixed public schema exists with pinned id", pub_schema is not None)
    if pub_schema:
        check("public declaration names/types/order are fixed",
              pub_schema["fields"] == EXPECTED_PUBLIC_FIELDS,
              f"actual={pub_schema['fields']} expected={EXPECTED_PUBLIC_FIELDS}")
    check("exactly one public schema id",
          sum(1 for sid in product_a.schemas if sid == "reading_public") == 1)
    check("schema ids are unique in merged product",
          not product_a.schema_id_duplicates, f"duplicates={product_a.schema_id_duplicates}")

    # --- every schemaUrl resolves inside the same document ------------------
    unresolved = [url for url in product_a.schema_urls if url not in product_a.schemas]
    check("all schemaUrl values resolve to declared schemas", not unresolved, f"unresolved={unresolved}")
    check("all four per-source private schemas declared",
          all(f"reading_private_{sid}" in product_a.schemas for sid in ("jia", "yi", "bing", "ding")),
          f"schemas={sorted(product_a.schemas)}")
    check("naive duplicate id 'reading' is not reused in merged product",
          "reading" not in product_a.schemas and product_a.schema_urls.count("reading") == 0)

    # Source fixtures really do share the file-local #reading name.
    source_reading_ids = {}
    for src in source_files:
        src_product = Product(src)
        source_reading_ids[src.name] = "reading" in src_product.schemas
    check("each incoming source KML declares its own #reading table",
          all(source_reading_ids.values()), str(source_reading_ids))

    # --- feature-by-feature content in the replacement product -------------
    for pid, expectation in REPLACEMENT_EXPECTATIONS.items():
        pm = product_a.placemarks.get(pid)
        check(f"placemark present: {pid}", pm is not None)
        if pm is None:
            continue
        check(f"{pid}: geometry kind {expectation['kind']}", pm["kind"] == expectation["kind"],
              f"actual={pm['kind']}")
        if expectation["kind"] == "Track":
            coord_count = _track_point_count(product_a, pid)
            check(f"{pid}: real point count == {expectation['points']}",
                  coord_count == expectation["points"], f"actual={coord_count}")
        elif expectation["kind"] == "Point":
            check(f"{pid}: Point has one coordinate", len(pm["coord_tokens"]) >= 2,
                  f"tokens={pm['coord_tokens']}")
        pub = product_a.public_block(pid)
        check(f"{pid}: public SchemaData references fixed table",
              pub is not None and any(b["url"] == "reading_public" for b in pm["blocks"]))
        if pub is None:
            continue
        for column, spec in expectation["public"].items():
            kind, expected = spec
            if kind == "scalar":
                actual = pub["simple"].get(column)
                check(f"{pid}: public {column} == {expected!r} (read per float/string declaration)",
                      actual is not None and close_numbers(actual, expected), f"actual={actual!r}")
            else:
                actual = pub["arrays"].get(column)
                check(f"{pid}: public array {column} exact values",
                      actual is not None and close_numbers(actual, expected), f"actual={actual}")
                check(f"{pid}: public array {column} length matches track points",
                      actual is not None and len(actual) == expectation["points"],
                      f"len={len(actual) if actual else None} points={expectation['points']}")
        for absent_column in expectation["public_absent"]:
            leaked = absent_column in pub["simple"] or absent_column in pub["arrays"]
            check(f"{pid}: public column {absent_column} not occupied", not leaked,
                  f"public simple={pub['simple']} arrays={list(pub['arrays'])}")
        for private_id, fields in expectation["private"].items():
            priv = product_a.private_block(pid, private_id)
            check(f"{pid}: private table {private_id} attached", priv is not None)
            if priv is None:
                continue
            for field_name, expected_values in fields.items():
                actual_simple = priv["simple"].get(field_name)
                actual_array = priv["arrays"].get(field_name)
                if actual_array is not None:
                    check(f"{pid}: private source array {field_name} preserved",
                          actual_array == [str(v) for v in expected_values], f"actual={actual_array}")
                else:
                    check(f"{pid}: private source field {field_name} preserved raw",
                          actual_simple == str(expected_values[0]), f"actual={actual_simple!r}")

    # Global alignment invariant: every public array length equals its track points.
    misaligned = []
    for pid, pm in product_a.placemarks.items():
        if pm["kind"] != "Track":
            continue
        point_count = _track_point_count(product_a, pid)
        pub = product_a.public_block(pid)
        if pub:
            for name, values in pub["arrays"].items():
                if len(values) != point_count:
                    misaligned.append((pid, name, len(values), point_count))
    check("every public gx array is aligned to its track points", not misaligned, str(misaligned))

    # Container names / coordinates preserved (no rename-based merge).
    for required_name in ("甲-载荷测点", "甲-温度轨迹", "乙-等级地标", "乙-双轨迹温度组",
                          "丙-千克载荷点", "丙-载荷轨迹", "丁-上游双发温度轨迹"):
        check(f"original container name preserved: {required_name}", required_name in product_a.text)
    for coord_fragment in ("116.4074", "39.9042", "114.3135", "30.6025", "113.2663", "23.1306",
                           "121.4756", "31.2319"):
        check(f"original coordinate preserved: {coord_fragment}", coord_fragment in product_a.text)

    # --- conflict epoch: replacement ticket absent -------------------------
    ding_conflict_pub = product_c.public_block("ding__DING-TRK-CF")
    check("conflict product: DING public block exists (bound to fixed table)", ding_conflict_pub is not None)
    if ding_conflict_pub is not None:
        check("conflict product: DING temp_c withheld from public column (no version forged)",
              "temp_c" not in ding_conflict_pub["arrays"] and "temp_c" not in ding_conflict_pub["simple"],
              f"blocks={ding_conflict_pub}")
    yi_short_conflict = product_c.public_block("yi__YI-TRK-SHORT")
    check("conflict product: short YI track keeps observer but no temp_c",
          yi_short_conflict is not None and yi_short_conflict["simple"].get("observer") == "乙-观测员08"
          and "temp_c" not in yi_short_conflict["arrays"])
    # Other approved content is unchanged between epochs.
    check("conflict product: JIA load conversion still published",
          close_numbers(product_c.public_block("jia__JIA-PT-LOAD")["simple"]["load_kg"], 3500.0))
    check("conflict product: BING load still published",
          close_numbers(product_c.public_block("bing__BING-PT-LOAD")["simple"]["load_kg"], 3500.0))
    check("public declaration identical before/after replacement ticket",
          product_a.public_schema_xml() == product_c.public_schema_xml()
          and product_a.public_schema_xml() != "")

    # --- order swap equivalence under the same valid tickets ----------------
    content_a = outcome_a.result.public_content()
    content_b = outcome_b.result.public_content()
    check("order swap: engine public content maps identical", content_a == content_b,
          f"A={json.dumps(content_a, ensure_ascii=False, sort_keys=True)}\nB={json.dumps(content_b, ensure_ascii=False, sort_keys=True)}")
    xml_content_a = {pid: product_a.public_block(pid) for pid in product_a.placemarks}
    xml_content_b = {pid: product_b.public_block(pid) for pid in product_b.placemarks}
    check("order swap: XML public SchemaData blocks identical per placemark",
          _public_blocks_equal(xml_content_a, xml_content_b))
    check("order swap: fixed public schema XML identical",
          product_a.public_schema_xml() == product_b.public_schema_xml())
    check("order swap: whole merged KML byte-identical",
          product_a.path.read_bytes() == product_b.path.read_bytes(),
          "products differ byte-for-byte despite canonical source ordering")

    # --- CLI entry point smoke (reversed explicit --source order) ----------
    cli_out = OUTPUT / "verify_cli_reversed.kml"
    cmd = [
        sys.executable, str(ROOT / "solve.py"),
        str(SOURCES), str(cli_out),
        "--contract", str(FIXTURES / "contract.json"),
        "--tickets", str(FIXTURES / "tickets.json"),
        "--policies", str(FIXTURES / "policies.json"),
        "--source", str(SOURCES / "team_yi.kml"),
        "--source", str(SOURCES / "team_jia.kml"),
        "--source", str(SOURCES / "team_bing.kml"),
        "--source", str(SOURCES / "team_ding_cf.kml"),
        "--no-report",
    ]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    check("CLI solve.py runs successfully with explicit reversed sources",
          proc.returncode == 0, f"rc={proc.returncode} stderr={proc.stderr[-800:]} stdout={proc.stdout[-400:]}")
    if cli_out.exists():
        cli_product = Product(cli_out)
        cli_ding = cli_product.public_block("ding__DING-TRK-CF")
        check("CLI product: replacement DING temp_c filled",
              cli_ding is not None and close_numbers(cli_ding["arrays"].get("temp_c", []),
                                                    [10.0, 12.5, 14.0, 15.5]),
              f"block={cli_ding}")
        cli_yi_short = cli_product.public_block("yi__YI-TRK-SHORT")
        check("CLI product: short YI array withheld, observer visible",
              cli_yi_short is not None and cli_yi_short["simple"].get("observer") == "乙-观测员08"
              and "temp_c" not in cli_yi_short["arrays"])
        unresolved_cli = [u for u in cli_product.schema_urls if u not in cli_product.schemas]
        check("CLI product: all schemaUrls resolve", not unresolved_cli, str(unresolved_cli))

    if verbose:
        print(f"\n{checks_run} checks run, {len(failures)} failures")
    return failures


def _track_point_count(product: Product, pid: str) -> int:
    pm = product.placemarks[pid]
    # Count gx:coord elements directly under the Track element in the source tree.
    for pm_elem in product.root.iter():
        if local(pm_elem.tag) != "Placemark" or pm_elem.get("id") != pid:
            continue
        track = next((e for e in pm_elem.iter() if local(e.tag) == "Track"), None)
        if track is not None:
            return len([c for c in list(track) if local(c.tag) == "coord"])
        point = next((e for e in pm_elem.iter() if local(e.tag) == "Point"), None)
        if point is not None:
            return 1
    return 0


def _public_blocks_equal(a: dict, b: dict) -> bool:
    if set(a) != set(b):
        return False
    for pid, block_a in a.items():
        block_b = b.get(pid)
        if block_a is None or block_b is None:
            if block_a is not block_b:
                return False
            continue
        if block_a["url"] != block_b["url"]:
            return False
        if block_a["simple"] != block_b["simple"]:
            return False
        if block_a["arrays"] != block_b["arrays"]:
            return False
    return True


def main() -> int:
    print("== reading merge acceptance verification ==")
    failures = run_checks(verbose=True)
    if failures:
        print("\nFAILED CHECKS:")
        for failure in failures:
            print(" -", failure)
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
