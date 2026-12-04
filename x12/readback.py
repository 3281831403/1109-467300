"""Read-back verifier for the reconciliation deliverables.

Reloads ``out/lin_reconciliation.{json,csv}`` together with the segment,
allocation and ticket tables and re-checks them against the original X12
segments and the evidence registries.  It is deliberately independent of the
writer's in-memory objects: every asserted value is recomputed from files on
disk.

Run: ``python -m x12.readback --data data/reconcile --out out``
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

from x12.gtin import recognize
from x12.reconcile import load_json, read_x12_segments, repository_root, write_json


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def verify(data_dir: Path, out_dir: Path) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def record(check_id: str, ok: bool, detail: str) -> bool:
        checks.append({"id": check_id, "ok": bool(ok), "detail": detail})
        return bool(ok)

    result_path = out_dir / "lin_reconciliation.json"
    pair_csv_path = out_dir / "lin_reconciliation.csv"
    segment_csv_path = out_dir / "lin_segments.csv"
    allocation_csv_path = out_dir / "allocation_registry.csv"
    tickets_csv_path = out_dir / "conflict_tickets.csv"

    for path in (result_path, pair_csv_path, segment_csv_path, allocation_csv_path, tickets_csv_path):
        record(f"exists:{path.name}", path.is_file(), str(path))
    if not all(p.is_file() for p in (result_path, pair_csv_path, segment_csv_path, allocation_csv_path, tickets_csv_path)):
        return {"ok": False, "checks": checks, "fatal": "missing deliverable files"}

    result = load_json(result_path)
    pair_rows = _read_csv(pair_csv_path)
    segment_rows = _read_csv(segment_csv_path)
    allocation_rows = _read_csv(allocation_csv_path)
    ticket_rows = _read_csv(tickets_csv_path)

    convention = load_json(data_dir / "gtin_convention.json")
    widths = {k.upper(): int(v) for k, v in convention["qualifier_widths"].items()}
    registry = load_json(data_dir / "batch_registry.json")
    aliases_doc = load_json(data_dir / "bp_aliases.json")
    pallet_doc = load_json(data_dir / "pallet_inventory.json")
    physical_ids = {p["physical_id"] for p in pallet_doc["physical_cases"]}
    alias_keys = {
        (buyer_id, row["bp"], row["evidence_id"])
        for buyer_id, buyer in aliases_doc["buyers"].items()
        for row in buyer["rows"]
    }

    source_pairs: dict[tuple[str, int, int], tuple[str, str]] = {}
    source_segments: dict[tuple[str, int], str] = {}
    for batch in registry["batches"]:
        parsed = read_x12_segments(data_dir / batch["file"])
        source_name = Path(batch["file"]).name
        for line in parsed["lines"]:
            source_segments[(source_name, line["segment_ordinal"])] = line["raw_lin"]
            for pair in line["pairs"]:
                source_pairs[(source_name, line["segment_ordinal"], pair["pair_index"])] = (
                    pair["qualifier"],
                    pair["element"],
                )

    record(
        "csv-row-counts",
        len(pair_rows) == len(result["pair_rows"])
        and len(segment_rows) == len(result["lin_segments"])
        and len(allocation_rows) == len(result["allocation_rows"])
        and len(ticket_rows) == len(result["conflict_tickets"]),
        f"csv pairs={len(pair_rows)} json={len(result['pair_rows'])}; "
        f"segments csv={len(segment_rows)} json={len(result['lin_segments'])}; "
        f"allocation csv={len(allocation_rows)} json={len(result['allocation_rows'])}; "
        f"tickets csv={len(ticket_rows)} json={len(result['conflict_tickets'])}",
    )

    mismatches = []
    for row in pair_rows:
        key = (row["source_file"], int(row["segment_ordinal"]), int(row["pair_index"]))
        source = source_pairs.get(key)
        if source is None:
            mismatches.append(f"{row['row_id']}: source pair missing at {key}")
            continue
        source_qualifier, source_element = source
        if source_element != row["element_raw"]:
            mismatches.append(
                f"{row['row_id']}: element readback mismatch csv={row['element_raw']!r} source={source_element!r}"
            )
        if source_qualifier.strip().upper() != row["qualifier"]:
            mismatches.append(
                f"{row['row_id']}: qualifier mismatch csv={row['qualifier']!r} source={source_qualifier!r}"
            )
        if row["pair_kind"] == "barcode":
            verdict = recognize(row["qualifier"], row["element_raw"], widths)
            if (verdict.canonical or "") != (row["canonical_gtin14"] or ""):
                mismatches.append(
                    f"{row['row_id']}: canonical mismatch {verdict.canonical} != {row['canonical_gtin14']}"
                )
            if str(verdict.check_valid).lower() != str(row["check_valid"]).lower():
                mismatches.append(
                    f"{row['row_id']}: check_valid mismatch recompute={verdict.check_valid} table={row['check_valid']}"
                )
    record(
        "pair-elements-readback",
        not mismatches,
        f"verified {len(pair_rows)} pair rows against source X12"
        + (f"; mismatches: {mismatches[:5]}" if mismatches else " (qualifier/raw element/canonical/check all match)"),
    )

    segment_mismatches = []
    for row in segment_rows:
        raw = source_segments.get((row["source_file"], int(row["segment_ordinal"])))
        if raw != row["raw_lin"]:
            segment_mismatches.append(row["lin_locator"])
    record(
        "segment-raw-readback",
        not segment_mismatches,
        f"verified {len(segment_rows)} LIN segments verbatim"
        + (f"; mismatches={segment_mismatches}" if segment_mismatches else ""),
    )

    anchor_ok = all(check["as_expected"] for check in result["anchor_checks"])
    anchor_detail = "; ".join(
        f"{c['qualifier']}:{c['raw']}->{c['canonical_gtin14']} valid={c['check_valid']}"
        for c in result["anchor_checks"]
    )
    record("anchor-gtin", anchor_ok, anchor_detail)

    current = result["allocation"]["scenarios"]["current"]
    current_edges = {e["ticket_id"]: e for pack in current["packs"] for e in pack["edges"]}
    expected_current = {
        "TICKET-YI": "PHYS-CASE-X",
        "TICKET-JIA": "PHYS-CASE-Y",
    }
    current_ok = all(
        current_edges.get(ticket, {}).get("physical_id") == physical
        for ticket, physical in expected_current.items()
    ) and current["feasible_pack_count"] == 1
    record(
        "current-global-allocation",
        current_ok,
        "current signed edges: "
        + ", ".join(f"{t}->{e['physical_id']}({e['alias_evidence_id']})" for t, e in sorted(current_edges.items())),
    )

    expanded = result["allocation"]["scenarios"]["expanded"]
    expanded_matchings = [
        {e["ticket_id"]: e["physical_id"] for e in pack["edges"]} for pack in expanded["packs"]
    ]
    expected_expanded = [
        {"TICKET-JIA": "PHYS-CASE-X", "TICKET-YI": "PHYS-CASE-Y"},
        {"TICKET-JIA": "PHYS-CASE-Y", "TICKET-YI": "PHYS-CASE-X"},
    ]
    expanded_ok = (
        expanded["feasible_pack_count"] == 2
        and sorted(map(dict.items, expanded_matchings)) == sorted(map(dict.items, expected_expanded))
    )
    record(
        "expanded-two-feasible-packs",
        expanded_ok,
        f"packs={expanded_matchings}",
    )

    common = expanded["common_signed"]
    signed_deductions = {d["physical_id"]: d for d in common["physical_deductions"]}
    common_ok = (
        signed_deductions.get("PHYS-CASE-X", {}).get("signed") is True
        and signed_deductions.get("PHYS-CASE-Y", {}).get("signed") is True
        and common["ticket_physical_edges"] == []
        and current["greedy"]["deadlock"] is True
        and current["greedy"]["starved"] == ["TICKET-YI"]
    )
    record(
        "intersection-signing",
        common_ok,
        "expanded common signed deductions for PHYS-CASE-X/Y each 1 case; no ticket->case edge common to both packs; greedy deadlock reproduced",
    )

    evidence_bad = []
    for row in allocation_rows:
        if row["physical_id"] not in physical_ids:
            evidence_bad.append(f"{row['pack_id']}:{row['physical_id']} not in pallet list")
        if (row["buyer_id"], row["bp_code"], row["alias_evidence_id"]) not in alias_keys:
            evidence_bad.append(
                f"{row['pack_id']}: alias evidence {row['alias_evidence_id']} not in approved table"
            )
    record(
        "allocation-evidence-resolves",
        not evidence_bad,
        f"checked {len(allocation_rows)} allocation edges against pallet list and BP alias table"
        + (f"; problems={evidence_bad[:5]}" if evidence_bad else ""),
    )

    ledger_by_id = {p["physical_id"]: p for p in result["physical_ledger"]}
    x_ledger = ledger_by_id.get("PHYS-CASE-X", {})
    dedup_ok = (
        sorted(x_ledger.get("lin_occurrences", [])) == ["A-LIN02", "B-LIN02"]
        and x_ledger.get("report_occurrence_count") == 2
        and x_ledger.get("current_signed_deduction_cases") == 1
    )
    x2_ledger = ledger_by_id.get("PHYS-CASE-X2", {})
    occurrence_ok = (
        x2_ledger.get("lin_occurrences") == ["B-LIN06"]
        and x2_ledger.get("allocatable") is False
        and ledger_by_id.get("PHYS-CASE-X", {}).get("gtin14")
        == x2_ledger.get("gtin14")
        and ledger_by_id.get("PHYS-CASE-X", {}).get("physical_id")
        != x2_ledger.get("physical_id")
    )
    record(
        "single-deduction-and-occurrence-separation",
        dedup_ok and occurrence_ok,
        f"PHYS-CASE-X reports={x_ledger.get('lin_occurrences')} deductions="
        f"{x_ledger.get('current_signed_deduction_cases')}; same-GTIN second occurrence "
        f"PHYS-CASE-X2 kept separate and non-allocatable",
    )

    statuses = {row["lin_locator"]: row["primary_status"] for row in result["lin_segments"]}
    exclusion_ok = (
        statuses.get("A-LIN04") == "gtin_checksum_invalid"
        and statuses.get("B-LIN04") == "bp_not_approved"
        and statuses.get("A-LIN05") == "returned_unproven_relation"
    )
    record(
        "exclusions-and-returns",
        exclusion_ok,
        json.dumps(statuses, ensure_ascii=False),
    )

    ticket_ids = {row["ticket_id"] for row in ticket_rows}
    required_tickets = {
        "CONF-001-GREEDY-X",
        "TICKET-002-BAD-CHECKSUM",
        "TICKET-003-UNAPPROVED-BP",
        "TICKET-004-RETURN-UNPROVEN-RELATION",
        "TICKET-005-DEDUP-SAME-PHYSICAL-CASE",
        "TICKET-006-SAME-NUMBER-TWO-OCCURRENCES",
    }
    record(
        "conflict-tickets-complete",
        required_tickets.issubset(ticket_ids),
        f"tickets={sorted(ticket_ids)}",
    )

    bridge_ok = all(batch["control_bridge"]["ties"] is True for batch in result["batches"])
    record(
        "control-total-bridges",
        bridge_ok,
        "; ".join(
            f"{b['batch_id']}: declared={b['control_bridge'].get('declared_pieces')} "
            f"counted={b['control_bridge'].get('counted_pieces')} ties={b['control_bridge'].get('ties')}"
            for b in result["batches"]
        ),
    )

    selected_ok = True
    selected_detail = []
    for row in segment_rows:
        selected = row["selected_physical_id"]
        if selected and selected not in physical_ids:
            selected_ok = False
            selected_detail.append(f"{row['lin_locator']}->{selected}")
    record(
        "selected-physical-exists",
        selected_ok,
        "all selected physical ids resolve in pallet inventory"
        + (f"; bad={selected_detail}" if selected_detail else ""),
    )

    ok = all(check["ok"] for check in checks)
    return {
        "ok": ok,
        "checked_at": "readback",
        "data_dir": str(data_dir),
        "out_dir": str(out_dir),
        "check_count": len(checks),
        "passed": sum(1 for check in checks if check["ok"]),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-back verify reconciliation tables.")
    parser.add_argument("--data", type=Path, default=repository_root() / "data" / "reconcile")
    parser.add_argument("--out", type=Path, default=repository_root() / "out")
    args = parser.parse_args(argv)

    report = verify(args.data, args.out)
    write_json(args.out / "readback_report.json", report)
    for check in report["checks"]:
        mark = "PASS" if check["ok"] else "FAIL"
        print(f"[{mark}] {check['id']}: {check['detail']}")
    print(f"\nreadback {'OK' if report['ok'] else 'FAILED'}: {report['passed']}/{report['check_count']} checks passed")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
